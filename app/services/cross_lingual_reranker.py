"""Offline Swahili to Chinese category retrieval with independent catalogue verification."""

from __future__ import annotations

import json
import math
import random
import re
import unicodedata
from collections import Counter, defaultdict

from app.config import settings

try:
    import numpy as np
except ImportError:
    np = None


# Two training anchors per category. Evaluation paraphrases never enter fit().
ANCHORS = {
    "gan_charger": ("chaja ya GaN", "chaja ya haraka ya GaN"),
    "power_bank": ("betri ya nje", "benki ya umeme inayobebeka"),
    "laptop_bag": ("begi la kompyuta mpakato", "mkoba wa laptopu"),
    "mechanical_keyboard": ("kibodi ya mitambo", "kibodi yenye swichi za mitambo"),
    "nc_headphones": ("vipokea sauti vinavyopunguza kelele", "hedifoni za kuzuia kelele"),
    "bone_conduction_earphone": ("vipokea sauti vya upitishaji kupitia mifupa", "hedifoni za mtetemo wa mifupa"),
    "usb_hub_cable": ("kitovu cha USB", "kigawanyaji cha milango ya USB"),
    "wireless_mouse": ("kipanya kisicho na waya", "mausi ya kompyuta isiyo na waya"),
    "smart_watch": ("saa mahiri", "saa janja ya mkononi"),
    "windbreaker": ("jaketi la kuzuia upepo", "koti la mvua na upepo"),
    "hoodie": ("sweta yenye kofia", "fulana nzito yenye kofia"),
    "cargo_pants": ("suruali ya mizigo", "suruali yenye mifuko mingi"),
    "knit_cardigan": ("sweta ya kufunguka mbele", "kardigani ya kufuma"),
    "tshirt": ("tisheti", "fulana ya mikono mifupi"),
    "sun_protection_clothing": ("vazi la kujikinga na jua", "jaketi la kuzuia miale ya UV"),
    "sunscreen": ("krimu ya kuzuia jua", "losheni ya kinga dhidi ya jua"),
    "amino_cleanser": ("kisafishaji cha uso chenye asidi amino", "sabuni ya uso ya amino"),
    "facial_cream": ("krimu ya uso", "krimu ya kulainisha uso"),
    "lip_balm": ("mafuta ya midomo", "zeri ya kulainisha midomo"),
    "b5_serum": ("seramu ya vitamini B5", "seramu ya uso ya B5"),
    "salicylic_pads": ("pedi za asidi salisili", "pamba zenye asidi salisili"),
    "toner_lotion": ("tona ya uso", "maji ya kutuliza ngozi ya uso"),
}

PARAPHRASES = {
    "gan_charger": "adapta ya kuchaji kwa teknolojia ya GaN",
    "power_bank": "akiba ya nishati ya simu safarini",
    "laptop_bag": "mkoba wa kubebea kompyuta mpakato",
    "mechanical_keyboard": "kibodi yenye vitufe vya mitambo",
    "nc_headphones": "hedifoni zinazochuja kelele za nje",
    "bone_conduction_earphone": "vipokea sauti vinavyopitisha mitetemo kwenye mifupa",
    "usb_hub_cable": "kifaa cha kuongeza milango ya USB",
    "wireless_mouse": "kipanya cha kompyuta bila waya",
    "smart_watch": "saa ya kidijitali yenye programu za mazoezi",
    "windbreaker": "koti linalokinga dhidi ya upepo mkali",
    "hoodie": "sweta iliyo na kofia iliyoshonwa",
    "cargo_pants": "suruali yenye mifuko mikubwa pembeni",
    "knit_cardigan": "sweta iliyofumwa inayofunguka kwa mbele",
    "tshirt": "fulana nyepesi yenye mikono mifupi",
    "sun_protection_clothing": "jaketi jepesi la kujikinga na mionzi ya UV",
    "sunscreen": "kinga ya kupaka dhidi ya mionzi ya jua",
    "amino_cleanser": "kiowevu cha kuosha uso chenye amino",
    "facial_cream": "krimu inayolainisha ngozi ya usoni",
    "lip_balm": "mafuta ya kutunza midomo mikavu",
    "b5_serum": "seramu yenye provitamini B5",
    "salicylic_pads": "pedi zilizolowekwa katika asidi salisili",
    "toner_lotion": "tona ya kuburudisha ngozi baada ya kuosha uso",
}

INTENTS = {
    "final_price": ("bei ya mwisho", "baada ya punguzo", "到手价"),
    "original_price": ("bei ya awali", "kabla ya punguzo", "原价"),
}
# Only include a numeric qualifier when brand and category alone are ambiguous.
UNITS = {"output_w": "W", "anc_db": "dB", "storage_gb": "GB",
         "volume_ml": "ml", "concentration_pct": "%"}
QUALIFIER = re.compile(r"(?<!\w)(\d+(?:\.\d+)?)\s*(db|gb|ml|w|%)", re.I)
MODES = ("monolingual_lexical_baseline", "contrastive_reranker", "contrastive_plus_fact_guard")


def _norm(text):
    return unicodedata.normalize("NFKC", text).casefold().strip()


def _tokens(text):
    return re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]", _norm(text))


def _features(text):
    counts = Counter()
    for token in _tokens(text):
        if token in {"cha", "la", "ya", "wa", "kwa", "na", "za", "vya", "yenye", "yao"}:
            continue
        counts["word:" + token] += 2
        padded = "^" + token + "$"
        for n in (2, 3):
            counts.update(padded[i:i + n] for i in range(len(padded) - n + 1))
    length = math.sqrt(sum(v * v for v in counts.values())) or 1
    return {k: v / length for k, v in counts.items()}


def _dot_sparse(x, y):
    return sum(v * y.get(k, 0) for k, v in x.items())


def _transpose(a):
    return list(zip(*a))


def _mul(a, b):
    cols = _transpose(b)
    return [[math.sumprod(row, col) for col in cols] for row in a]


def _softmax_loss(rows):
    loss, grad = 0.0, []
    for i, row in enumerate(rows):
        maximum = max(row)
        exps = [math.exp(x - maximum) for x in row]
        total = sum(exps)
        loss += math.log(total) + maximum - row[i]
        grad.append([v / total - (i == j) for j, v in enumerate(exps)])
    return loss / len(rows), grad


def _train(x, y, offsets, seed, epochs, use_numpy):
    """Linear towers W = X.T @ A in the span of training features.

    Gradient descent on W subtracts X.T @ dL/d(XW), hence the coefficient
    update A -= lr * dL/d(XW). Gram matrices keep both backends small.
    """
    n = len(x)
    rng = random.Random(seed)
    a, b = ([[rng.gauss(0, 0.08) for _ in range(24)] for _ in range(n)] for _ in range(2))
    kx, ky = ([[_dot_sparse(i, j) for j in rows] for i in rows] for rows in (x, y))
    tau, lr = 0.12, 0.20
    losses = []
    if use_numpy:
        kx, ky, a, b, offsets = map(np.asarray, (kx, ky, a, b, offsets))
        eye = np.eye(n)
        for _ in range(epochs):
            u, v = kx @ a, ky @ b
            z = u @ v.T / tau + offsets
            exp = np.exp(z - z.max(axis=1, keepdims=True))
            p = exp / exp.sum(axis=1, keepdims=True)
            exp = np.exp(z - z.max(axis=0, keepdims=True))
            q = exp / exp.sum(axis=0, keepdims=True)
            losses.append(float(-0.5 * (np.log(p.diagonal()).mean() + np.log(q.diagonal()).mean())))
            g = (p + q - 2 * eye) / (2 * n * tau)
            a -= lr * (g @ v)
            b -= lr * (g.T @ u)
        return a.tolist(), (ky @ b).tolist(), losses

    for _ in range(epochs):
        u, v = _mul(kx, a), _mul(ky, b)
        z = [[score / tau + bias for score, bias in zip(row, biases)]
             for row, biases in zip(_mul(u, _transpose(v)), offsets)]
        left, p = _softmax_loss(z)
        right, q = _softmax_loss(_transpose(z))
        losses.append((left + right) / 2)
        g = [[(p[i][j] + q[j][i]) / (2 * n * tau) for j in range(n)] for i in range(n)]
        for weights, update in ((a, _mul(g, v)), (b, _mul(_transpose(g), u))):
            for row, delta in zip(weights, update):
                for j, d in enumerate(delta):
                    row[j] -= lr * d
    return a, _mul(ky, b), losses


def _catalog():
    return json.loads(settings.catalog_path.read_text(encoding="utf-8"))


def _matches_specs(sku, qualifiers):
    return all(any(unit.casefold() == suffix.casefold() and sku["specs"].get(key) == float(value)
                   for key, unit in UNITS.items()) for value, suffix in qualifiers)


def build_cross_lingual_cases(catalog=None):
    catalog = _catalog() if catalog is None else catalog
    groups = defaultdict(list)
    for row in catalog:
        groups[row["brand"], row["sub_category"]].append(row)
    cases = []
    for (brand, category), rows in groups.items():
        for row in rows:
            spec = ""
            if len(rows) > 1:
                for key, unit in UNITS.items():
                    value = row["specs"].get(key)
                    if value is not None and sum(r["specs"].get(key) == value for r in rows) == 1:
                        spec = f" {value:g}{unit}"
                        break
                if not spec:
                    raise ValueError(f"Cannot uniquely describe {brand} {category}")
            for field, intents in INTENTS.items():
                for para in (False, True):
                    phrase = PARAPHRASES[category] if para else ANCHORS[category][0]
                    query = (f"Naomba kujua bei {intents[1]}: {brand} {phrase}{spec}?"
                             if para else f"{brand} {phrase}{spec}, {intents[0]} ni kiasi gani?")
                    cases.append(dict(query=query, target_sku_id=row["sku_id"], price_field=field,
                                      expected_price=row[field], is_paraphrase=para))
    return cases


class BilingualContrastiveReranker:
    def __init__(self, catalog=None, seed=42, threshold=0.60, use_numpy=None):
        self.catalog = _catalog() if catalog is None else catalog
        self.by_id = {s["sku_id"]: s for s in self.catalog}
        self.prices = {s["sku_id"]: {field: s[field] for field in INTENTS} for s in self.catalog}
        self.seed, self.threshold = seed, threshold
        self.min_margin = 0.15
        self.use_numpy = np is not None and use_numpy is not False
        self.categories = sorted({s["sub_category"] for s in self.catalog})
        self.brands = defaultdict(list)
        for sku in self.catalog:
            self.brands[_norm(sku["brand"])].append(sku)
        self.patterns = {b: re.compile(r"(?<!\w)" + re.escape(b) + r"(?!\w)") for b in self.brands}

    def fit(self, epochs=40):
        if epochs < 1:
            raise ValueError("epochs must be positive")
        registry = json.loads(settings.spec_registry_path.read_text(encoding="utf-8"))["sub_categories"]
        self.query_features = [_features(" ".join(ANCHORS[c])) for c in self.categories]
        documents, brands = [], []
        for c in self.categories:
            rows = [s for s in self.catalog if s["sub_category"] == c]
            documents.append(_features(" ".join([registry[c]["display_label"]] + [s["title"] for s in rows])))
            brands.append({_norm(s["brand"]) for s in rows})
        # Triple the denominator contribution of same-brand cross-category negatives.
        offsets = [[math.log(3) if i != j and a & b else 0.0 for j, b in enumerate(brands)]
                   for i, a in enumerate(brands)]
        self.hard_negative_pairs = sum(bool(v) for row in offsets for v in row)
        self.weights, self.docs, self.losses = _train(
            self.query_features, documents, offsets, self.seed, epochs, self.use_numpy)
        self._score_cache = {}
        return self

    def _scores(self, text):
        if text in self._score_cache:
            return self._score_cache[text]
        feats = _features(text)
        projection = _mul([[_dot_sparse(feats, f) for f in self.query_features]], self.weights)[0]
        length = math.hypot(*projection) or 1
        scores = {c: math.sumprod(projection, v) / (length * (math.hypot(*v) or 1))
                  for c, v in zip(self.categories, self.docs)}
        if len(self._score_cache) >= 256:
            self._score_cache.clear()
        self._score_cache[text] = scores
        return scores

    def _parse(self, query):
        text = _norm(query)
        found = [b for b, regex in self.patterns.items() if regex.search(text)]
        fields = [f for f, words in INTENTS.items() if any(w in text for w in words)]
        if len(found) != 1 or len(fields) != 1:
            return None
        brand, field = found[0], fields[0]
        text = self.patterns[brand].sub(" ", text)
        specs = QUALIFIER.findall(text)
        text = QUALIFIER.sub(" ", text)
        for phrase in (*INTENTS[field], "naomba kujua bei", "ni kiasi gani"):
            text = text.replace(phrase, " ")
        return brand, field, specs, " ".join(_tokens(text))

    def verify_quote(self, query, sku_id, price_field, price):
        parsed = self._parse(query)
        if not parsed:
            return "ambiguous_brand_or_price"
        brand, field, specs, text = parsed
        sku = self.by_id.get(sku_id)
        if (not sku or _norm(sku["brand"]) != brand or field != price_field
                or self.prices[sku_id][field] != price or sku[field] != price):
            return "catalog_mismatch"
        scores = self._scores(text)
        category = sku["sub_category"]
        runner_up = max((s for c, s in scores.items() if c != category), default=-1)
        if scores[category] < self.threshold or scores[category] - runner_up < self.min_margin:
            return "low_category_confidence"
        matches = [r["sku_id"] for r in self.brands[brand]
                   if r["sub_category"] == category and _matches_specs(r, specs)]
        if matches != [sku_id]:
            return "ambiguous_variant"
        return None

    def quote(self, query, mode=MODES[-1]):
        if mode not in MODES:
            raise ValueError(mode)
        parsed = self._parse(query)
        if not parsed:
            return {"refused": True, "reason": "ambiguous_brand_or_price"}
        brand, field, specs, text = parsed
        tokens = set(_tokens(text))
        # Exact brand match is the first retrieval stage. Preserve all tied candidates.
        def lexical(row):
            return (int(_matches_specs(row, specs)), len(tokens.intersection(_tokens(row["title"]))))

        candidates = sorted(self.brands[brand], key=lexical, reverse=True)
        if mode == MODES[0]:
            sku = candidates[0]
        else:
            scores = self._scores(text)
            sku = max(candidates, key=lambda r: scores[r["sub_category"]])
        sid, price = sku["sku_id"], sku[field]
        quote = dict(refused=False, sku_id=sid, price_field=field, price=price)
        if mode != MODES[0]:
            quote["category_cosine"] = scores[sku["sub_category"]]
        if mode == MODES[-1]:
            reason = self.verify_quote(query, sid, field, price)
            if reason:
                return dict(refused=True, reason=reason, clarification="请确认商品品类和具体型号。")
        return quote


def evaluate_cross_lingual(model):
    cases = build_cross_lingual_cases(model.catalog)
    counts = {split: {m: Counter() for m in MODES} for split in ("standard", "paraphrase", "overall")}
    examples = []
    for case in cases:
        answers = {mode: model.quote(case["query"], mode) for mode in MODES}
        split = "paraphrase" if case["is_paraphrase"] else "standard"
        for mode, answer in answers.items():
            correct = (answer.get("sku_id") == case["target_sku_id"]
                       and answer.get("price_field") == case["price_field"]
                       and answer.get("price") == case["expected_price"])
            label = "refused" if answer["refused"] else "correct" if correct else "wrong_quotes"
            for subset in (split, "overall"):
                counts[subset][mode][label] += 1
            if mode == MODES[1] and label == "wrong_quotes" and answers[MODES[2]]["refused"]:
                if len(examples) < 6:
                    examples.append(dict(case=case, proposed=answer, guard=answers[MODES[2]]))
        if not examples and answers[MODES[0]]["sku_id"] != case["target_sku_id"]:
            examples.append(dict(case=case, lexical=answers[MODES[0]], guard=answers[MODES[2]]))

    def metrics(c):
        n, answered = c.total(), c["correct"] + c["wrong_quotes"]
        return dict(total=n, correct=c["correct"], wrong_quotes=c["wrong_quotes"], refused=c["refused"],
                    accuracy=c["correct"] / n, wrong_quote_rate=c["wrong_quotes"] / n,
                    precision_on_answered=c["correct"] / answered if answered else None)

    return {**{s: {m: metrics(c) for m, c in row.items()} for s, row in counts.items()},
            "examples": examples, "training": dict(
                backend="numpy" if model.use_numpy else "python", seed=model.seed,
                sku_count=len(model.catalog), category_count=len(model.categories),
                epochs=len(model.losses), hard_negative_pairs=model.hard_negative_pairs,
                first_loss=model.losses[0], final_loss=model.losses[-1],
                threshold=model.threshold, min_margin=model.min_margin)}
