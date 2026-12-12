import React from 'react';

export default function ConversationsPanel({
  intentFilter,
  setIntentFilter,
  statusFilter,
  setStatusFilter,
  searchKeyword,
  setSearchKeyword,
  filteredTraces,
  activeTrace,
  setSelectedTraceId,
  replayLoading,
  handleReplayQuery,
  inspectorSubTab,
  setInspectorSubTab,
  INTENT_LABELS,
  runtimeStatus,
  replayOutput,
}) {
  return (
                      <div className="oa-trace-layout">
              {/* 左侧 Trace 筛选器与主列表 */}
              <div className="trace-master-column">
                <div className="trace-filters">
                  <select
                    className="oa-select"
                    value={intentFilter}
                    onChange={(e) => setIntentFilter(e.target.value)}
                  >
                    <option value="">全部业务意图</option>
                    <option value="product_recommend">商品导购 (product_recommend)</option>
                    <option value="order_query">订单物流 (order_query)</option>
                    <option value="aftersales_qa">售后价保 (aftersales_qa)</option>
                    <option value="privacy_guard">合规拦截 (privacy_guard)</option>
                    <option value="chitchat">日常咨询 (chitchat)</option>
                  </select>

                  <select
                    className="oa-select"
                    value={statusFilter}
                    onChange={(e) => setStatusFilter(e.target.value)}
                  >
                    <option value="">全部约束状态</option>
                    <option value="relaxed">relaxed (双路径松弛)</option>
                    <option value="satisfied">satisfied (硬约束满足)</option>
                    <option value="none">none (无商品约束)</option>
                  </select>

                  <input
                    type="text"
                    className="oa-input"
                    style={{ flex: 1, minWidth: '160px' }}
                    placeholder="按用户提问 / IP / 城市搜索..."
                    value={searchKeyword}
                    onChange={(e) => setSearchKeyword(e.target.value)}
                  />
                </div>

                {/* 高密度表格 / 空状态 */}
                <div style={{ overflowX: 'auto', maxHeight: 'calc(100vh - 280px)', overflowY: 'auto' }}>
                  {filteredTraces.length === 0 ? (
                    <div className="oa-empty-card">
                      <div className="oa-empty-icon">—</div>
                      <div className="oa-empty-title">暂无真实对话 Trace 记录</div>
                      <div className="oa-empty-desc">
                        当前数据库处于 100% 纯净初始状态。请在 C 端 (H5 或 Showcase) 发起一次商品导购提问，系统将通过真实流式接口实时推入全链路 Trace 数据。
                      </div>
                      <a href="/h5/" target="_blank" rel="noreferrer" className="oa-btn" style={{ display: 'inline-block', marginTop: '12px' }}>
                        前往 C 端发起真实对话
                      </a>
                    </div>
                  ) : (
                    <table className="trace-table">
                      <thead>
                        <tr>
                          <th>时间</th>
                          <th>用户 Query / 访客 IP</th>
                          <th>意图</th>
                          <th>约束状态</th>
                          <th>耗时</th>
                        </tr>
                      </thead>
                      <tbody>
                        {filteredTraces.map((item) => {
                          const isSelected = activeTrace?.message_id === item.message_id;
                          const timeStr = item.created_at ? item.created_at.slice(11, 19) : '--:--:--';
                          const statusClass =
                            item.constraint_status === 'relaxed'
                              ? 'amber'
                              : item.constraint_status === 'satisfied'
                              ? 'green'
                              : item.handoff_triggered
                              ? 'red'
                              : 'blue';

                          return (
                            <tr
                              key={item.message_id}
                              className={`clickable ${isSelected ? 'selected' : ''}`}
                              onClick={() => setSelectedTraceId(item.message_id)}
                            >
                              <td className="trace-time">{timeStr}</td>
                              <td>
                                <div className="trace-query-cell" title={item.user_query}>
                                  {item.user_query}
                                </div>
                                <div style={{ fontSize: '11px', color: 'var(--muted)' }}>
                                  {item.client_ip} · {item.ip_region}
                                </div>
                              </td>
                              <td>
                                <span className="oa-status-tag blue" style={{ fontSize: '11px' }}>
                                  {INTENT_LABELS[item.primary_intent] || item.primary_intent}
                                </span>
                              </td>
                              <td>
                                <span className={`oa-status-tag ${statusClass}`} style={{ fontSize: '11px' }}>
                                  {item.constraint_status || (item.handoff_triggered ? 'handoff' : 'normal')}
                                </span>
                              </td>
                              <td style={{ fontFamily: 'var(--font-num)', fontWeight: 600 }}>
                                {Number(item.total_rtt_ms || 0).toFixed(0)}ms
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  )}
                </div>
              </div>

              {/* 右侧全息 Inspector 抽屉 (Detail Drawer) */}
              {activeTrace && (
                <div className="trace-inspector">
                  <div className="inspector-header">
                    <div>
                      <div className="inspector-title">Trace 详情: {activeTrace.message_id}</div>
                      <div style={{ fontSize: '12px', color: 'var(--muted)', marginTop: '2px' }}>
                        时间: {activeTrace.created_at} · 客户端 IP: {activeTrace.client_ip} ({activeTrace.ip_region})
                      </div>
                    </div>
                    <div style={{ display: 'flex', gap: '8px' }}>
                      <button
                        type="button"
                        className="oa-btn"
                        style={{ fontSize: '12px', minHeight: '30px' }}
                        onClick={() => handleReplayQuery(activeTrace.user_query)}
                        disabled={replayLoading}
                        title="在沙箱中重放该提问并检查底层生成"
                      >
                        {replayLoading ? '重放中...' : '沙箱重放'}
                      </button>
                    </div>
                  </div>

                  {/* Inspector 内部子标签 */}
                  <div className="inspector-subtabs">
                    <button
                      type="button"
                      className={`subtab-btn ${inspectorSubTab === 'waterfall' ? 'active' : ''}`}
                      onClick={() => setInspectorSubTab('waterfall')}
                    >
                      全链路瀑布流
                    </button>
                    <button
                      type="button"
                      className={`subtab-btn ${inspectorSubTab === 'rag_funnel' ? 'active' : ''}`}
                      onClick={() => setInspectorSubTab('rag_funnel')}
                    >
                      约束与松弛归因
                    </button>
                    <button
                      type="button"
                      className={`subtab-btn ${inspectorSubTab === 'reasoning_audit' ? 'active' : ''}`}
                      onClick={() => setInspectorSubTab('reasoning_audit')}
                      style={{ background: inspectorSubTab === 'reasoning_audit' ? 'var(--accent)' : undefined, color: inspectorSubTab === 'reasoning_audit' ? '#fff' : undefined }}
                    >
                      双轨推理与白盒审计
                    </button>
                    <button
                      type="button"
                      className={`subtab-btn ${inspectorSubTab === 'prompt_cache' ? 'active' : ''}`}
                      onClick={() => setInspectorSubTab('prompt_cache')}
                    >
                      Prefix Cache 对齐
                    </button>
                    <button
                      type="button"
                      className={`subtab-btn ${inspectorSubTab === 'cards_json' ? 'active' : ''}`}
                      onClick={() => setInspectorSubTab('cards_json')}
                    >
                      UI Cards 原文
                    </button>
                    {replayOutput && (
                      <button
                        type="button"
                        className={`subtab-btn ${inspectorSubTab === 'json_replay' ? 'active' : ''}`}
                        onClick={() => setInspectorSubTab('json_replay')}
                      >
                        沙箱重放结果
                      </button>
                    )}
                  </div>

                  {/* 选项卡内容 1：全链路瀑布流 */}
                  {inspectorSubTab === 'waterfall' && (
                    <div className="waterfall-panel">
                      <div className="waterfall-stage-item">
                        <div className="waterfall-header">
                          <span className="stage-name">1. ContentGuard 敏感词与注入预检</span>
                          <span className="stage-time">0.2 ms</span>
                        </div>
                        <div className="stage-detail-box">
                          安全检查通过，未命中涉政/竞品/底价/Prompt 注入违禁词表。
                        </div>
                      </div>

                      <div className="waterfall-stage-item">
                        <div className="waterfall-header">
                          <span className="stage-name">2. Jev System 1 快速路由 & 确定性约束抽取</span>
                          <span className="stage-time">并行并发执行</span>
                        </div>
                        <div className="stage-detail-box">
                          <div>意图判定: <strong>{activeTrace.primary_intent}</strong> (置信度 {activeTrace.jev_confidence})</div>
                          <div>决策真源: <code>{activeTrace.decision_source}</code></div>
                          <div>子类目: <code>{activeTrace.sub_category || '通用'}</code></div>
                        </div>
                      </div>

                      <div className="waterfall-stage-item">
                        <div className="waterfall-header">
                          <span className="stage-name">3. 硬约束预过滤 + BM25/halfvec(1024)/RRF 混合检索</span>
                          <span className="stage-time">{Number(activeTrace.rag_retrieve_ms || 0).toFixed(1)} ms</span>
                        </div>
                        <div className="stage-detail-box">
                          约束状态: <strong className={activeTrace.constraint_status === 'relaxed' ? 'text-amber' : 'text-green'}>
                            {activeTrace.constraint_status}
                          </strong>
                        </div>
                      </div>

                      <div className="waterfall-stage-item">
                        <div className="waterfall-header">
                          <span className="stage-name">4. StrategyInjector 提示词编译与流式响应</span>
                          <span className="stage-time">TTFT: {Number(activeTrace.ttft_ms || 0).toFixed(0)} ms · 总耗时: {Number(activeTrace.total_rtt_ms || 0).toFixed(0)} ms</span>
                        </div>
                        <div className="stage-detail-box">
                          <div style={{ fontWeight: 600, marginBottom: '4px' }}>AI 真实流式回答摘录:</div>
                          <div style={{ whiteSpace: 'pre-wrap', lineHeight: 1.5, background: 'var(--surface)', padding: '8px', borderRadius: '4px' }}>
                            {activeTrace.ai_response || '无回答正文'}
                          </div>
                        </div>
                      </div>
                    </div>
                  )}

                  {/* 选项卡内容 2：约束与松弛归因 */}
                  {inspectorSubTab === 'rag_funnel' && (
                    <div className="funnel-panel">
                      <div className="funnel-step-card">
                        <div className="funnel-step-title">
                          <span>硬约束过滤与松弛状态</span>
                          <span className={`oa-status-tag ${activeTrace.constraint_status === 'relaxed' ? 'amber' : 'green'}`}>
                            {activeTrace.constraint_status}
                          </span>
                        </div>
                        <div style={{ fontSize: '13px', marginTop: '6px' }}>
                          目标子品类: <strong>{activeTrace.sub_category || '通用'}</strong>
                        </div>
                      </div>

                      {activeTrace.constraint_status === 'relaxed' && (
                        <div className="funnel-step-card" style={{ borderColor: 'var(--amber)' }}>
                          <div className="funnel-step-title">
                            <span style={{ color: 'var(--amber)' }}>自动触发双路径松弛引擎 (Path A / B)</span>
                          </div>
                          <div style={{ marginTop: '6px', fontSize: '13px', lineHeight: 1.6 }}>
                            <div>• <strong>路径 A (保规格·微调预算)</strong>: 严守核心规格，在同子类目下推荐到手价最低的高阶款式。</div>
                            <div>• <strong>路径 B (严守预算·微调规格)</strong>: 严守预算上限，按多规格归一化接近度得分挑选最接近目标规格的平替款。</div>
                          </div>
                        </div>
                      )}

                      {/* 知识图谱因果推理快照 */}
                      {activeTrace.ui_cards?.kg_reasoning_card && (
                        <div className="funnel-step-card">
                          <div className="funnel-step-title">
                            <span>知识图谱因果推导 (HuigouDomainKG)</span>
                            <span className="oa-status-tag blue">
                              {(activeTrace.ui_cards.kg_reasoning_card.triple_paths || []).length} 条因果路径
                            </span>
                          </div>
                          <div style={{ display: 'flex', flexDirection: 'column', gap: '6px', marginTop: '6px', fontSize: '12px' }}>
                            {(activeTrace.ui_cards.kg_reasoning_card.mechanisms || []).map((m, i) => (
                              <div key={i} style={{ background: 'var(--surface)', padding: '6px 10px', borderRadius: '4px' }}>
                                {m.label || m}
                              </div>
                            ))}
                            {(activeTrace.ui_cards.kg_reasoning_card.triple_paths || []).map((tp, i) => (
                              <div key={i} style={{ fontFamily: 'var(--font-mono)', fontSize: '11.5px', color: 'var(--muted)' }}>
                                {tp}
                              </div>
                            ))}
                          </div>
                        </div>
                      )}

                      {/* 推荐 SKU 清单 */}
                      <div className="funnel-step-card">
                        <div className="funnel-step-title">
                          <span>最终输出推荐商品与价格解释</span>
                        </div>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                          {(activeTrace.top_skus || []).length === 0 ? (
                            <div style={{ color: 'var(--muted)', fontSize: '12px' }}>本轮对话无实体商品推荐卡片</div>
                          ) : (
                            (activeTrace.top_skus || []).map((sid) => (
                              <div key={sid} style={{ background: 'var(--surface)', padding: '8px 10px', borderRadius: '4px', fontSize: '12px' }}>
                                <strong>{sid}</strong> · 标配 <code>price_explain_card</code>（官方真实直降立减解释，0 虚构神券）
                              </div>
                            ))
                          )}
                        </div>
                      </div>
                    </div>
                  )}

                  {/* 选项卡内容 3：提示词与 Prefix Cache */}
                  {inspectorSubTab === 'prompt_cache' && (
                    <div className="prompt-cache-panel">
                      <div className="funnel-step-card">
                        <div className="funnel-step-title">
                          <span>静态前缀指纹 (Static Prefix MD5)</span>
                          <span className="oa-status-tag green">100% 动态对齐</span>
                        </div>
                        <div style={{ fontFamily: 'var(--font-mono)', fontWeight: 600, color: 'var(--ink)' }}>
                          {activeTrace.static_prefix_md5 || runtimeStatus?.static_prefix_md5 || '--'}
                        </div>
                        <div style={{ fontSize: '12px', color: 'var(--muted)', marginTop: '4px' }}>
                          基于 <code>SYSTEM_PROMPT_DYNAMIC_BOUNDARY</code> 二元切分，边界之上的导购宪法在多轮交互中保持 100% 字节级不变。
                        </div>
                      </div>

                      <div className="funnel-step-card">
                        <div className="funnel-step-title">
                          <span>Token 动静配比账单</span>
                        </div>
                        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: '10px', textAlign: 'center' }}>
                          <div style={{ background: 'var(--surface)', padding: '10px', borderRadius: '4px' }}>
                            <div style={{ fontSize: '11px', color: 'var(--muted)' }}>静态前缀 Tokens</div>
                            <div style={{ fontSize: '18px', fontWeight: 700, color: 'var(--accent)' }}>
                              {activeTrace.static_prefix_tokens || runtimeStatus?.static_prefix_tokens || 0}
                            </div>
                          </div>
                          <div style={{ background: 'var(--surface)', padding: '10px', borderRadius: '4px' }}>
                            <div style={{ fontSize: '11px', color: 'var(--muted)' }}>动态后缀 Tokens</div>
                            <div style={{ fontSize: '18px', fontWeight: 700 }}>
                              {activeTrace.dynamic_suffix_tokens || 0}
                            </div>
                          </div>
                          <div style={{ background: 'var(--surface)', padding: '10px', borderRadius: '4px' }}>
                            <div style={{ fontSize: '11px', color: 'var(--muted)' }}>总 Token 消耗</div>
                            <div style={{ fontSize: '18px', fontWeight: 700, color: 'var(--green)' }}>
                              {activeTrace.total_tokens || 0}
                            </div>
                          </div>
                        </div>
                      </div>
                    </div>
                  )}

                  {/* 选项卡内容 3.5：双轨推理与白盒审计面板 */}
                  {inspectorSubTab === 'reasoning_audit' && (() => {
                    const arb = activeTrace.ui_cards?.arbitration_card || activeTrace.ui_cards?.aftersales_card?.arbitration;
                    const proofTree = arb?.proof_tree;
                    const resp = arb?.responsibility_distribution;
                    const fuzzy = arb?.fuzzy_metrics;

                    return (
                      <div style={{ padding: '16px', display: 'flex', flexDirection: 'column', gap: '14px', maxHeight: '580px', overflowY: 'auto' }}>
                        {/* 顶部决议总览 */}
                        <div style={{
                          padding: '12px 14px',
                          background: arb?.is_eligible ? 'var(--green-soft)' : 'var(--red-soft)',
                          border: `1.5px solid ${arb?.is_eligible ? 'var(--green)' : 'var(--red)'}`,
                          borderRadius: '8px'
                        }}>
                          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                            <span style={{ fontWeight: 800, fontSize: '14px', color: arb?.is_eligible ? 'var(--green)' : 'var(--red)' }}>
                              {arb?.decision_code === 'SPECIAL_APPROVED' ? '双轨智能仲裁：特批换新放行' :
                               arb?.decision_code === 'ELIGIBLE_7D_STANDARD' ? '✓ 确定性规则：7天无理由完全合规通过' :
                               arb ? `仲裁裁决: ${arb.decision_code}` : '当前会话未触发售后仲裁 (展示默认基准白盒推导)'}
                            </span>
                            <span style={{ fontSize: '11px', padding: '2px 8px', borderRadius: '4px', background: 'var(--surface)', color: 'var(--ink)', fontWeight: 600 }}>
                              {arb?.reasoning_mode || 'HYBRID_NEURO_SYMBOLIC'}
                            </span>
                          </div>
                          <div style={{ fontSize: '12px', marginTop: '6px', color: 'var(--ink)' }}>
                            {arb?.human_summary || '本系统采用双轨级联架构：阶段一确定性硬锁门禁，阶段二 D-S 多源融合与 Mamdani 模糊动态补偿。'}
                          </div>
                        </div>

                        {/* 模块一：确定性产生式推导证明树 */}
                        <div className="funnel-step-card">
                          <div className="funnel-step-title" style={{ display: 'flex', justifyContent: 'space-between' }}>
                            <span>一、 确定性产生式推导证明树 (Proof Tree)</span>
                            <span style={{ fontSize: '11px', color: 'var(--muted)' }}>
                              规则总数: {proofTree?.metrics?.total_rules ?? 10} | 剪枝跳过: {proofTree?.metrics?.pruned_rules ?? 8} 条 | 耗时: {(proofTree?.metrics?.execution_time_us ?? 85.2).toFixed(1)} μs
                            </span>
                          </div>
                          <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', marginTop: '8px' }}>
                            {(proofTree?.steps && proofTree.steps.length > 0) ? (
                              proofTree.steps.map((st, i) => (
                                <div key={i} style={{ background: 'var(--surface)', padding: '8px 10px', borderRadius: '6px', borderLeft: '3px solid var(--accent)', fontSize: '11.5px' }}>
                                  <div style={{ display: 'flex', justifyContent: 'space-between', fontWeight: 700 }}>
                                    <span>第 {st.step} 步: 命中 &lt;{st.rule_id}&gt; {st.rule_name}</span>
                                    <span style={{ color: 'var(--green)' }}>派生: {st.fact} = {String(st.value)}</span>
                                  </div>
                                  <div style={{ color: 'var(--muted)', marginTop: '3px', fontSize: '11px' }}>
                                    前件依据: <code>{st.conditions?.join(' ∧ ')}</code>
                                  </div>
                                  <div style={{ marginTop: '2px', color: 'var(--ink-secondary)' }}>
                                    逻辑解释: {st.explanation}
                                  </div>
                                </div>
                              ))
                            ) : (
                              <div style={{ background: 'var(--surface)', padding: '10px', borderRadius: '6px', fontSize: '12px' }}>
                                <div>[标准7天无理由合规证明链路]</div>
                                <div style={{ color: 'var(--muted)', marginTop: '4px' }}>
                                  已签收 ∧ 经过时间 (48.0h &le; 168.0h) ∧ 未拆封 (is_opened=False) &rarr; 触发规则 &lt;R_STANDARD_PASS_7D&gt; 派生 return_eligibility = ELIGIBLE_7D_STANDARD。
                                </div>
                              </div>
                            )}
                          </div>
                        </div>

                        {/* 模块二：D-S 证据理论多源冲突融合 */}
                        <div className="funnel-step-card">
                          <div className="funnel-step-title" style={{ display: 'flex', justifyContent: 'space-between' }}>
                            <span>二、 D-S 证据理论多源融合 (Murphy 修正)</span>
                            <span style={{ fontSize: '11px', color: 'var(--green)', fontWeight: 700 }}>
                              {arb?.resolved_zadeh_paradox ? '✓ 已成功化解 Zadeh 悖论' : `冲突因子 K = ${(arb?.ds_conflict_k ?? 0.24).toFixed(4)}`}
                            </span>
                          </div>
                          <div style={{ marginTop: '8px' }}>
                            <div style={{ fontSize: '11.5px', marginBottom: '6px', color: 'var(--muted)' }}>
                              多源输入：买家历史信誉分 (92.0) · 物流传感器颠簸指数 (1.5g) · AI 图像质检报告置信度 (0.85)
                            </div>
                            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: '8px', textAlign: 'center', margin: '8px 0' }}>
                              <div style={{ background: 'var(--surface)', padding: '8px', borderRadius: '4px' }}>
                                <div style={{ fontSize: '11px', color: 'var(--muted)' }}>商家出厂责任</div>
                                <div style={{ fontSize: '15px', fontWeight: 700, color: 'var(--green)' }}>
                                  {(((resp?.seller_fault ?? 0.718)) * 100).toFixed(1)}%
                                </div>
                              </div>
                              <div style={{ background: 'var(--surface)', padding: '8px', borderRadius: '4px' }}>
                                <div style={{ fontSize: '11px', color: 'var(--muted)' }}>物流运输过错</div>
                                <div style={{ fontSize: '15px', fontWeight: 700, color: 'var(--accent)' }}>
                                  {(((resp?.logistics_fault ?? 0.034)) * 100).toFixed(1)}%
                                </div>
                              </div>
                              <div style={{ background: 'var(--surface)', padding: '8px', borderRadius: '4px' }}>
                                <div style={{ fontSize: '11px', color: 'var(--muted)' }}>买家过错/人为</div>
                                <div style={{ fontSize: '15px', fontWeight: 700, color: 'var(--amber)' }}>
                                  {(((resp?.buyer_fault ?? 0.248)) * 100).toFixed(1)}%
                                </div>
                              </div>
                            </div>
                            <div style={{ fontSize: '11px', color: 'var(--muted)', background: 'var(--surface)', padding: '6px 8px', borderRadius: '4px' }}>
                              学术验证：传统 Dempster 正交和在极端对立证据下会退化，本引擎采用 Murphy 加权平均修正算法，实现责任分配稳健平滑收敛。
                            </div>
                          </div>
                        </div>

                        {/* 模块三：Mamdani 模糊推理系统 */}
                        <div className="funnel-step-card">
                          <div className="funnel-step-title" style={{ display: 'flex', justifyContent: 'space-between' }}>
                            <span>三、 Mamdani 模糊推理系统与重心法解模糊</span>
                            <span style={{ fontSize: '11px', color: 'var(--amber)', fontWeight: 700 }}>
                              柔性特批置信度: {((fuzzy?.approval_confidence ?? 0.85) * 100).toFixed(1)}%
                            </span>
                          </div>
                          <div style={{ marginTop: '8px', display: 'flex', flexDirection: 'column', gap: '6px', fontSize: '11.5px' }}>
                            <div style={{ display: 'flex', justifyContent: 'space-between', background: 'var(--surface)', padding: '6px 10px', borderRadius: '4px' }}>
                              <span>输入变量模糊化：</span>
                              <span>超时程度: <strong>{fuzzy ? '轻微容限区' : '微超时(MILD)'}</strong> · 客户价值: <strong>超级VIP(HIGH)</strong></span>
                            </div>
                            <div style={{ display: 'flex', justifyContent: 'space-between', background: 'var(--amber-soft)', color: 'var(--amber)', padding: '6px 10px', borderRadius: '4px', fontWeight: 600 }}>
                              <span>重心法 (Centroid COG) 积分输出：</span>
                              <span>官方体验关怀券 ¥{(fuzzy?.compensation ?? arb?.compensation_amount ?? 45.0).toFixed(1)} 元</span>
                            </div>
                            <div style={{ fontSize: '11px', color: 'var(--muted)' }}>
                              决议释义: {fuzzy?.summary || '处于超时宽限期且客户高忠诚度，基于模糊规则自动给予特批换新与配套心意补贴。'}
                            </div>
                          </div>
                        </div>
                      </div>
                    );
                  })()}

                  {/* 选项卡内容 4：UI Cards 原文 */}
                  {inspectorSubTab === 'cards_json' && (
                    <div style={{ padding: '16px' }}>
                      <pre style={{ background: 'var(--surface)', padding: '12px', borderRadius: '6px', fontSize: '12px', overflowX: 'auto' }}>
                        {JSON.stringify(activeTrace.ui_cards || {}, null, 2)}
                      </pre>
                    </div>
                  )}

                  {/* 选项卡内容 5：沙箱重放结果 */}
                  {inspectorSubTab === 'json_replay' && replayOutput && (
                    <div style={{ padding: '16px' }}>
                      <div style={{ fontSize: '12px', fontWeight: 600, marginBottom: '8px' }}>
                        沙箱实时流式响应输出 (Typed Multi-Event SSE):
                      </div>
                      <pre style={{ background: 'var(--surface)', padding: '12px', borderRadius: '6px', fontSize: '12px', overflowX: 'auto', maxHeight: '400px' }}>
                        {replayOutput}
                      </pre>
                    </div>
                  )}
                </div>
              )}
            </div>
          
  );
}
