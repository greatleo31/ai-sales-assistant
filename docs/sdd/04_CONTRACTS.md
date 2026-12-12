# 惠购 AI 导购系统 v2.0 正式契约规范 (Contracts Specification)

> **版本**：v2.0-SDD  
> **效力**：本文件为前后端联调、模型网关适配、数据生成校验与 TDD 自动化测试的唯一接口契约。

---

## 一、SSE 流式对话接口契约 (`POST /api/v1/chat/stream`)

### 1.1 请求体 (`ChatStreamRequest`)
```json
{
  "query": "string (1..2000 chars, 可选当 image_base64 非空时)",
  "session_id": "string (default: 'default-session')",
  "user_id": "string | null (用于跨会话偏好记忆与 PBAC 订单校验)",
  "history": [{"role": "user | assistant", "content": "string"}],
  "retrieval_mode": "hybrid_rerank | hybrid_rrf | bm25_only | dense_only",
  "allow_remote_llm": true,
  "allow_remote_embedding": false,
  "refresh_jev": false,
  "enable_kg_reasoning": true,
  "enable_long_term_memory": true,
  "image_base64": "string | null",
  "voice_input_enabled": false,
  "rtc_room_id": "string | null"
}
```
> **大破大立变更**：废除 `tenant_id` 多租户隔离逻辑；保留字段默认按 `platform_huigou` 处理或向后忽略，不再做多店铺过滤。

### 1.2 SSE 事件序列（严格有序，Fetch + ReadableStream 消费）
1. `event: decision_meta`
   - 包含核心路由字段：`message_id`, `session_id`, `primary_intent`, `intent_confidence`, `confidence_tier`, `need_rag`, `handoff_guard`, `decision_source`, `fallback_triggered`, `constraint_status` (`satisfied | relaxed | none`), `sub_category`, `decision_ledger` (持久化账本完整快照), `memory_stats` (`turn_count`, `active_turns`, `archived_turns`, `applied_preferences`), `kg_trace_summary` (场景/机理/跳数)。
2. `event: agent_status`
   - 阶段进度指示：`{"status": "analyzing | kg_reasoning | retrieving | generating | verifying", "text": "..."}`。
3. `event: ui_cards`
   - 结构化交互卡片集合（100% 后端真源生成，LLM 无权修改数值）：
     - `product_cards`: `ProductCard[]`
     - `price_explain_cards`: `PriceExplainCard[]`
     - `kg_reasoning_card`: `KGReasoningCard | null` (**新增**)
     - `tradeoff_card`: `TradeoffMatrixCard | null` (**新增**)
     - `order_cards`: `OrderCard[]`
     - `aftersales_card`: `AftersalesCard | null`
     - `arbitration_card`: `ArbitrationDecision | null`
     - `handoff_card`: `HandoffCard | null`
     - `wishlist_card`: `WishlistCard | null`
     - `citations`: `Citation[]`
4. `event: text_delta`
   - 经过 `StreamOrderAligner` + `SlidingWindowStreamFilter` 净化后的文本分片：`{"delta": "..."}`。
5. `event: grounding_patch` (**新增 · 线上幻觉自愈帧，仅触发拦截时发送**)
   - 若流尾实时 L3 门控检出未接地数值、违禁词或越权承诺：
     `{"action": "replace | append_notice", "violations": [...], "safe_text": "..."}`。
6. `event: ui_cards_sync` (**新增 · 卡片原子对齐帧**)
   - 依据最终文本中 `[[SKU:id]]` 与品牌提及先后顺序原子重排后的 `product_cards` 与 `price_explain_cards`，确保图文顺序 100% 一致。
7. `event: followup_pills`
   - `{"pills": ["...", "...", "..."]}`（最多 3 个可执行追问胶囊）。
8. `event: telemetry`
   - 完整遥测指标：含 `ttft_ms`, `total_rtt_ms`, `prefix_cache_aligned`, `static_prefix_md5`, `llm_input_tokens`, `llm_output_tokens`, `llm_cached_tokens`, `gateway_node`, `kg_hops`, `memory_window_turns`, `hallucination_guard_passed`, `hallucination_violations_count`。
9. `event: done`
   - `"[DONE]"`。

---

## 二、新增核心卡片与记忆/治理接口契约

### 2.1 `KGReasoningCard`（知识图谱因果推导卡）
```json
{
  "card_type": "kg_reasoning_card",
  "scenes": ["水下游泳/泳池训练场景"],
  "mechanisms": ["2.4GHz蓝牙水下剧烈衰减机理：必须具备高等级防水与机内本地存储MP3离线播放"],
  "derived_constraints": ["storage_gb >= 4", "battery_mp3_h > 0", "waterproof_rating in [ip68, ipx8]"],
  "excluded_items": ["neckband_in_ear"],
  "triple_paths": [["scene:underwater_swimming", "REQUIRES_MECHANISM", "mech:bt_attenuates_in_water"]],
  "search_kernel": "astar | deterministic_kg",
  "hops": 3
}
```

### 2.2 `TradeoffMatrixCard`（多品权衡对比矩阵卡）
```json
{
  "card_type": "tradeoff_card",
  "sub_category": "gan_charger",
  "candidates": [
    {"sku_id": "SKU-3C-010", "tier": "首选", "final_price": 129.0, "specs": {"power_w": 100, "ports": 3}, "caveat": "价格高出预算，体积略大"},
    {"sku_id": "SKU-3C-011", "tier": "备选 1", "final_price": 45.0, "specs": {"power_w": 65, "ports": 2}, "caveat": "双口总功率65W，不支持三设备满速同充"}
  ],
  "key_diffs": ["功率差 +35W（100W vs 65W）", "接口差 +1口（3口 vs 2口）", "价格差 +¥84.0"],
  "decision_advice": "多设备同步大功率快充选首选款；严控预算且日常双充选备选 1。"
}
```

### 2.3 记忆管理与治理 API（新增 / 重构）
- `GET /api/v1/memory/session/{session_id}`：查询当前会话 `DecisionLedgerState`、轮次计数与压缩摘要快照。
- `DELETE /api/v1/memory/session/{session_id}`：重置会话账本与上下文缓存。
- `GET /api/v1/memory/preferences?user_id=...`：查询指定用户持久化长期偏好与禁忌黑名单（供 H5 记忆抽屉透明展示）。
- `DELETE /api/v1/memory/preferences?user_id=...&key=...`：一键清除全部或指定长期偏好记忆。
- `GET /api/v1/admin/kg-stats`：返回编译后的 KG 节点数、三元组数、场景数、机理数、21 子类目覆盖与多跳基准命中指标。
- `GET /api/v1/admin/hallucination-audits`：返回线上实时 L3 幻觉门控拦截率、违规类型分布与自愈明细列表。
- **已清理废除接口**：移除 `/api/v1/tenants/public`、`/api/v1/admin/tenants`、`/api/v1/admin/tenants/{id}/rotate-key`（全面落地单一自营平台 `platform_huigou`）。

---

## 三、MMSP 模型网关契约 (`app/core/llm_gateway.py`)

- 使用官方 `mmsp.AutoLLMClient`：
  - `client_type="mmsp"`
  - `base_url=settings.llm_primary_base_url`（默认 `https://go.penguin.ooo/api/v1`）
  - `api_key=settings.llm_primary_api_key`
  - 生成模型：`deepseek-flash`，配置 `UniConfig(system_prompt=static_prefix, thinking_level="none", prompt_caching="enable", session_id=session_id)`。
  - 消息列表：`messages` 仅含纯净历史轮次与当前 `user` 组装消息（全部采用 `{"role": ..., "content_items": [{"type": "text.done", "text": ...}]}`；附图时追加 `{"type": "image_url.done", "image_url": data_url}`）。
  - 流式事件解析：从 `delta` 事件的 `text.delta` 消费增量文本；仅从唯一的 `stop` 事件读取 `usage_metadata`（`cached_tokens`, `prompt_tokens`, `thoughts_tokens`, `response_tokens`）。
  - 向量模型：`gemini-embedding-2`（`embedding_config={"dimensions": 1024}`），从 `embedding.done` 读取 1024 维向量。
  - 异常兜底：捕获 `MMSPError`（含 `UpstreamError`、`IncompleteStreamError`、`EmptyResponseError`）及 `asyncio.TimeoutError`，立即记录熔断失败计数并回落确定性合成器。

---

## 四、数据目录与自洽性契约 (`validate_catalog.py`)

- **SKU 总量与配额**：**110 SKUs / 21 Sub-Categories**（`3c_digital=48` [9 类], `apparel=32` [6 类], `beauty=30` [6 类]）。
- **冲突对真源**：`data/conflict_pairs.json` 包含 **C1–C8** 共 8 组冲突对，每组必须满足三条铁律（交集=0、Path A 满足全部规格且最低价、Path B 满足预算且数值归一化 Closeness 唯一第 1）。
- **图片与向量**：110 条 SKU 均拥有本地有效 JPEG 文件（`data/images/{sku_id}.jpg`，`\xff\xd8\xff` 魔数，HTTP 200）及 1024 维 `halfvec` 向量镜像（`data/local_vector_store.db`）。
- **标量与 Nullable 铁律**：数值型规格纯 `int/float`（无单位无 `+`）；枚举型规格取自 `spec_registry.json` 封闭词表；允许 `nullable: true` 的维度缺失时严格置 `null`，`retrieval_text` 标注“待核验”，禁止均值填充。

---

## 五、UI/UX 反 AI 味契约 (`DESIGN.md` 强制门禁)

- H5 样式表命名 `h5-frontend/src/styles/huigou-mobile.css`（废除 `ios27-glass.css`）。
- H5 与 Admin 源码中 **严禁** 出现 `backdrop-filter`（玻璃拟态）、紫蓝渐变（`#667eea` 等）、业务 Emoji 图标，所有图标采用内联 SVG 矢量图标。
- H5 严禁渲染开发者底层调试字段（`static_prefix_md5`, `jev_rtt_ms`, `recall_channels`, `static_ratio_pct`）。
- H5 与 Admin 均采用 `oklch()` 语义色板、正文行高 `>= 1.8`、不对称比例布局与留白梯度，严格禁止满屏 11px 灰字注释。
