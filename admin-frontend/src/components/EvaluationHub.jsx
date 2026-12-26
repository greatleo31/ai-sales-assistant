import React from 'react';
import { Empty, Icon, Kpi, Meter, number } from './ConsoleUI.jsx';
import PaperBenchmarks from './PaperBenchmarks.jsx';

const groups = {
  conflict_relaxation: '冲突松弛',
  multimodal_exact_search: '精准搜索',
  order_query: '订单物流',
  aftersales_verify: '售后价保',
  safety_and_escalation: '安全护栏',
};

const stageNames = {
  L1_CTX: '语境防漂移', L2_OOSR: '超纲护栏', L3_OOC: '能力边界',
  L4_TCC: '工具调用隔离', L5_CNT: '诉求召回', L6_RED: '语义反向闭包',
};

function SnapshotTable({ title, data, columns }) {
  const entries = Object.entries(data || {});
  return (
    <section className="oa-panel">
      <div className="oa-panel-header"><h2 className="oa-panel-title">{title}</h2></div>
      {entries.length ? (
        <div className="oa-scroll">
          <table className="oa-table">
            <thead><tr><th>方案</th>{columns.map(([label]) => <th key={label}>{label}</th>)}</tr></thead>
            <tbody>
              {entries.map(([name, row]) => (
                <tr key={name}>
                  <th scope="row">{name}</th>
                  {columns.map(([label, key, unit, digits]) => <td key={key}>{number(row[key], digits, unit)}</td>)}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : <Empty>暂无此项快照</Empty>}
    </section>
  );
}

function HistoricalBaseline({ summary, evalCases }) {
  if (!summary) return <Empty>暂无历史基线快照</Empty>;
  const single = summary.single_turn_50queries;
  const multi = summary.multi_turn_sessions;
  const stages = Object.entries(single?.cnt_funnel_summary?.stage_pass_rates || {});
  const prefix = summary.experiment_2_prefix_alignment_ab;
  return (
    <>
      <section className="oa-kpi-strip">
        <Kpi label="基准用例" tone="blue">{evalCases?.summary?.total_cases ?? evalCases?.total}</Kpi>
        <Kpi label="单轮 / 多轮断言通过率">
          {number(single?.overall_pass_rate_pct, null, '%')} / {number(multi?.turn_pass_rate_pct, null, '%')}
        </Kpi>
        <Kpi label="前缀缓存恒定率" tip="对比连续会话的静态前缀 MD5 是否一致。">
          {number(prefix?.['Boundary-Split (Proposed)']?.md5_stability_rate_pct, null, '%')}
        </Kpi>
        <Kpi label="多轮推理 P95 时延">{number(multi?.p95_turn_latency_ms, null, ' ms')}</Kpi>
      </section>
      <SnapshotTable title="多模态检索与硬约束隔离" data={summary.experiment_1_retrieval_ab} columns={[
        ['Hit@1', 'exact_hit@1_pct', '%'], ['Hit@3', 'exact_hit@3_pct', '%'], ['MRR', 'exact_mrr', '', 4],
        ['约束违规率', 'hard_constraint_violation_rate_pct', '%'], ['松弛准确率', 'conflict_path_ab_accuracy_pct', '%'],
        ['平均耗时', 'mean_latency_ms', ' ms'],
      ]} />
      <SnapshotTable title="前缀缓存对齐" data={prefix} columns={[
        ['MD5 恒定率', 'md5_stability_rate_pct', '%'], ['指纹数', 'unique_md5_count'],
        ['静态占比', 'avg_static_token_ratio_pct', '%'], ['缓存 Token', 'ten_turn_kv_cached_tokens'],
        ['费用节省', 'ten_turn_effective_billed_savings_pct', '%'],
      ]} />
      <SnapshotTable title="System 1 认知决策门控" data={summary.experiment_3_decision_gating_ab} columns={[
        ['意图准确率', 'intent_accuracy_50q_pct', '%'], ['口语多信号准确率', 'colloquial_stress_accuracy_pct', '%'],
        ['平均耗时', 'mean_latency_ms', ' ms'],
      ]} />
      <SnapshotTable title="Prompt 防幻觉消融" data={summary.experiment_4_prompt_modular_ab} columns={[
        ['违禁泄露', 'forbidden_claims_leak_rate_pct', '%'], ['越界承诺', 'out_of_capability_promise_rate_pct', '%'],
        ['L3 通过率', 'l3_semantic_grounding_pass_rate_pct', '%'],
      ]} />
      <SnapshotTable title="混沌容灾与 Fail-Closed" data={summary.experiment_5_chaos_fault_tolerance_ab} columns={[
        ['可用性', 'system_availability_pct', '%'], ['零幻觉率', 'zero_hallucination_rate_under_chaos_pct', '%'],
        ['恢复耗时', 'mean_recovery_latency_ms', ' ms'],
      ]} />
      <section className="oa-panel">
        <div className="oa-panel-header">
          <h2 className="oa-panel-title">CNT 六层漏斗</h2>
          <span>{multi?.total_sessions ?? '—'} 组多轮会话 · 通过 {multi?.passed_turns ?? '—'}/{multi?.total_turns ?? '—'} 轮</span>
        </div>
        {stages.map(([id, result]) => (
          <div key={id} className="oa-between"><span>{id} · {stageNames[id]}</span><strong>{result}</strong></div>
        ))}
      </section>
    </>
  );
}

function ReviewPool({ type, items, onAdopt }) {
  const feedback = type === 'feedback';
  return (
    <section className="oa-panel">
      <div className="oa-panel-header">
        <h2 className="oa-panel-title">{feedback ? 'C 端点踩反馈' : '未办结转人工工单'}</h2>
        <span className="oa-caption">{items.length} 条</span>
      </div>
      {!items.length && <Empty>暂无待复核记录</Empty>}
      {items.map(item => {
        const key = feedback ? item.feedback_id : item.ticket_id;
        return (
          <div key={key} className="oa-list-row review-row">
            <div><code>{key}</code><div className="oa-caption">{feedback ? item.created_at?.slice(0, 19).replace('T', ' ') : item.priority}</div></div>
            <span>{item.user_query}</span>
            <div className="review-text">{feedback ? item.ai_response || item.assistant_response : item.trigger_reason}</div>
            <button type="button" className="oa-btn" onClick={() => onAdopt(type, item)}>收录为基准用例</button>
          </div>
        );
      })}
    </section>
  );
}

const phases = {
  running_single_turn_50queries: '单轮断言',
  running_multiturn_sessions: '多轮会话',
  running_ab_ablations: 'A/B 消融',
};

export default function EvaluationHub({
  paperBenchmarks, loading, evalSummary, evalCases, evalCasesLoading, evalMode, setEvalMode,
  evalGroupFilter, setEvalGroupFilter, triggerEvalRun, evalRunning, evalTask, evalSubTab, setEvalSubTab,
  feedbacks, handoffs, evalCaseType, setEvalCaseType, evalStatusFilter, setEvalStatusFilter,
  evalKeyword, setEvalKeyword, openEvalDrawer, handleReplayQuery, replayLoading, replayOutput,
  fetchEvalCases, openAdoptModal,
}) {
  const pending = (handoffs?.items || []).filter(t => t.status !== 'resolved');
  const dislikes = (feedbacks?.items || []).filter(f => f.rating === 'dislike');
  const tabs = {
    paper_benchmarks: '论文四维离线基准',
    overview_ab: '历史基线快照',
    workbench: '基准题库工作台',
    feedback_pool: '线上反馈待复核池',
  };
  const counts = { workbench: evalCases?.total, feedback_pool: pending.length + dislikes.length };
  const page = evalCases?.page || 1;
  const pages = evalCases?.total_pages || 1;
  const taskLabel = evalTask?.status === 'completed' ? '评测完成' : evalTask?.status === 'failed'
    ? '评测失败' : phases[evalTask?.current_scenario] || evalTask?.current_scenario || '启动中';

  return (
    <>
      <section className="oa-panel oa-eval-runner-bar" aria-label="自动化评测">
        <div className="oa-mode-toggle">
          {Object.entries({ sandbox: '快速沙箱回归', e2e_llm: '端到端模型实测' }).map(([mode, label]) => (
            <button type="button" key={mode} className="oa-mode-btn" disabled={evalRunning}
              aria-pressed={evalMode === mode} onClick={() => setEvalMode(mode)}>{label}</button>
          ))}
        </div>
        <select className="oa-select" value={evalGroupFilter} aria-label="场景组" disabled={evalRunning}
          onChange={(e) => setEvalGroupFilter(e.target.value)}>
          <option value="all">全部场景组</option>
          {Object.entries(groups).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
        </select>
        {(evalRunning || evalTask) && (
          <div className="oa-inline eval-task" role="status">
            <span>{taskLabel}</span><Meter value={evalTask?.progress_pct} />{number(evalTask?.progress_pct, null, '%')}
          </div>
        )}
        <button type="button" className="oa-btn primary" onClick={triggerEvalRun} disabled={evalRunning}>
          <Icon name="play" size={13} />{evalRunning ? '评测执行中…' : '发起全量自动化评测'}
        </button>
      </section>
      <div className="oa-subtabs">
        {Object.entries(tabs).map(([key, label]) => (
          <button key={key} type="button" className="oa-subtab-btn" aria-pressed={evalSubTab === key}
            onClick={() => setEvalSubTab(key)}>{label}{counts[key] != null && <small>{counts[key]}</small>}</button>
        ))}
        {evalSubTab === 'paper_benchmarks' && paperBenchmarks?.timestamp && (
          <time className="oa-caption" dateTime={paperBenchmarks.timestamp} title={paperBenchmarks.timestamp}>
            离线报告 · {paperBenchmarks.timestamp.slice(0, 10)}
          </time>
        )}
      </div>

      {evalSubTab === 'paper_benchmarks' && (paperBenchmarks
        ? <PaperBenchmarks report={paperBenchmarks} />
        : <section className="oa-panel"><Empty>
            {loading ? '正在读取论文离线基准…' : '暂未取得论文报告'}
            {!loading && <button type="button" className="oa-btn" onClick={() => setEvalSubTab('overview_ab')}>查看历史基线快照</button>}
          </Empty></section>
      )}
      {evalSubTab === 'overview_ab' && <HistoricalBaseline summary={evalSummary} evalCases={evalCases} />}
      {evalSubTab === 'feedback_pool' && (
        <>
          <ReviewPool type="feedback" items={dislikes} onAdopt={openAdoptModal} />
          <ReviewPool type="handoff" items={pending} onAdopt={openAdoptModal} />
        </>
      )}
      {evalSubTab === 'workbench' && (
        <section className="oa-panel">
          <div className="oa-panel-header">
            <div className="oa-mode-toggle">
              {[
                ['all', '全部', evalCases?.summary?.total_cases],
                ['single_turn', '单轮基准', evalCases?.summary?.single_turn_count],
                ['multi_turn', '多轮会话', evalCases?.summary?.multi_turn_count],
              ].map(([key, label, count]) => (
                <button type="button" key={key} className="oa-mode-btn" aria-pressed={evalCaseType === key}
                  onClick={() => setEvalCaseType(key)}>{label} {count}</button>
              ))}
            </div>
            <div className="oa-inline">
              <select className="oa-select" aria-label="复核状态" value={evalStatusFilter} onChange={e => setEvalStatusFilter(e.target.value)}>
                <option value="all">全部复核状态</option>
                <option value="verified">已确认</option>
                <option value="pending_review">待复核</option>
              </select>
              <input type="search" className="oa-input" aria-label="检索用例" placeholder="用例编号或用户提问"
                value={evalKeyword} onChange={e => setEvalKeyword(e.target.value)} />
            </div>
          </div>
          {replayOutput && (
            <details open className="eval-replay">
              <summary>沙箱重放结果 · {replayOutput.query}</summary>
              <pre className="oa-snippet">{replayOutput.text}</pre>
            </details>
          )}
          <div className="oa-scroll eval-cases" aria-busy={evalCasesLoading}>
            <table className="oa-table">
              <thead><tr><th>用例编号</th><th>场景组</th><th>提问</th><th>复核状态</th><th>上次耗时</th><th>操作</th></tr></thead>
              <tbody>
                {(evalCases?.items || []).map(c => (
                  <tr key={c.case_id}>
                    <th scope="row">{c.case_id}</th>
                    <td title={c.scenario_group}>{groups[c.scenario_group] || c.scenario_group}</td>
                    <td><div className="oa-ellipsis" title={c.query_text}>{c.query_text}</div></td>
                    <td><span className={`oa-status-tag ${c.audit_status === 'verified' ? 'green' : 'amber'}`}>
                      {c.audit_status === 'verified' ? '已确认' : '待复核'}
                    </span></td>
                    <td>{number(c.last_run_latency_ms, null, ' ms')}</td>
                    <td><div className="oa-inline">
                      <button type="button" className="oa-btn" onClick={() => openEvalDrawer(c)}>质检抽屉</button>
                      <button type="button" className="oa-btn" disabled={replayLoading}
                        onClick={() => handleReplayQuery(c.query_text)}>沙箱重放</button>
                    </div></td>
                  </tr>
                ))}
              </tbody>
            </table>
            {!evalCases?.items?.length && <Empty>{evalCasesLoading ? '正在读取题库…' : '未找到匹配的评测用例'}</Empty>}
          </div>
          <div className="oa-inline eval-pagination">
            <span>第 {page} / {pages} 页 · 共 {evalCases?.total ?? '—'} 条</span>
            <button type="button" className="oa-btn" disabled={page <= 1 || evalCasesLoading} onClick={() => fetchEvalCases(page - 1)}>上一页</button>
            <button type="button" className="oa-btn" disabled={page >= pages || evalCasesLoading} onClick={() => fetchEvalCases(page + 1)}>下一页</button>
          </div>
        </section>
      )}
    </>
  );
}
