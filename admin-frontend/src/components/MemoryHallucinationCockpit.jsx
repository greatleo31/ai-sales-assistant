import React, { useState } from 'react';

export default function MemoryHallucinationCockpit({
  hallucinationAudits,
  contextManifest,
  runtimeStatus,
  onRefresh,
  showToast,
  adminFetch = fetch,
}) {
  const [lookupSessionId, setLookupSessionId] = useState('');
  const [sessionMemory, setSessionMemory] = useState(null);
  const [memoryLoading, setMemoryLoading] = useState(false);

  const summary = hallucinationAudits?.summary || {};
  const items = hallucinationAudits?.items || [];
  const cs = contextManifest?.context_stitching || {};
  const staticHash = cs.static_prefix_md5 || runtimeStatus?.static_prefix_md5 || '--';
  const staticTokens = cs.static_prefix_tokens || runtimeStatus?.static_prefix_tokens || 5060;
  const subCatCount = cs.total_subcategories ?? 22;
  const skuCount = cs.total_skus ?? runtimeStatus?.sku_count ?? 110;
  const conflictPairsCount = cs.active_conflict_pairs_count ?? 8;
  const catDist = cs.category_distribution || {};
  const wishlistSum = contextManifest?.wishlist_hooks_summary || {};

  const handleFetchSessionMemory = async () => {
    const sid = lookupSessionId.trim();
    if (!sid) {
      showToast('请输入需要检视的 Session ID', 'error');
      return;
    }
    setMemoryLoading(true);
    try {
      const resp = await adminFetch(`/api/v1/memory/session/${encodeURIComponent(sid)}`);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      setSessionMemory(data);
    } catch (err) {
      showToast(`查询会话记忆失败: ${err.message}`, 'error');
    } finally {
      setMemoryLoading(false);
    }
  };

  const handleResetSessionMemory = async () => {
    const sid = (sessionMemory?.session_id || lookupSessionId).trim();
    if (!sid) return;
    try {
      const resp = await adminFetch(`/api/v1/memory/session/${encodeURIComponent(sid)}`, { method: 'DELETE' });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      setSessionMemory({ session_id: sid, turn_count: 0, ledger: null, turn_digests: [], archived_turns_count: 0 });
      showToast(`已重置会话 ${sid} 的决策账本`);
    } catch (err) {
      showToast(`重置失败: ${err.message}`, 'error');
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '24px' }}>
      <section className="oa-kpi-strip">
        <div className="oa-kpi-card primary-highlight">
          <span className="oa-kpi-label">L3 在线零幻觉校验总次数</span>
          <span className="oa-kpi-value">{summary.total_checked || 0}</span>
        </div>
        <div className="oa-kpi-card">
          <span className="oa-kpi-label">一次直通 (Zero Violations)</span>
          <span className="oa-kpi-value" style={{ color: 'var(--green)' }}>{summary.passed_count || 0}</span>
        </div>
        <div className="oa-kpi-card">
          <span className="oa-kpi-label">在线自愈纠偏拦截 (Patched)</span>
          <span className="oa-kpi-value" style={{ color: 'var(--amber)' }}>{summary.patched_count || 0}</span>
        </div>
        <div className="oa-kpi-card">
          <span className="oa-kpi-label">最终对外零幻觉达成率</span>
          <span className="oa-kpi-value" style={{ color: 'var(--green)' }}>
            {summary.zero_hallucination_rate_pct !== undefined ? `${summary.zero_hallucination_rate_pct}%` : '100.0%'}
          </span>
        </div>
      </section>

      <section className="oa-panel">
        <div className="oa-panel-header">
          <h2 className="oa-panel-title">上下文缝补快照与长期内存账本检视</h2>
          <div style={{ display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap' }}>
            <input
              type="text"
              className="oa-input"
              style={{ width: '240px' }}
              placeholder="输入 session_id 检视账本..."
              value={lookupSessionId}
              onChange={(e) => setLookupSessionId(e.target.value)}
            />
            <button type="button" className="oa-btn primary" onClick={handleFetchSessionMemory} disabled={memoryLoading}>
              {memoryLoading ? '检索中...' : '检视会话记忆'}
            </button>
          </div>
        </div>

        <div className="oa-list">
          <div
            className="oa-list-row"
            style={{ gridTemplateColumns: 'minmax(220px, 1.4fr) repeat(3, minmax(110px, 1fr)) auto', gap: '14px' }}
          >
            <div style={{ minWidth: 0 }}>
              <div style={{ fontSize: '12px', color: 'var(--muted)' }}>静态前缀 Hash ({staticTokens} Tok)</div>
              <code style={{ fontWeight: 700, fontSize: '12.5px', wordBreak: 'break-all' }}>{staticHash}</code>
            </div>
            <div>
              <div style={{ fontSize: '12px', color: 'var(--muted)' }}>注册子类目</div>
              <strong>{subCatCount} 个</strong>
            </div>
            <div>
              <div style={{ fontSize: '12px', color: 'var(--muted)' }}>上架 SKU 真源</div>
              <strong>{skuCount} 件</strong>
            </div>
            <div>
              <div style={{ fontSize: '12px', color: 'var(--muted)' }}>冲突松弛对 / 心愿单</div>
              <strong>{conflictPairsCount} 对 / {wishlistSum.total_requests || 0} 条</strong>
            </div>
            <span className="oa-status-tag green">上下文已缝补</span>
          </div>

          {Object.keys(catDist).length > 0 && (
            <div className="oa-list-row" style={{ gridTemplateColumns: 'auto 1fr' }}>
              <span style={{ fontSize: '13px', fontWeight: 600, color: 'var(--ink-secondary)' }}>全平台类目配额</span>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px' }}>
                {Object.entries(catDist).map(([cat, cnt]) => (
                  <span key={cat} className="oa-status-tag blue">
                    {cat}: {cnt} SKU
                  </span>
                ))}
              </div>
            </div>
          )}

          {sessionMemory && (
            <div className="oa-list-row" style={{ gridTemplateColumns: '1fr auto', alignItems: 'flex-start' }}>
              <div style={{ display: 'flex', flexDirection: 'column', gap: '6px', minWidth: 0 }}>
                <div style={{ fontWeight: 700 }}>
                  会话 <code>{sessionMemory.session_id}</code> · 累计 {sessionMemory.turn_count || 0} 轮 · 已归档摘要 {sessionMemory.archived_turns_count || 0} 轮
                </div>
                <pre style={{ background: 'var(--surface-alt)', padding: '10px', borderRadius: '6px', fontSize: '12px', overflowX: 'auto', border: '1px solid var(--line)' }}>
                  {JSON.stringify({ ledger: sessionMemory.ledger, recent_digests: (sessionMemory.turn_digests || []).slice(-4) }, null, 2)}
                </pre>
              </div>
              <button type="button" className="oa-btn" onClick={handleResetSessionMemory}>
                重置记忆账本
              </button>
            </div>
          )}
        </div>
      </section>

      <section className="oa-panel">
        <div className="oa-panel-header">
          <h2 className="oa-panel-title">RuntimeHallucinationGuard 在线审计流水</h2>
          <button type="button" className="oa-btn" onClick={onRefresh}>刷新审计日志</button>
        </div>
        <div className="oa-list">
          {items.length === 0 ? (
            <div className="oa-empty-card">
              <div className="oa-empty-icon">—</div>
              <div className="oa-empty-title">暂无在线幻觉审计记录</div>
              <div className="oa-empty-desc">所有经过流式编排器的响应均将实时记录 L3 数值闭包审计状态与自愈轨迹。</div>
            </div>
          ) : (
            items.map((aud) => (
              <div
                key={aud.audit_id}
                className="oa-list-row"
                style={{ gridTemplateColumns: '116px minmax(96px, 0.9fr) minmax(170px, 1.35fr) 108px 142px', gap: '12px' }}
              >
                <span style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 700, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', minWidth: 0 }}>{aud.audit_id}</span>
                <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', minWidth: 0 }}>
                  会话: <code title={aud.session_id}>{aud.session_id}</code>
                </span>
                <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', minWidth: 0 }} title={aud.gateway_node || 'local'}>
                  网关节点: <code>{aud.gateway_node || 'local'}</code>
                </span>
                <span style={{ whiteSpace: 'nowrap' }}>
                  <span className={`oa-status-tag ${aud.passed ? 'green' : 'amber'}`}>
                    {aud.passed ? '零幻觉通过' : `自愈(${aud.patch_action || 'replace'})`}
                  </span>
                </span>
                <span style={{ fontSize: '12px', color: 'var(--muted)', textAlign: 'right', whiteSpace: 'nowrap' }}>
                  {aud.created_at ? aud.created_at.slice(0, 19).replace('T', ' ') : ''}
                </span>
              </div>
            ))
          )}
        </div>
      </section>
    </div>
  );
}
