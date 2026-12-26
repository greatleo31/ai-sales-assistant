import React, { useState } from 'react';
import { Empty, Kpi, Meter, number, rate } from './ConsoleUI.jsx';

const focusRelations = {
  RELAXES_TO: 'blue',
  HAS_NUMERIC_SPEC: 'teal',
  HAS_SOFT_FEATURE: 'indigo',
  MISSING_SPEC: 'amber',
};

function Distribution({ title, data, relations = false }) {
  const [limit, setLimit] = useState(8);
  const [expanded, setExpanded] = useState(false);
  const entries = Object.entries(data || {}).sort((a, b) => b[1] - a[1]);
  const maximum = entries[0]?.[1];
  const visible = expanded ? entries : entries.slice(0, limit);
  // 低频关键边单列标注，保留榜单原始排序。
  const extra = relations && !expanded
    ? entries.slice(limit).filter(([name]) => focusRelations[name])
    : [];

  return (
    <section className="oa-panel kg-distribution">
      <div className="oa-panel-header">
        <h2 className="oa-panel-title">{title} <span className="oa-caption">{entries.length} 类</span></h2>
        {entries.length > 8 && (
          <div className="oa-inline">
            {!expanded && (
              <select className="oa-select" aria-label={`${title}显示数量`}
                value={limit} onChange={e => setLimit(Number(e.target.value))}>
                <option value="8">Top 8</option>
                <option value="10">Top 10</option>
              </select>
            )}
            <button type="button" className="oa-btn" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
              {expanded ? '收起' : '展开全部'}
            </button>
          </div>
        )}
      </div>
      {!entries.length && <Empty>暂无分布数据</Empty>}
      {[...visible, ...extra].map(([name, count], index) => {
        const focus = relations && focusRelations[name];
        const tone = focus || (relations ? 'slate' : ['blue', 'teal', 'indigo'][index % 3]);
        const pinned = index >= visible.length;
        return (
          <div className={`kg-bar-row ${pinned ? 'pinned' : ''}`} key={name}>
            <code className={`oa-ellipsis ${focus || ''}`} title={name}>{name}</code>
            <Meter value={count} max={maximum} tone={tone} />
            <strong>{count}</strong>
            <span className="oa-caption">{pinned ? '关注' : `#${index + 1}`}</span>
          </div>
        );
      })}
    </section>
  );
}

export default function KGRagLab({ ragStats, kgStats }) {
  const rag = ragStats?.summary || {};
  const rows = ragStats?.subcategory_breakdown || [];
  return (
    <>
      <section className="oa-kpi-strip" aria-label="图谱与检索概览">
        <Kpi label="图谱节点 / 三元组边" tone="blue">{kgStats?.total_nodes ?? '—'} / {kgStats?.total_triples ?? '—'}</Kpi>
        <Kpi label="商品 SKU / 子类目">{kgStats?.sku_count ?? '—'} / {kgStats?.sub_category_count ?? '—'}</Kpi>
        <Kpi label="场景 / 机理">{kgStats?.scene_count ?? '—'} / {kgStats?.mechanism_count ?? '—'}</Kpi>
        <Kpi label="导购命中 / 双路径松弛" tip="硬约束无精确匹配时，分别尝试保留规格或保留预算。">
          {rag.exact_hits ?? '—'} / {rag.relaxed_hits ?? '—'}
        </Kpi>
      </section>
      <div className="kg-charts">
        <Distribution title="实体节点分布" data={kgStats?.node_types} />
        <Distribution title="因果与松弛拓扑边" data={kgStats?.relation_types} relations />
      </div>
      <section className="oa-panel">
        <div className="oa-panel-header">
          <h2 className="oa-panel-title">子类目检索与松弛分布</h2>
          <span className="oa-caption">累计查询 {rag.total_rag_queries ?? '—'} 次 · 平均耗时 {number(rag.avg_rag_retrieve_ms, null, ' ms')}</span>
        </div>
        {!rows.length ? <Empty>暂无子类目检索记录</Empty> : (
          <div className="oa-scroll kg-table-wrap">
            <table className="oa-table kg-table">
              <thead><tr><th>子类目</th><th>查询次数</th><th>松弛次数</th><th>平均耗时</th><th>松弛率</th></tr></thead>
              <tbody>
                {rows.map((row) => {
                  const ratio = row.query_count > 0 && row.relaxed_count != null ? row.relaxed_count / row.query_count : null;
                  return (
                    <tr key={row.sub_category}>
                      <th scope="row">{row.sub_category}</th>
                      <td>{row.query_count}</td>
                      <td>{row.relaxed_count}</td>
                      <td>{number(row.avg_latency_ms, null, ' ms')}</td>
                      <td><div className="kg-ratio"><Meter value={ratio} max={1} />{rate(ratio)}</div></td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}
