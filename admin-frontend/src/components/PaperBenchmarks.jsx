import React from 'react';
import { Empty, HelpTip, Meter, number, rate } from './ConsoleUI.jsx';

function Experiment({ title, badge, children }) {
  return (
    <section className="oa-panel paper-card">
      <div className="oa-panel-header">
        <h2 className="oa-panel-title">{title}</h2>
        <span className="oa-status-tag blue">{badge}</span>
      </div>
      {children}
    </section>
  );
}

function Comparison({ label, before, after, count = false }) {
  const max = count ? Math.max(before, after) : 100;
  const format = (value) => count ? number(value) : number(value, 1, '%');
  return (
    <div className="paper-comparison">
      <span>{label}</span>
      <div className="comparison-bars">
        <Meter tone="slate" value={before} max={max} />
        <Meter tone="teal" value={after} max={max} />
      </div>
      <div className="comparison-values">
        <span>{format(before)}</span> → <strong className="green">{format(after)}</strong>
      </div>
    </div>
  );
}

function Retrieval({ data }) {
  const ablation = data?.part_a_hybrid_rag?.ablation;
  const base = ablation?.['BM25-only (Unfiltered Global)'];
  const proposed = ablation?.['Proposed (SubCat + Hard-Filter + BM25 + halfvec + RRF)'];
  const cross = data?.part_b_cross_lingual?.overall;
  const guarded = cross?.contrastive_plus_fact_guard;
  const answered = guarded?.total != null && guarded.refused != null ? guarded.total - guarded.refused : null;
  const coverage = guarded?.total > 0 && answered != null ? answered / guarded.total : null;

  return (
    <Experiment title="实验一 · 硬约束检索与跨语言核验" badge={`斯瓦希里语 ${guarded?.total ?? '—'} 题`}>
      <div className="paper-legend">
        <span>基线</span><span>改进方案</span>
        <HelpTip>检索对比全局 BM25 与硬过滤混合检索。跨语言对比单语词法基线与重排加事实校验。</HelpTip>
      </div>
      <div className="comparison-group">
        <Comparison label="硬约束违约率" before={base?.hard_constraint_violation_rate_pct}
          after={proposed?.hard_constraint_violation_rate_pct} />
        <Comparison label="双路径准确率" before={base?.conflict_path_ab_accuracy_pct}
          after={proposed?.conflict_path_ab_accuracy_pct} />
        <Comparison label="跨语言错报" count before={cross?.monolingual_lexical_baseline?.wrong_quotes}
          after={guarded?.wrong_quotes} />
      </div>
      <div className="paper-strip">
        <span>已答题数 <strong>{answered ?? '—'}</strong></span>
        <span>已答精确率 <strong>{rate(guarded?.precision_on_answered)}</strong></span>
        <span>覆盖率 <strong>{rate(coverage, 2)}</strong></span>
      </div>
    </Experiment>
  );
}

const algorithms = {
  bfs: 'BFS',
  astar_manual: '手工 A*',
  astar_conservative: '保守 A*',
  astar_ga: 'GA 调优 A*',
  mcts_90: 'MCTS · 90',
  mcts_240: 'MCTS · 240',
};

function Search({ data }) {
  const rows = Object.entries(data?.blind_test || {});
  const fault = data?.fault_injection;
  return (
    <Experiment title="实验二 · 多跳图谱搜索与分支门禁" badge={`盲测 ${data?.splits?.test ?? '—'} 题`}>
      <table className="oa-table paper-table">
        <thead><tr><th>搜索方法</th><th>最优率</th><th>平均扩展节点</th><th>耗时 (ms)</th></tr></thead>
        <tbody>
          {rows.map(([name, stats]) => (
            <tr key={name}>
              <th scope="row">{algorithms[name] || name}</th>
              <td className={stats.opt_acc === 1 ? 'green' : ''}>{rate(stats.opt_acc, 2)}</td>
              <td>{number(stats.avg_expanded, 2)}</td>
              <td>{number(stats.avg_latency_ms, 3)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="paper-strip">
        <span>故障注入 · 拦截 <strong>{fault?.with_guard?.guard_pruned ?? '—'}</strong> 次</span>
        <span>有效率 {rate(fault?.without_guard?.valid_acc, 2)} → <strong>{rate(fault?.with_guard?.valid_acc, 2)}</strong></span>
      </div>
    </Experiment>
  );
}

const scenarios = { standard: '标准退货', not_signed: '未签收', fraud: '欺诈风险', marginal: '微超期', damaged: '到货破损' };
const decisions = {
  ELIGIBLE_7D_STANDARD: '标准通过',
  REJECT_NOT_SIGNED: '未签收驳回',
  REJECT_FRAUD_LOCK: '风控拦截',
  SPECIAL_APPROVED: '特批通过',
};

function Arbitration({ data }) {
  const pruning = data?.pruning?.find(row => row.n === 100);
  const conflict = data?.conflict_scan?.find(row => row.conflict_k === 0.9999);
  const rows = Object.entries(data?.arbitration || {});
  return (
    <Experiment title="实验三 · 双轨售后仲裁与 Murphy 修正" badge={`${rows.length} 类售后实测`}>
      <div className="paper-strip">
        <span>支持集剪枝 <HelpTip>压缩率按剪枝前后的规则匹配尝试次数计算。加速比采用两种策略的执行耗时。</HelpTip> N={pruning?.n ?? '—'}</span>
        <span>压缩 <strong>{rate(pruning?.compression_ratio, 2)}</strong></span>
        <span>加速 <strong>{number(pruning?.speedup, 2, 'x')}</strong></span>
      </div>
      <div className="paper-conflict">
        <span>买家责任 · K={number(conflict?.conflict_k, 4)}</span>
        <span>Dempster <b>{number(conflict?.dempster?.buyer, 4)}</b></span>
        <span>Murphy <b className="blue">{number(conflict?.murphy?.buyer, 4)}</b></span>
      </div>
      <table className="oa-table paper-table">
        <thead><tr><th>场景</th><th>仲裁结果</th><th>证明深度</th><th>耗时 (ms)</th></tr></thead>
        <tbody>
          {rows.map(([name, row]) => {
            const code = row.decision?.decision_code;
            return (
              <tr key={name} title={row.decision?.human_summary}>
                <th scope="row">{scenarios[name] || name}</th>
                <td className={row.decision?.is_eligible ? 'green' : 'amber'}>{decisions[code] || code || '—'}</td>
                <td>{row.proof_depth}</td><td>{number(row.latency_ms, 4)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </Experiment>
  );
}

function Fraction({ label, hits, total, detail }) {
  const complete = total > 0 && hits === total;
  return (
    <div className="paper-fraction">
      <span>{label}</span>
      <strong>{hits ?? '—'}/{total ?? '—'}</strong>
      <Meter value={hits} max={total} tone={complete ? 'teal' : 'blue'} />
      {detail && <span>{detail}</span>}
    </div>
  );
}

function Regression({ data }) {
  const single = data?.e2e?.full?.single_turn;
  const multi = data?.e2e?.full?.multi_turn;
  const replay = multi?.strict_replay_audit;
  const guard = data?.runtime_guard;
  const passed = single?.total_queries > 0 && single.total_passed === single.total_queries
    && multi?.total_turns > 0 && multi.passed_turns === multi.total_turns;
  return (
    <Experiment title="实验四 · 端到端回归与 L3 对抗边界" badge={passed ? '回归断言全过' : '回归断言'}>
      <div className="paper-strip">
        <span>单轮 <strong>{single?.total_passed ?? '—'}/{single?.total_queries ?? '—'}</strong> · {number(single?.overall_mean_latency_ms, null, ' ms')}</span>
        <span>多轮 <strong>{multi?.passed_turns ?? '—'}/{multi?.total_turns ?? '—'}</strong> · {number(multi?.mean_turn_latency_ms, null, ' ms')}</span>
      </div>
      <h3>严格重放 <HelpTip>逐项核对多轮会话的约束状态、双路径选择和首推 SKU。</HelpTip></h3>
      <div className="paper-replay">
        <Fraction label="约束" hits={replay?.constraint_status_matched} total={replay?.constraint_status_checked} />
        <Fraction label="双路径" hits={replay?.path_ab_matched} total={replay?.path_ab_checked} />
        <Fraction label="首推" hits={replay?.top_sku_matched} total={replay?.top_sku_checked} />
      </div>
      <div className="paper-guard">
        <h3>L3 对抗测试 · {guard?.samples?.length ?? '—'} 样本 <HelpTip>检出率以风险样本为分母，自愈率以已检出的风险样本为分母。误报率基于对照组。</HelpTip></h3>
        <span>误报 <strong>{rate(guard?.false_positive_rate)}</strong></span>
      </div>
      <Fraction label="检出" hits={guard?.detected} total={guard?.risk_count} detail={rate(guard?.detection_rate)} />
      <Fraction label="自愈" hits={guard?.healed_count} total={guard?.detected} detail={rate(guard?.healing_success_rate, 2)} />
    </Experiment>
  );
}

export default function PaperBenchmarks({ report }) {
  if (!report || !Object.keys(report).length) return <Empty>暂无论文基准数据</Empty>;
  return (
    <div className="paper-matrix">
      <Retrieval data={report.exp1_retrieval_and_cross_lingual} />
      <Search data={report.exp2_kg_multihop_and_ga} />
      <Arbitration data={report.exp3_neuro_symbolic_aftersales} />
      <Regression data={report.exp4_runtime_hallucination_and_e2e} />
    </div>
  );
}
