import React from 'react';
import { Empty, HelpTip, Icon, Meter, number, rate } from './ConsoleUI.jsx';

const constraints = { relaxed: '双路径松弛', satisfied: '硬约束满足', none: '无商品约束' };
const subCategories = {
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
  mechanical_keyboard: '机械键盘',
};
const decisionSources = {
  jev_cache: 'Jev 缓存路由',
  jev_live: 'Jev 实时路由',
  local_rule_fallback: '本地规则路由',
  local_rules: '本地规则路由',
};
const formatSubCategory = (key) => (key && key !== 'none' ? subCategories[key] || key : '');
const formatSource = (key) => (key ? decisionSources[key] || key : '');
const tabs = {
  waterfall: '全链路瀑布流',
  rag_funnel: '约束与松弛归因',
  reasoning_audit: '双轨推理与白盒审计',
  prompt_cache: 'Prefix Cache 对齐',
  cards_json: 'UI Cards 原文',
  json_replay: '沙箱重放结果',
};

function Constraint({ trace }) {
  const status = trace.constraint_status;
  const tone = trace.handoff_triggered ? 'red' : status === 'relaxed' ? 'amber' : status === 'satisfied' ? 'green' : '';
  return (
    <span className={`oa-status-tag ${tone}`} title={status}>
      {trace.handoff_triggered ? '转人工' : constraints[status] || status || '—'}
    </span>
  );
}

function Waterfall({ trace, intent }) {
  const stages = [
    {
      name: 'ContentGuard · 内容预检', tone: 'teal',
      detail: trace.handoff_triggered ? '已触发转人工' : '敏感词与注入预检',
    },
    {
      name: 'Jev · 意图路由与约束抽取', tone: 'indigo',
      detail: [intent, trace.jev_confidence != null && `置信度 ${trace.jev_confidence}`, formatSource(trace.decision_source)].filter(Boolean).join(' · '),
    },
    {
      name: 'RAG · 过滤与混合检索', tone: 'blue', time: trace.rag_retrieve_ms,
      detail: [formatSubCategory(trace.sub_category), constraints[trace.constraint_status] || trace.constraint_status].filter(Boolean).join(' · '),
    },
    {
      name: 'StrategyInjector · 流式响应', tone: 'amber', time: trace.ttft_ms,
      detail: '请求发出至首个 Token', prefix: 'TTFT ',
    },
  ];

  return (
    <div className="waterfall-panel">
      <div className="oa-between">
        <h3>请求耗时 <HelpTip>横条按往返总耗时缩放。首个 Token 延迟包含前置步骤，各项不可相加。</HelpTip></h3>
        <span>总耗时 <strong className="blue">{number(trace.total_rtt_ms, null, ' ms')}</strong></span>
      </div>
      <ol className="waterfall-stages">
        {stages.map((stage, index) => (
          <li className="waterfall-stage-item" key={stage.name}>
            <span className={`stage-index ${stage.tone}`}>{index + 1}</span>
            <div className="stage-summary">
              <strong>{stage.name}</strong>
              <span className="oa-caption">{stage.detail || '—'}</span>
            </div>
            {stage.time != null && trace.total_rtt_ms > 0
              ? <Meter value={stage.time} max={trace.total_rtt_ms} tone={stage.tone} />
              : <span className="stage-unmeasured" aria-hidden="true" />}
            <span className="stage-time">
              {stage.time == null ? '未单独计时' : `${stage.prefix || ''}${number(stage.time, null, ' ms')}`}
            </span>
          </li>
        ))}
      </ol>
      <div className="oa-between">
        <h3>回答摘录</h3>
        {trace.total_tokens != null && <span className="oa-caption">{trace.total_tokens} Tokens</span>}
      </div>
      <div className="trace-answer" tabIndex={0}>{trace.ai_response || '无回答正文'}</div>
    </div>
  );
}

function RagFunnel({ trace }) {
  const kg = trace.ui_cards?.kg_reasoning_card;
  const skus = trace.top_skus || [];
  return (
    <>
      <div className="oa-between"><h3>目标子类目 · {trace.sub_category || '通用'}</h3><Constraint trace={trace} /></div>
      {trace.constraint_status === 'relaxed' && (
        <div className="trace-block">
          <h3>双路径松弛</h3>
          <div>路径 A · 保留规格，在同子类目中调整预算。</div>
          <div>路径 B · 保留预算，选择规格最接近的商品。</div>
        </div>
      )}
      {kg && (
        <div className="trace-block">
          <h3>知识图谱因果路径 · {kg.triple_paths?.length ?? 0} 条</h3>
          {(kg.mechanisms || []).map((m, i) => <div key={i}>{m.label || String(m)}</div>)}
          {(kg.triple_paths || []).map((path, i) => <code key={i}>{typeof path === 'string' ? path : JSON.stringify(path)}</code>)}
        </div>
      )}
      <div className="trace-block">
        <h3>推荐 SKU</h3>
        <div className="oa-inline">
          {skus.length ? skus.map((sku, i) => <code className="oa-status-tag blue" key={i}>{sku.sku_id || String(sku)}</code>) : '本轮无商品推荐'}
        </div>
      </div>
    </>
  );
}

function PrefixCache({ trace, runtime }) {
  const fingerprint = trace.static_prefix_md5;
  const current = runtime?.static_prefix_md5;
  const aligned = fingerprint && current && fingerprint === current;
  return (
    <>
      <div className="oa-between">
        <h3>静态前缀指纹 <HelpTip>比较本轮请求与运行时的静态前缀 MD5。</HelpTip></h3>
        {fingerprint && current && (
          <span className={`oa-status-tag ${aligned ? 'green' : 'amber'}`}>{aligned ? '指纹一致' : '指纹不同'}</span>
        )}
      </div>
      <div className="trace-block">
        <div>本轮请求　<code>{fingerprint || '—'}</code></div>
        <div>运行状态　<code>{current || '—'}</code></div>
      </div>
      <div className="trace-block">
        <h3>Token 分布</h3>
        <div className="oa-between"><span>静态前缀</span><strong>{trace.static_prefix_tokens ?? '—'}</strong></div>
        <div className="oa-between"><span>动态后缀</span><strong>{trace.dynamic_suffix_tokens ?? '—'}</strong></div>
        <div className="oa-between"><span>总消耗</span><strong>{trace.total_tokens ?? '—'}</strong></div>
      </div>
    </>
  );
}

function ArbitrationAudit({ cards }) {
  const arb = cards?.arbitration_card || cards?.aftersales_card?.arbitration;
  if (!arb) return <Empty>本次请求未触发售后仲裁</Empty>;
  const proof = arb.proof_tree;
  const metrics = proof?.metrics;
  const resp = arb.responsibility_distribution;
  const fuzzy = arb.fuzzy_metrics;
  return (
    <>
      <div className="trace-block">
        <div className="oa-between">
          <h3 className={arb.is_eligible ? 'green' : 'amber'}>{arb.decision_code}</h3>
          <code>{arb.reasoning_mode}</code>
        </div>
        {arb.human_summary}
      </div>
      <div className="trace-block">
        <div className="oa-between">
          <h3>确定性推导证明树</h3>
          {metrics && <span className="oa-caption">
            共 {metrics.total_rules} 条规则 · 剪枝 {metrics.pruned_rules} 条 · {number(metrics.execution_time_us, 1, ' μs')}
          </span>}
        </div>
        {!proof?.steps?.length && <span>未记录推导步骤</span>}
        {proof?.steps?.map(step => (
          <div className="proof-step" key={step.step}>
            <strong>{step.step} · {step.rule_name} <code>{step.rule_id}</code></strong>
            <div><code>{step.conditions?.join(' ∧ ')} → {step.fact} = {String(step.value)}</code></div>
            <span>{step.explanation}</span>
          </div>
        ))}
      </div>
      {resp && Object.keys(resp).length > 0 && (
        <div className="trace-block">
          <div className="oa-between">
            <h3>D-S 多源融合 · Murphy 修正</h3>
            <span>冲突因子 K = {number(arb.ds_conflict_k, 4)} {arb.resolved_zadeh_paradox && '· 已化解 Zadeh 悖论'}</span>
          </div>
          <div className="oa-between">
            <span>商家责任 {rate(resp.seller_fault)}</span>
            <span>物流责任 {rate(resp.logistics_fault)}</span>
            <span>买家责任 {rate(resp.buyer_fault)}</span>
          </div>
        </div>
      )}
      {fuzzy && (
        <div className="trace-block">
          <h3>Mamdani 模糊推理</h3>
          <div>特批置信度 {rate(fuzzy.approval_confidence)} · 补偿 {number(fuzzy.compensation ?? arb.compensation_amount, 2, ' 元')}</div>
          {fuzzy.summary}
        </div>
      )}
    </>
  );
}

export default function ConversationsPanel({
  intentFilter, setIntentFilter, statusFilter, setStatusFilter, searchKeyword, setSearchKeyword,
  filteredTraces, activeTrace, setSelectedTraceId, replayLoading, handleReplayQuery, inspectorSubTab,
  setInspectorSubTab, INTENT_LABELS, runtimeStatus, replayOutput,
}) {
  const hasFilter = Boolean(intentFilter || statusFilter || searchKeyword);
  const hasReplay = replayOutput && replayOutput.query === activeTrace?.user_query;
  const tab = !hasReplay && inspectorSubTab === 'json_replay' ? 'waterfall' : inspectorSubTab;
  const intent = trace => INTENT_LABELS[trace.primary_intent] || trace.primary_intent || '—';

  return (
    <div className="oa-trace-layout">
      <section className="oa-panel trace-master-column">
        <div className="oa-panel-header">
          <h2 className="oa-panel-title">最近请求</h2>
          <span className="oa-caption">{filteredTraces.length} 条</span>
        </div>
        <div className="trace-filters">
          <input type="search" className="oa-input" placeholder="搜索提问、IP 或城市" aria-label="搜索请求"
            value={searchKeyword} onChange={e => setSearchKeyword(e.target.value)} />
          <select className="oa-select" value={intentFilter} aria-label="业务意图" onChange={e => setIntentFilter(e.target.value)}>
            <option value="">全部业务意图</option>
            {Object.entries(INTENT_LABELS).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
          </select>
          <select className="oa-select" value={statusFilter} aria-label="约束状态" onChange={e => setStatusFilter(e.target.value)}>
            <option value="">全部约束状态</option>
            {Object.entries(constraints).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
          </select>
        </div>
        <div className="trace-list">
          {!filteredTraces.length && (
            <Empty>
              {hasFilter ? '没有匹配的请求' : '暂无会话记录'}
              {hasFilter && <button type="button" className="oa-btn" onClick={() => {
                setIntentFilter('');
                setStatusFilter('');
                setSearchKeyword('');
              }}>重置筛选</button>}
            </Empty>
          )}
          {filteredTraces.map(item => (
            <button type="button" key={item.message_id} className="trace-item"
              aria-pressed={activeTrace?.message_id === item.message_id} onClick={() => setSelectedTraceId(item.message_id)}>
              <span className="trace-meta">
                <time>{item.created_at?.slice(11, 19)}</time>
                <span className="oa-ellipsis">{intent(item)}</span>
                <Constraint trace={item} />
              </span>
              <strong className="oa-ellipsis" title={item.user_query}>{item.user_query}</strong>
              <span className="trace-meta oa-caption">
                <span className="oa-ellipsis">{[item.client_ip, item.ip_region].filter(Boolean).join(' · ')}</span>
                <span>{number(item.total_rtt_ms, null, ' ms')}</span>
              </span>
            </button>
          ))}
        </div>
      </section>

      <section className="oa-panel trace-inspector">
        {!activeTrace ? <Empty>选择请求后查看链路详情</Empty> : (
          <>
            <div className="oa-panel-header inspector-header">
              <div>
                <h2 className="oa-panel-title oa-ellipsis" title={activeTrace.message_id}>
                  Trace 详情 <code>{activeTrace.message_id}</code>
                </h2>
                <div className="oa-caption oa-ellipsis">
                  {[activeTrace.created_at?.slice(0, 19).replace('T', ' '), activeTrace.client_ip, activeTrace.ip_region].filter(Boolean).join(' · ')}
                </div>
              </div>
              <button type="button" className="oa-btn" onClick={() => handleReplayQuery(activeTrace.user_query)}
                disabled={replayLoading || !activeTrace.user_query}>
                <Icon name="play" size={13} />{replayLoading ? '重放中…' : '沙箱重放'}
              </button>
            </div>
            <div className="trace-query">{activeTrace.user_query}</div>
            <div className="oa-subtabs inspector-subtabs">
              {Object.entries(tabs).map(([key, label]) => key === 'json_replay' && !hasReplay ? null : (
                <button key={key} type="button" className="oa-subtab-btn" aria-pressed={tab === key}
                  onClick={() => setInspectorSubTab(key)}>{label}</button>
              ))}
            </div>
            <div className="inspector-body" key={`${activeTrace.message_id}-${tab}`}>
              {tab === 'waterfall' && <Waterfall trace={activeTrace} intent={intent(activeTrace)} />}
              {tab === 'rag_funnel' && <RagFunnel trace={activeTrace} />}
              {tab === 'reasoning_audit' && <ArbitrationAudit cards={activeTrace.ui_cards} />}
              {tab === 'prompt_cache' && <PrefixCache trace={activeTrace} runtime={runtimeStatus} />}
              {tab === 'cards_json' && <pre className="oa-snippet">{JSON.stringify(activeTrace.ui_cards || {}, null, 2)}</pre>}
              {tab === 'json_replay' && <pre className="oa-snippet">{replayOutput.text}</pre>}
            </div>
          </>
        )}
      </section>
    </div>
  );
}
