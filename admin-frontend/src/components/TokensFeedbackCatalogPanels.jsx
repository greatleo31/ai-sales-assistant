import React from 'react';

export function TokensPanel({ tokenStats }) {
  return (
                      <>
              <section className="oa-kpi-strip">
                <div className="oa-kpi-card primary-highlight">
                  <span className="oa-kpi-label">静态前缀对齐率 (MD5 恒定)</span>
                  <span className="oa-kpi-value" style={{ color: 'var(--green)' }}>
                    {tokenStats?.summary?.prefix_alignment_rate_pct !== undefined
                      ? `${tokenStats.summary.prefix_alignment_rate_pct}%`
                      : '100.0%'}
                  </span>
                </div>
                <div className="oa-kpi-card">
                  <span className="oa-kpi-label">KV 缓存节省算力比例</span>
                  <span className="oa-kpi-value">
                    {tokenStats?.summary?.estimated_cost_savings_pct !== undefined
                      ? `${tokenStats.summary.estimated_cost_savings_pct}%`
                      : '0.0%'}
                  </span>
                </div>
                <div className="oa-kpi-card">
                  <span className="oa-kpi-label">全平台累计消耗 Tokens</span>
                  <span className="oa-kpi-value">
                    {Number(tokenStats?.summary?.total_tokens || 0).toLocaleString()}
                  </span>
                </div>
                <div className="oa-kpi-card">
                  <span className="oa-kpi-label">静态前缀基准长度</span>
                  <span className="oa-kpi-value" style={{ color: 'var(--accent)' }}>
                    {tokenStats?.summary?.static_prefix_tokens_per_turn || 5060} Tok
                  </span>
                </div>
              </section>

              <section className="oa-panel">
                <div className="oa-panel-header">
                  <h2 className="oa-panel-title">平台每日真实算力消耗明细</h2>
                </div>
                <div className="oa-list">
                  {(tokenStats?.daily_tokens || []).length === 0 ? (
                    <div className="oa-empty-card">
                      <div className="oa-empty-icon">—</div>
                      <div className="oa-empty-title">暂无算力消耗记录</div>
                      <div className="oa-empty-desc">当前为零数据纯净初始状态。发起真实对话后，系统将使用 tiktoken 计量前后缀 Token 并在此处按日出具台账。</div>
                    </div>
                  ) : (
                    (tokenStats?.daily_tokens || []).map((t) => (
                      <div key={t.day} className="oa-list-row" style={{ gridTemplateColumns: '1.2fr 1fr 1fr 1fr auto' }}>
                        <div style={{ fontWeight: 600 }}>{t.day}</div>
                        <div>静态前缀: {Number(t.static_tokens || 0).toLocaleString()} Tok</div>
                        <div>动态后缀: {Number(t.dynamic_tokens || 0).toLocaleString()} Tok</div>
                        <div>生成输出: {Number(t.completion_tokens || 0).toLocaleString()} Tok</div>
                        <span className="oa-status-tag green">
                          总计: {Number(t.total_tokens || 0).toLocaleString()} Tok
                        </span>
                      </div>
                    ))
                  )}
                </div>
              </section>
            </>
          
  );
}

export function FeedbacksPanel({ feedbacks }) {
  return (
                      <>
              <section className="oa-kpi-strip">
                <div className="oa-kpi-card primary-highlight">
                  <span className="oa-kpi-label">C 端评价总数</span>
                  <span className="oa-kpi-value">{feedbacks.total || 0}</span>
                </div>
                <div className="oa-kpi-card">
                  <span className="oa-kpi-label">点赞好评率 (Like Rate)</span>
                  <span className="oa-kpi-value" style={{ color: 'var(--green)' }}>
                    {feedbacks.satisfaction_rate_pct !== undefined ? `${feedbacks.satisfaction_rate_pct}%` : '100.0%'}
                  </span>
                </div>
                <div className="oa-kpi-card">
                  <span className="oa-kpi-label">好评数量</span>
                  <span className="oa-kpi-value" style={{ color: 'var(--green)' }}>{feedbacks.likes || 0}</span>
                </div>
                <div className="oa-kpi-card">
                  <span className="oa-kpi-label">差评与待复核</span>
                  <span className="oa-kpi-value" style={{ color: 'var(--red)' }}>{feedbacks.dislikes || 0}</span>
                </div>
              </section>

              <section className="oa-panel">
                <div className="oa-panel-header">
                  <h2 className="oa-panel-title">顾客满意度与真实评价列表</h2>
                </div>
                <div className="oa-list">
                  {(feedbacks.items || []).length === 0 ? (
                    <div className="oa-empty-card">
                      <div className="oa-empty-icon">—</div>
                      <div className="oa-empty-title">暂无客户评价记录</div>
                      <div className="oa-empty-desc">
                        当前为零数据纯净初始状态。当 C 端客户在回答气泡下方点击点赞或点踩时，评价数据与快捷原因标签将实时推送到此处供审核。
                      </div>
                    </div>
                  ) : (
                    (feedbacks.items || []).map((fb) => (
                      <div
                        key={fb.feedback_id || fb.message_id}
                        className="oa-list-row"
                        style={{ gridTemplateColumns: '100px 1.5fr 1.5fr 1fr' }}
                      >
                        <div>
                          <span className={`oa-status-tag ${fb.rating === 'like' ? 'green' : 'red'}`}>
                            {fb.rating === 'like' ? '好评' : '差评'}
                          </span>
                        </div>
                        <div>
                          <div style={{ fontWeight: 600 }}>{fb.user_query}</div>
                          <div style={{ fontSize: '12px', color: 'var(--muted)', marginTop: '2px' }}>
                            IP: {fb.client_ip || '未知'}
                          </div>
                        </div>
                        <div>
                          <div style={{ fontSize: '13px' }}>{fb.comment || '未留补充评价'}</div>
                          {fb.reason_tags && fb.reason_tags.length > 0 && (
                            <div style={{ display: 'flex', gap: '4px', marginTop: '4px' }}>
                              {fb.reason_tags.map((tag) => (
                                <span key={tag} className="oa-status-tag blue" style={{ fontSize: '10px' }}>
                                  {tag}
                                </span>
                              ))}
                            </div>
                          )}
                        </div>
                        <div style={{ fontSize: '12px', color: 'var(--muted)', textAlign: 'right' }}>
                          {fb.created_at ? fb.created_at.slice(5, 16) : ''}
                        </div>
                      </div>
                    ))
                  )}
                </div>
              </section>
            </>
          
  );
}

export function HandoffsCatalogPanel({ handoffs, catalog, handleResolveTicket }) {
  return (
                      <div style={{ display: 'flex', flexDirection: 'column', gap: '28px' }}>
              <section className="oa-panel">
                <div className="oa-panel-header">
                  <h2 className="oa-panel-title">12315 维权公关与极端情绪升级工单台</h2>
                </div>
                <div className="oa-list">
                  {(handoffs.items || []).length === 0 ? (
                    <div className="oa-empty-card">
                      <div className="oa-empty-icon">—</div>
                      <div className="oa-empty-title">当前平台无待处置的维权工单</div>
                      <div className="oa-empty-desc">
                        当前为零数据纯净初始状态。当用户提问提及 12315 投诉、严重质量维权或触发 handoff_guard 时，系统将自动接入 P0 绿色通道生成紧急工单。
                      </div>
                    </div>
                  ) : (
                    (handoffs.items || []).map((tk) => (
                      <div
                        key={tk.ticket_id}
                        className="oa-list-row"
                        style={{ gridTemplateColumns: '1.2fr 2fr 1fr 1fr auto', alignItems: 'center' }}
                      >
                        <div>
                          <div style={{ fontWeight: 700 }}>{tk.ticket_id}</div>
                          <div style={{ color: 'var(--muted)', fontSize: '12px' }}>访客: {tk.client_ip}</div>
                        </div>
                        <div>
                          <div style={{ fontWeight: 600 }}>{tk.user_query}</div>
                          <div style={{ color: 'var(--ink-secondary)', fontSize: '12px' }}>
                            席位: {tk.assigned_agent || tk.assigned_specialist || '高级售后专家席'}
                          </div>
                        </div>
                        <div>
                          <span className={`oa-status-tag ${tk.status === 'resolved' ? 'green' : 'red'}`}>
                            {tk.status === 'resolved' ? '已办结' : '待专席接入'}
                          </span>
                        </div>
                        <div>
                          <span className="oa-status-tag amber">{tk.priority || 'P0 紧急'}</span>
                        </div>
                        <div>
                          {tk.status !== 'resolved' ? (
                            <button
                              type="button"
                              className="oa-btn"
                              style={{ fontSize: '12px', minHeight: '32px' }}
                              onClick={() => handleResolveTicket(tk.ticket_id)}
                            >
                              一键办结
                            </button>
                          ) : (
                            <span style={{ fontSize: '12px', color: 'var(--green)' }}>已归档</span>
                          )}
                        </div>
                      </div>
                    ))
                  )}
                </div>
              </section>

              {/* 平台规则只读洞察 */}
              <section className="oa-panel">
                <div className="oa-panel-header">
                  <h2 className="oa-panel-title">平台权威只读交易规则 (Single Source of Truth)</h2>
                </div>
                <div className="oa-list">
                  {(catalog.platform_rules || []).length === 0 ? (
                    <div className="oa-empty-card">
                      <div className="oa-empty-icon">—</div>
                      <div className="oa-empty-title">暂无平台交易规则</div>
                    </div>
                  ) : (
                    (catalog.platform_rules || []).map((r) => (
                      <div key={r.rule_id} className="oa-list-row" style={{ gridTemplateColumns: '140px 1.5fr 2fr' }}>
                        <div style={{ fontWeight: 700 }}>{r.rule_id}</div>
                        <div style={{ fontWeight: 600 }}>{r.name}</div>
                        <div style={{ fontSize: '13px', color: 'var(--ink-secondary)' }}>
                          <strong>核验条件:</strong> {r.condition} | <strong>处置:</strong> {r.action}
                        </div>
                      </div>
                    ))
                  )}
                </div>
              </section>
            </div>
          
  );
}
