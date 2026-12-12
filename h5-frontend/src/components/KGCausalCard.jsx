import React, { useState } from 'react';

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
      width="13"
      height="13"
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

export default function KGCausalCard({ card }) {
  const [expanded, setExpanded] = useState(false);

  if (!card) return null;
  const sceneLabels = Array.isArray(card.scene_labels) ? card.scene_labels : [];
  const mechanisms = Array.isArray(card.mechanisms) ? card.mechanisms : [];
  const excludedRules = Array.isArray(card.excluded_rules) ? card.excluded_rules : [];
  const triplePaths = Array.isArray(card.triple_paths) ? card.triple_paths : [];

  if (
    sceneLabels.length === 0 &&
    mechanisms.length === 0 &&
    excludedRules.length === 0 &&
    triplePaths.length === 0
  ) {
    return null;
  }

  return (
    <section className="hg-kg-card" aria-label="知识图谱选购推理">
      <div className="hg-kg-head">
        <span className="hg-kg-title-wrap">
          <span style={{ color: 'var(--accent)', display: 'inline-flex' }}>
            <IconGraphNode />
          </span>
          <span>知识图谱因果推理</span>
        </span>
        {sceneLabels.length > 0 && (
          <span className="hg-kg-scene-badge">{sceneLabels[0]}</span>
        )}
      </div>

      {mechanisms.length > 0 && (
        <div className="hg-kg-list">
          {mechanisms.map((m, idx) => (
            <div key={m.mech_id || idx} className="hg-kg-item">
              {m.label || m}
            </div>
          ))}
        </div>
      )}

      {excludedRules.length > 0 && (
        <div className="hg-kg-exclusions">
          {excludedRules.map((rule, idx) => (
            <span key={idx} className="hg-kg-exclusion-pill">
              已避坑排除: {typeof rule === 'string' ? rule : rule.label || `${rule.spec_key || '项'}: ${rule.value || ''}`}
            </span>
          ))}
        </div>
      )}

      {triplePaths.length > 0 && (
        <>
          <button
            type="button"
            className="hg-kg-toggle"
            aria-expanded={expanded}
            onClick={() => setExpanded((v) => !v)}
          >
            <span>{expanded ? '收起图谱推理路径' : `查看图谱因果链路 (${triplePaths.length})`}</span>
            <IconChevronDown rotated={expanded} />
          </button>

          {expanded && (
            <div className="hg-kg-triples">
              {triplePaths.map((p, idx) => (
                <div key={idx}>{p}</div>
              ))}
            </div>
          )}
        </>
      )}
    </section>
  );
}
