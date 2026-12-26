import React from 'react';
import { Empty, Kpi, Meter, number } from './ConsoleUI.jsx';

export default function OverviewPanel({ kpi, tokenStats, dashboard, intentLabels }) {
  const trend = dashboard?.daily_trend || [];
  const intents = dashboard?.intent_distribution || [];
  const clients = dashboard?.top_active_ips || [];
  const dailyMax = Math.max(...trend.map(d => d.messages ?? d.message_count ?? 0), 0);

  return (
    <>
      <section className="oa-kpi-strip">
        <Kpi label="累计对话 Trace" tone="blue">{kpi.total_messages}</Kpi>
        <Kpi label="平均往返耗时">{number(kpi.avg_rtt_ms, 1, ' ms')}</Kpi>
        <Kpi label="静态前缀对齐率" tone="green" tip="按静态前缀的 MD5 指纹统计一致性。">
          {number(kpi.prefix_cache_alignment_pct, null, '%')}
        </Kpi>
        <Kpi label="前缀缓存预计节省费用" tip="根据可复用前缀 Token 估算费用节省比例。">
          {number(tokenStats?.summary?.estimated_cost_savings_pct, null, '%')}
        </Kpi>
      </section>
      <div className="oa-asymmetric-row">
        <section className="oa-panel">
          <div className="oa-panel-header"><h2 className="oa-panel-title">近 7 日会话趋势</h2></div>
          {!trend.length ? <Empty>暂无会话数据</Empty> : (
            <div className="oa-scroll">
              <table className="oa-table oa-trend">
                <thead><tr><th>日期</th><th>对话次数</th><th>访客 IP</th><th>Tokens</th></tr></thead>
                <tbody>
                  {trend.map(day => {
                    const count = day.messages ?? day.message_count;
                    return (
                      <tr key={day.day || day.date}>
                        <th scope="row">{day.day || day.date}</th>
                        <td><div className="oa-inline"><Meter value={count} max={dailyMax} />{count ?? '—'}</div></td>
                        <td>{day.active_ips ?? day.unique_ips ?? '—'}</td>
                        <td>{day.tokens?.toLocaleString() ?? '—'}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>
        <section className="oa-panel">
          <div className="oa-panel-header"><h2 className="oa-panel-title">Jev 意图分布</h2></div>
          {!intents.length && <Empty>暂无意图统计</Empty>}
          {intents.map(item => (
            <div key={item.intent} className="intent-row">
              <span className="oa-ellipsis" title={item.intent}>{intentLabels[item.intent] || item.intent}</span>
              <Meter value={item.count} max={kpi.total_messages} tone="teal" />
              <strong>{item.count} 次</strong>
            </div>
          ))}
        </section>
      </div>
      <section className="oa-panel">
        <div className="oa-panel-header"><h2 className="oa-panel-title">活跃客户端 IP 审计</h2></div>
        {!clients.length ? <Empty>暂无客户端访问记录</Empty> : (
          <div className="oa-scroll">
            <table className="oa-table">
              <thead><tr><th>客户端 IP</th><th>归属地</th><th>会话次数</th><th>最近活跃</th></tr></thead>
              <tbody>
                {clients.map(client => (
                  <tr key={client.client_ip}>
                    <th scope="row"><code>{client.client_ip}</code></th>
                    <td>{client.ip_region || '—'}</td>
                    <td>{client.message_count}</td>
                    <td>{client.last_seen?.slice(0, 19).replace('T', ' ') || '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}
