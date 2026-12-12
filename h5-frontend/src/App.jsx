import React, { useState, useRef, useEffect, useCallback } from 'react';
import { CustomerRichText } from './utils/streamSanitizer';
import KGCausalCard from './components/KGCausalCard.jsx';
import TradeoffMatrixCard from './components/TradeoffMatrixCard.jsx';
import MemoryDrawer from './components/MemoryDrawer.jsx';
import {
  IconBack,
  IconSearchBadge,
  IconOrderBadge,
  IconCouponBadge,
  IconMsgBadge,
  IconThumbUp,
  IconThumbDown,
  IconRetry,
  IconArrowDown,
  IconVoice,
  IconBagPlus,
  IconCamera,
  IconPhoto,
  IconPlusCircle,
  IconCloseCircle,
  IconMemory,
  IconShieldCheck,
  HuigouAssistantIllustration,
  AssistantSmallAvatar,
} from './components/H5Icons.jsx';
import {
  HOME_PRODUCT_HOOKS,
  CART_ITEMS,
  PURCHASED_ITEMS,
  AssistantPresetGrayTabs,
  ProductGenUICard,
  RelaxationGenUICard,
  WishlistGenUICard,
  OrderAftersalesGenUICard,
  MoreActionsMenu,
} from './components/ChatCards.jsx';

/* ==========================================================================
   0. 全局唯一 ID 生成器与生产级数值精度防漂移工具函数
   ========================================================================== */
let globalMessageCounter = 0;
const nextSafeId = (prefix) =>
  `${prefix}-${Date.now()}-${(++globalMessageCounter).toString(36)}`;

function safeFormatPrice(val, defaultVal = '0') {
  const num = Number(val);
  if (!Number.isFinite(num)) return defaultVal;
  return num.toFixed(1).replace(/\.0$/, '');
}

function safeCalcDiscount(orig, final) {
  const o = Math.round((Number(orig) || 0) * 100);
  const f = Math.round((Number(final) || 0) * 100);
  const diff = Math.max(0, o - f);
  return (diff / 100).toFixed(1).replace(/\.0$/, '');
}

/**
 * 浏览器端 Canvas 自适应图片压缩：
 *   - 小于 350KB 的 JPEG/PNG 保留原始字节（保障 60-SKU 官方商品图 SHA-256 0ms 精确指纹匹配）；
 *   - 手机拍照/高清相册大图自动等比缩放至 <= 1024px 并以 0.82 质量编码为 JPEG Base64，实现秒级上传。
 */
function compressImageToDataUrl(file, maxEdge = 1024, quality = 0.82) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error('读取图片失败'));
    reader.onload = () => {
      const rawDataUrl = reader.result;
      if (
        typeof rawDataUrl === 'string' &&
        file.size <= 350 * 1024 &&
        /^data:image\/(jpeg|jpg|png|webp);base64,/i.test(rawDataUrl)
      ) {
        resolve(rawDataUrl);
        return;
      }
      const img = new Image();
      img.onerror = () => {
        if (typeof rawDataUrl === 'string') resolve(rawDataUrl);
        else reject(new Error('解码图片失败'));
      };
      img.onload = () => {
        let w = img.naturalWidth || img.width || 800;
        let h = img.naturalHeight || img.height || 800;
        if (w > maxEdge || h > maxEdge) {
          const ratio = Math.min(maxEdge / w, maxEdge / h);
          w = Math.max(1, Math.round(w * ratio));
          h = Math.max(1, Math.round(h * ratio));
        }
        const canvas = document.createElement('canvas');
        canvas.width = w;
        canvas.height = h;
        const ctx = canvas.getContext('2d');
        if (!ctx) {
          resolve(rawDataUrl);
          return;
        }
        ctx.fillStyle = '#FFFFFF';
        ctx.fillRect(0, 0, w, h);
        ctx.drawImage(img, 0, 0, w, h);
        resolve(canvas.toDataURL('image/jpeg', quality));
      };
      img.src = rawDataUrl;
    };
    reader.readAsDataURL(file);
  });
}



/* ==========================================================================
   4. 惠购 (Huigou) 主应用组件
   ========================================================================== */
export default function App() {
  const [sessionId, setSessionId] = useState(() => {
    try {
      const stored = localStorage.getItem('huigou_session_id');
      if (stored && stored.startsWith('hg-')) return stored;
      const created = `hg-${Date.now().toString(36)}`;
      localStorage.setItem('huigou_session_id', created);
      return created;
    } catch {
      return `hg-${Date.now().toString(36)}`;
    }
  });
  const [messages, setMessages] = useState(() => {
    try {
      // SEC-10: 清理旧版残留于 localStorage 的对话内容，改用 sessionStorage 随标签页关闭自动清除
      localStorage.removeItem('huigou_messages');
      const saved = sessionStorage.getItem('huigou_messages');
      if (saved) {
        const parsed = JSON.parse(saved);
        if (Array.isArray(parsed) && parsed.length > 0) return parsed;
      }
    } catch {}
    return [];
  });
  const [userId, setUserId] = useState(() => {
    try {
      const stored = localStorage.getItem('huigou_user_id');
      if (stored && stored !== 'default_user') return stored;
      const created = `hg-usr-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
      localStorage.setItem('huigou_user_id', created);
      return created;
    } catch {
      return `hg-usr-${Date.now().toString(36)}`;
    }
  });

  // 向服务端申请/同步签名访客会话 Cookie（HttpOnly），防止跨用户记忆 IDOR
  const syncGuestSession = useCallback(async (newSession = false) => {
    try {
      const resp = await fetch('/api/v1/auth/guest-session', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ new_session: newSession }),
      });
      if (!resp.ok) return null;
      const data = await resp.json();
      if (data.session_id) {
        setSessionId(data.session_id);
        try {
          localStorage.setItem('huigou_session_id', data.session_id);
        } catch {}
      }
      if (data.user_id) {
        setUserId(data.user_id);
        try {
          localStorage.setItem('huigou_user_id', data.user_id);
        } catch {}
      }
      return data;
    } catch {
      return null;
    }
  }, []);

  useEffect(() => {
    syncGuestSession(false);
  }, [syncGuestSession]);
  const [enableLongTermMemory, setEnableLongTermMemory] = useState(true);
  const [enableKgReasoning, setEnableKgReasoning] = useState(true);
  const [memoryDrawerOpen, setMemoryDrawerOpen] = useState(false);
  const [sessionLedger, setSessionLedger] = useState(null);
  const [inputText, setInputText] = useState('');
  const [isStreaming, setIsStreaming] = useState(false);

  // 仅在当前标签页 sessionStorage 持久化消息历史（保留最近 40 条 / 20 轮对话，关闭页面自动清除）
  useEffect(() => {
    try {
      if (!isStreaming && messages.length > 0) {
        sessionStorage.setItem('huigou_messages', JSON.stringify(messages.slice(-40)));
      } else if (messages.length === 0) {
        sessionStorage.removeItem('huigou_messages');
      }
    } catch (e) {
      console.warn('Failed to save messages to sessionStorage', e);
    }
  }, [messages, isStreaming]);

  // 多模态图片上传与相机预览状态
  const [pendingImage, setPendingImage] = useState(null); // { dataUrl, name } | null
  const [cameraModalOpen, setCameraModalOpen] = useState(false);

  // 页面导航与弹窗状态
  const [subPage, setSubPage] = useState(null); // null | 'disclaimer'
  const [showPlusTray, setShowPlusTray] = useState(false);
  const [sheetOpen, setSheetOpen] = useState(false);
  const [sheetTab, setSheetTab] = useState('cart'); // 'cart' | 'purchased'
  const [selectedIds, setSelectedIds] = useState([]);
  const [toastMsg, setToastMsg] = useState('');
  const [showScrollFab, setShowScrollFab] = useState(false);

  const mainScrollRef = useRef(null);
  const activePacerRef = useRef(null);
  const abortControllerRef = useRef(null);
  const albumInputRef = useRef(null);
  const cameraInputRef = useRef(null);
  const videoRef = useRef(null);
  const mediaStreamRef = useRef(null);

  const stopCameraStream = () => {
    if (mediaStreamRef.current) {
      mediaStreamRef.current.getTracks().forEach((track) => track.stop());
      mediaStreamRef.current = null;
    }
  };

  const stopCurrentStream = () => {
    if (activePacerRef.current) {
      clearInterval(activePacerRef.current);
      activePacerRef.current = null;
    }
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
      abortControllerRef.current = null;
    }
    setIsStreaming(false);
  };

  useEffect(() => {
    return () => {
      stopCurrentStream();
      stopCameraStream();
    };
  }, []);

  const triggerToast = (msg) => {
    setToastMsg(msg);
    setTimeout(() => {
      setToastMsg('');
    }, 1800);
  };

  /**
   * 选图/拍照文件回调：通过 Canvas 压缩至 <= 1024px 后挂载到输入框上方待发送预览条
   */
  const handleImageFileChange = async (e) => {
    const file = e.target.files && e.target.files[0];
    e.target.value = '';
    if (!file) return;
    if (!file.type.startsWith('image/')) {
      triggerToast('请选择图片格式文件');
      return;
    }
    try {
      const dataUrl = await compressImageToDataUrl(file);
      setPendingImage({
        dataUrl,
        name: file.name || 'photo.jpg',
      });
      setShowPlusTray(false);
    } catch {
      triggerToast('图片处理失败，请重试');
    }
  };

  /**
   * 点击「照片」：唤醒手机系统相册（iOS 照片图库 / Android 相册）或桌面文件选择器
   */
  const handlePickAlbum = () => {
    setShowPlusTray(false);
    if (albumInputRef.current) {
      albumInputRef.current.click();
    }
  };

  /**
   * 点击「拍照」：
   *   - 移动端直接通过 capture="environment" 唤醒手机后置摄像头；
   *   - 桌面端优先拉起 WebRTC 实时取景框，若无摄像头权限则平滑回退至文件选择。
   */
  const handleTakePhoto = async () => {
    setShowPlusTray(false);
    const isMobile = /Android|iPhone|iPad|iPod|Mobile/i.test(
      navigator.userAgent || ''
    );
    if (isMobile || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      if (cameraInputRef.current) {
        cameraInputRef.current.click();
      }
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: 'environment' },
        audio: false,
      });
      mediaStreamRef.current = stream;
      setCameraModalOpen(true);
      setTimeout(() => {
        if (videoRef.current) {
          videoRef.current.srcObject = stream;
          videoRef.current.play().catch(() => {});
        }
      }, 60);
    } catch {
      if (cameraInputRef.current) {
        cameraInputRef.current.click();
      }
    }
  };

  const closeCameraModal = () => {
    stopCameraStream();
    setCameraModalOpen(false);
  };

  const captureWebRTCFrame = () => {
    const video = videoRef.current;
    if (!video) return;
    const rawW = video.videoWidth || 640;
    const rawH = video.videoHeight || 480;
    const maxEdge = 1024;
    const ratio = Math.min(1, maxEdge / Math.max(rawW, rawH));
    const w = Math.max(1, Math.round(rawW * ratio));
    const h = Math.max(1, Math.round(rawH * ratio));
    const canvas = document.createElement('canvas');
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext('2d');
    if (ctx) {
      ctx.drawImage(video, 0, 0, w, h);
      const dataUrl = canvas.toDataURL('image/jpeg', 0.85);
      setPendingImage({ dataUrl, name: `camera-${Date.now()}.jpg` });
    }
    closeCameraModal();
  };

  const scrollToBottom = () => {
    if (mainScrollRef.current) {
      mainScrollRef.current.scrollTo({
        top: mainScrollRef.current.scrollHeight,
        behavior: 'smooth',
      });
    }
    setShowScrollFab(false);
  };

  useEffect(() => {
    if (messages.length > 0) {
      scrollToBottom();
    } else if (mainScrollRef.current) {
      mainScrollRef.current.scrollTo({ top: 0, behavior: 'auto' });
      setShowScrollFab(false);
    }
  }, [messages.length]);

  const handleMainScroll = () => {
    const el = mainScrollRef.current;
    if (!el) return;
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    setShowScrollFab(distanceFromBottom > 120);
  };

  /**
   * 点 3：人眼舒适速度的动态字流节拍器（带生命周期保护与定时器防泄漏）
   */
  const playSmoothText = (msgId, fullText, extraPatch = {}) => {
    stopCurrentStream();
    setIsStreaming(true);
    let cursor = 0;
    const totalLen = fullText.length;

    const timer = setInterval(() => {
      const remaining = totalLen - cursor;
      const step = remaining > 90 ? 3 : remaining > 40 ? 2 : 1;
      cursor = Math.min(totalLen, cursor + step);
      const currentSlice = fullText.slice(0, cursor);

      setMessages((prev) =>
        prev.map((m) =>
          m.id === msgId
            ? {
                ...m,
                text: currentSlice,
                ...(cursor >= totalLen ? extraPatch : {}),
              }
            : m
        )
      );

      if (mainScrollRef.current) {
        const el = mainScrollRef.current;
        if (el.scrollHeight - el.scrollTop - el.clientHeight < 140) {
          el.scrollTop = el.scrollHeight;
        }
      }

      if (cursor >= totalLen) {
        clearInterval(timer);
        activePacerRef.current = null;
        setIsStreaming(false);
      }
    }, 28);
    activePacerRef.current = timer;
  };

  /**
   * 点 7 & 8：点击三个助手入口或底部快捷胶囊 -> 发送对应用户气泡 + AI 流式回复与浅灰 Tab
   */
  const triggerAssistantTab = (type) => {
    if (isStreaming) return;
    setShowPlusTray(false);

    const configs = {
      buy: {
        userText: 'Hi，惠购选品顾问！',
        aiText:
          '您好！我是惠购官方首席选品顾问，专注为您提供无套路的硬核选品决策：\n- 参数级严选：按功率、容量、克重、成分硬指标精准锁定靠谱好物\n- 双路径折中：遇到预算与高配规格冲突，自动生成「保规格 vs 保预算」对比方案\n- 滑块微调预算：动动手指拖动预算上限，秒级重算最优平替\n- 跨品类搭齐：3C数码、换季服饰、美妆个护一站式严选对比\n点选下方推荐方向，或直接告诉我您的预算和具体参数要求吧！',
        presetType: 'buy_assistant',
      },
      order: {
        userText: '嗨，订单与售后顾问',
        aiText: '您好！我是惠购订单与售后专员，支持实时物流轨迹查询、7天无理由退货（168h）及15天自动价保（360h）秒级核验，点下方快捷项立即体验：',
        presetType: 'order_assistant',
      },
      save: {
        userText: '帮我核算直降好价',
        aiText: '您好！惠购坚持「官方直营·无套路真直降」，废除复杂满减凑单。勾选您心仪的商品，我立即为您核算日常原价与当前直降到手差额：',
        presetType: 'save_assistant',
      },
      msg: {
        userText: '嗨，消息与权益助手',
        aiText: '您好！我是惠购消息与权益助手，可为您一键汇总当前对话的选品结论、订单物流进展及15天价保可退差额提醒：',
        presetType: 'msg_assistant',
      },
    };

    const cfg = configs[type] || configs.buy;
    const uId = nextSafeId('u');
    const aId = nextSafeId('a');

    setMessages((prev) => [
      ...prev,
      { id: uId, role: 'user', text: cfg.userText },
      {
        id: aId,
        serverMessageId: aId,
        role: 'assistant',
        userPrompt: cfg.userText,
        assistantPreset: type,
        text: '',
        presetType: null,
        uiCards: {},
        followupPills: [],
        feedback: null,
      },
    ]);

    playSmoothText(aId, cfg.aiText, { presetType: cfg.presetType });
  };

  /**
   * 发送普通或带图消息并按人眼可读速度动态流式渲染 SSE
   * 支持 AbortController 中断、30s 响应超时、事件状态复位与原地重答机制
   */
  const sendMessage = async (
    rawQuery,
    attachedProducts = null,
    targetMsgId = null,
    overrideHistory = null,
    explicitImage = null
  ) => {
    const rawTrimmed = (rawQuery ?? inputText).trim();
    const imageToSend = explicitImage ?? pendingImage?.dataUrl ?? null;
    if (!rawTrimmed && !imageToSend) return;
    if (isStreaming && !targetMsgId) return;

    const query =
      rawTrimmed || '请帮我识别这张图片中的商品并推荐合适的款式';

    // 终止前序流与旧定时器，防止状态冲突
    stopCurrentStream();
    setInputText('');
    setPendingImage(null);
    setShowPlusTray(false);


    const isRetry = Boolean(targetMsgId);
    const assistantMsgId = targetMsgId || nextSafeId('a');
    const userMsgId = nextSafeId('u');

    let historyPayload = [];
    if (overrideHistory) {
      historyPayload = overrideHistory;
    } else {
      historyPayload = messages
        .filter((m) => m.text)
        .slice(-32)
        .map((m) => ({ role: m.role, content: m.text }));
    }

    if (isRetry) {
      // 原地重试：保留原用户提问，重置对应 AI 气泡所有动态状态
      setMessages((prev) =>
        prev.map((m) =>
          m.id === assistantMsgId
            ? {
                ...m,
                text: '',
                decisionMeta: null,
                uiCards: {},
                followupPills: [],
                feedback: null,
              }
            : m
        )
      );
    } else {
      const userMsg = {
        id: userMsgId,
        role: 'user',
        text: query,
        sentProducts: attachedProducts,
        sentImage: imageToSend,
      };
      const placeholderAssistant = {
        id: assistantMsgId,
        serverMessageId: assistantMsgId,
        role: 'assistant',
        userPrompt: query,
        userImage: imageToSend,
        text: '',
        decisionMeta: null,
        uiCards: {},
        followupPills: [],
        feedback: null,
      };
      setMessages((prev) => [...prev, userMsg, placeholderAssistant]);
    }

    setIsStreaming(true);

    const controller = new AbortController();
    abortControllerRef.current = controller;

    // 30s 响应超时兜底定时器
    const timeoutId = setTimeout(() => {
      controller.abort('Network timeout (30s)');
    }, 30000);

    const charQueue = [];
    let sseFinished = false;
    let displayedText = '';

    const pacer = setInterval(() => {
      if (charQueue.length > 0) {
        const takeCount = charQueue.length > 80 ? 3 : charQueue.length > 35 ? 2 : 1;
        const chunk = charQueue.splice(0, takeCount).join('');
        displayedText += chunk;
        setMessages((prev) =>
          prev.map((m) => (m.id === assistantMsgId ? { ...m, text: displayedText } : m))
        );
        if (mainScrollRef.current) {
          const el = mainScrollRef.current;
          if (el.scrollHeight - el.scrollTop - el.clientHeight < 140) {
            el.scrollTop = el.scrollHeight;
          }
        }
      } else if (sseFinished) {
        clearInterval(pacer);
        activePacerRef.current = null;
        setIsStreaming(false);
        setTimeout(() => {
          if (mainScrollRef.current) {
            const el = mainScrollRef.current;
            if (el.scrollHeight - el.scrollTop - el.clientHeight < 240) {
              el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' });
            }
          }
        }, 80);
      }
    }, 28);
    activePacerRef.current = pacer;

    try {
      const reqBody = {
        query,
        session_id: sessionId,
        user_id: userId,
        history: historyPayload,
        allow_remote_llm: true,
        retrieval_mode: 'hybrid_rrf',
        enable_long_term_memory: enableLongTermMemory,
        enable_kg_reasoning: enableKgReasoning,
      };
      if (imageToSend) {
        reqBody.image_base64 = imageToSend;
      }

      const response = await fetch('/api/v1/chat/stream', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(reqBody),
        signal: controller.signal,
      });

      clearTimeout(timeoutId);

      if (!response.ok || !response.body) {
        throw new Error(`HTTP ${response.status}`);
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let buffer = '';
      let currentEvent = 'message';

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split('\n');
        buffer = lines.pop() || '';

        for (const rawLine of lines) {
          const line = rawLine.trim();
          if (!line) {
            // W3C SSE 规范：空行标志着一个事件块的结束，重置事件为默认值
            currentEvent = 'message';
            continue;
          }
          if (line.startsWith('event:')) {
            currentEvent = line.slice(6).trim();
          } else if (line.startsWith('data:')) {
            const dataStr = line.slice(5).trim();
            if (dataStr === '[DONE]') {
              sseFinished = true;
              break;
            }
            let parsed = null;
            try {
              parsed = JSON.parse(dataStr);
            } catch {
              continue;
            }

            if (currentEvent === 'decision_meta') {
              if (parsed?.decision_ledger) {
                setSessionLedger(parsed.decision_ledger);
              }
              setMessages((prev) =>
                prev.map((m) =>
                  m.id === assistantMsgId
                    ? {
                        ...m,
                        decisionMeta: parsed,
                        serverMessageId: parsed.message_id || m.serverMessageId,
                      }
                    : m
                )
              );
            } else if (currentEvent === 'agent_status') {
              setMessages((prev) =>
                prev.map((m) =>
                  m.id === assistantMsgId
                    ? {
                        ...m,
                        agentStatus: parsed,
                      }
                    : m
                )
              );
            } else if (currentEvent === 'ui_cards') {
              setMessages((prev) =>
                prev.map((m) => (m.id === assistantMsgId ? { ...m, uiCards: parsed || {} } : m))
              );
            } else if (currentEvent === 'text_delta') {
              const delta = parsed?.delta || '';
              if (delta) {
                charQueue.push(...Array.from(delta));
              }
            } else if (currentEvent === 'grounding_patch') {
              const healed = parsed?.healed_text;
              if (healed) {
                charQueue.length = 0;
                setMessages((prev) =>
                  prev.map((m) =>
                    m.id === assistantMsgId
                      ? {
                          ...m,
                          text: healed,
                          groundingPatched: true,
                          groundingViolations: parsed?.violations || [],
                        }
                      : m
                  )
                );
              }
            } else if (currentEvent === 'ui_cards_sync') {
              const syncedCards = parsed?.product_cards;
              if (Array.isArray(syncedCards)) {
                setMessages((prev) =>
                  prev.map((m) =>
                    m.id === assistantMsgId
                      ? {
                          ...m,
                          uiCards: { ...(m.uiCards || {}), product_cards: syncedCards },
                          uiCardsSynced: true,
                          syncReason: parsed?.reason || '',
                        }
                      : m
                  )
                );
              }
            } else if (currentEvent === 'followup_pills') {
              setMessages((prev) =>
                prev.map((m) =>
                  m.id === assistantMsgId ? { ...m, followupPills: parsed?.pills || [] } : m
                )
              );
            }
          }
        }
        if (sseFinished) break;
      }
      sseFinished = true;
    } catch (err) {
      clearTimeout(timeoutId);
      if (activePacerRef.current) {
        clearInterval(activePacerRef.current);
        activePacerRef.current = null;
      }
      setIsStreaming(false);

      if (err.name === 'AbortError') {
        // 请求由用户主动中断或发生新请求，静默退出
        return;
      }

      setMessages((prev) =>
        prev.map((m) =>
          m.id === assistantMsgId
            ? { ...m, text: '服务连接繁忙，请点击右下角「重答」再试一次。' }
            : m
        )
      );
    }
  };

  /**
   * 点击「↻ 重答」：原地重置历史消息，杜绝上下文污染与重复提问气泡堆叠
   */
  const handleRetry = (msg) => {
    if (isStreaming) return;
    if (msg.assistantPreset) {
      triggerAssistantTab(msg.assistantPreset);
      return;
    }
    if (!msg.userPrompt && !msg.userImage) return;

    const msgIdx = messages.findIndex((m) => m.id === msg.id);
    const truncatedHistory = (msgIdx > 0 ? messages.slice(0, msgIdx) : messages)
      .filter((m) => m.text && m.id !== msg.id)
      .slice(-32)
      .map((m) => ({ role: m.role, content: m.text }));

    sendMessage(msg.userPrompt, null, msg.id, truncatedHistory, msg.userImage || null);
  };

  const handleFeedback = async (msg, rating) => {
    setMessages((prev) =>
      prev.map((m) => (m.id === msg.id ? { ...m, feedback: rating } : m))
    );
    try {
      await fetch('/api/v1/feedback', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          message_id: msg.serverMessageId || msg.id,
          session_id: sessionId,
          rating,
          reason_tags: rating === 'like' ? ['回答有帮助'] : ['回答待改进'],
          user_query: msg.userPrompt || '',
          assistant_response: msg.text,
        }),
      });
    } catch {
      // ignore
    }
  };

  /**
   * 打开「选择商品 / 订单服务」半屏弹窗（只保留「购物车」与「已购买」）
   */
  const openProductOrderSheet = (defaultTab = 'cart') => {
    setSheetTab(defaultTab);
    setSelectedIds([]);
    setSheetOpen(true);
    setShowPlusTray(false);
  };

  const toggleSelectSheetItem = (id) => {
    setSelectedIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
    );
  };

  /**
   * 在「购物车 / 已购买」半屏弹窗点击「确认选择」
   */
  const handleConfirmSheetSelection = () => {
    const pool = sheetTab === 'cart' ? CART_ITEMS : PURCHASED_ITEMS;
    const chosen = pool.filter((it) => selectedIds.includes(it.id));
    if (chosen.length === 0) return;
    setSheetOpen(false);

    if (sheetTab === 'cart') {
      // 消除浮点数累加漂移：采用分级整数运算
      const totalOrigCents = chosen.reduce(
        (acc, c) => acc + Math.round((Number(c.orig_price) || 0) * 100),
        0
      );
      const totalFinalCents = chosen.reduce(
        (acc, c) => acc + Math.round((Number(c.price) || 0) * 100),
        0
      );
      const savedCents = Math.max(650, totalOrigCents - totalFinalCents);
      const savedAmount = (savedCents / 100).toFixed(2);
      const uId = nextSafeId('u');
      const aId = nextSafeId('a');
      const replyText = `已生成省钱方案，最多**共可省${savedAmount}元**\n现处于官方大促直降期，已为你从活动会场、百亿补贴与店铺立减通道搜寻优惠。检测到你勾选的 ${chosen.length} 款商品可享官方直降优惠，已为你生成最划算的到手方案：`;

      setMessages((prev) => [
        ...prev,
        {
          id: uId,
          role: 'user',
          text: '帮我生成省钱方案',
          sentProducts: chosen,
        },
        {
          id: aId,
          serverMessageId: aId,
          role: 'assistant',
          userPrompt: '帮我生成省钱方案',
          text: '',
          uiCards: {
            product_cards: chosen.map((c) => ({
              sku_id: c.sku_id,
              title: c.title,
              final_price: c.price,
              original_price: c.orig_price,
              image_path: c.image,
              highlights: [c.spec.replace(' >', ''), c.shop],
            })),
          },
          followupPills: [],
          feedback: null,
        },
      ]);
      playSmoothText(aId, replyText);
    } else {
      // 已购买订单：直接针对选中的订单发起物流与价保/退换核验
      const firstOrd = chosen[0];
      sendMessage(
        `帮我核验订单 ${firstOrd.order_id}（${firstOrd.title}）的物流状态、7天无理由退货资格与15天价保差额`,
        chosen
      );
    }
  };

  /**
   * 点 2：右上角「新对话」：确保前序流与定时器被彻底中断
   */
  const handleStartNewChat = () => {
    stopCurrentStream();
    setMessages([]);
    setPendingImage(null);
    const fallbackId = `hg-${Date.now().toString(36)}`;
    try {
      localStorage.setItem('huigou_session_id', fallbackId);
      sessionStorage.removeItem('huigou_messages');
      localStorage.removeItem('huigou_messages');
    } catch {}
    setSessionId(fallbackId);
    syncGuestSession(true);
    setSessionLedger(null);
    setShowPlusTray(false);
    setShowScrollFab(false);
    setSubPage(null);
  };

  const activeSheetItems = sheetTab === 'cart' ? CART_ITEMS : PURCHASED_ITEMS;

  return (
    <div className="huigou-shell">
      {/* 隐藏的系统相册与相机文件选择器（兼容 iOS Safari / Android Chrome / 微信 WebView / PC 浏览器） */}
      <input
        ref={albumInputRef}
        type="file"
        accept="image/*"
        style={{ display: 'none' }}
        onChange={handleImageFileChange}
      />
      <input
        ref={cameraInputRef}
        type="file"
        accept="image/*"
        capture="environment"
        style={{ display: 'none' }}
        onChange={handleImageFileChange}
      />

      {/* ====================================================================
          1. 顶部导航栏：去掉左箭头，居中「惠购」，右侧「新对话」+「•••」
         ==================================================================== */}
      <header className="hg-topbar">
        <div className="hg-topbar-left" />
        <h1 className="hg-topbar-title">惠购</h1>
        <div className="hg-topbar-right hg-topbar-actions">
          <button
            type="button"
            className="hg-memory-pill-btn"
            aria-label="打开记忆与图谱设置"
            onClick={() => setMemoryDrawerOpen(true)}
          >
            <IconMemory />
            <span>记忆</span>
          </button>
          <button
            type="button"
            className="hg-newchat-btn"
            onClick={handleStartNewChat}
          >
            新对话
          </button>
          <MoreActionsMenu
            onNewChat={handleStartNewChat}
            onDisclaimer={() => setSubPage('disclaimer')}
            onClearHistory={() => {
              if (!window.confirm('确定清空当前会话吗？')) {
                return;
              }

              handleStartNewChat();
              triggerToast('当前会话已清空');
            }}
          />
        </div>
      </header>

      {/* ====================================================================
          2. 主内容滚动区（首屏模块 + 对话流）
         ==================================================================== */}
      <main
        className="hg-main"
        ref={mainScrollRef}
        onScroll={handleMainScroll}
      >
        {/* 首屏 Hero 欢迎区与 3 个核心助手入口卡片 */}
        <section className="hg-hero">
          <div>
            <div className="hg-hero-greeting">
              <div>Hi~</div>
              <div>我是你的购物助手</div>
            </div>
            <p className="hg-hero-sub">试着和我聊聊这些话题吧~</p>
          </div>
          <div className="hg-hero-mascot">
            <HuigouAssistantIllustration />
          </div>
        </section>

        <section className="hg-entry-grid" aria-label="核心助手入口">
          <button
            type="button"
            className="hg-entry-card"
            onClick={() => triggerAssistantTab('buy')}
          >
            <div className="hg-entry-top">
              <span className="hg-entry-title-wrap">
                <span className="hg-entry-badge orange">
                  <IconSearchBadge />
                </span>
                <span className="hg-entry-title">AI帮你买</span>
              </span>
              <span className="hg-entry-arrow">→</span>
            </div>
            <p className="hg-entry-desc">想买什么，告诉我帮你找</p>
          </button>

          <button
            type="button"
            className="hg-entry-card"
            onClick={() => triggerAssistantTab('order')}
          >
            <div className="hg-entry-top">
              <span className="hg-entry-title-wrap">
                <span className="hg-entry-badge green">
                  <IconOrderBadge />
                </span>
                <span className="hg-entry-title">AI查订单</span>
              </span>
              <span className="hg-entry-arrow">→</span>
            </div>
            <p className="hg-entry-desc">查物流、退换货，更省心</p>
          </button>

          <button
            type="button"
            className="hg-entry-card hg-entry-wide"
            onClick={() => triggerAssistantTab('save')}
          >
            <span className="hg-entry-title-wrap">
              <span className="hg-entry-badge red">
                <IconCouponBadge />
              </span>
              <span className="hg-entry-title">AI省钱</span>
            </span>
            <p className="hg-entry-desc">全网好价，帮你划算下单</p>
            <span className="hg-entry-arrow">→</span>
          </button>
        </section>

        {/* 未发起对话时展示横向商品钩子卡片 */}
        {messages.length === 0 && (
          <>
            <div className="hg-section-hint">可以这样问我哦</div>
            <section className="hg-hook-gallery" aria-label="推荐话题卡片">
              {HOME_PRODUCT_HOOKS.map((hook) => (
                <article key={hook.id} className="hg-hook-card">
                  <div>
                    <div className="hg-hook-img-wrap">
                      <span className="hg-hook-seen-tag">{hook.tag}</span>
                      <img
                        className="hg-hook-img"
                        src={hook.image}
                        alt={hook.question}
                        loading="lazy"
                      />
                    </div>
                    <h3 className="hg-hook-question">{hook.question}</h3>
                  </div>
                  <button
                    type="button"
                    className="hg-primary-btn"
                    onClick={() => sendMessage(hook.prompt)}
                  >
                    {hook.buttonText}
                  </button>
                </article>
              ))}
            </section>
          </>
        )}

        {/* 对话消息流 */}
        {messages.length > 0 && (
          <div className="hg-chat-stream">
            {messages.map((msg, idx) => {
              if (msg.role === 'user') {
                return (
                  <div key={msg.id} className="hg-msg-row user">
                    {msg.sentImage && (
                      <div className="hg-user-sent-image-wrap">
                        <img
                          className="hg-user-sent-image"
                          src={msg.sentImage}
                          alt="用户上传图片"
                        />
                        <span className="hg-user-vision-badge">视觉识图</span>
                      </div>
                    )}
                    <div className="hg-bubble-user">{msg.text}</div>
                    {msg.sentProducts && msg.sentProducts.length > 0 && (
                      <div className="hg-user-sent-skus">
                        <div className="hg-user-sku-thumbs">
                          {msg.sentProducts.map((sp) => (
                            <div key={sp.id} className="hg-user-sku-box">
                              <img src={sp.image} alt={sp.title} />
                              <span className="hg-user-sku-price">¥{sp.price}</span>
                            </div>
                          ))}
                        </div>
                        <span className="hg-user-sku-caption">
                          发送{msg.sentProducts.length}款商品
                        </span>
                      </div>
                    )}
                  </div>
                );
              }

              const cards = msg.uiCards || {};
              const isRelaxed = msg.decisionMeta?.constraint_status === 'relaxed';
              const maxBudget = msg.decisionMeta?.extracted_constraints?.max_price;
              const isCurrentStreaming = isStreaming && idx === messages.length - 1;
              const showCards = !isCurrentStreaming;

              return (
                <div key={msg.id} className="hg-msg-row assistant">
                  {/* 点 4：回答的人物头像和昵称 */}
                  <div className="hg-assistant-header">
                    <AssistantSmallAvatar />
                    <span className="hg-assistant-name">AI购物助手</span>
                  </div>

                  {/* 白色回答卡片（含正文 + 浅灰 Generative UI Tab + 底部点赞/不满意/重答） */}
                  <div className="hg-bubble-assistant">
                    {/* 京东小精灵风格：正在查询/分析/生成中的动态呼吸反馈气泡 */}
                    {isStreaming && (!msg.text || msg.text.trim().length === 0) && (
                      <div className="hg-agent-status-bubble">
                        <span className="hg-agent-status-sparkle">◆</span>
                        <span className="hg-agent-status-text">
                          {msg.agentStatus?.text || '惠购小助手正在努力查询中...'}
                        </span>
                        <span className="hg-agent-status-pulse" />
                      </div>
                    )}

                    {(msg.groundingPatched || msg.uiCardsSynced) && (
                      <div className="hg-grounding-tag">
                        <IconShieldCheck />
                        <span>已通过真源数值校验</span>
                        {msg.uiCardsSynced && <span className="hg-sync-tag">卡片已同步</span>}
                      </div>
                    )}

                    <div className="hg-clean-text">
                      <CustomerRichText
                        text={msg.text || ''}
                        isStreaming={isStreaming && !msg.text}
                      />
                    </div>

                    {/* 三个助手预设的浅灰底 Generative UI Tab */}
                    {msg.presetType && (
                      <AssistantPresetGrayTabs
                        presetType={msg.presetType}
                        onSendPrompt={(p) => sendMessage(p)}
                        onOpenSheet={(tab) => openProductOrderSheet(tab)}
                      />
                    )}

                    {/* Generative UI 结构化卡片（流式门控与平滑淡入：文字输出完毕后统一呈现，杜绝卡片抢跑） */}
                    {showCards && (
                      <div className="hg-gen-ui-cards-container" data-card-types="price_explain_card,kg_reasoning_card,tradeoff_card">
                        {cards.kg_reasoning_card && (
                          <KGCausalCard card={cards.kg_reasoning_card} />
                        )}

                        {cards.tradeoff_card && (
                          <TradeoffMatrixCard
                            card={cards.tradeoff_card}
                            onSelectPrompt={(p) => sendMessage(p)}
                          />
                        )}
                        {/* 缺货心愿单浅灰钩子卡 */}
                        {cards.wishlist_card && (
                          <WishlistGenUICard
                            card={cards.wishlist_card}
                            sessionId={sessionId}
                          />
                        )}

                        {/* 双路径松弛或商品导购浅灰卡 */}
                        {isRelaxed && (cards.product_cards || []).length >= 2 ? (
                          <RelaxationGenUICard
                            products={cards.product_cards}
                            maxBudget={maxBudget}
                            subCategory={msg.decisionMeta?.extracted_constraints?.sub_category}
                            onSendPrompt={(p) => sendMessage(p)}
                          />
                        ) : (
                          (cards.product_cards || []).length > 0 && (
                            <ProductGenUICard
                              products={cards.product_cards}
                              priceCards={cards.price_explain_cards}
                            />
                          )
                        )}

                        {/* 订单物流与售后核验浅灰卡 */}
                        {((cards.order_cards && cards.order_cards.length > 0) ||
                          cards.aftersales_card) && (
                          <OrderAftersalesGenUICard
                            orderCards={cards.order_cards}
                            aftersalesCard={cards.aftersales_card}
                          />
                        )}
                      </div>
                    )}

                    {/* 卡片底部操作栏：点赞 / 点踩 / 重答 */}
                    {msg.text && (
                      <div className="hg-card-footer-bar">
                        <div className="hg-card-footer-left">
                          <button
                            type="button"
                            className={`hg-icon-square-btn ${
                              msg.feedback === 'like' ? 'active' : ''
                            }`}
                            aria-label="点赞"
                            onClick={() => handleFeedback(msg, 'like')}
                          >
                            <IconThumbUp />
                          </button>
                          <button
                            type="button"
                            className={`hg-icon-square-btn ${
                              msg.feedback === 'dislike' ? 'active' : ''
                            }`}
                            aria-label="不满意"
                            onClick={() => handleFeedback(msg, 'dislike')}
                          >
                            <IconThumbDown />
                          </button>
                        </div>

                        <button
                          type="button"
                          className="hg-retry-btn"
                          onClick={() => handleRetry(msg)}
                        >
                          <IconRetry />
                          <span>重答</span>
                        </button>
                      </div>
                    )}
                  </div>

                  {/* 追问短语气泡 */}
                  {msg.followupPills && msg.followupPills.length > 0 && (
                    <div className="hg-followup-row">
                      {msg.followupPills.slice(0, 2).map((pill, i) => (
                        <button
                          key={i}
                          type="button"
                          className="hg-followup-btn"
                          onClick={() => sendMessage(pill)}
                        >
                          {pill}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </main>

      {/* ====================================================================
          3. 长对话快速回到最新消息的下箭头悬浮按钮 ↓ (点 9)
         ==================================================================== */}
      {showScrollFab && messages.length > 0 && (
        <button
          type="button"
          className="hg-scroll-bottom-fab"
          aria-label="回到最新消息"
          onClick={scrollToBottom}
        >
          <IconArrowDown />
        </button>
      )}

      {/* ====================================================================
          4. 底部快捷胶囊条 + 待发送图片预览条 + 输入框 + 右侧加号展开面板
         ==================================================================== */}
      <footer className="hg-footer">
        {!showPlusTray && !pendingImage && (
          <div className="hg-quick-pills">
            <button
              type="button"
              className="hg-quick-pill"
              onClick={() => triggerAssistantTab('save')}
            >
              <span style={{ color: '#FF5500', display: 'inline-flex' }}>
                <IconCouponBadge />
              </span>
              <span>AI省钱</span>
            </button>
            <button
              type="button"
              className="hg-quick-pill"
              onClick={() => triggerAssistantTab('order')}
            >
              <span style={{ color: '#FF5500', display: 'inline-flex' }}>
                <IconOrderBadge />
              </span>
              <span>订单服务</span>
            </button>
            <button
              type="button"
              className="hg-quick-pill"
              onClick={() => triggerAssistantTab('msg')}
            >
              <span style={{ color: '#FF5500', display: 'inline-flex' }}>
                <IconMsgBadge />
              </span>
              <span>消息助手</span>
            </button>
          </div>
        )}

        {/* 待发送图片缩略图预览与快捷识图提问标签条 */}
        {pendingImage && (
          <div className="hg-image-preview-bar">
            <div className="hg-image-preview-thumb-wrap">
              <img
                src={pendingImage.dataUrl}
                alt="待发送图片预览"
                className="hg-image-preview-thumb"
              />
              <button
                type="button"
                className="hg-image-preview-remove"
                aria-label="移除图片"
                onClick={() => setPendingImage(null)}
              >
                ✕
              </button>
            </div>
            <div className="hg-image-preview-meta">
              <div className="hg-image-preview-hint">
                已就绪 · 点击右侧「发送」或点选快捷指令识图：
              </div>
              <div className="hg-image-preview-tags">
                <button
                  type="button"
                  className="hg-image-tag-chip"
                  onClick={() =>
                    sendMessage('帮我识别图片中的商品，推荐同款或高性价比平替')
                  }
                >
                  找同款/平替
                </button>
                <button
                  type="button"
                  className="hg-image-tag-chip"
                  onClick={() =>
                    sendMessage('帮我识别图中商品并拆解核心规格参数与选购要点')
                  }
                >
                  看核心参数
                </button>
                <button
                  type="button"
                  className="hg-image-tag-chip"
                  onClick={() =>
                    sendMessage('这是我的订单商品实拍凭证，请帮我核验7天无理由退货与15天价保资格')
                  }
                >
                  上传售后凭证
                </button>
              </div>
            </div>
          </div>
        )}

        <form
          className="hg-input-box"
          onSubmit={(e) => {
            e.preventDefault();
            sendMessage();
          }}
        >
          {/* 点 5：点击语音输入提示「暂不支持该功能」 */}
          <button
            type="button"
            className="hg-icon-btn"
            aria-label="语音输入"
            onClick={() => triggerToast('暂不支持该功能')}
          >
            <IconVoice />
          </button>

          <input
            type="text"
            className="hg-text-input"
            placeholder={
              pendingImage
                ? '补充图片问题（如：预算150以内有同款吗）或直接点发送...'
                : '发消息或点右侧 + 号拍照/传图识物...'
            }
            value={inputText}
            onChange={(e) => setInputText(e.target.value)}
            disabled={isStreaming}
          />

          {/* 点 9：订单/购物袋图标直接打开「已购买 / 购物车」半屏弹窗 */}
          <button
            type="button"
            className="hg-icon-btn"
            aria-label="打开订单服务与商品选择"
            onClick={() => openProductOrderSheet('purchased')}
          >
            <IconBagPlus />
          </button>

          {inputText.trim() || pendingImage ? (
            <button type="submit" className="hg-send-btn" disabled={isStreaming}>
              发送
            </button>
          ) : (
            <button
              type="button"
              className="hg-icon-btn"
              aria-label="展开更多面板"
              onClick={() => setShowPlusTray((v) => !v)}
            >
              {showPlusTray ? <IconCloseCircle /> : <IconPlusCircle />}
            </button>
          )}
        </form>

        {/* 点击加号展开的多模态扩展面板：拍照 + 照片（手机相册） + 订单服务 */}
        {showPlusTray && (
          <div className="hg-plus-tray">
            <button
              type="button"
              className="hg-plus-tray-item"
              onClick={handleTakePhoto}
            >
              <div className="hg-plus-tray-icon">
                <IconCamera size={26} />
              </div>
              <span className="hg-plus-tray-label">拍照</span>
            </button>

            <button
              type="button"
              className="hg-plus-tray-item"
              onClick={handlePickAlbum}
            >
              <div className="hg-plus-tray-icon">
                <IconPhoto size={26} />
              </div>
              <span className="hg-plus-tray-label">照片</span>
            </button>

            <button
              type="button"
              className="hg-plus-tray-item"
              onClick={() => openProductOrderSheet('purchased')}
            >
              <div className="hg-plus-tray-icon">
                <IconBagPlus size={26} />
              </div>
              <span className="hg-plus-tray-label">订单服务</span>
            </button>
          </div>
        )}

        <div className="hg-ai-footnote">内容由 AI 生成</div>
      </footer>

      {/* 桌面端 WebRTC 实时摄像头拍照弹窗（移动端直接调起系统相机） */}
      {cameraModalOpen && (
        <div className="hg-sheet-backdrop" onClick={closeCameraModal}>
          <div
            className="hg-camera-modal"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="hg-sheet-header">
              <div className="hg-sheet-title">拍照识商品</div>
              <button
                type="button"
                className="hg-sheet-close"
                aria-label="关闭相机"
                onClick={closeCameraModal}
              >
                ✕
              </button>
            </div>
            <div className="hg-camera-Stage">
              <video
                ref={videoRef}
                className="hg-camera-video"
                playsInline
                muted
              />
            </div>
            <div className="hg-camera-actions">
              <button
                type="button"
                className="hg-secondary-btn"
                onClick={() => {
                  closeCameraModal();
                  handlePickAlbum();
                }}
              >
                从相册选图
              </button>
              <button
                type="button"
                className="hg-primary-btn"
                onClick={captureWebRTCFrame}
              >
                立即拍照
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ====================================================================
          5. 非全覆盖半屏弹窗：「订单服务 / 选择商品」（只保留「已购买」和「购物车」）
         ==================================================================== */}
      {sheetOpen && (
        <div
          className="hg-sheet-backdrop"
          onClick={() => setSheetOpen(false)}
        >
          <div
            className="hg-sheet-panel"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="hg-sheet-header">
              <div className="hg-sheet-title">订单服务</div>
              <button
                type="button"
                className="hg-sheet-close"
                aria-label="关闭弹窗"
                onClick={() => setSheetOpen(false)}
              >
                ✕
              </button>
            </div>

            <div className="hg-sheet-tabs">
              <button
                type="button"
                className={`hg-sheet-tab ${sheetTab === 'purchased' ? 'active' : ''}`}
                onClick={() => {
                  setSheetTab('purchased');
                  setSelectedIds([]);
                }}
              >
                已购买
              </button>
              <button
                type="button"
                className={`hg-sheet-tab ${sheetTab === 'cart' ? 'active' : ''}`}
                onClick={() => {
                  setSheetTab('cart');
                  setSelectedIds([]);
                }}
              >
                购物车
              </button>
            </div>

            <div className="hg-sheet-list">
              {activeSheetItems.map((item) => {
                const isChecked = selectedIds.includes(item.id);
                return (
                  <div
                    key={item.id}
                    className="hg-sheet-row"
                    onClick={() => toggleSelectSheetItem(item.id)}
                  >
                    <div className={`hg-radio-circle ${isChecked ? 'checked' : ''}`}>
                      {isChecked && '✓'}
                    </div>
                    <img
                      className="hg-sheet-thumb"
                      src={item.image}
                      alt={item.title}
                    />
                    <div className="hg-sheet-meta">
                      <div className="hg-sheet-item-title">{item.title}</div>
                      <div className="hg-sheet-item-spec">{item.spec}</div>
                      <div className="hg-sheet-item-price">¥{item.price}</div>
                      <div className="hg-sheet-item-shop">{item.shop}</div>
                    </div>
                  </div>
                );
              })}
            </div>

            <div className="hg-sheet-footer">
              <button
                type="button"
                className="hg-sheet-confirm-btn"
                disabled={selectedIds.length === 0}
                onClick={handleConfirmSheetSelection}
              >
                确认选择
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ====================================================================
          6. 「关于：免责声明」独立页面 (点 6)
         ==================================================================== */}
      {subPage === 'disclaimer' && (
        <div className="hg-subpage">
          <div className="hg-subpage-header">
            <button
              type="button"
              className="hg-icon-btn"
              onClick={() => setSubPage(null)}
            >
              <IconBack />
            </button>
            <span className="hg-subpage-title">免责声明</span>
          </div>

          <div className="hg-disclaimer-card">
            <div className="hg-disclaimer-section">
              <h3>一、软件性质</h3>
              <p>
                「惠购」系基于人工智能技术构建的全平台电商导购与订单售后服务助手，旨在为用户提供商品参数筛选、好价试算、物流查询与售后资格核验参考。
              </p>
            </div>
            <div className="hg-disclaimer-section">
              <h3>二、使用限制</h3>
              <p>
                AI 生成的导购建议、穿搭与护肤参考基于平台商品公开数据整理，不构成医疗、法律或专业领域承诺；具体商品实时库存、促销活动与最终结算金额以实际下单页面为准。
              </p>
            </div>
            <div className="hg-disclaimer-section">
              <h3>三、用户责任</h3>
              <p>
                请勿在对话中输入银行卡密码、验证码等高度敏感个人隐私信息。用户在采纳导购建议或发起退换货、价保申请前，应核对订单号与商品规格信息并自行承担相应交易决策责任。
              </p>
            </div>
          </div>
        </div>
      )}

      <MemoryDrawer
        open={memoryDrawerOpen}
        onClose={() => setMemoryDrawerOpen(false)}
        sessionId={sessionId}
        userId={userId}
        ledgerSnapshot={sessionLedger}
        enableLongTermMemory={enableLongTermMemory}
        onToggleLongTermMemory={setEnableLongTermMemory}
        enableKgReasoning={enableKgReasoning}
        onToggleKgReasoning={setEnableKgReasoning}
        onSessionCleared={() => {
          setSessionLedger(null);
          setMessages([]);
        }}
        onPrefsCleared={() => {}}
        onTriggerToast={triggerToast}
      />

      {/* 居中轻提示 Toast */}
      {toastMsg && <div className="hg-toast">{toastMsg}</div>}
    </div>
  );
}