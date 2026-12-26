import React from 'react';

const paths = {
  dashboard: 'M3 3h7v9H3zM14 3h7v5h-7zM3 16h7v5H3zM14 12h7v9h-7z',
  conversations: 'M4 4h16a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H9l-5 3v-3H3V5a1 1 0 0 1 1-1ZM7 9h10M7 13h6',
  rag: 'M15 5a3 3 0 1 1-6 0 3 3 0 0 1 6 0ZM8 18a3 3 0 1 1-6 0 3 3 0 0 1 6 0ZM22 18a3 3 0 1 1-6 0 3 3 0 0 1 6 0ZM10.5 8 6 15M13.5 8l4.5 7M8 18h8',
  governance: 'M12 2 4 5v6q0 7 8 11 8-4 8-11V5ZM8 12l3 3 5-6',
  evaluation: 'M9 3h6v4H9zM7 5H5v16h14V5h-2M8 14l3 3 5-6',
  tokens: 'M5 5h14v14H5zM9 9h6v6H9zM9 2v3M15 2v3M9 19v3M15 19v3M2 9h3M2 15h3M19 9h3M19 15h3',
  feedbacks: 'M21 11a9 9 0 1 0-16 6l-1 4 5-1.5A9 9 0 0 0 21 11ZM8 13q4 5 8 0M9 9h.1M15 9h.1',
  handoffs_catalog: 'M3 5h18v5a2 2 0 0 0 0 4v5H3v-5a2 2 0 0 0 0-4ZM15 5v3m0 3v2m0 3v3',
  external: 'M6 18 18 6M7 6h11v11',
  refresh: 'M20 10a8 8 0 1 0-.7 6M20 4v6h-6',
  moon: 'M21 13A9 9 0 1 1 11 3a8 8 0 0 0 10 10Z',
  sun: 'M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0ZM12 2v2m0 16v2M2 12h2m16 0h2M5 5l1 1m12 12 1 1M5 19l1-1M18 6l1-1',
  user: 'M16 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM4 21a8 7 0 0 1 16 0',
  down: 'm6 9 6 6 6-6',
  logout: 'M10 3H4v18h6M9 12h12m-5-5 5 5-5 5',
  play: 'M6 4v16l13-8Z',
  search: 'M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0Zm-2 5 6 6',
};

export function Icon({ name, size = 15 }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={paths[name]} />
    </svg>
  );
}

export function BrandMark() {
  return (
    <svg className="oa-brand-mark" viewBox="0 0 28 28" fill="none" aria-hidden="true">
      <path fill="currentColor" d="M2 8 8 4v9l12-7v7L8 20v4l-6-4z" />
      <path fill="currentColor" opacity=".68" d="M26 20 20 24v-9l-10 6v-6l10-6V4l6 4z" />
    </svg>
  );
}

export function HelpTip({ children }) {
  return (
    <span className="oa-help-tip" tabIndex={0} role="img" aria-label={children} data-tip={children}>?</span>
  );
}

export function Kpi({ label, tip, tone, children }) {
  return (
    <div className="oa-kpi-card">
      <span className="oa-kpi-label">{label}{tip && <HelpTip>{tip}</HelpTip>}</span>
      <strong className={`oa-kpi-value ${tone || ''}`}>{children ?? '—'}</strong>
    </div>
  );
}

export function Meter({ value, max = 100, tone = 'blue' }) {
  const percent = max > 0 && Number.isFinite(value) ? Math.min(100, Math.max(0, value / max * 100)) : 0;
  return (
    <span className="oa-progress-track" aria-hidden="true">
      <span className={`oa-progress-fill ${tone}`} style={{ width: `${percent}%` }} />
    </span>
  );
}

export function Empty({ children }) {
  return <div className="oa-empty-card">{children}</div>;
}

export function number(value, digits, unit = '') {
  if (value == null || value === '' || !Number.isFinite(Number(value))) return '—';
  return `${digits == null ? Number(value) : Number(value).toFixed(digits)}${unit}`;
}

export function rate(ratio, digits = 1) {
  return ratio == null ? '—' : number(ratio * 100, digits, '%');
}
