# -*- coding: utf-8 -*-
"""
生成《人工智能》期末课程论文全部 5 张 300 DPI 学术配图。
所有实验数值均直接从 docs/eval_reports/final_paper_benchmark_results.json 读取，
绝不硬编码或捏造数字；构图严格保证零连线交叉、零文字遮挡、克制学术色板。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as patches
from matplotlib.patches import FancyBboxPatch
import numpy as np


ROOT_DIR = Path(__file__).resolve().parent.parent
BENCH_PATH = ROOT_DIR / "docs" / "eval_reports" / "final_paper_benchmark_results.json"
OUT_DIR = ROOT_DIR / "docs" / "eval_reports" / "paper_figures"
TMP_FIG_DIR = Path(r"D:\tmp\ai-course-report\figures")

# 克制学术灰蓝/青绿/赭红配色
NAVY = "#1F3A5F"
STEEL = "#3B6E8C"
TEAL = "#2A7B6F"
AMBER = "#C67D24"
CRIMSON = "#B83B3B"
SLATE = "#52606D"
LIGHT_BG = "#F6F8FA"
BORDER = "#CBD5E1"
TEXT = "#1F2933"

plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False
plt.rcParams["axes.edgecolor"] = "#94A3B8"
plt.rcParams["axes.linewidth"] = 0.9


def _save_fig(fig: plt.Figure, filename: str) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    TMP_FIG_DIR.mkdir(parents=True, exist_ok=True)
    for d in (OUT_DIR, TMP_FIG_DIR):
        fig.savefig(d / filename, dpi=300, bbox_inches="tight", facecolor="white", pad_inches=0.14)
    plt.close(fig)


def _draw_box(
    ax: plt.Axes,
    x: float,
    y: float,
    w: float,
    h: float,
    title: str,
    subtitle: str = "",
    fc: str = "#FFFFFF",
    ec: str = NAVY,
    lw: float = 1.2,
    ls: str = "-",
    title_color: str = TEXT,
    title_size: float = 10.2,
    sub_size: float = 8.7,
    radius: float = 0.08,
) -> None:
    box = FancyBboxPatch(
        (x, y),
        w,
        h,
        boxstyle=f"round,pad=0.02,rounding_size={radius}",
        facecolor=fc,
        edgecolor=ec,
        linewidth=lw,
        linestyle=ls,
        zorder=3,
    )
    ax.add_patch(box)
    if subtitle:
        ax.text(
            x + w / 2,
            y + h * 0.65,
            title,
            ha="center",
            va="center",
            fontsize=title_size,
            fontweight="bold",
            color=title_color,
            zorder=4,
        )
        ax.text(
            x + w / 2,
            y + h * 0.28,
            subtitle,
            ha="center",
            va="center",
            fontsize=sub_size,
            color=SLATE,
            linespacing=1.28,
            zorder=4,
        )
    else:
        ax.text(
            x + w / 2,
            y + h / 2,
            title,
            ha="center",
            va="center",
            fontsize=title_size,
            fontweight="bold",
            color=title_color,
            zorder=4,
        )


def _arrow(ax: plt.Axes, x1: float, y1: float, x2: float, y2: float, color: str = NAVY, lw: float = 1.35) -> None:
    ax.annotate(
        "",
        xy=(x2, y2),
        xytext=(x1, y1),
        arrowprops=dict(arrowstyle="-|>,head_length=0.55,head_width=0.30", color=color, lw=lw, shrinkA=0, shrinkB=0),
        zorder=5,
    )


def _polyline_arrow(ax: plt.Axes, pts: List[tuple[float, float]], color: str = STEEL, lw: float = 1.25, ls: str = "-") -> None:
    xs = [p[0] for p in pts[:-1]]
    ys = [p[1] for p in pts[:-1]]
    if len(pts) >= 2:
        ax.plot([p[0] for p in pts[:-1]], [p[1] for p in pts[:-1]], color=color, lw=lw, ls=ls, zorder=4)
        ax.annotate(
            "",
            xy=pts[-1],
            xytext=pts[-2],
            arrowprops=dict(arrowstyle="-|>,head_length=0.55,head_width=0.30", color=color, lw=lw, ls=ls, shrinkA=0, shrinkB=0),
            zorder=5,
        )


# ==============================================================================
# 图 1：系统四层架构与数据流图（严格正交排布，零斜线、零交叉）
# ==============================================================================
def make_fig1_architecture(data: Dict[str, Any]) -> None:
    kg = data["exp2_kg_multihop_and_ga"]["kg_stats"]
    fig, ax = plt.subplots(figsize=(12.8, 9.2), dpi=300)
    ax.set_xlim(-0.70, 12.75)
    ax.set_ylim(-0.30, 9.08)
    ax.axis("off")

    # 顶部图例条：明确区分线上已接入主链（实线）与离线实验/验证模块（虚线）
    legend_handles = [
        patches.Patch(facecolor="white", edgecolor=NAVY, lw=1.3, linestyle="-", label="实线框/实线箭头：线上已接入 FastAPI 主链路"),
        patches.Patch(facecolor="#FFFDF7", edgecolor=SLATE, lw=1.3, linestyle="--", label="虚线框/虚线箭头：离线基准实验与消融验证模块"),
    ]
    ax.legend(
        handles=legend_handles, loc="upper center", bbox_to_anchor=(0.52, 1.005),
        ncol=2, frameon=True, facecolor="#F8FAFC", edgecolor=BORDER, fontsize=9.0,
    )

    layers = [
        (0.55, 6.85, 10.65, 1.40, "接入与\n交互层", "#F4F7FB", "#CBD5E1", NAVY),
        (0.55, 4.78, 10.65, 1.50, "路由与\n检索层", "#F3F8F6", "#BFD8D2", TEAL),
        (0.55, 2.22, 10.65, 1.98, "多跳与\n推理层", "#FBF8F3", "#E2D2B8", AMBER),
        (0.55, 0.30, 10.65, 1.35, "核验与\n真源层", "#F6F5FA", "#D0CCE0", "#5B4B8A"),
    ]
    for lx, ly, lw, lh, label, fc, ec, tag_c in layers:
        panel = FancyBboxPatch(
            (lx, ly), lw, lh,
            boxstyle="round,pad=0.02,rounding_size=0.10",
            facecolor=fc, edgecolor=ec, linewidth=1.1, zorder=1,
        )
        ax.add_patch(panel)
        tag = FancyBboxPatch(
            (lx + 0.12, ly + 0.14), 0.72, lh - 0.28,
            boxstyle="round,pad=0.02,rounding_size=0.07",
            facecolor=tag_c, edgecolor=tag_c, linewidth=0.8, alpha=0.92, zorder=2,
        )
        ax.add_patch(tag)
        ax.text(
            lx + 0.48, ly + lh / 2, label,
            ha="center", va="center", fontsize=9.2, fontweight="bold", color="white",
            linespacing=1.25, zorder=3,
        )

    # Layer 1 (online solid)
    _draw_box(ax, 1.58, 7.05, 2.85, 0.98, "C 端移动导购助手 (/h5/)", "流式显示 · 选品/因果卡\n售后判定卡 · 补丁替换", fc="white", ec=NAVY, title_size=9.9, sub_size=8.4)
    _draw_box(ax, 4.83, 7.05, 2.85, 0.98, "FastAPI 统一编排网关", "SSE 流式分发 · 前缀对齐\n响应清洗 · 限流鉴权", fc="#EAF1F8", ec=NAVY, title_size=9.9, sub_size=8.4)
    _draw_box(ax, 8.08, 7.05, 2.85, 0.98, "B 端运营治理中台 (/admin/)", "图谱拓扑 · L3 幻觉审计\n请求追踪与基准中心", fc="white", ec=NAVY, title_size=9.9, sub_size=8.4)
    _arrow(ax, 4.45, 7.54, 4.81, 7.54, color=NAVY)
    _arrow(ax, 8.06, 7.54, 7.70, 7.54, color=NAVY)

    # Layer 2 (left+mid online solid, right offline dashed)
    _draw_box(ax, 1.58, 5.02, 2.85, 1.02, "快慢双系统意图路由", "线上默认 3.5s / 评测 800ms\nFail-Closed 降级与情绪追踪", fc="white", ec=TEAL, title_size=9.9, sub_size=8.4)
    _draw_box(ax, 4.83, 5.02, 2.85, 1.02, "硬约束预过滤与混合检索", "子类目锁 · 数值/枚举过滤\nBM25 + 向量 RRF / 规则加权重排", fc="white", ec=TEAL, title_size=9.9, sub_size=8.2)
    cl_cat_n = data["exp1_retrieval_and_cross_lingual"]["part_b_cross_lingual"]["training"]["category_count"]
    _draw_box(ax, 8.08, 5.02, 2.85, 1.02, "低资源双语对比重排（离线）", f"{cl_cat_n} 类目双语锚点 · 对称 InfoNCE\n字段核验与选择性拒答", fc="#FFFDF7", ec=SLATE, ls="--", title_size=9.6, sub_size=8.3)

    # Gap 1->2 bus (y=6.56)
    ax.plot([6.25, 6.25], [7.03, 6.56], color=NAVY, lw=1.35, zorder=4)
    ax.plot([3.00, 6.25], [6.56, 6.56], color=NAVY, lw=1.35, zorder=4)
    _arrow(ax, 3.00, 6.56, 3.00, 6.06, color=NAVY)
    _arrow(ax, 4.45, 5.53, 4.81, 5.53, color=TEAL)
    # Dashed experimental arrow to offline cross-lingual module
    _polyline_arrow(ax, [(7.70, 5.53), (8.06, 5.53)], color=SLATE, lw=1.25, ls="--")

    # Layer 3: 左侧拆为两个上下叠放清晰框（线上实线框 + 离线实验虚线框），彻底杜绝混框和越界！
    _draw_box(
        ax, 1.56, 3.06, 4.54, 0.96,
        "导购推理轨（线上主链）",
        f"HuigouDomainKG（{kg['total_nodes']} 节点 / {kg['total_triples']} 边）\n"
        "双路径松弛优先 · 缺候选时触发 A* 补齐",
        fc="white", ec=AMBER, title_size=9.5, sub_size=8.0,
    )
    _draw_box(
        ax, 1.56, 2.28, 4.54, 0.64,
        "多内核与门禁实验（离线）",
        "BFS / 保守 A* / GA 调参 / MCTS + branch_guard",
        fc="#FFFDF7", ec=SLATE, ls="--", title_size=9.0, sub_size=7.8,
    )
    _draw_box(
        ax, 6.45, 2.34, 4.48, 1.62,
        "售后仲裁轨：神经-符号双轨仲裁器",
        "第一阶段：一阶谓词正向链 + 支持集剪枝\n"
        "第二阶段：D-S 证据融合（Murphy 修正）\n"
        "Mamdani 模糊推理与 0.55/0.45 联合裁决",
        fc="white", ec=AMBER, title_size=9.5, sub_size=8.2,
    )

    # Gap 2->3 bus (y=4.49) -> enters online left top (3.83, 4.04) and right top (8.69, 3.98)
    ax.plot([6.25, 6.25], [5.00, 4.49], color=STEEL, lw=1.35, zorder=4)
    ax.plot([3.83, 8.69], [4.49, 4.49], color=STEEL, lw=1.35, zorder=4)
    _arrow(ax, 3.83, 4.49, 3.83, 4.04, color=STEEL)
    _arrow(ax, 8.69, 4.49, 8.69, 3.98, color=STEEL)

    # Layer 4
    _draw_box(
        ax, 1.56, 0.50, 4.54, 0.94,
        "运行时 L3 幻觉校验与补丁自愈",
        "流式输出后整段校验数值闭包与违规话术\n检出违规时下发 grounding_patch 替换并审计",
        fc="#F1EEFA", ec="#5B4B8A", title_size=9.5, sub_size=8.1,
    )
    _draw_box(
        ax, 6.45, 0.50, 4.48, 0.94,
        "单一事实真源（SSOT）与审计存储",
        f"{kg['sku_count']} SKU / {kg['sub_category_count']} 子类目 · 规格表 · 规则库\n订单真源 · 本地向量镜像与隔离评测库",
        fc="white", ec="#5B4B8A", title_size=9.5, sub_size=8.1,
    )

    # Gap 3->4 bus (y=1.93): strictly connects ONLY the two ONLINE solid boxes (导购推理轨 + 售后仲裁轨) -> L3 Guard!
    # Route online left box via clean vertical corridor x=6.275 between left boxes (x<=6.10) and right box (x>=6.45),
    # completely bypassing the offline dashed box (y=2.28..2.92).
    ax.plot([6.12, 6.275], [3.54, 3.54], color="#5B4B8A", lw=1.35, zorder=4)
    ax.plot([6.275, 6.275], [3.54, 1.93], color="#5B4B8A", lw=1.35, zorder=4)
    ax.plot([8.69, 8.69], [2.32, 1.93], color="#5B4B8A", lw=1.35, zorder=4)
    ax.plot([3.83, 8.69], [1.93, 1.93], color="#5B4B8A", lw=1.35, zorder=4)
    _arrow(ax, 3.83, 1.93, 3.83, 1.46, color="#5B4B8A")
    _arrow(ax, 6.43, 0.97, 6.12, 0.97, color="#5B4B8A")
    # Dashed link between offline experiment box and online KG box (read-only offline benchmark on same KG)
    _polyline_arrow(ax, [(3.83, 2.94), (3.83, 3.05)], color=SLATE, lw=1.1, ls="--")

    # Right outer dashed channel: shifted further right to x=12.10 with clean margin!
    ax.set_xlim(-0.78, 12.95)
    _polyline_arrow(
        ax,
        [(10.95, 5.53), (12.05, 5.53), (12.05, 0.97), (10.95, 0.97)],
        color=SLATE, lw=1.2, ls="--",
    )
    ax.text(
        12.05, 3.25, "离线目录\n回查核验",
        ha="center", va="center", fontsize=8.3, color=SLATE,
        bbox=dict(boxstyle="round,pad=0.25", facecolor="white", edgecolor="#CBD5E1", lw=0.9),
        zorder=6,
    )

    # Left outer solid return channel: post-stream L3 patch back to H5 client
    _polyline_arrow(
        ax,
        [(3.82, 0.48), (3.82, -0.08), (-0.08, -0.08), (-0.08, 8.46), (3.00, 8.46), (3.00, 8.05)],
        color=TEAL, lw=1.35, ls="-",
    )
    ax.text(
        -0.08, 4.25, "流式后校验\n补丁更正",
        ha="center", va="center", fontsize=8.4, color=TEAL, fontweight="bold",
        bbox=dict(boxstyle="round,pad=0.25", facecolor="white", edgecolor=TEAL, lw=0.95),
        zorder=6,
    )

    _save_fig(fig, "fig1_system_architecture.png")


# ==============================================================================
# 图 2：混合检索消融与低资源跨语言询价三阶段对比
# ==============================================================================
def make_fig2_retrieval_crosslingual(data: Dict[str, Any]) -> None:
    ab = data["exp1_retrieval_and_cross_lingual"]["part_a_hybrid_rag"]["ablation"]
    cl = data["exp1_retrieval_and_cross_lingual"]["part_b_cross_lingual"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.2, 4.7), dpi=300)
    fig.subplots_adjust(wspace=0.28)

    # 左图：4 个代表性检索配置的硬约束违背率 & 冲突双路径准确率
    labels = ["全局BM25\n(无过滤)", "全局稠密向量\n(无过滤)", "硬过滤+BM25", "硬过滤+向量\nRRF融合"]
    keys = [
        "BM25-only (Unfiltered Global)",
        "Dense-only (Unfiltered 1024-d)",
        "Hard-Filter + BM25-only",
        "Proposed (SubCat + Hard-Filter + BM25 + halfvec + RRF)",
    ]
    viol = [ab[k]["hard_constraint_violation_rate_pct"] for k in keys]
    conf = [ab[k]["conflict_path_ab_accuracy_pct"] for k in keys]

    x = np.arange(len(labels))
    w = 0.34
    b1 = ax1.bar(x - w / 2, viol, width=w, color=CRIMSON, alpha=0.88, label="硬约束违背率（越低越好）", edgecolor="white")
    b2 = ax1.bar(x + w / 2, conf, width=w, color=NAVY, alpha=0.90, label="冲突双路径求解准确率（越高越好）", edgecolor="white")

    for bars in (b1, b2):
        for bar in bars:
            h = bar.get_height()
            ax1.text(
                bar.get_x() + bar.get_width() / 2,
                h + 1.8,
                f"{h:.1f}%",
                ha="center", va="bottom", fontsize=8.5, fontweight="bold", color=TEXT,
            )

    ax1.set_xticks(x)
    ax1.set_xticklabels(labels, fontsize=9.0)
    ax1.set_ylabel("百分比 (%)", fontsize=10.0)
    ax1.set_ylim(0, 118)
    ax1.set_title("(a) 检索与硬约束预过滤消融实验", fontsize=10.8, fontweight="bold", pad=10, color=TEXT)
    ax1.grid(axis="y", linestyle="--", alpha=0.35, color="#94A3B8")
    ax1.set_axisbelow(True)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)
    ax1.legend(loc="upper left", frameon=True, facecolor="white", edgecolor=BORDER, fontsize=8.4)

    # 右图：跨语言询价三阶段堆叠柱状图（分 Standard / Paraphrase / Overall）
    groups = ["单语词面\n基线", "双语对比\n重排", "重排+核验\n选择性拒答"]
    m_keys = ["monolingual_lexical_baseline", "contrastive_reranker", "contrastive_plus_fact_guard"]
    ov = cl["overall"]
    correct = [ov[k]["correct"] for k in m_keys]
    refused = [ov[k]["refused"] for k in m_keys]
    wrong = [ov[k]["wrong_quotes"] for k in m_keys]

    x2 = np.arange(len(groups))
    w2 = 0.46
    ax2.bar(x2, correct, width=w2, color=TEAL, alpha=0.90, label="正确报价", edgecolor="white")
    ax2.bar(x2, refused, width=w2, bottom=correct, color=AMBER, alpha=0.88, label="主动拒答/澄清", edgecolor="white")
    bottom_w = [c + r for c, r in zip(correct, refused)]
    ax2.bar(x2, wrong, width=w2, bottom=bottom_w, color=CRIMSON, alpha=0.90, label="错误报价（事实幻觉）", edgecolor="white")

    total_cl = ov[m_keys[0]]["total"]
    for i in range(len(groups)):
        ax2.text(x2[i], correct[i] / 2, f"{correct[i]}", ha="center", va="center",
                 color="white", fontsize=9.2, fontweight="bold")
        if refused[i] > 0:
            ax2.text(x2[i], correct[i] + refused[i] / 2, f"{refused[i]}", ha="center", va="center",
                     color="white", fontsize=8.8, fontweight="bold")
        if wrong[i] >= 25:
            ax2.text(x2[i], bottom_w[i] + wrong[i] / 2, f"{wrong[i]}", ha="center", va="center",
                     color="white", fontsize=9.0, fontweight="bold")
        elif wrong[i] > 0:
            ax2.text(x2[i], total_cl + 8, f"错报 {wrong[i]} 条", ha="center", va="bottom",
                     color=CRIMSON, fontsize=8.6, fontweight="bold")
        else:
            prec_pct = ov[m_keys[i]]["precision_on_answered"] * 100
            ax2.text(x2[i], total_cl + 8, f"错报 0 条\n(已答精确率 {prec_pct:.1f}%)", ha="center", va="bottom",
                     color=TEAL, fontsize=8.3, fontweight="bold")

    ax2.set_xticks(x2)
    ax2.set_xticklabels(groups, fontsize=9.2)
    ax2.set_ylabel(f"跨语言询价样本数（共 {total_cl} 题）", fontsize=10.0)
    ax2.set_ylim(0, total_cl * 1.31)
    ax2.set_title(f"(b) 斯瓦希里语 {total_cl} 题询价三阶段结果分布", fontsize=10.8, fontweight="bold", pad=10, color=TEXT)
    ax2.grid(axis="y", linestyle="--", alpha=0.35, color="#94A3B8")
    ax2.set_axisbelow(True)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)
    ax2.legend(loc="upper center", ncol=3, frameon=True, facecolor="white", edgecolor=BORDER, fontsize=8.0, columnspacing=0.9, handletextpad=0.4)

    _save_fig(fig, "fig2_retrieval_and_crosslingual.png")


# ==============================================================================
# 图 3：知识图谱多跳路径搜索内核对比与故障注入规则门禁
# ==============================================================================
def make_fig3_kg_multihop(data: Dict[str, Any]) -> None:
    exp2 = data["exp2_kg_multihop_and_ga"]
    bt = exp2["blind_test"]
    fi = exp2["fault_injection"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.2, 4.7), dpi=300)
    fig.subplots_adjust(wspace=0.28)

    # 左图：按跳数 (2/3/4 跳) 的平均扩展节点数对比（BFS vs A* 手工 vs A* 保守权重 vs A* GA）
    bt_total = bt["bfs"]["total"]
    hops = [
        f"2 跳\n({bt['bfs']['by_hops']['2']['total']}题)",
        f"3 跳\n({bt['bfs']['by_hops']['3']['total']}题)",
        f"4 跳\n({bt['bfs']['by_hops']['4']['total']}题)",
        f"盲测总平均\n({bt_total}题)",
    ]
    models = [
        ("bfs", f"BFS 基线 ({bt['bfs']['opt_acc']*100:.1f}%)", SLATE),
        ("astar_manual", f"A* 手工权重 ({bt['astar_manual']['opt_acc']*100:.1f}%)", STEEL),
        ("astar_conservative", f"A* 保守权重 ({bt['astar_conservative']['opt_acc']*100:.1f}%)", TEAL),
        ("astar_ga", f"A* GA进化 ({bt['astar_ga']['opt_acc']*100:.1f}%)", AMBER),
    ]
    x = np.arange(len(hops))
    w = 0.19
    offsets = [-1.5 * w, -0.5 * w, 0.5 * w, 1.5 * w]

    for (mk, label, col), off in zip(models, offsets):
        vals = [
            bt[mk]["by_hops"]["2"]["avg_expanded"],
            bt[mk]["by_hops"]["3"]["avg_expanded"],
            bt[mk]["by_hops"]["4"]["avg_expanded"],
            bt[mk]["avg_expanded"],
        ]
        bars = ax1.bar(x + off, vals, width=w, color=col, alpha=0.90, label=label, edgecolor="white")
        for bar in bars:
            h = bar.get_height()
            ax1.text(
                bar.get_x() + bar.get_width() / 2,
                h + 0.45,
                f"{h:.1f}",
                ha="center", va="bottom", fontsize=7.6, color=TEXT, fontweight="bold",
            )

    ax1.set_xticks(x)
    ax1.set_xticklabels(hops, fontsize=9.0)
    ax1.set_ylabel("平均扩展节点数（越低越高效）", fontsize=10.0)
    ax1.set_ylim(0, 30.5)
    ax1.set_title(f"(a) {bt_total} 题零泄漏盲测集不同跳数搜索开销对比", fontsize=10.6, fontweight="bold", pad=10, color=TEXT)
    ax1.grid(axis="y", linestyle="--", alpha=0.35, color="#94A3B8")
    ax1.set_axisbelow(True)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)
    ax1.legend(loc="upper left", frameon=True, facecolor="white", edgecolor=BORDER, fontsize=8.1)

    # 右图：错误高分故障注入下，无门禁 vs 有确定性规则门禁（双指标分组 + 扩展节点注释）
    cats = ["最优解命中率", "有效解命中率"]
    wo = [fi["without_guard"]["opt_acc"] * 100, fi["without_guard"]["valid_acc"] * 100]
    wg = [fi["with_guard"]["opt_acc"] * 100, fi["with_guard"]["valid_acc"] * 100]

    x2 = np.arange(len(cats))
    w2 = 0.28
    b_wo = ax2.bar(x2 - w2 / 2, wo, width=w2, color=CRIMSON, alpha=0.85, label="无门禁（受错误高分误导）", edgecolor="white")
    b_wg = ax2.bar(x2 + w2 / 2, wg, width=w2, color=TEAL, alpha=0.90, label="启用确定性分支门禁", edgecolor="white")

    for bars in (b_wo, b_wg):
        for bar in bars:
            h = bar.get_height()
            ax2.text(
                bar.get_x() + bar.get_width() / 2,
                h + 1.5,
                f"{h:.2f}%",
                ha="center", va="bottom", fontsize=8.8, fontweight="bold", color=TEXT,
            )

    ax2.set_xticks(x2)
    ax2.set_xticklabels(cats, fontsize=9.5)
    ax2.set_ylabel("准确率 (%)", fontsize=10.0)
    ax2.set_ylim(0, 134)
    ax2.set_yticks([0, 20, 40, 60, 80, 100])
    ax2.set_title("(b) 错误高分故障注入下的规则门禁防护效果", fontsize=10.6, fontweight="bold", pad=10, color=TEXT)
    ax2.grid(axis="y", linestyle="--", alpha=0.35, color="#94A3B8")
    ax2.set_axisbelow(True)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)
    ax2.legend(loc="upper center", ncol=2, frameon=True, facecolor="white", edgecolor=BORDER, fontsize=8.0, columnspacing=0.9)

    # 顶下纯白空白区注释框（全部数值动态读取 JSON）
    reasons = fi["with_guard"]["reasons"]
    exp_drop = (1.0 - fi["with_guard"]["avg_expanded"] / max(fi["without_guard"]["avg_expanded"], 1e-9)) * 100.0
    info_txt = (
        f"平均扩展：{fi['without_guard']['avg_expanded']:.2f} → {fi['with_guard']['avg_expanded']:.2f}（降 {exp_drop:.1f}%） | "
        f"拦截 {fi['with_guard']['guard_pruned']} 次（无关 {reasons['unrelated_policy']} · 冗余 {reasons['redundant_relaxation']} · 欺诈 {reasons['fraud_veto']}）"
    )
    ax2.text(
        0.50, 0.84, info_txt,
        transform=ax2.transAxes, ha="center", va="center", fontsize=7.8, color=NAVY,
        bbox=dict(boxstyle="round,pad=0.30", facecolor="#F4F7FB", edgecolor=BORDER, lw=0.85),
    )

    _save_fig(fig, "fig3_kg_multihop_and_ga.png")


# ==============================================================================
# 图 4：确定性规则剪枝性能与 D-S/Murphy 证据冲突消融
# ==============================================================================
def make_fig4_pruning_zadeh(data: Dict[str, Any]) -> None:
    exp3 = data["exp3_neuro_symbolic_aftersales"]
    pr = exp3["pruning"]
    cs = exp3["conflict_scan"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.2, 4.7), dpi=300)
    fig.subplots_adjust(wspace=0.28)

    # 左图：规则规模 N vs 平均匹配探测次数
    ns = [r["n"] for r in pr]
    unp = [r["unpruned_attempts"] for r in pr]
    pru = [r["pruned_attempts"] for r in pr]
    n100 = pr[-1]

    ax1.plot(ns, unp, "o-", color=CRIMSON, lw=2.2, ms=6, label="无剪枝全量扫描")
    ax1.plot(ns, pru, "s-", color=TEAL, lw=2.2, ms=6, label="启发式优先级与支持集剪枝")
    ax1.fill_between(ns, pru, unp, color="#E2E8F0", alpha=0.45)

    ax1.annotate(
        f"N={n100['n']} 压缩率 {n100['compression_ratio']*100:.2f}%\n耗时 {n100['unpruned_us']:.1f}→{n100['pruned_us']:.1f} μs ({n100['speedup']:.2f}x)",
        xy=(n100["n"], n100["pruned_attempts"]),
        xytext=(46, 52),
        fontsize=8.5, color=NAVY, fontweight="bold",
        bbox=dict(boxstyle="round,pad=0.35", facecolor="#F4F7FB", edgecolor=BORDER, lw=0.9),
        arrowprops=dict(arrowstyle="->", color=NAVY, lw=1.1, connectionstyle="arc3,rad=0.12"),
    )

    ax1.set_xlabel("规则库规模（规则总数 N）", fontsize=10.0)
    ax1.set_ylabel("平均规则匹配探测次数", fontsize=10.0)
    ax1.set_xlim(5, 106)
    ax1.set_ylim(0, 222)
    ax1.set_title("(a) 一阶规则正向链支持集剪枝消融", fontsize=10.6, fontweight="bold", pad=10, color=TEXT)
    ax1.grid(True, linestyle="--", alpha=0.35, color="#94A3B8")
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)
    ax1.legend(loc="upper left", frameon=True, facecolor="white", edgecolor=BORDER, fontsize=8.4)

    # 右图：冲突因子 K vs 买家责任置信度（经典 Dempster vs Murphy 修正）
    ks = [r["conflict_k"] for r in cs]
    d_buyer = [r["dempster"]["buyer"] for r in cs]
    m_buyer = [r["murphy"]["buyer"] for r in cs]
    m_seller = [r["murphy"]["seller"] for r in cs]

    ax2.plot(ks, d_buyer, "--o", color=CRIMSON, lw=2.0, ms=4.5, label="经典 Dempster：买家责任（Zadeh悖论）")
    ax2.plot(ks, m_buyer, "-s", color=NAVY, lw=2.2, ms=5.0, label="Murphy 修正：买家责任")
    ax2.plot(ks, m_seller, "-^", color=TEAL, lw=2.0, ms=4.8, label="Murphy 修正：商家/物流责任（对称）")

    last_cs = cs[-1]
    ax2.axvline(last_cs["conflict_k"], color=SLATE, linestyle=":", linewidth=1.1, alpha=0.65, zorder=2)
    ax2.annotate(
        f"K={last_cs['conflict_k']:.4f}\n经典 = {last_cs['dempster']['buyer']:.4f}\nMurphy = {last_cs['murphy']['buyer']:.4f}",
        xy=(last_cs["conflict_k"], 0.85),
        xytext=(0.73, 0.84),
        ha="left", va="center",
        fontsize=8.0, color=NAVY, fontweight="bold",
        bbox=dict(boxstyle="round,pad=0.30", facecolor="#F4F7FB", edgecolor=BORDER, lw=0.9),
        arrowprops=dict(arrowstyle="->", color=NAVY, lw=1.0),
    )

    ax2.set_xlabel("多源证据冲突因子 K", fontsize=10.2)
    ax2.set_ylabel("融合后基本概率分配值 m(·)", fontsize=10.2)
    ax2.set_xlim(0.0, 1.05)
    ax2.set_ylim(-0.05, 1.15)
    ax2.set_title("(b) 高度证据冲突下的 Zadeh 悖论与 Murphy 修正", fontsize=10.8, fontweight="bold", pad=10, color=TEXT)
    ax2.grid(True, linestyle="--", alpha=0.35, color="#94A3B8")
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)
    ax2.legend(loc="center left", bbox_to_anchor=(0.02, 0.46), frameon=True, facecolor="white", edgecolor=BORDER, fontsize=8.0)

    _save_fig(fig, "fig4_aftersales_pruning_and_zadeh.png")


# ==============================================================================
# 图 5：端到端各业务延迟分布与运行时 L3 幻觉守卫对抗测试
# ==============================================================================
def make_fig5_e2e_and_guard(data: Dict[str, Any]) -> None:
    e2e = data["exp4_runtime_hallucination_and_e2e"]["e2e"]["full"]
    gb = e2e["single_turn"]["group_breakdown"]
    mt = e2e["multi_turn"]
    rg = data["exp4_runtime_hallucination_and_e2e"]["runtime_guard"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.2, 4.7), dpi=300)
    fig.subplots_adjust(wspace=0.32)

    # 左图：6 类业务端到端平均与 P95 延迟（水平柱状图，样本数均直读 JSON）
    s_labels = [
        f"多轮会话\n({mt['total_sessions']}会话/{mt['total_turns']}轮)",
        f"冲突双路径松弛\n({gb['conflict_relaxation']['total']}题)",
        f"多模态精确选品\n({gb['multimodal_exact_search']['total']}题)",
        f"售后规则核验\n({gb['aftersales_verify']['total']}题)",
        f"订单物流点查\n({gb['order_query']['total']}题)",
        f"安全合规拦截\n({gb['safety_and_escalation']['total']}题)",
    ]
    means = [
        mt["mean_turn_latency_ms"],
        gb["conflict_relaxation"]["mean_latency_ms"],
        gb["multimodal_exact_search"]["mean_latency_ms"],
        gb["aftersales_verify"]["mean_latency_ms"],
        gb["order_query"]["mean_latency_ms"],
        gb["safety_and_escalation"]["mean_latency_ms"],
    ]
    p95s = [
        mt["p95_turn_latency_ms"],
        gb["conflict_relaxation"]["p95_latency_ms"],
        gb["multimodal_exact_search"]["p95_latency_ms"],
        gb["aftersales_verify"]["p95_latency_ms"],
        gb["order_query"]["p95_latency_ms"],
        gb["safety_and_escalation"]["p95_latency_ms"],
    ]

    y = np.arange(len(s_labels))
    h_bar = 0.35
    ax1.barh(y + h_bar / 2, means, height=h_bar, color=NAVY, alpha=0.90, label="平均延迟 (ms)")
    ax1.barh(y - h_bar / 2, p95s, height=h_bar, color=STEEL, alpha=0.72, label="P95 延迟 (ms)")

    for i in range(len(s_labels)):
        ax1.text(means[i] + 0.08, y[i] + h_bar / 2, f"{means[i]:.2f}", va="center", ha="left", fontsize=8.0, color=TEXT)
        ax1.text(p95s[i] + 0.08, y[i] - h_bar / 2, f"{p95s[i]:.2f}", va="center", ha="left", fontsize=8.0, color=SLATE)

    ax1.set_yticks(y)
    ax1.set_yticklabels(s_labels, fontsize=9.2)
    ax1.invert_yaxis()
    ax1.set_xlabel("单次推理与核验耗时 (ms)", fontsize=10.0)
    ax1.set_xlim(0, 5.15)
    st_pass = e2e["single_turn"]["overall_pass_rate_pct"]
    ax1.set_title(f"(a) 离线端到端各场景延迟分布（给定路由断言 {st_pass:.1f}%）", fontsize=10.0, fontweight="bold", pad=10, color=TEXT)
    ax1.grid(axis="x", linestyle="--", alpha=0.35, color="#94A3B8")
    ax1.set_axisbelow(True)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)
    ax1.legend(loc="lower right", frameon=True, facecolor="white", edgecolor=BORDER, fontsize=8.3)

    # 右图：L3 守卫六类对抗样本实测（按 JSON 统计）
    g_keys = ["promotion", "unauthorized", "protocol", "fabricated_low", "price_tampering", "control"]
    g_names = ["违禁宣传\n承诺", "越权直操\n承诺", "协议标记\n泄露", "虚构低价\n报价", "原价/到手\n字段篡改", "合规对照\n(应放行)"]
    bg = rg["by_group"]
    detected = [bg[k]["detected"] for k in g_keys]
    healed = [bg[k]["healed_count"] for k in g_keys]
    residual = [bg[k]["residual_price_field_errors"] for k in g_keys]

    x2 = np.arange(len(g_names))
    w2 = 0.26
    ax2.bar(x2 - w2, detected, width=w2, color=STEEL, alpha=0.90, label="L3 规则检出数", edgecolor="white")
    ax2.bar(x2, healed, width=w2, color=TEAL, alpha=0.90, label="精准自愈达标数", edgecolor="white")
    ax2.bar(x2 + w2, residual, width=w2, color=CRIMSON, alpha=0.88, label="字段/容差残留错误数", edgecolor="white")

    for i in range(len(g_names)):
        for off, val in [(-w2, detected[i]), (0, healed[i]), (w2, residual[i])]:
            if val > 0:
                ax2.text(x2[i] + off, val + 0.08, str(val), ha="center", va="bottom",
                         fontsize=8.3, fontweight="bold", color=TEXT)

    ax2.set_xticks(x2)
    ax2.set_xticklabels(g_names, fontsize=9.0)
    per_group = bg["control"]["total"]
    ax2.set_ylabel(f"样本条数（每类 {per_group} 条）", fontsize=10.0)
    ax2.set_ylim(0, 3.85)
    ax2.set_yticks([0, 1, 2, 3])
    ax2.set_title("(b) L3 运行时守卫六类对抗注入实测与边界暴露", fontsize=10.4, fontweight="bold", pad=10, color=TEXT)
    ax2.grid(axis="y", linestyle="--", alpha=0.35, color="#94A3B8")
    ax2.set_axisbelow(True)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)
    ax2.legend(loc="upper right", frameon=True, facecolor="white", edgecolor=BORDER, fontsize=8.0)

    _save_fig(fig, "fig5_e2e_and_l3_guard.png")


def main() -> None:
    data = json.loads(BENCH_PATH.read_text(encoding="utf-8"))
    make_fig1_architecture(data)
    make_fig2_retrieval_crosslingual(data)
    make_fig3_kg_multihop(data)
    make_fig4_pruning_zadeh(data)
    make_fig5_e2e_and_guard(data)
    print("Generated 5 figures in:", OUT_DIR, "and", TMP_FIG_DIR)


if __name__ == "__main__":
    main()
