import React from 'react';

export default function KGRagLab({ ragStats, kgStats }) {
  const nodeTypes = Object.entries(kgStats?.node_types || {});
  const relationTypes = Object.entries(kgStats?.relation_types || {});

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '24px' }}>
      <section className="oa-kpi-strip">
        <div className="oa-kpi-card primary-highlight">
          <span className="oa-kpi-label">知识图谱节点 / 三元组边</span>
          <span className="oa-kpi-value">
            {kgStats?.total_nodes || 0} / {kgStats?.total_triples || 0}
          </span>
        </div>
        <div className="oa-kpi-card">
          <span className="oa-kpi-label">图谱商品 SKU / 子类目</span>
          <span className="oa-kpi-value" style={{ color: 'var(--accent)' }}>
            {kgStats?.sku_count || 110} / {kgStats?.sub_category_count || 22}
          </span>
        </div>
        <div className="oa-kpi-card">
          <span className="oa-kpi-label">累计导购检索与精准命中</span>
          <span className="oa-kpi-value" style={{ color: 'var(--green)' }}>
            {ragStats?.summary?.total_rag_queries || 0} ({ragStats?.summary?.exact_hits || 0} 命中)
          </span>
        </div>
        <div className="oa-kpi-card">
          <span className="oa-kpi-label">双路径松弛 / 平均耗时</span>
          <span className="oa-kpi-value">
            {ragStats?.summary?.relaxed_hits || 0} ({ragStats?.summary?.avg_rag_retrieve_ms ? `${ragStats.summary.avg_rag_retrieve_ms}ms` : '0.0ms'})
          </span>
        </div>
      </section>

      <section className="oa-asymmetric-row">
        <div className="oa-panel">
          <div className="oa-panel-header">
            <h2 className="oa-panel-title">领域知识图谱实体节点分布 (HuigouDomainKG)</h2>
            <span className="oa-status-tag blue">场景 {kgStats?.scene_count || 0} · 机理 {kgStats?.mechanism_count || 0}</span>
          </div>
          <div className="oa-list">
            {nodeTypes.length === 0 ? (
              <div className="oa-empty-card">
                <div className="oa-empty-icon">—</div>
                <div className="oa-empty-title">暂无图谱统计快照</div>
              </div>
            ) : (
              nodeTypes.map(([ntype, count]) => (
                <div key={ntype} className="oa-list-row" style={{ gridTemplateColumns: 'minmax(0, 1fr) auto', padding: '14px 18px' }}>
                  <span style={{ fontWeight: 600, fontFamily: 'var(--font-mono)', fontSize: '13px', overflowWrap: 'anywhere' }}>{ntype}</span>
                  <span className="oa-status-tag green">{count} 节点</span>
                </div>
              ))
            )}
          </div>
        </div>

        <div className="oa-panel">
          <div className="oa-panel-header">
            <h2 className="oa-panel-title">图谱因果关系与松弛拓扑边统计</h2>
          </div>
          <div className="oa-list">
            {relationTypes.length === 0 ? (
              <div className="oa-empty-card">
                <div className="oa-empty-icon">—</div>
                <div className="oa-empty-title">暂无关系拓扑数据</div>
              </div>
            ) : (
              relationTypes.map(([rtype, count]) => (
                <div key={rtype} className="oa-list-row" style={{ gridTemplateColumns: 'minmax(0, 1fr) auto', padding: '14px 18px' }}>
                  <span style={{ fontWeight: 600, fontFamily: 'var(--font-mono)', fontSize: '13px', overflowWrap: 'anywhere' }}>{rtype}</span>
                  <span className="oa-status-tag blue">{count} 条有向边</span>
                </div>
              ))
            )}
          </div>
        </div>
      </section>

      <section className="oa-panel">
        <div className="oa-panel-header">
          <h2 className="oa-panel-title">子类目真实检索池分布与松弛统计</h2>
        </div>
        <div className="oa-list">
          {(ragStats?.subcategory_breakdown || []).length === 0 ? (
            <div className="oa-empty-card">
              <div className="oa-empty-icon">—</div>
              <div className="oa-empty-title">暂无品类检索松弛记录</div>
              <div className="oa-empty-desc">当用户在导购对话中提出预算与规格约束冲突时，系统将在此处自动呈现各子品类的精确命中与松弛触发率。</div>
            </div>
          ) : (
            (ragStats?.subcategory_breakdown || []).map((sc) => (
              <div key={sc.sub_category} className="oa-list-row" style={{ gridTemplateColumns: '1.2fr 1fr 1fr 1fr auto' }}>
                <div>
                  <div style={{ fontWeight: 700 }}>{sc.sub_category}</div>
                  <div style={{ fontSize: '12px', color: 'var(--muted)' }}>累计查询: {sc.query_count || 0} 次</div>
                </div>
                <div>
                  <span className="oa-status-tag green">松弛触发 {sc.relaxed_count || 0} 次</span>
                </div>
                <div>
                  <span>平均耗时 {sc.avg_latency_ms || 0} ms</span>
                </div>
                <div style={{ fontWeight: 600, color: 'var(--accent)' }}>
                  松弛率 {sc.query_count > 0 ? Math.round((sc.relaxed_count / sc.query_count) * 100) : 0}%
                </div>
              </div>
            ))
          )}
        </div>
      </section>
    </div>
  );
}
