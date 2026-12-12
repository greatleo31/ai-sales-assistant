import React from 'react';

function IconScale() {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M12 3v18" />
      <path d="M5 7h14" />
      <path d="M5 7l-2.5 6a3 3 0 0 0 5 0L5 7z" />
      <path d="M19 7l-2.5 6a3 3 0 0 0 5 0L19 7z" />
      <path d="M8 21h8" />
    </svg>
  );
}

function IconAlertTriangle() {
  return (
    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" style={{ flexShrink: 0, marginTop: '2px' }} aria-hidden="true">
      <path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z" />
      <line x1="12" y1="9" x2="12" y2="13" />
      <line x1="12" y1="17" x2="12.01" y2="17" />
    </svg>
  );
}

export default function TradeoffMatrixCard({ card, onSelectPrompt }) {
  if (!card || !Array.isArray(card.candidates) || card.candidates.length === 0) {
    return null;
  }

  const keyDiffs = Array.isArray(card.key_diffs) ? card.key_diffs : [];

  return (
    <section className="hg-tradeoff-card" aria-label="候选商品参数与代价权衡矩阵">
      <div className="hg-tradeoff-head">
        <span className="hg-tradeoff-title-wrap">
          <span style={{ color: 'var(--accent)', display: 'inline-flex' }}>
            <IconScale />
          </span>
          <span>参数权衡与取舍对照 ({card.sub_category_label || card.sub_category || '严选对比'})</span>
        </span>
      </div>

      {keyDiffs.length > 0 && (
        <div className="hg-kg-exclusions">
          {keyDiffs.slice(0, 4).map((diff, idx) => (
            <span key={idx} className="hg-memory-chip">
              {diff}
            </span>
          ))}
        </div>
      )}

      <div className="hg-tradeoff-grid">
        {card.candidates.map((cand) => {
          const readableEntries = Object.entries(cand.readable_specs || {}).slice(0, 4);
          return (
            <div key={cand.sku_id} className="hg-tradeoff-row">
              <div className="hg-tradeoff-row-top">
                <span className="hg-tradeoff-tier">
                  {cand.tier || '候选'}{cand.relaxation_path ? ` · 路径${cand.relaxation_path}` : ''}
                </span>
                <span className="hg-tradeoff-price">¥{cand.final_price}</span>
              </div>

              <div className="hg-tradeoff-title">{cand.title}</div>

              {readableEntries.length > 0 && (
                <div className="hg-tradeoff-specs">
                  {readableEntries.map(([label, val]) => (
                    <span key={label} className="hg-tradeoff-spec-chip">
                      {label}: {val}
                    </span>
                  ))}
                </div>
              )}

              {cand.caveat && (
                <div className="hg-tradeoff-caveat">
                  <IconAlertTriangle />
                  <span>代价与注意: {cand.caveat}</span>
                </div>
              )}

              {onSelectPrompt && (
                <button
                  type="button"
                  className="hg-gray-action-pill"
                  onClick={() => onSelectPrompt(`对比并详细介绍 ${cand.title}（${cand.sku_id}，¥${cand.final_price}）的核心优势与注意事项`)}
                >
                  深入对比此款
                </button>
              )}
            </div>
          );
        })}
      </div>
    </section>
  );
}
