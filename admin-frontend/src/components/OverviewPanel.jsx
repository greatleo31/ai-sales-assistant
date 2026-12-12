import React from 'react';

export default function OverviewPanel({ kpi, tokenStats, dashboard, intentLabels }) {
  return (
    <>
      <section className="oa-kpi-strip">
        <div className="oa-kpi-card primary-highlight">
          <span className="oa-kpi-label">全平台累计对话 Trace</span>
          <span className="oa-kpi-value">{kpi.total_messages || 0}</span>
        </div>
        <div className="oa-kpi-card">
          <span className="oa-kpi-label">平均耗时 (RTT)</span>
          <span className="oa-kpi-value">{kpi.avg_rtt_ms ? Number(kpi.avg_rtt_ms).toFixed(1) : '0.0'} ms</span>
        </div>
        <div className="oa-kpi-card">
          <span className="oa-kpi-label">静态前缀对齐率 (MD5 恒定)</span>
          <span className="oa-kpi-value" style={{ color: 'var(--green)' }}>
            {kpi.prefix_cache_alignment_pct !== undefined ? `${kpi.prefix_cache_alignment_pct}%` : '100.0%'}
          </span>
        </div>
        <div className="oa-kpi-card">
          <span className="oa-kpi-label">Prefix Cache 节省开销比例</span>
          <span className="oa-kpi-value" style={{ color: 'var(--accent)' }}>
            {tokenStats?.summary?.estimated_cost_savings_pct !== undefined
              ? `${tokenStats.summary.estimated_cost_savings_pct}%`
              : '0.0%'}
          </span>
        </div>
      </section>

      <section className="oa-asymmetric-row">
        <div className="oa-panel">
          <div className="oa-panel-header">
            <h2 className="oa-panel-title">近 7 日真实会话调用趋势</h2>
          </div>
          <div className="oa-list">
            {(dashboard?.daily_trend || []).length === 0 ? (
              <div className="oa-empty-card">
                <div className="oa-empty-icon">—</div>
                <div className="oa-empty-title">暂无历史走势数据</div>
                <div className="oa-empty-desc">当前为零数据纯净初始状态。发起真实流式请求后，系统将按天自动聚合并展示走势。</div>
              </div>
            ) : (
              (dashboard?.daily_trend || []).map((d) => (
                <div
                  key={d.day || d.date}
                  className="oa-list-row"
                  style={{ gridTemplateColumns: '1.2fr 1fr 1fr 1fr' }}
                >
                  <span style={{ fontWeight: 600 }}>{d.day || d.date}</span>
                  <span>对话 {d.messages || d.message_count || 0} 次</span>
                  <span>访客 IP {d.active_ips || d.unique_ips || 0} 个</span>
                  <span className="oa-status-tag blue">
                    Token: {Number(d.tokens || 0).toLocaleString()}
                  </span>
                </div>
              ))
            )}
          </div>
        </div>

        <div className="oa-panel">
          <div className="oa-panel-header">
            <h2 className="oa-panel-title">System 1 (Jev) 活跃意图分布</h2>
          </div>
          <div className="oa-list">
            {(dashboard?.intent_distribution || []).length === 0 ? (
              <div className="oa-empty-card">
                <div className="oa-empty-icon">—</div>
                <div className="oa-empty-title">暂无意图分布统计</div>
                <div className="oa-empty-desc">发起提问后，Jev System 1 决策模型将对每轮对话进行意图分类并实时聚合。</div>
              </div>
            ) : (
              (dashboard?.intent_distribution || []).map((it) => {
                const totalMsgs = kpi.total_messages || 1;
                const pct = Math.round((it.count / totalMsgs) * 100);
                return (
                  <div
                    key={it.intent}
                    className="oa-list-row"
                    style={{ gridTemplateColumns: '120px 1fr 60px' }}
                  >
                    <span style={{ fontWeight: 600 }}>{intentLabels[it.intent] || it.intent}</span>
                    <div className="oa-progress-bar">
                      <div className="oa-progress-fill" style={{ width: `${pct}%` }} />
                    </div>
                    <span style={{ textAlign: 'right', fontWeight: 600 }}>{it.count} 次</span>
                  </div>
                );
              })
            )}
          </div>
        </div>
      </section>

      <section className="oa-panel">
        <div className="oa-panel-header">
          <h2 className="oa-panel-title">真实客户端 IP 访问审计榜 (Top Active Clients)</h2>
        </div>
        <div className="oa-list">
          {(dashboard?.top_active_ips || []).length === 0 ? (
            <div className="oa-empty-card">
              <div className="oa-empty-icon">—</div>
              <div className="oa-empty-title">暂无客户端访问记录</div>
              <div className="oa-empty-desc">系统已开启严格真实 Client IP 采集，真实客户端发起请求后即可呈现地域归属与频次。</div>
            </div>
          ) : (
            (dashboard?.top_active_ips || []).map((ipItem) => (
              <div
                key={ipItem.client_ip}
                className="oa-list-row"
                style={{ gridTemplateColumns: '1.5fr 1.5fr 1fr 1fr' }}
              >
                <span style={{ fontWeight: 700, fontFamily: 'var(--font-mono)' }}>{ipItem.client_ip}</span>
                <span>{ipItem.ip_region || '本地回环 · 内网调试'}</span>
                <span>会话: {ipItem.message_count} 次</span>
                <span style={{ color: 'var(--muted)', fontSize: '12px' }}>
                  最近活跃: {ipItem.last_seen ? ipItem.last_seen.slice(11, 19) : '--'}
                </span>
              </div>
            ))
          )}
        </div>
      </section>
    </>
  );
}
