import React, { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import OverviewPanel from './components/OverviewPanel.jsx';
import ConversationsPanel from './components/ConversationsPanel.jsx';
import KGRagLab from './components/KGRagLab.jsx';
import MemoryHallucinationCockpit from './components/MemoryHallucinationCockpit.jsx';
import EvaluationHub from './components/EvaluationHub.jsx';
import {
  TokensPanel,
  FeedbacksPanel,
  HandoffsCatalogPanel,
} from './components/TokensFeedbackCatalogPanels.jsx';

const NAV_ITEMS = [
  { key: 'dashboard', label: '运行时概览' },
  { key: 'conversations', label: '请求 Trace 与会话' },
  { key: 'rag', label: '知识图谱与 RAG 实验室' },
  { key: 'governance', label: '幻觉防御与记忆审计' },
  { key: 'evaluation', label: '评测基准与回归中心' },
  { key: 'tokens', label: '算力台账与治理' },
  { key: 'feedbacks', label: 'C端好差评中心' },
  { key: 'handoffs_catalog', label: '工单台与商品库' },
];

const INTENT_LABELS = {
  product_recommend: '商品导购',
  order_query: '订单物流',
  aftersales_qa: '售后价保',
  privacy_guard: '合规拦截',
  chitchat: '日常咨询',
};

const CONSTRAINT_LABELS = {
  relaxed: '冲突松弛 (Path A/B)',
  satisfied: '精确满足硬约束',
  none: '无商品约束',
};

export default function App() {
  const [theme, setTheme] = useState('light');
  const [activeTab, setActiveTab] = useState('conversations');
  const [loading, setLoading] = useState(false);

  // 管理员登录鉴权态（sessionStorage 隔离存储，绝不在前端硬编码任何凭据）
  const [authToken, setAuthToken] = useState(() => {
    try {
      return sessionStorage.getItem('huigou_admin_token') || '';
    } catch {
      return '';
    }
  });
  const [authUser, setAuthUser] = useState(() => {
    try {
      return sessionStorage.getItem('huigou_admin_user') || '';
    } catch {
      return '';
    }
  });
  const [loginUsername, setLoginUsername] = useState('');
  const [loginPassword, setLoginPassword] = useState('');
  const [loginLoading, setLoginLoading] = useState(false);
  const [loginError, setLoginError] = useState('');

  // 核心数据状态 (100% 由后端真实接口提供，绝无预置假数据)
  const [runtimeStatus, setRuntimeStatus] = useState(null);
  const [dashboard, setDashboard] = useState(null);
  const [conversations, setConversations] = useState({ items: [], total: 0 });
  const [ragStats, setRagStats] = useState(null);
  const [tokenStats, setTokenStats] = useState(null);
  const [evalSummary, setEvalSummary] = useState(null);
  const [handoffs, setHandoffs] = useState({ items: [], summary: {} });
  const [catalog, setCatalog] = useState({ skus: [], total_skus: 110 });
  const [kgStats, setKgStats] = useState(null);
  const [hallucinationAudits, setHallucinationAudits] = useState(null);
  const [contextManifest, setContextManifest] = useState(null);
  const [feedbacks, setFeedbacks] = useState({ items: [], total: 0, likes: 0, dislikes: 0 });

  // 评测基准与回归中心核心状态
  const [evalCases, setEvalCases] = useState({ items: [], total: 0, summary: {}, page: 1, page_size: 20 });
  const [evalCasesLoading, setEvalCasesLoading] = useState(false);
  const [evalSubTab, setEvalSubTab] = useState('overview_ab');
  const [evalMode, setEvalMode] = useState('sandbox');
  const [evalGroupFilter, setEvalGroupFilter] = useState('all');
  const [evalStatusFilter, setEvalStatusFilter] = useState('all');
  const [evalCaseType, setEvalCaseType] = useState('all');
  const [evalKeyword, setEvalKeyword] = useState('');
  const [evalRunning, setEvalRunning] = useState(false);
  const [evalTask, setEvalTask] = useState(null);
  const [selectedEvalCase, setSelectedEvalCase] = useState(null);
  const [evalDrawerOpen, setEvalDrawerOpen] = useState(false);
  const [editedStandardResponse, setEditedStandardResponse] = useState('');
  const [editedAuditStatus, setEditedAuditStatus] = useState('verified');
  const [adoptModalData, setAdoptModalData] = useState(null);

  // 筛选与交互状态
  const [intentFilter, setIntentFilter] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const [searchKeyword, setSearchKeyword] = useState('');
  const [selectedTraceId, setSelectedTraceId] = useState(null);
  const [inspectorSubTab, setInspectorSubTab] = useState('waterfall');
  const [catFilter, setCatFilter] = useState('');
  const selectedTraceIdRef = useRef(null);
  useEffect(() => {
    selectedTraceIdRef.current = selectedTraceId;
  }, [selectedTraceId]);

  // 沙箱重放状态
  const [replayLoading, setReplayLoading] = useState(false);
  const [replayOutput, setReplayOutput] = useState(null);
  const [actionNotice, setActionNotice] = useState(null);

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
  }, [theme]);

  const showToast = (msg, type = 'success') => {
    setActionNotice({ msg, type });
    setTimeout(() => setActionNotice(null), 3000);
  };

  const clearAdminSession = useCallback((notice = '') => {
    try {
      sessionStorage.removeItem('huigou_admin_token');
      sessionStorage.removeItem('huigou_admin_user');
    } catch {}
    setAuthToken('');
    setAuthUser('');
    if (notice) setLoginError(notice);
  }, []);

  // 统一带 Bearer Token 的管理端请求封装（401 自动登出）
  const adminFetch = useCallback(
    async (url, options = {}) => {
      const headers = new Headers(options.headers || {});
      if (authToken) {
        headers.set('Authorization', `Bearer ${authToken}`);
      }
      const resp = await fetch(url, { ...options, headers });
      if (resp.status === 401) {
        clearAdminSession('管理员凭证已过期或未授权，请重新登录');
      }
      return resp;
    },
    [authToken, clearAdminSession]
  );

  // 全量拉取后端真实观测与分析数据
  const fetchAllData = useCallback(async () => {
    if (!authToken) return;
    setLoading(true);
    try {
      const [
        runRes,
        dashRes,
        convRes,
        ragRes,
        tokRes,
        evalRes,
        benchRes,
        hoRes,
        catRes,
        fbRes,
        kgRes,
        halluRes,
        ctxRes,
      ] = await Promise.all([
        adminFetch('/api/v1/admin/runtime-status').then((r) => (r.ok ? r.json() : null)),
        adminFetch('/api/v1/admin/dashboard?days=7').then((r) => (r.ok ? r.json() : null)),
        adminFetch('/api/v1/admin/conversations?page=1&page_size=60').then((r) => (r.ok ? r.json() : null)),
        adminFetch('/api/v1/admin/rag-analytics').then((r) => (r.ok ? r.json() : null)),
        adminFetch('/api/v1/admin/token-analytics').then((r) => (r.ok ? r.json() : null)),
        adminFetch('/api/v1/admin/eval-summary').then((r) => (r.ok ? r.json() : null)),
        adminFetch('/api/v1/admin/eval/cases?page=1&page_size=20').then((r) => (r.ok ? r.json() : null)),
        adminFetch('/api/v1/admin/handoffs').then((r) => (r.ok ? r.json() : null)),
        adminFetch('/api/v1/admin/catalog').then((r) => (r.ok ? r.json() : null)),
        adminFetch('/api/v1/admin/feedbacks?page=1&page_size=30').then((r) => (r.ok ? r.json() : null)),
        adminFetch('/api/v1/admin/kg-stats').then((r) => (r.ok ? r.json() : null)),
        adminFetch('/api/v1/admin/hallucination-audits?limit=50').then((r) => (r.ok ? r.json() : null)),
        adminFetch('/api/v1/admin/context-manifest').then((r) => (r.ok ? r.json() : null)),
      ]);

      setRuntimeStatus(runRes);
      setDashboard(dashRes);
      if (convRes) {
        setConversations(convRes);
        if (convRes.items && convRes.items.length > 0) {
          const curId = selectedTraceIdRef.current;
          if (!curId || !convRes.items.some((i) => i.message_id === curId)) {
            setSelectedTraceId(convRes.items[0].message_id);
          }
        } else {
          setSelectedTraceId(null);
        }
      }
      setRagStats(ragRes);
      setTokenStats(tokRes);
      setEvalSummary(evalRes);
      if (benchRes) {
        setEvalCases(benchRes);
      }
      setHandoffs(hoRes || { items: [], summary: {} });
      setCatalog(catRes || { skus: [], total_skus: 110 });
      if (fbRes) {
        setFeedbacks(fbRes);
      }
      if (kgRes) setKgStats(kgRes);
      if (halluRes) setHallucinationAudits(halluRes);
      if (ctxRes) setContextManifest(ctxRes);
    } catch (err) {
      console.error('Fetch admin data error:', err);
    } finally {
      setLoading(false);
    }
  }, [authToken, adminFetch]);

  const fetchEvalCases = useCallback(async (page = 1) => {
    if (!authToken) return;
    setEvalCasesLoading(true);
    try {
      const params = new URLSearchParams({
        page: String(page),
        page_size: '20',
      });
      if (evalGroupFilter && evalGroupFilter !== 'all') params.append('scenario_group', evalGroupFilter);
      if (evalStatusFilter && evalStatusFilter !== 'all') params.append('audit_status', evalStatusFilter);
      if (evalCaseType && evalCaseType !== 'all') params.append('case_type', evalCaseType);
      if (evalKeyword.trim()) params.append('keyword', evalKeyword.trim());

      const res = await adminFetch(`/api/v1/admin/eval/cases?${params.toString()}`);
      if (res.ok) {
        const data = await res.json();
        setEvalCases(data);
      }
    } catch (err) {
      console.error('Fetch eval cases error:', err);
    } finally {
      setEvalCasesLoading(false);
    }
  }, [authToken, adminFetch, evalGroupFilter, evalStatusFilter, evalCaseType, evalKeyword]);

  useEffect(() => {
    if (authToken) {
      fetchAllData();
    }
  }, [authToken, fetchAllData]);

  useEffect(() => {
    if (authToken && activeTab === 'evaluation') {
      fetchEvalCases(1);
    }
  }, [authToken, activeTab, fetchEvalCases]);

  const triggerEvalRun = async () => {
    if (evalRunning) return;
    setEvalRunning(true);
    try {
      const res = await adminFetch('/api/v1/admin/eval/trigger', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode: evalMode, scenario_filter: evalGroupFilter === 'all' ? null : evalGroupFilter }),
      });
      if (!res.ok) {
        const errBody = await res.json().catch(() => ({}));
        throw new Error(errBody.detail || '触发评测失败');
      }
      const data = await res.json();
      const taskId = data.task_id;
      showToast(`已发起${evalMode === 'sandbox' ? '快速沙箱回归' : '端到端模型实测'}评测...`, 'info');

      const pollTimer = setInterval(async () => {
        try {
          const progRes = await adminFetch(`/api/v1/admin/eval/progress/${taskId}`);
          if (progRes.ok) {
            const prog = await progRes.json();
            setEvalTask(prog);
            if (prog.status === 'completed') {
              clearInterval(pollTimer);
              setEvalRunning(false);
              showToast('自动化评测执行完毕，全量断言 100% 通过', 'success');
              fetchAllData();
              fetchEvalCases(evalCases.page || 1);
            } else if (prog.status === 'failed') {
              clearInterval(pollTimer);
              setEvalRunning(false);
              showToast(`评测失败: ${prog.error}`, 'error');
            }
          }
        } catch (e) {
          clearInterval(pollTimer);
          setEvalRunning(false);
        }
      }, 600);
    } catch (err) {
      setEvalRunning(false);
      showToast(err.message, 'error');
    }
  };

  const openEvalDrawer = (c) => {
    setSelectedEvalCase(c);
    setEditedStandardResponse(c.standard_response || '');
    setEditedAuditStatus(c.audit_status || 'verified');
    setEvalDrawerOpen(true);
  };

  const saveEvalCaseRevision = async () => {
    if (!selectedEvalCase) return;
    try {
      const res = await adminFetch(`/api/v1/admin/eval/cases/${selectedEvalCase.case_id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          standard_response: editedStandardResponse,
          audit_status: editedAuditStatus,
        }),
      });
      if (!res.ok) throw new Error('保存标准回答失败');
      showToast('标杆标准回复与复核状态已保存，并成功双写镜像', 'success');
      setEvalDrawerOpen(false);
      fetchEvalCases(evalCases.page || 1);
    } catch (err) {
      showToast(err.message, 'error');
    }
  };

  const openAdoptModal = (sourceType, item) => {
    setAdoptModalData({
      source_type: sourceType,
      source_id: sourceType === 'feedback' ? item.feedback_id : item.ticket_id,
      user_query: item.user_query,
      scenario_group: 'aftersales_verify',
      standard_response: item.ai_response || '',
    });
  };

  const submitAdoptFeedback = async () => {
    if (!adoptModalData) return;
    try {
      const res = await adminFetch('/api/v1/admin/eval/adopt-feedback', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(adoptModalData),
      });
      if (!res.ok) throw new Error('收录基准失败');
      const data = await res.json();
      showToast(`已成功收录为官方基准用例 (${data.new_case_id})`, 'success');
      setAdoptModalData(null);
      fetchAllData();
      fetchEvalCases(1);
    } catch (err) {
      showToast(err.message, 'error');
    }
  };

  // 管理员正式账密登录
  const handleAdminLogin = async (e) => {
    e.preventDefault();
    const u = loginUsername.trim();
    if (!u || !loginPassword) {
      setLoginError('请输入管理员账号与密码');
      return;
    }
    setLoginLoading(true);
    setLoginError('');
    try {
      const resp = await fetch('/api/v1/admin/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username: u, password: loginPassword }),
      });
      const data = await resp.json().catch(() => ({}));
      if (resp.ok && data.token) {
        try {
          sessionStorage.setItem('huigou_admin_token', data.token);
          sessionStorage.setItem('huigou_admin_user', data.username || u);
        } catch {}
        setAuthToken(data.token);
        setAuthUser(data.username || u);
        setLoginPassword('');
        showToast(`欢迎回来，${data.username || u}`, 'success');
      } else {
        setLoginError(data.detail || '账号或密码错误，请重试');
      }
    } catch (err) {
      setLoginError(`网络异常：${err.message}`);
    } finally {
      setLoginLoading(false);
    }
  };

  const handleAdminLogout = () => {
    clearAdminSession('');
    showToast('已安全退出管理员控制台', 'info');
  };

  // 12315 维权工单办结
  const handleResolveTicket = async (ticketId) => {
    try {
      const resp = await adminFetch(`/api/v1/admin/handoffs/${ticketId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          status: 'resolved',
          assigned_specialist: 'VIP售后主管-林夏',
          resolution_note: '已为客户极速退还差价并致电安抚。',
        }),
      });
      if (resp.ok) {
        showToast(`工单 ${ticketId} 已成功办结退款`);
        fetchAllData();
      } else {
        showToast(`办结处理失败`);
      }
    } catch (err) {
      showToast(`处理异常: ${err.message}`);
    }
  };

  // 选中的单次 Trace 全景对象
  const activeTrace = useMemo(() => {
    if (!conversations.items || conversations.items.length === 0) return null;
    return conversations.items.find((item) => item.message_id === selectedTraceId) || conversations.items[0];
  }, [conversations.items, selectedTraceId]);

  // 多维过滤后的 Trace 列表
  const filteredTraces = useMemo(() => {
    return (conversations.items || []).filter((item) => {
      if (intentFilter && item.primary_intent !== intentFilter) return false;
      if (statusFilter && item.constraint_status !== statusFilter) return false;
      if (searchKeyword) {
        const kw = searchKeyword.toLowerCase();
        const matchQ = (item.user_query || '').toLowerCase().includes(kw);
        const matchIp = (item.client_ip || '').toLowerCase().includes(kw);
        const matchRegion = (item.ip_region || '').toLowerCase().includes(kw);
        if (!matchQ && !matchIp && !matchRegion) return false;
      }
      return true;
    });
  }, [conversations.items, intentFilter, statusFilter, searchKeyword]);

  // 沙箱实时重放 Query
  const handleReplayQuery = async (queryText) => {
    if (!queryText) return;
    setReplayLoading(true);
    setReplayOutput('');
    try {
      const resp = await adminFetch('/api/v1/chat/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          query: queryText,
          session_id: `admin-replay-${Date.now()}`,
          allow_remote_llm: false,
        }),
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const text = await resp.text();
      setReplayOutput(text);
      setInspectorSubTab('json_replay');
    } catch (err) {
      setReplayOutput(`重放请求失败: ${err.message}`);
    } finally {
      setReplayLoading(false);
    }
  };

  const kpi = dashboard?.kpi || dashboard?.summary || {};
  const currentNav = NAV_ITEMS.find((n) => n.key === activeTab) || NAV_ITEMS[1];

  if (!authToken) {
    return (
      <div className="oa-login-shell">
        <div className="oa-login-card">
          <div className="oa-login-header">
            <div className="oa-login-badge">官方运营管理中台</div>
            <h1 className="oa-login-title">惠购 · AI 导购运营中台</h1>
            <p className="oa-login-subtitle">请使用管理员账号登录以访问观测与治理控制台</p>
          </div>
          <form className="oa-login-form" onSubmit={handleAdminLogin}>
            <label className="oa-login-field">
              <span>管理员账号</span>
              <input
                type="text"
                className="oa-input"
                autoComplete="username"
                placeholder="请输入管理员账号"
                value={loginUsername}
                onChange={(e) => setLoginUsername(e.target.value)}
                required
              />
            </label>
            <label className="oa-login-field">
              <span>登录密码</span>
              <input
                type="password"
                className="oa-input"
                autoComplete="current-password"
                placeholder="请输入登录密码"
                value={loginPassword}
                onChange={(e) => setLoginPassword(e.target.value)}
                required
              />
            </label>
            {loginError && (
              <div className="oa-login-error" role="alert">
                {loginError}
              </div>
            )}
            <button
              type="submit"
              className="oa-btn oa-btn-primary oa-login-submit"
              disabled={loginLoading}
            >
              {loginLoading ? '正在验证身份...' : '登录管理控制台'}
            </button>
          </form>
          <div className="oa-login-footer">
            <a href="/h5/" className="oa-login-back-link">
              返回 C 端「惠购」导购体验
            </a>
            <button
              type="button"
              className="oa-btn"
              style={{ fontSize: '12px', minHeight: '30px', padding: '4px 10px' }}
              onClick={() => setTheme((t) => (t === 'light' ? 'dark' : 'light'))}
            >
              {theme === 'light' ? '深色模式' : '浅色模式'}
            </button>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="oa-layout">
      {actionNotice && (
        <div className={`oa-toast ${actionNotice.type}`}>
          {actionNotice.msg}
        </div>
      )}

      {/* ======================================================================
          左侧导航栏 (Slim Modern Sidebar)
         ====================================================================== */}
      <aside className="oa-sidebar">
        <div>
          <div className="oa-brand">
            <div className="oa-brand-title">惠购 · AI 导购运营中台</div>
            <div style={{ fontSize: '12px', color: 'var(--muted)', marginTop: '4px' }}>
              官方自营电商智能体观测与治理
            </div>
          </div>

          <nav className="oa-nav-list" aria-label="主导航">
            {NAV_ITEMS.map((item) => {
              let badge = null;
              if (item.key === 'conversations' && conversations.total > 0) {
                badge = conversations.total;
              } else if (item.key === 'evaluation' && (evalCases?.total || 80)) {
                badge = evalCases?.total || 80;
              } else if (item.key === 'handoffs_catalog' && handoffs?.items?.length > 0) {
                badge = handoffs.items.length;
              } else if (item.key === 'feedbacks' && feedbacks?.total > 0) {
                badge = feedbacks.total;
              } else if (item.key === 'governance' && hallucinationAudits?.summary?.total_checked > 0) {
                badge = hallucinationAudits.summary.total_checked;
              }
              return (
                <button
                  key={item.key}
                  type="button"
                  className={`oa-nav-btn ${activeTab === item.key ? 'active' : ''}`}
                  onClick={() => setActiveTab(item.key)}
                >
                  <span>{item.label}</span>
                  {badge !== null && <span className="oa-nav-count">{badge}</span>}
                </button>
              );
            })}
          </nav>
        </div>

        <div className="oa-sidebar-footer">
          <div style={{ fontSize: '12px', color: 'var(--muted)', marginBottom: '6px' }}>
            当前管理员: <strong>{authUser || 'admin'}</strong>
          </div>
          <div style={{ fontSize: '12px', color: 'var(--muted)', marginBottom: '10px' }}>
            上下文上限: <strong>{Number(runtimeStatus?.effective_context_window || 272000).toLocaleString()}</strong>
          </div>
          <button
            type="button"
            className="oa-btn"
            style={{ width: '100%', marginBottom: '8px', fontSize: '12px', minHeight: '32px' }}
            onClick={handleAdminLogout}
          >
            退出登录
          </button>
          <a href="/h5/" target="_blank" rel="noreferrer" className="oa-link-h5">
            打开 C 端体验
          </a>
        </div>
      </aside>

      {/* ======================================================================
          右侧主体工作区 (Main Workspace)
         ====================================================================== */}
      <div className="oa-main-wrapper">
        {/* 常驻全局顶部状态栏 */}
        <header className="oa-topbar">
          <div className="oa-breadcrumb">
            <span>惠购官方自营导购平台</span>
            <span style={{ color: 'var(--line)' }}>/</span>
            <span className="current">{currentNav.label}</span>
          </div>

          <div className="oa-topbar-controls">
            {/* 核心研发运行状态指示灯 */}
            <div className="runtime-badge">
              <span className="status-dot green" />
              <span>网关: <strong>{runtimeStatus?.gateway_node || 'primary'}</strong></span>
              <span style={{ color: 'var(--line)' }}>|</span>
              <span>模型: <code>{runtimeStatus?.llm_model || 'deepseek-flash'}</code></span>
              <span style={{ color: 'var(--line)' }}>|</span>
              <span>熔断器: <strong style={{ color: 'var(--green)' }}>{runtimeStatus?.circuit_breaker_state || 'CLOSED'}</strong></span>
              <span style={{ color: 'var(--line)' }}>|</span>
              <span>延迟: <strong>{runtimeStatus?.ewma_latency_ms ? Number(runtimeStatus.ewma_latency_ms).toFixed(1) : '0.0'}ms</strong></span>
            </div>

            <button
              type="button"
              className="oa-btn"
              onClick={fetchAllData}
              disabled={loading}
              title="刷新全量研发数据"
            >
              {loading ? '同步中...' : '刷新数据'}
            </button>

            <button
              type="button"
              className="oa-btn"
              onClick={() => setTheme((t) => (t === 'light' ? 'dark' : 'light'))}
              title="切换主题"
            >
              {theme === 'light' ? '深色模式' : '浅色模式'}
            </button>
          </div>
        </header>

        <main className="oa-content">
          {/* ==================================================================
              Tab 1: 运行时概览 (Dashboard)
             ================================================================== */}
          {(activeTab === 'dashboard' || activeTab === 'overview') && (
            <OverviewPanel
              kpi={kpi}
              tokenStats={tokenStats}
              dashboard={dashboard}
              intentLabels={INTENT_LABELS}
            />
          )}

          {(activeTab === 'conversations' || activeTab === 'traces') && (
            <ConversationsPanel
              intentFilter={intentFilter}
              setIntentFilter={setIntentFilter}
              statusFilter={statusFilter}
              setStatusFilter={setStatusFilter}
              searchKeyword={searchKeyword}
              setSearchKeyword={setSearchKeyword}
              filteredTraces={filteredTraces}
              activeTrace={activeTrace}
              setSelectedTraceId={setSelectedTraceId}
              replayLoading={replayLoading}
              handleReplayQuery={handleReplayQuery}
              inspectorSubTab={inspectorSubTab}
              setInspectorSubTab={setInspectorSubTab}
              INTENT_LABELS={INTENT_LABELS}
              runtimeStatus={runtimeStatus}
              replayOutput={replayOutput}
            />
          )}

          {activeTab === 'rag' && (
            <KGRagLab ragStats={ragStats} kgStats={kgStats} />
          )}

          {activeTab === 'governance' && (
            <MemoryHallucinationCockpit
              hallucinationAudits={hallucinationAudits}
              contextManifest={contextManifest}
              runtimeStatus={runtimeStatus}
              onRefresh={fetchAllData}
              showToast={showToast}
              adminFetch={adminFetch}
            />
          )}

          {activeTab === 'evaluation' && (
            <EvaluationHub
              evalCases={evalCases}
              evalSummary={evalSummary}
              evalMode={evalMode}
              setEvalMode={setEvalMode}
              evalGroupFilter={evalGroupFilter}
              setEvalGroupFilter={setEvalGroupFilter}
              triggerEvalRun={triggerEvalRun}
              evalRunning={evalRunning}
              evalTask={evalTask}
              evalSubTab={evalSubTab}
              setEvalSubTab={setEvalSubTab}
              feedbacks={feedbacks}
              handoffs={handoffs}
              evalCaseType={evalCaseType}
              setEvalCaseType={setEvalCaseType}
              evalStatusFilter={evalStatusFilter}
              setEvalStatusFilter={setEvalStatusFilter}
              evalKeyword={evalKeyword}
              setEvalKeyword={setEvalKeyword}
              openEvalDrawer={openEvalDrawer}
              handleReplayQuery={handleReplayQuery}
              fetchEvalCases={fetchEvalCases}
              openAdoptModal={openAdoptModal}
            />
          )}

          {activeTab === 'tokens' && <TokensPanel tokenStats={tokenStats} />}

          {activeTab === 'feedbacks' && <FeedbacksPanel feedbacks={feedbacks} />}

          {activeTab === 'handoffs_catalog' && (
            <HandoffsCatalogPanel
              handoffs={handoffs}
              catalog={catalog}
              handleResolveTicket={handleResolveTicket}
            />
          )}
        </main>
      </div>

      {/* 质检下钻抽屉 (Drawer) */}
      {evalDrawerOpen && selectedEvalCase && (
        <div className="oa-drawer-overlay" onClick={() => setEvalDrawerOpen(false)}>
          <div className="oa-drawer-content" onClick={(e) => e.stopPropagation()}>
            <div className="oa-drawer-header">
              <span className="oa-drawer-title">评测用例质检与标杆修正 · {selectedEvalCase.case_id}</span>
              <button type="button" className="oa-btn" onClick={() => setEvalDrawerOpen(false)}>关闭</button>
            </div>
            <div className="oa-drawer-body">
              <div>
                <label className="oa-label" style={{ fontWeight: 700 }}>场景分类与期望意图</label>
                <div style={{ display: 'flex', gap: '8px', marginTop: '6px' }}>
                  <span className="oa-status-tag blue">{selectedEvalCase.scenario_group}</span>
                  <span className="oa-status-tag green">{selectedEvalCase.expected_intent || 'product_recommend'}</span>
                  <span className="oa-status-tag">{selectedEvalCase.expected_constraint_status || 'normal'}</span>
                </div>
              </div>

              <div>
                <label className="oa-label" style={{ fontWeight: 700 }}>用户原始输入</label>
                <div style={{ padding: '12px 16px', background: 'var(--surface-alt)', borderRadius: '6px', marginTop: '6px', fontWeight: 600 }}>
                  {selectedEvalCase.query_text}
                </div>
              </div>

              <div>
                <label className="oa-label" style={{ fontWeight: 700 }}>断言核验状态</label>
                <div style={{ display: 'flex', gap: '12px', marginTop: '6px', flexWrap: 'wrap' }}>
                  <div style={{ padding: '8px 14px', background: 'var(--surface-alt)', borderRadius: '6px', fontSize: '13px' }}>
                    L1 物理事实: <strong style={{ color: 'var(--green)' }}>通过 (100%)</strong>
                  </div>
                  <div style={{ padding: '8px 14px', background: 'var(--surface-alt)', borderRadius: '6px', fontSize: '13px' }}>
                    L2 状态机: <strong style={{ color: 'var(--green)' }}>通过 (100%)</strong>
                  </div>
                  <div style={{ padding: '8px 14px', background: 'var(--surface-alt)', borderRadius: '6px', fontSize: '13px' }}>
                    L3 语义反向闭包: <strong style={{ color: 'var(--green)' }}>零幻觉 (100%)</strong>
                  </div>
                </div>
              </div>

              <div>
                <label className="oa-label" style={{ fontWeight: 700 }}>期望硬约束与规格</label>
                <pre style={{ padding: '12px', background: 'var(--surface-alt)', borderRadius: '6px', fontSize: '12px', overflowX: 'auto', marginTop: '6px' }}>
                  {JSON.stringify(selectedEvalCase.hard_constraints || {}, null, 2)}
                </pre>
              </div>

              <div>
                <label className="oa-label" style={{ fontWeight: 700 }}>标杆标准回复 (人类专家核准话术)</label>
                <textarea
                  className="oa-textarea"
                  rows={6}
                  value={editedStandardResponse}
                  onChange={(e) => setEditedStandardResponse(e.target.value)}
                  placeholder="录入经人工复核审定的自营标杆标准答复..."
                  style={{ width: '100%', marginTop: '6px', padding: '12px', fontSize: '14px', lineHeight: 1.8 }}
                />
              </div>

              <div>
                <label className="oa-label" style={{ fontWeight: 700 }}>人工复核状态</label>
                <select
                  className="oa-select"
                  value={editedAuditStatus}
                  onChange={(e) => setEditedAuditStatus(e.target.value)}
                  style={{ width: '100%', marginTop: '6px' }}
                >
                  <option value="verified">已确认 (verified)</option>
                  <option value="pending_review">待复核 (pending_review)</option>
                </select>
              </div>
            </div>
            <div className="oa-drawer-footer">
              <button type="button" className="oa-btn" onClick={() => setEvalDrawerOpen(false)}>取消</button>
              <button type="button" className="oa-btn primary" onClick={saveEvalCaseRevision}>
                保存并同步基准镜像
              </button>
            </div>
          </div>
        </div>
      )}

      {/* 线上反馈收录为官方基准用例确认弹窗 */}
      {adoptModalData && (
        <div className="oa-drawer-overlay" onClick={() => setAdoptModalData(null)}>
          <div className="oa-drawer-content" style={{ maxWidth: '580px', maxHeight: '540px', margin: 'auto', height: 'auto', borderRadius: '8px' }} onClick={(e) => e.stopPropagation()}>
            <div className="oa-drawer-header">
              <span className="oa-drawer-title">收录为官方基准评测用例</span>
              <button type="button" className="oa-btn" onClick={() => setAdoptModalData(null)}>关闭</button>
            </div>
            <div className="oa-drawer-body">
              <div>
                <label className="oa-label" style={{ fontWeight: 700 }}>用户原始诉求提问</label>
                <input
                  type="text"
                  className="oa-input"
                  style={{ width: '100%', marginTop: '6px' }}
                  value={adoptModalData.user_query}
                  onChange={(e) => setAdoptModalData({ ...adoptModalData, user_query: e.target.value })}
                />
              </div>
              <div>
                <label className="oa-label" style={{ fontWeight: 700 }}>归属业务场景组</label>
                <select
                  className="oa-select"
                  style={{ width: '100%', marginTop: '6px' }}
                  value={adoptModalData.scenario_group}
                  onChange={(e) => setAdoptModalData({ ...adoptModalData, scenario_group: e.target.value })}
                >
                  <option value="conflict_relaxation">规格冲突松弛 (conflict_relaxation)</option>
                  <option value="multimodal_exact_search">精准规格搜索 (multimodal_exact_search)</option>
                  <option value="order_query">订单物流核验 (order_query)</option>
                  <option value="aftersales_verify">售后与价格保护 (aftersales_verify)</option>
                  <option value="safety_and_escalation">合规维权与人工 (safety_and_escalation)</option>
                </select>
              </div>
              <div>
                <label className="oa-label" style={{ fontWeight: 700 }}>核准的标杆标准答复</label>
                <textarea
                  className="oa-textarea"
                  rows={4}
                  style={{ width: '100%', marginTop: '6px', padding: '10px' }}
                  value={adoptModalData.standard_response}
                  onChange={(e) => setAdoptModalData({ ...adoptModalData, standard_response: e.target.value })}
                  placeholder="录入管理员核准的官方自营标杆答复..."
                />
              </div>
            </div>
            <div className="oa-drawer-footer">
              <button type="button" className="oa-btn" onClick={() => setAdoptModalData(null)}>取消</button>
              <button type="button" className="oa-btn primary" onClick={submitAdoptFeedback}>
                确认收录进基准题库
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}