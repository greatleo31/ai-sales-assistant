import React, { useEffect, useRef, useState } from 'react';
import ProductImagePreview from './ProductImagePreview.jsx';
import {
  IconMore,
  IconBagPlus,
  IconCouponBadge,
  IconOrderBadge,
  IconSearchBadge,
} from './H5Icons.jsx';

function safeFormatPrice(val, defaultVal = '0') {
  const num = Number(val);
  if (!Number.isFinite(num)) return defaultVal;
  return num.toFixed(1).replace(/\.0$/, '');
}

function safeCalcDiscount(orig, final) {
  const o = Math.round((Number(orig) || 0) * 100);
  const f = Math.round((Number(final) || 0) * 100);
  const diff = Math.max(0, o - f);
  return (diff / 100).toFixed(1).replace(/\.0$/, '');
}

const getSkuImage = (skuId) => `/static/images/${skuId}.jpg`;

export const HOME_PRODUCT_HOOKS = [
  {
    id: 'hook-headphones',
    tag: '看过',
    image: getSkuImage('SKU-3C-019'),
    question: '这款漫步者W820NB耳机和索尼差别大吗',
    buttonText: '看亮点',
    prompt: '这款漫步者 W820NB 双金标头戴式降噪耳机有哪些核心亮点？200多元值得买吗？',
  },
  {
    id: 'hook-keyboard',
    tag: '看过',
    image: getSkuImage('SKU-3C-015'),
    question: '有没有类似风格的三模机械键盘平价款推荐？',
    buttonText: '试一试',
    prompt: '我想买一把无线三模热插拔机械键盘，预算 150 元以内，有平价款推荐吗？',
  },
  {
    id: 'hook-jacket',
    tag: '看过',
    image: getSkuImage('SKU-APP-001'),
    question: '同价位有没有更值得入手的防水冲锋衣推荐？',
    buttonText: '试一试',
    prompt: '帮我看看拓路者暴雨级防水超轻冲锋衣的亮点和到手好价',
  },
  {
    id: 'hook-wishlist',
    tag: '看过',
    image: getSkuImage('SKU-3C-001'),
    question: '想买一台家用空气炸锅，目前有现货吗？',
    buttonText: '试一试',
    prompt: '想买一台家用空气炸锅，目前有现货吗？',
  },
];

/* 半屏弹窗：购物车 & 已购买列表（1:1 复刻截图6 选择商品布局） */
export const CART_ITEMS = [
  {
    id: 'cart-1',
    sku_id: 'SKU-3C-004',
    title: '绿联 13.3寸轻薄笔记本防刮内胆包 适配MacBook Air',
    spec: '13.3寸【防泼水绒里+便携轻薄】深空灰 >',
    price: 15.9,
    orig_price: 25.0,
    shop: '绿联数码官方旗舰店',
    image: getSkuImage('SKU-3C-004'),
  },
  {
    id: 'cart-2',
    sku_id: 'SKU-3C-019',
    title: '漫步者 W820NB 双金标版 头戴式主动降噪蓝牙耳机',
    spec: '云岩白【-43dB深度降噪+50h长续航】 >',
    price: 239.0,
    orig_price: 299.0,
    shop: '漫步者官方自营旗舰店',
    image: getSkuImage('SKU-3C-019'),
  },
  {
    id: 'cart-3',
    sku_id: 'SKU-APP-017',
    title: '重磅 280g/㎡ 新疆长绒棉纯白短袖T恤 防凸点不透肉打底衫',
    spec: 'L码【280g重磅纯棉+久洗不变形】本白 >',
    price: 59.0,
    orig_price: 79.0,
    shop: '惠购精选服饰自营店',
    image: getSkuImage('SKU-APP-017'),
  },
  {
    id: 'cart-4',
    sku_id: 'SKU-BEA-004',
    title: '适乐肤 C霜 三重神经酰胺NP深层保湿修护面霜 50ml',
    spec: '50ml标准装【干敏皮修护屏障】 >',
    price: 79.0,
    orig_price: 98.0,
    shop: '适乐肤官方海外旗舰店',
    image: getSkuImage('SKU-BEA-004'),
  },
  {
    id: 'cart-5',
    sku_id: 'SKU-3C-001',
    title: '安克 Anker 30W 氮化镓超能充 Nano3 折叠插脚单口快充头',
    spec: '冰晶蓝【30W疾速快充+折叠插脚】 >',
    price: 35.0,
    orig_price: 49.0,
    shop: 'Anker安克官方旗舰店',
    image: getSkuImage('SKU-3C-001'),
  },
];

export const PURCHASED_ITEMS = [
  {
    id: 'ord-1',
    order_id: 'ORD-20261001-001',
    sku_id: 'SKU-APP-001',
    title: '拓路者 10000mm暴雨级防水超轻冲锋衣 280g便携防风外套',
    spec: 'XL码【暴雨级防水+支持7天无理由】苍山绿 >',
    price: 399.0,
    orig_price: 459.0,
    shop: '订单号 ORD-20261001-001 · 已签收',
    image: getSkuImage('SKU-APP-001'),
  },
  {
    id: 'ord-2',
    order_id: 'ORD-20261001-002',
    sku_id: 'SKU-3C-015',
    title: 'VGN V98Pro 三模无线客制化机械键盘 TTC金粉轴V2',
    spec: '极光蓝【15天价保期内·可退差价¥100】 >',
    price: 249.0,
    orig_price: 349.0,
    shop: '订单号 ORD-20261001-002 · 已签收',
    image: getSkuImage('SKU-3C-015'),
  },
  {
    id: 'ord-3',
    order_id: 'ORD-20261001-005',
    sku_id: 'SKU-BEA-011',
    title: '修丽可 色修B5保湿舒缓精华液 30ml 泛醇透明质酸退红修护',
    spec: '30ml【顺丰派送中·SF1420981234】 >',
    price: 169.0,
    orig_price: 199.0,
    shop: '订单号 ORD-20261001-005 · 运输中',
    image: getSkuImage('SKU-BEA-011'),
  },
];

/* ==========================================================================
   3. 卡片内嵌浅灰底 Generative UI 组件群（1:1 复刻截图2/3/4/5）
   ========================================================================== */

export function AssistantPresetGrayTabs({ presetType, onSendPrompt, onOpenSheet }) {
  if (presetType === 'buy_assistant') {
    const items = [
      {
        title: '天凉了该添件外套',
        desc: '最近降温明显，帮你挑几件保暖防风又好看的外套与开衫',
        image: getSkuImage('SKU-APP-001'),
        prompt: '最近降温了，帮我推荐几件保暖防风又好看的冲锋衣或针织开衫外套',
      },
      {
        title: '换季皮肤干痒怎么救',
        desc: '秋冬换季皮肤容易缺水，挑款保湿力强的神经酰胺面霜',
        image: getSkuImage('SKU-BEA-004'),
        prompt: '秋冬换季皮肤干燥敏感，帮我推荐一款保湿力强又不闷痘的修护面霜',
      },
      {
        title: '差旅通勤数码好装备',
        desc: '降噪耳机与轻便快充现在买更划算，帮你看看哪款省心好用',
        image: getSkuImage('SKU-3C-019'),
        prompt: '帮我推荐一套适合通勤差旅的头戴式降噪耳机和氮化镓快充头',
      },
    ];
    return (
      <div className="hg-gray-tabs-stack">
        {items.map((it) => (
          <button
            key={it.title}
            type="button"
            className="hg-gray-feature-card"
            onClick={() => onSendPrompt(it.prompt)}
          >
            <div className="hg-gray-feature-top">
              <span className="hg-gray-feature-title">
                <span className="hg-star-red">✦</span>
                <span>{it.title}</span>
              </span>
              <span className="hg-arrow-ne">↗</span>
            </div>
            <div className="hg-gray-feature-bottom">
              <span className="hg-gray-feature-desc">{it.desc}</span>
              <img className="hg-gray-feature-thumb" src={it.image} alt={it.title} />
            </div>
          </button>
        ))}
      </div>
    );
  }

  if (presetType === 'order_assistant') {
    return (
      <div className="hg-gray-pill-list">
        <button
          type="button"
          className="hg-gray-action-pill"
          onClick={() =>
            onSendPrompt('帮我总结下最近订单 ORD-20261001-005 和 ORD-20261001-001 的物流进度')
          }
        >
          <span>帮我总结下最近订单的物流进度</span>
          <span className="hg-arrow-ne">↗</span>
        </button>
        <button
          type="button"
          className="hg-gray-action-pill"
          onClick={() =>
            onSendPrompt('查一下我最近的购买记录，看看哪笔订单能退差价或7天无理由退货')
          }
        >
          <span>查一下我最近的购买记录</span>
          <span className="hg-arrow-ne">↗</span>
        </button>
        <button
          type="button"
          className="hg-gray-action-pill"
          onClick={() => onOpenSheet('purchased')}
        >
          <span>找一笔订单发起服务</span>
          <span className="hg-arrow-ne">&gt;</span>
        </button>
      </div>
    );
  }

  if (presetType === 'save_assistant') {
    return (
      <div className="hg-gray-tabs-stack">
        <button
          type="button"
          className="hg-gray-full-btn"
          onClick={() => onOpenSheet('cart')}
        >
          选择商品
        </button>
      </div>
    );
  }

  if (presetType === 'msg_assistant') {
    return (
      <div className="hg-gray-pill-list">
        <button
          type="button"
          className="hg-gray-action-pill"
          onClick={() => onSendPrompt('总结当前对话与订单需要注意的地方')}
        >
          <span>总结当前对话与订单需要注意的地方</span>
          <span className="hg-arrow-ne">↗</span>
        </button>
        <button
          type="button"
          className="hg-gray-action-pill"
          onClick={() => onSendPrompt('总结物流、售后等消息')}
        >
          <span>总结物流、售后等消息</span>
          <span className="hg-arrow-ne">↗</span>
        </button>
      </div>
    );
  }

  return null;
}

/**
 * 商品卡片（浅灰底内嵌在 AI 回答卡片中）
 */
export function ProductGenUICard({ products, priceCards }) {
  const [expandedSku, setExpandedSku] = useState(null);
  const [drawerMode, setDrawerMode] = useState('highlights');

  if (!products || products.length === 0) return null;

  const priceMap = {};
  (priceCards || []).forEach((pc) => {
    if (pc.sku_id) priceMap[pc.sku_id] = pc;
  });

  const toggleDrawer = (skuId, mode) => {
    if (expandedSku === skuId && drawerMode === mode) {
      setExpandedSku(null);
    } else {
      setExpandedSku(skuId);
      setDrawerMode(mode);
    }
  };

  return (
    <div className="hg-inbubble-section">
      {products.slice(0, 3).map((item) => {
        const skuId = item.sku_id;
        const priceInfo = priceMap[skuId];
        const rawFinal = item.final_price ?? item.price ?? 0;
        const rawOrig = item.original_price ?? priceInfo?.original_price ?? rawFinal;
        const finalPrice = safeFormatPrice(rawFinal);
        const origPrice = safeFormatPrice(rawOrig);
        const discount = safeCalcDiscount(rawOrig, rawFinal);
        const highlights = item.highlights || item.matched_tags || [];
        const isExpanded = expandedSku === skuId;

        return (
          <div key={skuId} className="hg-prod-item">
            <ProductImagePreview
              src={
                item.image_path ||
                item.image_url ||
                getSkuImage(item.sku_id || 'SKU-3C-001')
              }
              alt={item.title || '商品图片'}
            />
            <div className="hg-prod-info">
              <div className="hg-prod-name">{item.title}</div>
              <div className="hg-prod-price">¥{finalPrice}</div>
              <div className="hg-prod-actions">
                <button
                  type="button"
                  className="hg-primary-btn"
                  onClick={() => toggleDrawer(skuId, 'highlights')}
                >
                  {isExpanded && drawerMode === 'highlights' ? '收起亮点' : '看亮点'}
                </button>
                <button
                  type="button"
                  className="hg-secondary-btn"
                  style={{ background: '#FFFFFF' }}
                  onClick={() => toggleDrawer(skuId, 'price')}
                >
                  {isExpanded && drawerMode === 'price' ? '收起好价' : '算好价'}
                </button>
              </div>
            </div>

            {isExpanded && drawerMode === 'highlights' && (
              <div className="hg-prod-drawer">
                {highlights.length > 0
                  ? `核心亮点：${highlights.slice(0, 4).join(' · ')}`
                  : '官方自营正品保障，支持 7 天无理由退货与 15 天自动价保。'}
              </div>
            )}

            {isExpanded && drawerMode === 'price' && (
              <div className="hg-prod-drawer">
                <div className="hg-order-kv">
                  <span className="hg-order-kv-label">日常价</span>
                  <span className="hg-order-kv-val">¥{origPrice}</span>
                </div>
                <div className="hg-order-kv">
                  <span className="hg-order-kv-label">官方直降立减</span>
                  <span className="hg-order-kv-val" style={{ color: 'var(--accent)' }}>
                    -¥{discount}
                  </span>
                </div>
                <div className="hg-order-kv">
                  <span className="hg-order-kv-label">预估到手好价</span>
                  <span className="hg-order-kv-val" style={{ color: 'var(--accent)' }}>
                    ¥{finalPrice}
                  </span>
                </div>
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

export const SUB_CATEGORY_ZH_MAP = {
  laptop_bag: '笔记本电脑包',
  gan_charger: '氮化镓快充充电器',
  mechanical_keyboard: '机械键盘',
  nc_headphones: '头戴式降噪耳机',
  power_bank: '移动电源',
  usb_hub_cable: 'Type-C拓展坞',
  hoodie: '卫衣',
  knit_cardigan: '针织开衫',
  windbreaker: '户外冲锋衣',
  cargo_pants: '工装裤',
  tshirt: '短袖T恤',
  facial_cream: '保湿修护面霜',
  amino_cleanser: '氨基酸洁面',
  sunscreen: '防晒霜',
  b5_serum: 'B5修护精华液',
  salicylic_pads: '水杨酸棉片',
  lip_balm: '润唇膏',
  bone_conduction_earphone: '骨传导运动耳机',
  smart_watch: '智能运动手表',
  wireless_mouse: '无线轻量化鼠标',
  sun_protection_clothing: '户外防晒服',
  toner_lotion: '修护舒缓爽肤水',
};

function getRelaxationTabLabel(prod, idx) {
  const rp = String(prod?.relaxation_path || '').trim().toLowerCase();
  if (rp === 'a' || rp === 'path_a' || rp === 'relax_budget') return '保配置';
  if (rp === 'b' || rp === 'path_b' || rp === 'relax_spec') return '保预算';
  if (rp === 'astar_relax') return '图谱折中';
  return idx === 0 ? '折中首选' : `折中备选 ${idx}`;
}

/**
 * 双路径冲突松弛浅灰块 + 流内预算滑块（按真实 relaxation_path 枚举贴标，绝不按位置错标）
 */
export function RelaxationGenUICard({ products, maxBudget, subCategory, onSendPrompt }) {
  const [activeIdx, setActiveIdx] = useState(0);
  const initialBudget = Number(maxBudget) > 0 ? Number(maxBudget) : 150;
  const [sliderBudget, setSliderBudget] = useState(initialBudget);

  useEffect(() => {
    if (Number(maxBudget) > 0) {
      setSliderBudget(Number(maxBudget));
    }
  }, [maxBudget]);

  if (!products || products.length < 2) return null;
  const tabProds = products.slice(0, 2);
  const safeIdx = activeIdx < tabProds.length ? activeIdx : 0;
  const current = tabProds[safeIdx];
  const rawSub = subCategory || current.sub_category || tabProds[0].sub_category || '';
  const targetSubCat = SUB_CATEGORY_ZH_MAP[rawSub] || rawSub || '款式';
  const maxProdPrice = Math.max(...tabProds.map((p) => Number(p?.final_price || 0)), initialBudget);
  const minProdPrice = Math.min(...tabProds.map((p) => Number(p?.final_price || 30)));
  const sliderMax = Math.max(600, Math.ceil((maxProdPrice * 1.3) / 50) * 50);
  const sliderMin = Math.min(20, Math.max(10, Math.floor(minProdPrice * 0.6)));

  return (
    <div className="hg-inbubble-section">
      <div className="hg-path-tabs">
        {tabProds.map((prod, idx) => (
          <button
            key={prod.sku_id || idx}
            type="button"
            className={`hg-path-tab ${safeIdx === idx ? 'active' : ''}`}
            onClick={() => setActiveIdx(idx)}
          >
            {getRelaxationTabLabel(prod, idx)} (¥{safeFormatPrice(prod.final_price)})
          </button>
        ))}
      </div>

      <div className="hg-prod-item">
        <ProductImagePreview
          src={
            current.image_url ||
            current.image_path ||
            getSkuImage(current.sku_id || 'SKU-3C-015')
          }
          alt={current.title || '商品图片'}
        />
        <div className="hg-prod-info">
          <div className="hg-prod-name">{current.title}</div>
          <div className="hg-prod-price">¥{safeFormatPrice(current.final_price)}</div>
        </div>
      </div>

      <div className="hg-slider-box">
        <div className="hg-slider-top">
          <span>拖动调整预算上限</span>
          <span className="hg-slider-val">¥{sliderBudget}</span>
        </div>
        <input
          type="range"
          min={sliderMin}
          max={sliderMax}
          step="10"
          value={Math.min(sliderMax, Math.max(sliderMin, sliderBudget))}
          onChange={(e) => setSliderBudget(Number(e.target.value))}
          className="hg-range-input"
        />
        <button
          type="button"
          className="hg-primary-btn"
          onClick={() =>
            onSendPrompt(
              `把预算放宽到 ${sliderBudget} 元以内，再帮我找一轮最合适的${targetSubCat}`
            )
          }
        >
          放宽到 ¥{sliderBudget} 再找一轮 ↗
        </button>
      </div>
    </div>
  );
}

/**
 * 缺货品类心愿单浅灰钩子块
 */
export function WishlistGenUICard({ card, sessionId }) {
  const defaultOptions = ['¥100以内', '¥100-300', '¥300-800', '¥800以上'];
  const budgetOptions =
    Array.isArray(card.budget_options) && card.budget_options.length > 0
      ? card.budget_options
      : defaultOptions;
  const [selectedBudget, setSelectedBudget] = useState(
    budgetOptions[1] || budgetOptions[0] || '¥100-300'
  );
  const [submitted, setSubmitted] = useState(false);

  const handleSubscribe = async () => {
    try {
      await fetch('/api/v1/wishlist', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          missing_item: card.missing_item,
          user_query: card.query || '',
          session_id: sessionId,
          expected_budget: selectedBudget,
          user_subscribed: true,
        }),
      });
    } catch {
      // ignore error
    }
    setSubmitted(true);
  };

  return (
    <div className="hg-inbubble-section">
      <div style={{ fontWeight: 700, fontSize: '15px' }}>
        {card.title || `暂无「${card.missing_item}」`}
      </div>
      <div className="hg-chip-row">
        {budgetOptions.map((opt) => (
          <button
            key={opt}
            type="button"
            disabled={submitted}
            className={`hg-chip-btn ${selectedBudget === opt ? 'active' : ''}`}
            onClick={() => setSelectedBudget(opt)}
          >
            {opt}
          </button>
        ))}
      </div>
      {submitted ? (
        <div className="hg-done-banner">
          已登记「{card.missing_item}（{selectedBudget}）」心愿单，上架后第一时间提醒您
        </div>
      ) : (
        <button type="button" className="hg-primary-btn" onClick={handleSubscribe}>
          暂无当前商品 · 点击登记尽快上架
        </button>
      )}
    </div>
  );
}

/**
 * 订单物流与售后核验浅灰块
 */
export function OrderAftersalesGenUICard({ orderCards, aftersalesCard }) {
  const [actionDone, setActionDone] = useState('');
  const [showProofTree, setShowProofTree] = useState(false);
  const order = orderCards && orderCards[0];
  if (!order && !aftersalesCard) return null;

  const refundAmount = Number(aftersalesCard?.refund_amount ?? aftersalesCard?.price_diff_amount ?? 0);
  const arbitration = aftersalesCard?.arbitration;
  const isSpecialApproved = arbitration?.decision_code === 'SPECIAL_APPROVED';
  const eligible = aftersalesCard ? Boolean(aftersalesCard.return_7d_eligible || isSpecialApproved || aftersalesCard.eligible) : true;
  const compAmount = arbitration ? Number(arbitration.compensation_amount || 0) : 0;
  const resp = arbitration?.responsibility_distribution;
  const proofTree = arbitration?.proof_tree;

  return (
    <div className={`hg-inbubble-section ${isSpecialApproved ? 'hg-arb-card-approved' : ''}`}>
      {/* 头部仲裁徽章 */}
      {arbitration && (
        <div className="hg-arb-header">
          <span
            className={`hg-arb-badge ${
              isSpecialApproved ? 'approved' : arbitration.is_eligible ? 'eligible' : 'care'
            }`}
          >
            {isSpecialApproved
              ? '双轨智能仲裁：特批换新'
              : arbitration.decision_code === 'ELIGIBLE_7D_STANDARD'
                ? '7天无理由完全合规'
                : arbitration.is_eligible
                  ? '审核通过'
                  : '争议柔性协商结案'}
          </span>
          <span className="hg-arb-mode">
            {arbitration.reasoning_mode === 'HYBRID_NEURO_SYMBOLIC' ? '双轨混合推理' : '确定性规则'}
          </span>
        </div>
      )}

      {order && (
        <>
          <div className="hg-order-kv">
            <span className="hg-order-kv-label">订单编号</span>
            <span className="hg-order-kv-val">{order.order_id || aftersalesCard?.order_id}</span>
          </div>
          <div className="hg-order-kv">
            <span className="hg-order-kv-label">商品名称</span>
            <span className="hg-order-kv-val">{order.sku_title || order.title || aftersalesCard?.sku_title}</span>
          </div>
          {order.carrier && (
            <div className="hg-order-kv">
              <span className="hg-order-kv-label">物流单号</span>
              <span className="hg-order-kv-val">
                {order.carrier} · {order.tracking_no}
              </span>
            </div>
          )}
        </>
      )}

      {/* D-S 责任划分天平条 */}
      {resp && (
        <div style={{ margin: '8px 0', padding: '8px 10px', background: 'var(--surface)', border: '1px solid var(--line)', borderRadius: '8px', fontSize: '11.5px' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '5px', color: 'var(--ink-secondary)', fontWeight: 600 }}>
            <span>D-S 多源责任判责</span>
            <span>商 {((resp.seller_fault || 0) * 100).toFixed(0)}% · 运 {((resp.logistics_fault || 0) * 100).toFixed(0)}% · 买 {((resp.buyer_fault || 0) * 100).toFixed(0)}%</span>
          </div>
          <div style={{ display: 'flex', height: '6px', borderRadius: '3px', overflow: 'hidden' }}>
            <div style={{ width: `${(resp.seller_fault || 0) * 100}%`, background: 'var(--green)' }} title="商家责任" />
            <div style={{ width: `${(resp.logistics_fault || 0) * 100}%`, background: 'var(--muted)' }} title="物流责任" />
            <div style={{ width: `${(resp.buyer_fault || 0) * 100}%`, background: 'var(--accent)' }} title="买家责任" />
          </div>
        </div>
      )}

      {/* 模糊关怀心意券 */}
      {compAmount > 0 && (
        <div className="hg-order-kv" style={{ background: 'var(--accent-soft)', padding: '6px 8px', borderRadius: '6px', margin: '4px 0' }}>
          <span className="hg-order-kv-label" style={{ color: 'var(--accent)', fontWeight: 600 }}>特批关怀礼券</span>
          <span className="hg-order-kv-val" style={{ color: 'var(--accent)', fontWeight: 700 }}>
            ¥{compAmount.toFixed(1)} 元
          </span>
        </div>
      )}

      {aftersalesCard && refundAmount > 0 && (
        <div className="hg-order-kv">
          <span className="hg-order-kv-label">核定可退差额</span>
          <span className="hg-order-kv-val" style={{ color: 'var(--accent)' }}>
            ¥{refundAmount.toFixed(2)}
          </span>
        </div>
      )}

      {/* 可折叠白盒证明树 */}
      {proofTree && proofTree.steps && proofTree.steps.length > 0 && (
        <div style={{ marginTop: '8px' }}>
          <button
            type="button"
            onClick={() => setShowProofTree(!showProofTree)}
            style={{
              background: 'none',
              border: 'none',
              color: 'var(--accent)',
              fontSize: '11.5px',
              fontWeight: 600,
              padding: '2px 0',
              cursor: 'pointer',
              display: 'flex',
              alignItems: 'center',
              gap: '4px'
            }}
          >
            <span>{showProofTree ? '▾ 收起白盒证明链' : '▸ 查看白盒推理证明链 (Proof Tree)'}</span>
          </button>
          {showProofTree && (
            <div style={{ marginTop: '6px', padding: '8px 10px', background: 'var(--surface)', border: '1px solid var(--line)', borderRadius: '8px', fontSize: '11px', color: 'var(--ink-secondary)', maxHeight: '190px', overflowY: 'auto' }}>
              <div style={{ fontWeight: 700, marginBottom: '4px', color: 'var(--ink)' }}>产生式规则推导序列：</div>
              {proofTree.steps.map((st, i) => (
                <div key={i} style={{ marginBottom: '6px', borderLeft: '2px solid var(--accent)', paddingLeft: '8px' }}>
                  <div style={{ fontWeight: 600, color: 'var(--ink)' }}>[{st.step}] 命中 {st.rule_id} ({st.rule_name})</div>
                  <div style={{ color: 'var(--muted)', fontSize: '10.5px' }}>依据: {st.conditions?.join(' ∧ ')}</div>
                  <div style={{ color: 'var(--green)', fontSize: '10.5px', fontWeight: 600 }}>派生: {st.fact} = {String(st.value)}</div>
                </div>
              ))}
              {proofTree.metrics && (
                <div style={{ fontSize: '10px', color: 'var(--muted)', borderTop: '1px solid var(--line)', paddingTop: '4px' }}>
                  耗时: {proofTree.metrics.execution_time_us?.toFixed(1)}μs · 剪枝跳过: {proofTree.metrics.pruned_rules}条
                </div>
              )}
            </div>
          )}
        </div>
      )}

      <div style={{ marginTop: '8px' }}>
        {actionDone ? (
          <div className="hg-done-banner">{actionDone}</div>
        ) : refundAmount > 0 ? (
          <button
            type="button"
            className="hg-primary-btn"
            onClick={() =>
              setActionDone(`已受理 ¥${refundAmount.toFixed(2)} 价保退差，预计 2 小时内退回原账户`)
            }
          >
            一键申领 ¥{refundAmount.toFixed(2)} 差价
          </button>
        ) : isSpecialApproved ? (
          <button
            type="button"
            className="hg-primary-btn"
            style={{ background: '#27ae60' }}
            onClick={() => setActionDone('已通过双轨仲裁特批换新！已为您预约顺丰专员上门送新取旧')}
          >
            一键确认特批换新 (立享关怀券)
          </button>
        ) : eligible ? (
          <button
            type="button"
            className="hg-gray-full-btn"
            style={{ background: '#FFFFFF' }}
            onClick={() => setActionDone('已为您生成极速退换服务单，快递员将预约上门取件')}
          >
            申请退换货服务
          </button>
        ) : (
          <button
            type="button"
            className="hg-gray-full-btn"
            style={{ background: '#FFFFFF' }}
            onClick={() => setActionDone('已为您领取关怀心意礼券，并转接专属客服为您协助处理')}
          >
            领取关怀券并转人工协调
          </button>
        )}
      </div>
    </div>
  );
}

function MenuActionIcon({ type }) {
  return (
    <svg
      width="20"
      height="20"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {type === 'new' && (
        <>
          <rect x="3" y="4" width="18" height="16" rx="2" />
          <path d="M12 8v8M8 12h8" />
        </>
      )}
      {type === 'info' && (
        <>
          <path d="M6 3h9l4 4v14H6z" />
          <path d="M15 3v5h4M9 12h7M9 16h7" />
        </>
      )}
      {type === 'clear' && (
        <>
          <path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13" />
          <path d="M10 11v5M14 11v5" />
        </>
      )}
    </svg>
  );
}

export function MoreActionsMenu({
  onNewChat,
  onDisclaimer,
  onClearHistory
}) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef(null);
  const triggerRef = useRef(null);

  useEffect(() => {
    if (!open) return;

    const handleOutside = (event) => {
      if (!rootRef.current?.contains(event.target)) {
        setOpen(false);
      }
    };

    const handleEscape = (event) => {
      if (event.key === 'Escape') {
        setOpen(false);
        triggerRef.current?.focus();
      }
    };

    document.addEventListener('pointerdown', handleOutside);
    document.addEventListener('keydown', handleEscape);

    return () => {
      document.removeEventListener('pointerdown', handleOutside);
      document.removeEventListener('keydown', handleEscape);
    };
  }, [open]);

  const execute = (callback) => {
    setOpen(false);
    callback();
  };

  return (
    <div className="hg-more-anchor" ref={rootRef}>
      <button
        ref={triggerRef}
        type="button"
        className="hg-icon-btn hg-more-trigger"
        aria-label="更多操作"
        aria-expanded={open}
        aria-controls="hg-more-menu"
        onClick={() => setOpen(value => !value)}
      >
        <IconMore />
      </button>

      {open && (
        <div
          id="hg-more-menu"
          className="hg-more-menu"
          role="group"
          aria-label="更多操作"
        >
          <button
            type="button"
            className="hg-more-menu-item"
            onClick={() => execute(onNewChat)}
          >
            <MenuActionIcon type="new" />
            <span>新对话</span>
          </button>

          <button
            type="button"
            className="hg-more-menu-item"
            onClick={() => execute(onDisclaimer)}
          >
            <MenuActionIcon type="info" />
            <span>免责声明</span>
          </button>

          <div className="hg-more-menu-divider" />

          <button
            type="button"
            className="hg-more-menu-item hg-more-menu-danger"
            onClick={() => execute(onClearHistory)}
          >
            <MenuActionIcon type="clear" />
            <span>清空聊天记录</span>
          </button>
        </div>
      )}
    </div>
  );
}
