import React, { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { BrandMark, Icon, number } from './components/ConsoleUI.jsx';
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

function RuntimeBadge({ status }) {
  if (!status) return <span className="runtime-badge">引擎状态待同步</span>;
  const local = status.llm_mode === 'deterministic_local';
  const windowSize = status.effective_context_window;
  const context = windowSize ? ` · ${Math.round(windowSize / 1000)}K` : '';
  const state = status.circuit_breaker_state;
  const detail = local
    ? '未配置远端模型密钥，默认采用本地规则与确定性生成'
    : `已配置远端模型 · ${status.gateway_node || '—'} · 平滑延迟 ${number(status.ewma_latency_ms, 1, ' ms')}${context}`;
  return (
    <span className="runtime-badge" title={detail}>
      <span className={`status-dot ${local || state === 'CLOSED' ? 'green' : 'amber'}`} />
      <span className="oa-ellipsis">
        {local ? `本地确定性模式${context}` : `${status.llm_model || '—'} · 熔断器 ${state || '—'}`}
      </span>
    </span>
  );
}

function AccountMenu({ username, onLogout }) {
  const [open, setOpen] = useState(false);
  const toggle = useRef(null);
  return (
    <div className="oa-account"
      onBlur={(e) => { if (!e.currentTarget.contains(e.relatedTarget)) setOpen(false); }}
      onKeyDown={(e) => {
        if (e.key === 'Escape') {
          setOpen(false);
          toggle.current.focus();
        }
      }}>
      <button type="button" className="oa-btn oa-account-toggle" ref={toggle}
        aria-expanded={open} onClick={() => setOpen(!open)}>
        <Icon name="user" /><span className="oa-ellipsis">{username}</span><Icon name="down" size={12} />
      </button>
      {open && (
        <div className="oa-account-menu">
          <button type="button" className="oa-btn" onClick={onLogout}>
            <Icon name="logout" />退出登录
          </button>
        </div>
      )}
    </div>
  );
}

export default function App() {
  const [theme, setTheme] = useState('light');
  const [activeTab, setActiveTab] = useState('conversations');
  const [loading, setLoading] = useState(false);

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

  const [runtimeStatus, setRuntimeStatus] = useState(null);
  const [dashboard, setDashboard] = useState(null);
  const [conversations, setConversations] = useState({ items: [], total: 0 });
  const [ragStats, setRagStats] = useState(null);
  const [tokenStats, setTokenStats] = useState(null);
  const [evalSummary, setEvalSummary] = useState(null);
  const [paperBenchmarks, setPaperBenchmarks] = useState(null);
  const [handoffs, setHandoffs] = useState({ items: [], summary: {} });
  const [catalog, setCatalog] = useState({ skus: [] });
  const [kgStats, setKgStats] = useState(null);
  const [hallucinationAudits, setHallucinationAudits] = useState(null);
  const [contextManifest, setContextManifest] = useState(null);
  const [feedbacks, setFeedbacks] = useState({ items: [], total: 0, likes: 0, dislikes: 0 });

  // 评测基准与回归中心核心状态
  const [evalCases, setEvalCases] = useState({ items: [], total: null, summary: {}, page: 1, page_size: 20 });
  const [evalCasesLoading, setEvalCasesLoading] = useState(false);
  const [evalSubTab, setEvalSubTab] = useState('paper_benchmarks');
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

  const showToast = useCallback((msg, type = 'success') => {
    setActionNotice({ msg, type });
    setTimeout(() => setActionNotice(null), 3000);
  }, []);

  const clearAdminSession = useCallback((notice = '') => {
    try {
      sessionStorage.removeItem('huigou_admin_token');
      sessionStorage.removeItem('huigou_admin_user');
    } catch {}
    setAuthToken('');
    setAuthUser('');
    if (notice) setLoginError(notice);
  }, []);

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
        paperRes,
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
        adminFetch('/api/v1/admin/paper-benchmarks').then((r) => (r.ok ? r.json() : null)).catch(() => null),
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
      setPaperBenchmarks(paperRes);
      setHandoffs(hoRes || { items: [], summary: {} });
      setCatalog(catRes || { skus: [] });
      if (fbRes) {
        setFeedbacks(fbRes);
      }
      if (kgRes) setKgStats(kgRes);
      if (halluRes) setHallucinationAudits(halluRes);
      if (ctxRes) setContextManifest(ctxRes);
    } catch {
      showToast('数据同步失败，请刷新重试', 'error');
    } finally {
      setLoading(false);
    }
  }, [authToken, adminFetch, showToast]);

  const evalRequest = useRef(0);
  const fetchEvalCases = useCallback(async (page = 1) => {
    if (!authToken) return;
    const requestId = ++evalRequest.current;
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
      if (!res.ok) throw new Error();
      const data = await res.json();
      if (requestId === evalRequest.current) setEvalCases(data);
    } catch {
      showToast('题库读取失败，请刷新重试', 'error');
    } finally {
      if (requestId === evalRequest.current) setEvalCasesLoading(false);
    }
  }, [authToken, adminFetch, showToast, evalGroupFilter, evalStatusFilter, evalCaseType, evalKeyword]);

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
    setEvalTask(null);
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
          if (!progRes.ok) throw new Error('无法获取评测进度');
          const prog = await progRes.json();
          setEvalTask(prog);
          if (prog.status === 'completed') {
            clearInterval(pollTimer);
            setEvalRunning(false);
            showToast('自动化评测已完成', 'success');
            fetchAllData();
            fetchEvalCases(evalCases.page || 1);
          } else if (prog.status === 'failed') {
            clearInterval(pollTimer);
            setEvalRunning(false);
            showToast(`评测失败: ${prog.error}`, 'error');
          }
        } catch (e) {
          clearInterval(pollTimer);
          setEvalRunning(false);
          showToast(e.message, 'error');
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
      query_text: item.user_query || '',
      scenario_group: 'aftersales_verify',
      standard_response: item.ai_response || item.assistant_response || '',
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
        setActionNotice(null);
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

  const activeTrace = filteredTraces.find((item) => item.message_id === selectedTraceId) || filteredTraces[0];

  // 沙箱实时重放 Query
  const handleReplayQuery = async (queryText) => {
    if (!queryText) return;
    const source = { query: queryText, panel: activeTab, traceId: activeTrace?.message_id };
    setReplayLoading(true);
    setReplayOutput(null);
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
      setReplayOutput({ ...source, text });
    } catch (err) {
      setReplayOutput({ ...source, text: `重放请求失败 · ${err.message}` });
    } finally {
      if (activeTab === 'conversations') setInspectorSubTab('json_replay');
      setReplayLoading(false);
    }
  };

  const kpi = dashboard?.kpi || dashboard?.summary || {};
  const currentNav = NAV_ITEMS.find((n) => n.key === activeTab) || NAV_ITEMS[1];

  const themeButton = (
    <button type="button" className="oa-btn oa-tool" onClick={() => setTheme(theme === 'light' ? 'dark' : 'light')}
      title={theme === 'light' ? '切换到深色模式' : '切换到浅色模式'}>
      <Icon name={theme === 'light' ? 'moon' : 'sun'} />
      <span>{theme === 'light' ? '深色' : '浅色'}</span>
    </button>
  );

  if (!authToken) {
    return (
      <div className="oa-login-shell">
        <div className="oa-login-card">
          <div className="oa-login-header">
            <BrandMark />
            <h1 className="oa-login-title">惠购 · AI 导购治理中台</h1>
          </div>
          <form className="oa-login-form" onSubmit={handleAdminLogin}>
            <label className="oa-login-field">
              <span>管理员账号 <b aria-hidden="true">*</b></span>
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
              <span>登录密码 <b aria-hidden="true">*</b></span>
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
              className="oa-btn primary oa-login-submit"
              disabled={loginLoading}
            >
              {loginLoading ? '正在验证身份...' : '登录管理控制台'}
            </button>
          </form>
          <div className="oa-login-footer">
            <a href="/h5/" className="oa-login-back-link">打开 C 端导购 <Icon name="external" /></a>
            {themeButton}
          </div>
        </div>
      </div>
    );
  }

  function refresh() {
    fetchAllData();
    if (activeTab === 'evaluation') fetchEvalCases(evalCases.page);
  }

  return (
    <div className="oa-layout">
      {actionNotice && <div role="status" className={`oa-toast ${actionNotice.type}`}>{actionNotice.msg}</div>}
      <aside className="oa-sidebar">
        <div className="oa-brand"><BrandMark /><strong>惠购</strong><span>AI 导购治理中台</span></div>
        <nav className="oa-nav-list" aria-label="主导航">
          {NAV_ITEMS.map((item) => (
            <button key={item.key} type="button"
              className={`oa-nav-btn ${activeTab === item.key ? 'active' : ''}`}
              aria-current={activeTab === item.key ? 'page' : undefined}
              onClick={() => setActiveTab(item.key)}>
              <Icon name={item.key} /><span>{item.label}</span>
            </button>
          ))}
        </nav>
        <a href="/h5/" target="_blank" rel="noreferrer" className="oa-link-h5">
          打开 C 端导购 <Icon name="external" />
        </a>
      </aside>

      <div className="oa-main-wrapper">
        <header className="oa-topbar">
          <h1 className="oa-page-title">{currentNav.label}</h1>
          <div className="oa-topbar-controls">
            <RuntimeBadge status={runtimeStatus} />
            <button type="button" className="oa-btn oa-tool" onClick={refresh} disabled={loading} title="刷新数据">
              <Icon name="refresh" /><span>{loading ? '同步中' : '刷新'}</span>
            </button>
            {themeButton}
            <AccountMenu username={authUser || 'admin'} onLogout={handleAdminLogout} />
          </div>
        </header>

        <main className="oa-content">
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
              replayOutput={replayOutput?.panel === 'conversations' && replayOutput.traceId === activeTrace?.message_id ? replayOutput : null}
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
              loading={loading}
              showToast={showToast}
              adminFetch={adminFetch}
            />
          )}

          {activeTab === 'evaluation' && (
            <EvaluationHub
              evalCases={evalCases}
              evalSummary={evalSummary}
              evalCasesLoading={evalCasesLoading}
              paperBenchmarks={paperBenchmarks}
              loading={loading}
              replayOutput={replayOutput?.panel === 'evaluation' ? replayOutput : null}
              replayLoading={replayLoading}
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
                <label className="oa-label">场景分类与期望意图</label>
                <div className="oa-inline">
                  <span className="oa-status-tag blue">{selectedEvalCase.scenario_group}</span>
                  <span className="oa-status-tag green">{selectedEvalCase.expected_intent || '未指定意图'}</span>
                  <span className="oa-status-tag">{selectedEvalCase.expected_constraint_status || '未指定约束'}</span>
                </div>
              </div>

              <div>
                <label className="oa-label">用户原始输入</label>
                <div className="oa-snippet">
                  {selectedEvalCase.query_text}
                </div>
              </div>

              {selectedEvalCase.last_run_latency_ms != null && (
                <div>最近评测耗时 <strong>{selectedEvalCase.last_run_latency_ms} ms</strong></div>
              )}

              <div>
                <label className="oa-label">期望硬约束与规格</label>
                <pre className="oa-snippet">
                  {JSON.stringify(selectedEvalCase.hard_constraints || {}, null, 2)}
                </pre>
              </div>

              <div>
                <label className="oa-label">标杆标准回复</label>
                <textarea
                  className="oa-textarea"
                  rows={6}
                  value={editedStandardResponse}
                  onChange={(e) => setEditedStandardResponse(e.target.value)}
                  placeholder="录入经人工复核审定的自营标杆标准答复..."
                />
              </div>

              <div>
                <label className="oa-label">人工复核状态</label>
                <select
                  className="oa-select"
                  value={editedAuditStatus}
                  onChange={(e) => setEditedAuditStatus(e.target.value)}
                >
                  <option value="verified">已确认</option>
                  <option value="pending_review">待复核</option>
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
          <div className="oa-drawer-content oa-adopt-dialog" onClick={(e) => e.stopPropagation()}>
            <div className="oa-drawer-header">
              <span className="oa-drawer-title">收录为官方基准评测用例</span>
              <button type="button" className="oa-btn" onClick={() => setAdoptModalData(null)}>关闭</button>
            </div>
            <div className="oa-drawer-body">
              <div>
                <label className="oa-label">用户提问</label>
                <input
                  type="text"
                  className="oa-input"
                  value={adoptModalData.query_text}
                  onChange={(e) => setAdoptModalData({ ...adoptModalData, query_text: e.target.value })}
                />
              </div>
              <div>
                <label className="oa-label">归属业务场景组</label>
                <select
                  className="oa-select"
                  value={adoptModalData.scenario_group}
                  onChange={(e) => setAdoptModalData({ ...adoptModalData, scenario_group: e.target.value })}
                >
                  <option value="conflict_relaxation">规格冲突松弛</option>
                  <option value="multimodal_exact_search">精准规格搜索</option>
                  <option value="order_query">订单物流核验</option>
                  <option value="aftersales_verify">售后与价格保护</option>
                  <option value="safety_and_escalation">合规维权与人工</option>
                </select>
              </div>
              <div>
                <label className="oa-label">核准的标杆标准答复</label>
                <textarea
                  className="oa-textarea"
                  rows={4}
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
