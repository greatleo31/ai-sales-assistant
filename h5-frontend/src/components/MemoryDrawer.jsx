import React, { useEffect, useState } from 'react';
import { SUB_CATEGORY_ZH_MAP } from './ChatCards.jsx';

const PREF_KEY_LABELS = {
  skin_type: '肤质特征',
  skin_soft_tag: '护肤诉求',
  excluded_wearing_type: '排除佩戴形态',
  excluded_switch_type: '排除轴体',
  excluded_ingredients: '避忌成分',
};

const PREF_VAL_LABELS = {
  dry_sensitive: '干敏肌',
  oily_acne: '油痘肌',
  combination: '混合肌',
  in_ear: '入耳式',
  neckband_in_ear: '颈挂入耳式',
  clicky: '强段落声轴',
};

function formatPrefValue(val) {
  if (Array.isArray(val)) return val.map((x) => PREF_VAL_LABELS[x] || String(x)).join('、');
  if (typeof val === 'object' && val !== null) return JSON.stringify(val);
  return PREF_VAL_LABELS[val] || String(val);
}

function IconClose() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <line x1="18" y1="6" x2="6" y2="18" />
      <line x1="6" y1="6" x2="18" y2="18" />
    </svg>
  );
}

export default function MemoryDrawer({
  open,
  onClose,
  sessionId,
  userId,
  ledgerSnapshot,
  enableLongTermMemory,
  onToggleLongTermMemory,
  enableKgReasoning,
  onToggleKgReasoning,
  onSessionCleared,
  onPrefsCleared,
  onTriggerToast,
}) {
  const [loading, setLoading] = useState(false);
  const [sessionState, setSessionState] = useState(null);
  const [prefsState, setPrefsState] = useState(null);

  const loadMemoryDetails = async () => {
    setLoading(true);
    try {
      const [sRes, pRes] = await Promise.all([
        fetch(`/api/v1/memory/session/${encodeURIComponent(sessionId)}`, { credentials: 'same-origin' }).then((r) => (r.ok ? r.json() : null)),
        fetch(`/api/v1/memory/preferences?user_id=${encodeURIComponent(userId)}`, { credentials: 'same-origin' }).then((r) => (r.ok ? r.json() : null)),
      ]);
      if (sRes) setSessionState(sRes);
      if (pRes) setPrefsState(pRes);
    } catch {
      // ignore offline preview error
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (open) {
      loadMemoryDetails();
    }
  }, [open, sessionId, userId]);

  if (!open) return null;

  const ledger = sessionState?.ledger || ledgerSnapshot || {};
  const turnDigests = Array.isArray(sessionState?.turn_digests) ? sessionState.turn_digests : [];
  const prefs = prefsState?.preferences || {};
  const prefEntries = Object.entries(prefs).filter(([, v]) => v !== null && v !== undefined && v !== '');
  const lockedSubCat = ledger.locked_sub_category || ledger.active_sub_category;
  const budgetCap = ledger.budget_max ?? ledger.budget_ceiling;
  const excludedCount = Array.isArray(ledger.excluded_specs)
    ? ledger.excluded_specs.length
    : Object.keys(ledger.excluded_specs || {}).length;
  const archivedSkuCount = Array.isArray(ledger.archived_skus) ? ledger.archived_skus.length : 0;

  const handleClearSessionMemory = async () => {
    try {
      await fetch(`/api/v1/memory/session/${encodeURIComponent(sessionId)}`, {
        method: 'DELETE',
        credentials: 'same-origin',
      });
      setSessionState({ session_id: sessionId, turn_count: 0, ledger: null, turn_digests: [], archived_turns_count: 0 });
      onSessionCleared?.();
      onTriggerToast?.('已清空本会话决策账本');
    } catch {
      onTriggerToast?.('清空会话记忆失败');
    }
  };

  const handleClearUserPreferences = async () => {
    try {
      await fetch(`/api/v1/memory/preferences?user_id=${encodeURIComponent(userId)}`, {
        method: 'DELETE',
        credentials: 'same-origin',
      });
      setPrefsState({ user_id: userId, preferences: {} });
      onPrefsCleared?.();
      onTriggerToast?.('已清空长期消费偏好档案');
    } catch {
      onTriggerToast?.('重置长期偏好失败');
    }
  };

  return (
    <div className="hg-sheet-backdrop" onClick={onClose} role="dialog" aria-modal="true" aria-label="决策记忆与偏好控制抽屉">
      <div className="hg-memory-panel" onClick={(e) => e.stopPropagation()}>
        <div className="hg-sheet-header">
          <div className="hg-sheet-title">导购记忆与知识图谱开关</div>
          <button type="button" className="hg-sheet-close" aria-label="关闭记忆抽屉" onClick={onClose}>
            <IconClose />
          </button>
        </div>

        <div className="hg-memory-body">
          <section className="hg-memory-section">
            <div className="hg-memory-section-head">
              <span className="hg-memory-section-title">推理与记忆隐私开关</span>
              <span style={{ fontSize: '11px', color: 'var(--muted)' }}>
                {loading ? '同步中...' : '实时可控'}
              </span>
            </div>

            <label className="hg-memory-toggle-row">
              <span>跨场次长期偏好记忆 (LTM)</span>
              <input
                type="checkbox"
                checked={Boolean(enableLongTermMemory)}
                onChange={(e) => onToggleLongTermMemory?.(e.target.checked)}
              />
            </label>

            <label className="hg-memory-toggle-row">
              <span>知识图谱因果推理卡 (KG Reasoning)</span>
              <input
                type="checkbox"
                checked={Boolean(enableKgReasoning)}
                onChange={(e) => onToggleKgReasoning?.(e.target.checked)}
              />
            </label>
          </section>

          <section className="hg-memory-section">
            <div className="hg-memory-section-head">
              <span className="hg-memory-section-title">本场决策账本 ({sessionState?.turn_count || ledger.turn_count || 0} 轮)</span>
              <button type="button" className="hg-memory-clear-btn" onClick={handleClearSessionMemory}>
                清空会话记忆
              </button>
            </div>

            <div className="hg-memory-kv-grid">
              <div className="hg-memory-kv">
                <div className="hg-memory-k">锁定子类目</div>
                <div className="hg-memory-v">
                  {lockedSubCat ? SUB_CATEGORY_ZH_MAP[lockedSubCat] || lockedSubCat : '待确定'}
                </div>
              </div>
              <div className="hg-memory-kv">
                <div className="hg-memory-k">当前预算上限</div>
                <div className="hg-memory-v">{budgetCap ? `¥${budgetCap}` : '不限'}</div>
              </div>
              <div className="hg-memory-kv">
                <div className="hg-memory-k">已排除规则 / 归档款</div>
                <div className="hg-memory-v">
                  {excludedCount} 规则 · {archivedSkuCount} 归档
                </div>
              </div>
              <div className="hg-memory-kv">
                <div className="hg-memory-k">已归档早期摘要</div>
                <div className="hg-memory-v">{sessionState?.archived_turns_count || 0} 轮</div>
              </div>
            </div>

            {turnDigests.length > 0 && (
              <div className="hg-memory-chips">
                {turnDigests.slice(-4).map((d, idx) => (
                  <span key={idx} className="hg-memory-chip">
                    {typeof d === 'string' ? d : d.summary || `第${d.turn_id || idx + 1}轮`}
                  </span>
                ))}
              </div>
            )}
          </section>

          <section className="hg-memory-section">
            <div className="hg-memory-section-head">
              <span className="hg-memory-section-title">长期用户偏好档案 ({userId})</span>
              <button type="button" className="hg-memory-clear-btn" onClick={handleClearUserPreferences}>
                重置偏好档案
              </button>
            </div>

            {prefEntries.length === 0 ? (
              <div style={{ fontSize: '12px', color: 'var(--muted)' }}>
                暂无跨会话固化偏好。开启 LTM 并多轮选品后将在此沉淀，随时可一键清除。
              </div>
            ) : (
              <div className="hg-memory-chips">
                {prefEntries.map(([k, val]) => (
                  <span key={k} className="hg-memory-chip">
                    {PREF_KEY_LABELS[k] || k}: {formatPrefValue(val)}
                  </span>
                ))}
              </div>
            )}
          </section>
        </div>
      </div>
    </div>
  );
}
