import React, { useEffect, useMemo, useState } from 'react';

const INTENT_ZH = {
  product_recommend: '商品导购',
  order_query: '订单物流',
  aftersales_qa: '售后仲裁',
  privacy_guard: '安全护栏',
  chitchat: '日常咨询',
  context_recall: '上下文回顾',
};

const SUB_CAT_ZH = {
  laptop_bag: '笔记本电脑包',
  gan_charger: '氮化镓充电器',
  power_bank: '移动电源',
  facial_cream: '保湿修护面霜',
  b5_serum: 'B5 修护精华',
  sunscreen: '防晒霜',
  windbreaker: '户外冲锋衣',
  sun_protection_clothing: '防晒服',
  smart_watch: '运动智能手表',
  wireless_mouse: '无线鼠标',
  headphones: '降噪耳机',
  bone_conduction: '骨传导耳机',
  mechanical_keyboard: '机械键盘',
};

const CONSTRAINT_ZH = {
  satisfied: { label: '硬约束精确满足', cls: 'green' },
  relaxed: { label: '冲突双路径松弛', cls: 'amber' },
  none: { label: '常规 / 规则路由', cls: 'blue' },
};

const QUICK_SCENARIOS = [
  {
    tag: '冲突松弛',
    title: '预算与规格无交集求解',
    query: '帮我找个 20 元以内的 17 寸防震游戏本电脑包',
  },
  {
    tag: '多跳图谱',
    title: '场景机理推导与跨类目防串扰',
    query: '刷酸翻车脸颊泛红刺痛，想修护皮肤屏障，预算100元以内',
  },
  {
    tag: '双轨仲裁',
    title: '微超期订单 D-S + 模糊特批',
    query: '帮我核验订单 ORD-20261001-006 签收刚超7天还没拆封，能申请退换吗',
  },
];

function getPathBadge(card) {
  const rp = String(card?.relaxation_path || '').trim().toLowerCase();
  if (rp === 'a' || rp === 'path_a' || rp === 'relax_budget') {
    return { text: '方案 A · 保规格微调预算', cls: 'amber' };
  }
  if (rp === 'b' || rp === 'path_b' || rp === 'relax_spec') {
    return { text: '方案 B · 严守预算微调规格', cls: 'green' };
  }
  if (rp === 'astar_relax') {
    return { text: 'A* 图谱折中补齐', cls: 'blue' };
  }
  return { text: '硬约束优选', cls: 'blue' };
}

function formatConstraintTag(c) {
  if (!c || typeof c !== 'object') return '';
  if (c.key === 'final_price') return `预算 ${c.op || '<='} ¥${c.value}`;
  return `${c.key} ${c.op || ''} ${c.value}`.trim();
}

export default function ReasoningInspectorPanel({
  messages,
  sessionLedger,
  isStreaming,
  streamingMsgId = null,
  onQuickPrompt,
}) {
  const assistantTurns = useMemo(() => {
    const out = [];
    let lastUserText = '';
    for (const m of messages || []) {
      if (!m || typeof m !== 'object') continue;
      if (m.role === 'user') {
        lastUserText = m.text || '';
      } else if (m.role === 'assistant') {
        out.push({ ...m, userQuery: lastUserText });
      }
    }
    return out;
  }, [messages]);

  const [selectedIdx, setSelectedIdx] = useState(-1);

  useEffect(() => {
    if (assistantTurns.length > 0) {
      setSelectedIdx(assistantTurns.length - 1);
    } else {
      setSelectedIdx(-1);
    }
  }, [assistantTurns.length]);

  const activeIdx =
    selectedIdx >= 0 && selectedIdx < assistantTurns.length
      ? selectedIdx
      : assistantTurns.length - 1;
  const activeTurn = activeIdx >= 0 ? assistantTurns[activeIdx] : null;
  const activeIsStreaming = Boolean(
    isStreaming &&
      activeTurn &&
      (streamingMsgId ? activeTurn.id === streamingMsgId : activeIdx === assistantTurns.length - 1)
  );

  const meta = activeTurn?.decisionMeta || null;
  const cards = activeTurn?.uiCards || {};
  const tel = activeTurn?.telemetry || null;
  const ledger = meta?.decision_ledger || sessionLedger || null;

  const extracted = meta?.extracted_constraints || {};
  const kgCard = cards.kg_reasoning_card || null;
  const tradeoffCard = cards.tradeoff_card || null;
  const prodCards = Array.isArray(cards.product_cards) ? cards.product_cards.filter(Boolean) : [];
  const aftersalesCard = cards.aftersales_card || null;
  const arbitration = cards.arbitration_card || aftersalesCard?.arbitration || null;
  const isOrderFlow =
    Boolean(arbitration || aftersalesCard) ||
    meta?.primary_intent === 'aftersales_qa' ||
    meta?.primary_intent === 'order_query';
  const subCat = isOrderFlow ? null : extracted.sub_category || ledger?.locked_sub_category || null;
  const subCatLabel = isOrderFlow
    ? aftersalesCard?.order_id || '售后订单核验'
    : subCat
      ? SUB_CAT_ZH[subCat] || subCat
      : '自动识别';
  const cStatus = meta?.constraint_status || 'none';
  const cMeta = CONSTRAINT_ZH[cStatus] || CONSTRAINT_ZH.none;

  const respDist = arbitration?.responsibility_distribution || null;
  const proofTree = arbitration?.proof_tree || null;
  const proofSteps = Array.isArray(proofTree?.steps) ? proofTree.steps.filter(Boolean) : [];
  const respPct = useMemo(() => {
    if (!respDist || typeof respDist !== 'object') return null;
    const keys = ['seller_fault', 'logistics_fault', 'buyer_fault'];
    const hasFinite = keys.some((k) => respDist[k] != null && Number.isFinite(Number(respDist[k])));
    if (!hasFinite) return null;
    const rawS = Math.max(0, Number(respDist.seller_fault) || 0);
    const rawL = Math.max(0, Number(respDist.logistics_fault) || 0);
    const rawB = Math.max(0, Number(respDist.buyer_fault) || 0);
    const rawSum = rawS + rawL + rawB;
    if (rawSum <= 1e-6) return null;
    return {
      sLabel: (rawS * 100).toFixed(1),
      lLabel: (rawL * 100).toFixed(1),
      bLabel: (rawB * 100).toFixed(1),
      sBar: (rawS / rawSum) * 100,
      lBar: (rawL / rawSum) * 100,
      bBar: (rawB / rawSum) * 100,
    };
  }, [respDist]);

  const l3GuardView = useMemo(() => {
    if (!activeTurn) return { label: '--', cls: '' };
    if (activeTurn.isError) return { label: '请求未完成', cls: 'amber' };
    if (activeTurn.isPreset || activeTurn.presetType) return { label: '引导话术（免校验）', cls: '' };
    if (activeIsStreaming) return { label: '流式校验中…', cls: '' };
    if (activeTurn.groundingPatched) return { label: '补丁自愈完成', cls: 'amber' };
    const hasVerifiedTel = Boolean(
      tel &&
        typeof tel === 'object' &&
        ('total_rtt_ms' in tel || 'prefix_cache_aligned' in tel || 'recall_channels' in tel)
    );
    if (hasVerifiedTel) return { label: '零幻觉一次直通', cls: 'green' };
    return { label: '未上报校验结果', cls: '' };
  }, [activeTurn, activeIsStreaming, tel]);

  const hardConstraints = Array.isArray(extracted.hard_constraints)
    ? extracted.hard_constraints.filter(Boolean)
    : [];
  const kgReasoningSteps = Array.isArray(kgCard?.reasoning_steps)
    ? kgCard.reasoning_steps.filter(Boolean)
    : [];
  const evaluatedSkus = Array.isArray(ledger?.evaluated_skus)
    ? ledger.evaluated_skus.filter(Boolean)
    : [];
  const archivedSkus = Array.isArray(ledger?.archived_skus)
    ? ledger.archived_skus.filter(Boolean)
    : [];

  const excludedEntries = Object.entries(extracted.excluded_specs || {}).flatMap(([k, vals]) =>
    (Array.isArray(vals) ? vals : [vals]).map((v) => `${k} ≠ ${v}`)
  );

  return (
    <aside className="hg-inspector-pane" aria-label="神经-符号实时推理透视台">
      <header className="hg-insp-header">
        <div className="hg-insp-title-row">
          <span className="hg-insp-brand-mark" aria-hidden="true">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round">
              <circle cx="6" cy="6" r="2.5" />
              <circle cx="18" cy="6" r="2.5" />
              <circle cx="12" cy="18" r="2.5" />
              <path d="M8.2 7.4L10.8 15.6M15.8 7.4L13.2 15.6M8.5 6h7" />
            </svg>
          </span>
          <div>
            <h2 className="hg-insp-title">神经-符号实时推理透视台</h2>
          </div>
          <span className={`hg-insp-pill ${activeTurn ? cMeta.cls : 'neutral'}`}>
            {isStreaming ? '实时推导中…' : activeTurn ? cMeta.label : '实时 SSE 监听就绪'}
          </span>
        </div>

        <div className="hg-insp-header-actions">
          {assistantTurns.length > 0 && (
            <div className="hg-insp-turn-tabs" role="tablist" aria-label="轮次切换">
              {assistantTurns.map((t, idx) => (
                <button
                  key={t.id}
                  type="button"
                  role="tab"
                  aria-selected={idx === (selectedIdx >= 0 ? selectedIdx : assistantTurns.length - 1)}
                  className={`hg-insp-turn-btn ${idx === (selectedIdx >= 0 ? selectedIdx : assistantTurns.length - 1) ? 'active' : ''}`}
                  onClick={() => setSelectedIdx(idx)}
                >
                  第 {idx + 1} 轮
                </button>
              ))}
            </div>
          )}
          <a href="/admin/" className="hg-insp-admin-link">
            治理中台 ↗
          </a>
        </div>
      </header>

      <div className="hg-insp-body">
        {!activeTurn ? (
          <div className="hg-insp-empty">
            <div className="hg-insp-empty-hero">
              <div className="hg-insp-empty-title">端到端白盒推理同步观测</div>
              <p className="hg-insp-empty-desc">
                在左侧发起任意导购、多跳场景或售后订单提问，此处将直接绑定后端 SSE 实时事件流，透明展示硬约束提取、领域图谱推导、双轨仲裁与 L3 幻觉校验。
              </p>
            </div>

            <div className="hg-insp-cap-grid">
              <div className="hg-insp-cap-card">
                <div className="hg-insp-cap-k">硬约束混合检索</div>
                <div className="hg-insp-cap-v">110 SKU · 22 子类目 · 双路径 Path A/B</div>
              </div>
              <div className="hg-insp-cap-card">
                <div className="hg-insp-cap-k">领域知识图谱</div>
                <div className="hg-insp-cap-v">679 实体节点 · 1204 条有向关系边</div>
              </div>
              <div className="hg-insp-cap-card">
                <div className="hg-insp-cap-k">双轨售后仲裁</div>
                <div className="hg-insp-cap-v">一阶正向链剪枝 + Murphy 修正 + 模糊推理</div>
              </div>
              <div className="hg-insp-cap-card">
                <div className="hg-insp-cap-k">运行时 L3 守卫</div>
                <div className="hg-insp-cap-v">流式后置数值闭包核验与补丁自愈</div>
              </div>
            </div>

            <div className="hg-insp-quick-wrap">
              <div className="hg-insp-section-k">一键实测典型场景</div>
              <div className="hg-insp-quick-list">
                {QUICK_SCENARIOS.map((sc) => (
                  <button
                    key={sc.tag}
                    type="button"
                    className="hg-insp-quick-btn"
                    onClick={() => onQuickPrompt && onQuickPrompt(sc.query)}
                  >
                    <span className="hg-insp-pill blue">{sc.tag}</span>
                    <span className="hg-insp-quick-main">
                      <strong>{sc.title}</strong>
                      <span>{sc.query}</span>
                    </span>
                    <span className="hg-insp-quick-go">发送 →</span>
                  </button>
                ))}
              </div>
            </div>
          </div>
        ) : (
          <div className="hg-insp-stack">
            {/* 1. 意图路由与硬约束提取 */}
            <section className="hg-insp-card">
              <div className="hg-insp-card-head">
                <span className="hg-insp-section-k">1. 意图路由与硬约束抽取</span>
                <span className="hg-insp-mono-muted">
                  {meta?.decision_source || 'streaming'} · 置信度 {meta?.intent_confidence != null ? Number(meta.intent_confidence).toFixed(2) : '--'}
                </span>
              </div>
              <div className="hg-insp-kv-grid">
                <div className="hg-insp-kv">
                  <span className="hg-insp-kv-k">主意图</span>
                  <span className="hg-insp-kv-v">{INTENT_ZH[meta?.primary_intent] || meta?.primary_intent || '解析中'}</span>
                </div>
                <div className="hg-insp-kv">
                  <span className="hg-insp-kv-k">锁定子类目</span>
                  <span className="hg-insp-kv-v">{subCatLabel}</span>
                </div>
                <div className="hg-insp-kv">
                  <span className="hg-insp-kv-k">预算上限</span>
                  <span className="hg-insp-kv-v num">
                    {extracted.max_price != null ? `≤ ¥${extracted.max_price}` : '不限'}
                  </span>
                </div>
                <div className="hg-insp-kv">
                  <span className="hg-insp-kv-k">情绪 / 转人工</span>
                  <span className="hg-insp-kv-v">
                    {meta?.emotion_type || 'neutral'} · {meta?.handoff_guard ? '需人工' : '自助'}
                  </span>
                </div>
              </div>
              {(hardConstraints.length > 0 || excludedEntries.length > 0) && (
                <div className="hg-insp-chip-row">
                  {hardConstraints.map((c, i) => (
                    <span key={`hc-${i}`} className="hg-insp-chip blue">
                      {formatConstraintTag(c)}
                    </span>
                  ))}
                  {excludedEntries.map((ex, i) => (
                    <span key={`ex-${i}`} className="hg-insp-chip red">
                      避坑 {ex}
                    </span>
                  ))}
                </div>
              )}
            </section>

            {/* 2. 核心推理视图：售后双轨仲裁 OR 图谱多跳/双路径松弛 */}
            {arbitration ? (
              <section className="hg-insp-card">
                <div className="hg-insp-card-head">
                  <span className="hg-insp-section-k">2. 神经-符号双轨售后仲裁</span>
                  <span className={`hg-insp-pill ${arbitration.decision_code === 'SPECIAL_APPROVED' ? 'green' : 'amber'}`}>
                    {arbitration.decision_code}
                  </span>
                </div>

                <div className="hg-insp-kv-grid">
                  <div className="hg-insp-kv">
                    <span className="hg-insp-kv-k">推理轨模式</span>
                    <span className="hg-insp-kv-v">{arbitration.reasoning_mode === 'HYBRID_NEURO_SYMBOLIC' ? '双轨混合仲裁' : '一阶规则直判'}</span>
                  </div>
                  <div className="hg-insp-kv">
                    <span className="hg-insp-kv-k">D-S 冲突因子 K</span>
                    <span className="hg-insp-kv-v num">{arbitration.ds_conflict_k != null ? Number(arbitration.ds_conflict_k).toFixed(4) : '0.0000'}</span>
                  </div>
                  <div className="hg-insp-kv">
                    <span className="hg-insp-kv-k">模糊关怀补偿</span>
                    <span className="hg-insp-kv-v num" style={{ color: 'var(--accent)' }}>
                      ¥{Number(arbitration.compensation_amount || 0).toFixed(2)}
                    </span>
                  </div>
                  <div className="hg-insp-kv">
                    <span className="hg-insp-kv-k">白盒证明步数</span>
                    <span className="hg-insp-kv-v num">{proofSteps.length} 步</span>
                  </div>
                </div>

                {respPct && (
                  <div className="hg-insp-ds-box">
                    <div className="hg-insp-ds-head">
                      <span>Murphy 修正三方归因分布</span>
                      <span className="num">
                        商家 {respPct.sLabel}% · 物流 {respPct.lLabel}% · 买家 {respPct.bLabel}%
                      </span>
                    </div>
                    <div className="hg-insp-ds-bar">
                      <div style={{ width: `${respPct.sBar}%`, background: '#16A34A' }} />
                      <div style={{ width: `${respPct.lBar}%`, background: '#2563EB' }} />
                      <div style={{ width: `${respPct.bBar}%`, background: '#F97316' }} />
                    </div>
                  </div>
                )}

                {proofSteps.length > 0 && (
                  <div className="hg-insp-steps">
                    {proofSteps.slice(0, 4).map((st, idx) => (
                      <div key={idx} className="hg-insp-step-row">
                        <span className="hg-insp-step-idx">{st.step || idx + 1}</span>
                        <span className="hg-insp-step-txt">
                          <strong>{st.rule_id}</strong>
                          {st.rule_name ? ` (${st.rule_name})` : ''} → <code>{st.fact}={String(st.value)}</code>
                        </span>
                      </div>
                    ))}
                    {proofTree?.metrics && (
                      <div className="hg-insp-mono-muted" style={{ paddingTop: 2 }}>
                        正向链耗时 {Number(proofTree.metrics.execution_time_us || 0).toFixed(1)}μs · 支持集剪枝跳过 {proofTree.metrics.pruned_rules ?? 0} 条规则
                      </div>
                    )}
                  </div>
                )}
              </section>
            ) : (
              <section className="hg-insp-card">
                <div className="hg-insp-card-head">
                  <span className="hg-insp-section-k">
                    2. {cStatus === 'relaxed' ? '冲突双路径松弛求解 (Path A / B)' : '领域知识图谱多跳推导与选品对比'}
                  </span>
                  {kgCard?.scene_labels?.[0] && (
                    <span className="hg-insp-pill blue">{kgCard.scene_labels[0]}</span>
                  )}
                </div>

                {kgCard && (
                  <>
                    {kgCard.headline && <div className="hg-insp-headline">{kgCard.headline}</div>}
                    <div className="hg-insp-chip-row">
                      {(kgCard.derived_requirements_zh || []).filter(Boolean).slice(0, 3).map((r, i) => (
                        <span key={`dr-${i}`} className="hg-insp-chip green">✓ {r}</span>
                      ))}
                      {(kgCard.excluded_items_zh || kgCard.excluded_rules || []).filter(Boolean).slice(0, 3).map((ex, i) => (
                        <span key={`ke-${i}`} className="hg-insp-chip red">
                          ✕ {typeof ex === 'string' ? ex : ex?.label || ex?.value || ''}
                        </span>
                      ))}
                    </div>
                  </>
                )}

                {cStatus === 'relaxed' && prodCards.length >= 2 ? (
                  <div className="hg-insp-dual-grid">
                    {prodCards.slice(0, 2).map((p, idx) => {
                      const pb = getPathBadge(p);
                      return (
                        <div key={p.sku_id || idx} className="hg-insp-path-box">
                          <div className="hg-insp-path-top">
                            <span className={`hg-insp-pill ${pb.cls}`}>{pb.text}</span>
                            <span className="hg-insp-path-price num">¥{p.final_price}</span>
                          </div>
                          <div className="hg-insp-path-title">{p.title}</div>
                          <div className="hg-insp-path-meta">
                            <code>{p.sku_id}</code> · 原价 ¥{p.original_price}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                ) : (
                  <>
                    {kgReasoningSteps.length > 0 && (
                      <div className="hg-insp-steps">
                        {kgReasoningSteps.slice(0, 3).map((st, idx) => (
                          <div key={idx} className="hg-insp-step-row">
                            <span className="hg-insp-step-idx">{st.step || idx + 1}</span>
                            <span className="hg-insp-step-txt">
                              <strong>{st.title}</strong>
                              {st.detail ? `：${st.detail}` : ''}
                            </span>
                          </div>
                        ))}
                      </div>
                    )}
                    {tradeoffCard?.key_diffs?.length > 0 && (
                      <div className="hg-insp-chip-row">
                        {tradeoffCard.key_diffs.slice(0, 3).map((d, i) => (
                          <span key={`kd-${i}`} className="hg-insp-chip neutral">{d}</span>
                        ))}
                      </div>
                    )}
                  </>
                )}
              </section>
            )}

            {/* 3. 多轮决策账本与跨场景防串扰 */}
            <section className="hg-insp-card">
              <div className="hg-insp-card-head">
                <span className="hg-insp-section-k">3. 多轮决策账本与跨类目防串扰</span>
                <span className="hg-insp-mono-muted">
                  第 {ledger?.turn_count || assistantTurns.length} 轮 · {ledger?.decision_stage || 'exploration'}
                </span>
              </div>
              <div className="hg-insp-ledger-rows">
                <div className="hg-insp-ledger-line">
                  <span className="hg-insp-kv-k">{isOrderFlow ? '暂存选品账本' : '活跃锁定类目'}</span>
                  <span className="hg-insp-chip blue">
                    {ledger?.locked_sub_category ? (SUB_CAT_ZH[ledger.locked_sub_category] || ledger.locked_sub_category) : '未锁定'}
                  </span>
                  {evaluatedSkus.slice(0, 3).map((s, idx) => (
                    <span key={s.sku_id || idx} className="hg-insp-sku-chip">
                      {s.sku_id} · ¥{s.final_price}
                    </span>
                  ))}
                </div>
                {archivedSkus.length > 0 && (
                  <div className="hg-insp-ledger-line">
                    <span className="hg-insp-kv-k">跨场景已归档隔离</span>
                    {archivedSkus.slice(0, 3).map((s, idx) => (
                      <span key={`ar-${s.sku_id || idx}`} className="hg-insp-sku-chip archived">
                        已隔离 {s.sku_id} ({SUB_CAT_ZH[s.category_name] || s.category_name})
                      </span>
                    ))}
                  </div>
                )}
              </div>
            </section>

            {/* 4. 运行时 L3 幻觉守卫 & 遥测 */}
            <section className="hg-insp-telemetry-bar">
              <div className="hg-insp-tel-item">
                <span className="hg-insp-kv-k">L3 幻觉守卫</span>
                <span className={`hg-insp-tel-v ${l3GuardView.cls}`}>
                  {l3GuardView.label}
                </span>
              </div>
              <div className="hg-insp-tel-item">
                <span className="hg-insp-kv-k">前缀缓存对齐</span>
                <span className="hg-insp-tel-v num">
                  {tel ? `${tel.prefix_cache_aligned ? '✓' : '—'} ${tel.static_ratio_pct ?? 0}%` : '等待完成'}
                </span>
              </div>
              <div className="hg-insp-tel-item">
                <span className="hg-insp-kv-k">召回漏斗</span>
                <span className="hg-insp-tel-v num">
                  {tel?.recall_channels
                    ? `池 ${tel.recall_channels.sub_category_pool ?? 0} → 滤 ${tel.recall_channels.hard_filtered ?? 0}`
                    : '直达规则'}
                </span>
              </div>
              <div className="hg-insp-tel-item">
                <span className="hg-insp-kv-k">检索 / 总耗时</span>
                <span className="hg-insp-tel-v num">
                  {tel
                    ? `${Number(tel.rag_retrieve_ms || 0).toFixed(0)}ms / ${Number(tel.total_rtt_ms || 0).toFixed(0)}ms`
                    : '--'}
                </span>
              </div>
            </section>
          </div>
        )}
      </div>
    </aside>
  );
}
