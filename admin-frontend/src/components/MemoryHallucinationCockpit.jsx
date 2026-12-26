import React, { useState } from 'react';
import { Empty, HelpTip, Icon, Kpi, number } from './ConsoleUI.jsx';

const categoryLabels = { '3c': '3C', '3c_digital': '3C数码', apparel: '服饰', beauty: '美妆' };

export default function MemoryHallucinationCockpit({
  hallucinationAudits, contextManifest, runtimeStatus, onRefresh, loading, showToast, adminFetch = fetch,
}) {
  const [lookupSessionId, setLookupSessionId] = useState('');
  const [sessionMemory, setSessionMemory] = useState(null);
  const [memoryLoading, setMemoryLoading] = useState(false);
  const summary = hallucinationAudits?.summary || {};
  const items = hallucinationAudits?.items || [];
  const cs = contextManifest?.context_stitching || {};
  const staticHash = cs.static_prefix_md5 || runtimeStatus?.static_prefix_md5 || '—';
  const staticTokens = cs.static_prefix_tokens ?? runtimeStatus?.static_prefix_tokens;
  const categoryCounts = Object.entries(cs.category_distribution || {});

  async function lookup(sessionId) {
    const sid = sessionId.trim();
    if (!sid || memoryLoading) return;
    setLookupSessionId(sid);
    setSessionMemory(null);
    setMemoryLoading(true);
    try {
      const resp = await adminFetch(`/api/v1/memory/session/${encodeURIComponent(sid)}`);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      setSessionMemory(await resp.json());
    } catch (err) {
      showToast(`查询会话记忆失败 · ${err.message}`, 'error');
    } finally {
      setMemoryLoading(false);
    }
  }

  async function reset() {
    const sid = sessionMemory?.session_id;
    if (!sid || !window.confirm(`确认清空会话 ${sid} 的记忆账本？`)) return;
    setMemoryLoading(true);
    try {
      const resp = await adminFetch(`/api/v1/memory/session/${encodeURIComponent(sid)}`, { method: 'DELETE' });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      setSessionMemory(null);
      showToast(`已重置会话 ${sid} 的决策账本`);
    } catch (err) {
      showToast(`重置失败 · ${err.message}`, 'error');
    } finally {
      setMemoryLoading(false);
    }
  }

  return (
    <>
      <section className="oa-kpi-strip" aria-label="在线校验概览">
        <Kpi label="L3 在线校验" tone="blue" tip="校验回答中的价格、优惠与授权承诺是否有事实依据。">{summary.total_checked}</Kpi>
        <Kpi label="一次通过" tone="green">{summary.passed_count}</Kpi>
        <Kpi label="在线自愈纠偏" tone="amber">{summary.patched_count}</Kpi>
        <Kpi label="最终零幻觉达成率" tone="green">{number(summary.zero_hallucination_rate_pct, null, '%')}</Kpi>
      </section>

      <section className="oa-panel memory-context" aria-label="上下文真源">
        <div className="memory-fingerprint">
          <div className="oa-caption">静态前缀 Hash <HelpTip>悬停查看完整 MD5，核对静态前缀是否一致。</HelpTip></div>
          <div className="oa-inline">
            <code className="memory-hash" title={staticHash}>
              {staticHash.length > 12 ? `${staticHash.slice(0, 12)}...` : staticHash}
            </code>
            <span className="oa-status-tag">{staticTokens ?? '—'} Tok</span>
          </div>
        </div>
        <div className="memory-counts">
          <span><strong>{cs.total_subcategories ?? '—'}</strong> 子类目</span>
          <span><strong>{cs.total_skus ?? runtimeStatus?.sku_count ?? '—'}</strong> SKU</span>
          <span><strong>{cs.active_conflict_pairs_count ?? '—'}</strong> 冲突对</span>
          <span><strong>{contextManifest?.wishlist_hooks_summary?.total_requests ?? '—'}</strong> 心愿单</span>
        </div>
        <div className="oa-inline memory-categories">
          {categoryCounts.map(([name, count]) => (
            <span key={name} className="oa-status-tag blue">{categoryLabels[name.toLowerCase()] || name} {count}</span>
          ))}
        </div>
        <form className="memory-search" onSubmit={(e) => { e.preventDefault(); lookup(lookupSessionId); }}>
          <input className="oa-input" aria-label="会话 ID" placeholder="输入 session_id"
            value={lookupSessionId} disabled={memoryLoading} onChange={(e) => setLookupSessionId(e.target.value)} />
          <button type="submit" className="oa-btn primary" disabled={memoryLoading || !lookupSessionId.trim()}>
            <Icon name="search" />{memoryLoading ? '处理中' : '检视会话记忆'}
          </button>
        </form>
      </section>

      {sessionMemory && (
        <section className="oa-panel">
          <div className="oa-panel-header">
            <h2 className="oa-panel-title oa-ellipsis">会话 {sessionMemory.session_id}</h2>
            <div className="oa-inline">
              <span>累计 {sessionMemory.turn_count} 轮 · 已归档 {sessionMemory.archived_turns_count} 轮</span>
              <button type="button" className="oa-btn red" disabled={memoryLoading} onClick={reset}>重置记忆账本</button>
              <button type="button" className="oa-btn" onClick={() => setSessionMemory(null)}>收起</button>
            </div>
          </div>
          <pre className="oa-snippet memory-ledger">
            {JSON.stringify({ ledger: sessionMemory.ledger, recent_digests: sessionMemory.turn_digests?.slice(-4) }, null, 2)}
          </pre>
        </section>
      )}

      <section className="oa-panel">
        <div className="oa-panel-header">
          <h2 className="oa-panel-title">RuntimeHallucinationGuard 在线审计流水</h2>
          <button type="button" className="oa-btn" onClick={onRefresh} disabled={loading}>
            <Icon name="refresh" />刷新审计日志
          </button>
        </div>
        <div className="audit-scroll">
          <div role="table" aria-label="在线审计流水" className="audit-table">
            <div role="row" className="audit-row audit-header">
              {['审计 ID', '会话', '网关节点', '校验结果', '时间'].map(label => (
                <span key={label} role="columnheader">{label}</span>
              ))}
            </div>
            {items.map((audit) => {
              const result = audit.passed ? '零幻觉通过' : ['自愈', audit.patch_action].filter(Boolean).join(' · ');
              return (
                <div key={audit.audit_id} className="audit-row" role="row">
                  <code role="cell" title={audit.audit_id}>{audit.audit_id}</code>
                  <span role="cell">
                    <button type="button" className="audit-session oa-ellipsis" disabled={memoryLoading || !audit.session_id}
                      title={audit.session_id} onClick={() => lookup(audit.session_id)}>{audit.session_id || '—'}</button>
                  </span>
                  <code role="cell" title={audit.gateway_node}>{audit.gateway_node || '—'}</code>
                  <span role="cell" title={result}>
                    <span className={`oa-status-tag ${audit.passed ? 'green' : 'amber'}`}>{result}</span>
                  </span>
                  <time role="cell" dateTime={audit.created_at}>{audit.created_at?.slice(0, 19).replace('T', ' ') || '—'}</time>
                </div>
              );
            })}
          </div>
        </div>
        {!items.length && <Empty>{loading ? '正在读取审计流水…' : '暂无在线幻觉审计记录'}</Empty>}
      </section>
    </>
  );
}
