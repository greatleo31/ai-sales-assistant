import React, { useEffect, useState } from 'react';

function IconGraphNode() {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <circle cx="6" cy="6" r="2.5" />
      <circle cx="18" cy="6" r="2.5" />
      <circle cx="12" cy="18" r="2.5" />
      <path d="M8.2 7.4L10.8 15.6" />
      <path d="M15.8 7.4L13.2 15.6" />
      <path d="M8.5 6h7" />
    </svg>
  );
}

function IconChevronDown({ rotated }) {
  return (
    <svg
      width="14"
      height="14"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      style={{ transform: rotated ? 'rotate(180deg)' : 'rotate(0deg)', transition: 'transform 160ms ease' }}
      aria-hidden="true"
    >
      <path d="M6 9l6 6 6-6" />
    </svg>
  );
}

function IconCheckCircle() {
  return (
    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <circle cx="12" cy="12" r="9" />
      <path d="M9 12l2 2 4-4" />
    </svg>
  );
}

function IconBan() {
  return (
    <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <circle cx="12" cy="12" r="9" />
      <line x1="6" y1="6" x2="18" y2="18" />
    </svg>
  );
}

function formatLegacyTripleLine(raw) {
  const txt = String(raw || '');
  if (!txt.includes('--[')) return txt;
  return txt
    .replace(/--\[REQUIRES_MECHANISM\]-->/g, ' → 适用原理：')
    .replace(/--\[IMPLIES_SUBCATEGORY\]-->/g, ' → 锁定品类：')
    .replace(/--\[EXCLUDES_SUBCATEGORY\]-->/g, ' → 已避开品类：')
    .replace(/--\[EXCLUDES_ENUM\]-->/g, ' → 已避开规格：')
    .replace(/--\[IMPLIES_CONSTRAINT\]-->/g, ' → 补全条件：')
    .replace(/--\[IMPLIES_ENUM_SET\]-->/g, ' → 优选范围：')
    .replace(/--\[CONFLICT_DETECTED\]-->/g, ' → 触发智能折中：')
    .replace(/--\[RELAXES_TO\]-->/g, ' → 备选匹配：')
    .replace(/--\[HARD_CONSTRAINT_MATCH\]-->/g, ' → 精确匹配：')
    .replace(/--\[SPEC:([^\]]+)\]-->/g, ' · $1=');
}

const MODE_META = {
  scene_causal: { title: '场景避坑推导', badge: '按场景自动把关' },
  astar_relaxation: { title: '多维折中求解', badge: '参数最接近排序' },
  dual_relaxation: { title: '双方案取舍求解', badge: '预算与配置权衡' },
  exact_match: { title: '选品筛选过程', badge: '条件直筛' },
};

export default function KGCausalCard({ card }) {
  const [expanded, setExpanded] = useState(false);

  useEffect(() => {
    setExpanded(false);
  }, [card]);

  if (!card) return null;

  const sceneLabels = Array.isArray(card.scene_labels) ? card.scene_labels : [];
  const mechanisms = Array.isArray(card.mechanisms) ? card.mechanisms : [];
  const excludedItemsZh = Array.isArray(card.excluded_items_zh) ? card.excluded_items_zh : [];
  const excludedRules = Array.isArray(card.excluded_rules) ? card.excluded_rules : [];
  const derivedReqsZh = Array.isArray(card.derived_requirements_zh) ? card.derived_requirements_zh : [];
  const summaryTags = Array.isArray(card.summary_tags) ? card.summary_tags : [];
  const reasoningSteps = Array.isArray(card.reasoning_steps) ? card.reasoning_steps : [];
  const triplePaths = Array.isArray(card.triple_paths) ? card.triple_paths : [];
  const metrics = card.search_metrics || {};

  if (
    !card.headline &&
    sceneLabels.length === 0 &&
    mechanisms.length === 0 &&
    excludedRules.length === 0 &&
    triplePaths.length === 0
  ) {
    return null;
  }

  const modeCfg = MODE_META[card.mode] || {
    title: '智能选品推导',
    badge: card.kernel_label || '白盒筛选',
  };
  const headerBadge = sceneLabels[0] || modeCfg.badge;
  const displayExcluded = excludedItemsZh.length > 0 ? excludedItemsZh : excludedRules;
  const hasSteps = reasoningSteps.length > 0 || triplePaths.length > 0;
  const stepCount = reasoningSteps.length > 0 ? reasoningSteps.length : triplePaths.length;

  return (
    <section className="hg-kg-card" aria-label="智能选品与图谱匹配过程">
      <div className="hg-kg-head">
        <span className="hg-kg-title-wrap">
          <span style={{ color: 'var(--accent)', display: 'inline-flex' }}>
            <IconGraphNode />
          </span>
          <span>{modeCfg.title}</span>
        </span>
        {headerBadge && <span className="hg-kg-scene-badge">{headerBadge}</span>}
      </div>

      {card.headline && <div className="hg-kg-headline">{card.headline}</div>}

      {(summaryTags.length > 0 || derivedReqsZh.length > 0 || displayExcluded.length > 0) && (
        <div className="hg-kg-exclusions">
          {summaryTags.slice(0, 3).map((tag, idx) => (
            <span key={`tag-${idx}`} className="hg-kg-neutral-pill">
              {tag}
            </span>
          ))}
          {derivedReqsZh.slice(0, 3).map((req, idx) => (
            <span key={`req-${idx}`} className="hg-kg-req-pill">
              <IconCheckCircle />
              <span>{req}</span>
            </span>
          ))}
          {displayExcluded.slice(0, 3).map((rule, idx) => (
            <span key={`exc-${idx}`} className="hg-kg-exclusion-pill">
              <IconBan />
              <span>
                {typeof rule === 'string'
                  ? rule
                  : rule.label || `${rule.spec_key || '项'}: ${rule.value || ''}`}
              </span>
            </span>
          ))}
        </div>
      )}

      {hasSteps && (
        <>
          <button
            type="button"
            className="hg-kg-toggle"
            aria-expanded={expanded}
            onClick={() => setExpanded((v) => !v)}
          >
            <span>
              {expanded
                ? '收起匹配过程'
                : `展开选品匹配过程（${stepCount} 步）`}
            </span>
            <IconChevronDown rotated={expanded} />
          </button>

          {expanded && (
            <div className="hg-kg-timeline">
              {reasoningSteps.length > 0 ? (
                reasoningSteps.map((st, idx) => {
                  const isLast = idx === reasoningSteps.length - 1;
                  const subItems = Array.isArray(st.items) ? st.items : [];
                  return (
                    <div key={st.step || idx} className="hg-kg-step">
                      <div className="hg-kg-step-rail" aria-hidden="true">
                        <span className="hg-kg-step-dot">{st.step || idx + 1}</span>
                        {!isLast && <span className="hg-kg-step-line" />}
                      </div>
                      <div className="hg-kg-step-body">
                        <div className="hg-kg-step-title">{st.title}</div>
                        {st.detail && <div className="hg-kg-step-detail">{st.detail}</div>}
                        {subItems.length > 0 && (
                          <div className="hg-kg-step-items">
                            {subItems.map((it, i) => (
                              <div key={i} className="hg-kg-step-subitem">
                                {it}
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    </div>
                  );
                })
              ) : (
                triplePaths.map((p, idx) => (
                  <div key={idx} className="hg-kg-step">
                    <div className="hg-kg-step-rail" aria-hidden="true">
                      <span className="hg-kg-step-dot">{idx + 1}</span>
                      {idx < triplePaths.length - 1 && <span className="hg-kg-step-line" />}
                    </div>
                    <div className="hg-kg-step-body">
                      <div className="hg-kg-step-detail">{formatLegacyTripleLine(p)}</div>
                    </div>
                  </div>
                ))
              )}

              {metrics.pool_size > 0 && (
                <div className="hg-kg-metrics-foot">
                  <span>同品类核验 {metrics.pool_size} 款</span>
                  {metrics.expanded_nodes > 0 && (
                    <span>图谱步进探索 {metrics.expanded_nodes} 节点</span>
                  )}
                  {metrics.latency_ms > 0 && (
                    <span>推理耗时 {metrics.latency_ms}ms</span>
                  )}
                </div>
              )}
            </div>
          )}
        </>
      )}
    </section>
  );
}
