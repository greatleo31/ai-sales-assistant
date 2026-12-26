import React from 'react';
import { Empty, Kpi, number } from './ConsoleUI.jsx';

const count = value => value?.toLocaleString() ?? '—';

export function TokensPanel({ tokenStats }) {
  const summary = tokenStats?.summary || {};
  const rows = tokenStats?.daily_tokens || [];
  return (
    <>
      <section className="oa-kpi-strip">
        <Kpi label="静态前缀对齐率" tone="green" tip="根据每轮请求的静态前缀 MD5 判断是否对齐。">
          {number(summary.prefix_alignment_rate_pct, null, '%')}
        </Kpi>
        <Kpi label="KV 缓存预计节省费用">{number(summary.estimated_cost_savings_pct, null, '%')}</Kpi>
        <Kpi label="累计消耗 Tokens" tone="blue">{count(summary.total_tokens)}</Kpi>
        <Kpi label="静态前缀基准长度">{number(summary.static_prefix_tokens_per_turn, null, ' Tok')}</Kpi>
      </section>
      <section className="oa-panel">
        <div className="oa-panel-header"><h2 className="oa-panel-title">每日 Token 消耗</h2></div>
        {!rows.length ? <Empty>暂无算力消耗记录</Empty> : (
          <div className="oa-scroll">
            <table className="oa-table">
              <thead><tr><th>日期</th><th>静态前缀</th><th>动态后缀</th><th>生成输出</th><th>合计</th></tr></thead>
              <tbody>
                {rows.map(row => (
                  <tr key={row.day}>
                    <th scope="row">{row.day}</th>
                    <td>{count(row.static_tokens)}</td><td>{count(row.dynamic_tokens)}</td>
                    <td>{count(row.completion_tokens)}</td><td className="blue">{count(row.total_tokens)}</td>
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

export function FeedbacksPanel({ feedbacks }) {
  const items = feedbacks.items || [];
  return (
    <>
      <section className="oa-kpi-strip">
        <Kpi label="C 端评价总数" tone="blue">{feedbacks.total}</Kpi>
        <Kpi label="好评率" tone="green">{number(feedbacks.satisfaction_rate_pct, null, '%')}</Kpi>
        <Kpi label="好评数量">{feedbacks.likes}</Kpi>
        <Kpi label="差评数量" tone="red">{feedbacks.dislikes}</Kpi>
      </section>
      <section className="oa-panel">
        <div className="oa-panel-header"><h2 className="oa-panel-title">用户评价</h2></div>
        {!items.length && <Empty>暂无用户评价</Empty>}
        {items.map(fb => (
          <div key={fb.feedback_id || fb.message_id} className="oa-list-row feedback-row">
            <span className={`oa-status-tag ${fb.rating === 'like' ? 'green' : 'red'}`}>{fb.rating === 'like' ? '好评' : '差评'}</span>
            <div><strong>{fb.user_query}</strong><div className="oa-caption">{fb.client_ip || '—'}</div></div>
            <div>
              {fb.comment || '未留补充评价'}
              {!!fb.reason_tags?.length && (
                <div className="oa-inline">
                  {fb.reason_tags.map(tag => <span key={tag} className="oa-status-tag blue">{tag}</span>)}
                </div>
              )}
            </div>
            <time className="oa-caption">{fb.created_at?.slice(0, 19).replace('T', ' ')}</time>
          </div>
        ))}
      </section>
    </>
  );
}

export function HandoffsCatalogPanel({ handoffs, catalog, handleResolveTicket }) {
  const tickets = handoffs.items || [];
  const rules = catalog.platform_rules || [];
  return (
    <>
      <section className="oa-panel">
        <div className="oa-panel-header"><h2 className="oa-panel-title">维权与转人工工单</h2></div>
        {!tickets.length && <Empty>暂无工单</Empty>}
        {tickets.map(ticket => {
          const resolved = ticket.status === 'resolved';
          return (
            <div key={ticket.ticket_id} className="oa-list-row ticket-row">
              <div><code>{ticket.ticket_id}</code><div className="oa-caption">{ticket.client_ip}</div></div>
              <div>
                <strong>{ticket.user_query}</strong>
                <div className="oa-caption">{ticket.assigned_agent || ticket.assigned_specialist || '未分配席位'}</div>
              </div>
              <span className={`oa-status-tag ${resolved ? 'green' : 'red'}`}>{resolved ? '已办结' : '待处理'}</span>
              <span className="oa-status-tag amber">{ticket.priority || '—'}</span>
              {!resolved && <button type="button" className="oa-btn" onClick={() => handleResolveTicket(ticket.ticket_id)}>一键办结</button>}
            </div>
          );
        })}
      </section>
      <section className="oa-panel">
        <div className="oa-panel-header">
          <h2 className="oa-panel-title">平台交易规则</h2>
          <span className="oa-caption">只读 · 商品库 {catalog.total_skus ?? '—'} SKU</span>
        </div>
        {!rules.length && <Empty>暂无平台交易规则</Empty>}
        {rules.map(rule => (
          <div key={rule.rule_id} className="oa-list-row rule-row">
            <code>{rule.rule_id}</code><strong>{rule.name}</strong>
            <span>{rule.condition}</span><span>{rule.action}</span>
          </div>
        ))}
      </section>
    </>
  );
}
