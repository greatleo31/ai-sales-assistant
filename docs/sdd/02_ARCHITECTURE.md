# 惠购 AI 导购决策 Agent 技术架构设计文档 (Architecture Design)

> **版本**：v2.0-SDD  
> **设计原则**：高内聚低耦合、单一真源（SSOT）、确定性硬锁护航概率推理、边界清晰可测

---

## 一、大破大立：简化与重构策略（Simplify First）

在增强之前，先拆解当前 5 个超长巨石文件并清理历史冗余，将单一模块控制在清晰职责边界内：

1. **废弃与清理（Sunset Archive）**：
   - **移除多租户伪隔离**：下线 `tenants` 表操作与 `/api/v1/tenants/public`、`/api/v1/admin/tenants*` 多店铺隔离路径，统一平台身份为 `platform_huigou`（`admin_analytics_service.py` 减重）。
   - **移除玻璃拟态与伪数据**：删除 `ios27-glass.css` 及内联 Emoji；删除 H5 `runLongConversationSummary` 假订单字符串（改由后端/真实记忆账本驱动总结）；删除未使用的前端旧占位数据依赖。
2. **后端模块化拆解**：
   - `app/core/llm_gateway.py`：独立承载 **MMSP SDK (`AutoLLMClient`)** 统一适配器、`EWMALatencyRouter` 与无锁三态熔断器（`CLOSED / OPEN / HALF_OPEN`）。
   - `app/core/memory_store.py`：独立承载持久化 `DecisionLedgerState`（SQLite + 内存双写）、20 轮分级对话窗口与可控用户长期偏好/禁忌（`UserPreferenceProfile`）。
   - `app/core/hallucination_guard.py`：独立承载线上实时 L1/L2/L3 核验器、沙利文 R1/P3/U2 自愈引擎、`StreamOrderAligner` 与 `SlidingWindowStreamFilter`。
   - `app/core/synthesizer.py`：独立承载确定性零幻觉话术合成器（含沙利文三档 + 【代价与注意事项】+【条件改变句】+ KG 机理解释）。
   - `app/core/chat_orchestrator.py`：收敛为纯粹 7 阶段状态机调度中枢（目标 ≤ 650 行）。
   - `app/reasoning/tradeoff_engine.py`：独立承载多商品确定性物理量纲 Diff 与 Trade-off 取舍矩阵计算。
   - `app/services/analytics_repo.py` & `app/services/eval_hub_service.py`：拆解 `admin_analytics_service.py`（2147 行）为「运营审计仓储」与「评测中心双写执行器」。

---

## 二、目标系统分层架构（Target Architecture）

```text
+---------------------------------------------------------------------------+
| 1. 双端人机交互层 (DESIGN.md 纯净扁平 oklch 规范)                           |
|  - C 端 H5 (/h5/): 流式对话 + 记忆状态抽屉 + KG 因果链卡 + Trade-off 对比卡 |
|  - B 端 Admin (/admin/): 运行概览 + Trace 审计 + KG/记忆/幻觉驾驶舱 + 评测   |
+-------------------------------------+-------------------------------------+
                                      | POST /api/v1/chat/stream (Fetch SSE)
                                      v
+---------------------------------------------------------------------------+
| 2. 网关安全与编排层 (FastAPI + ChatOrchestrator)                          |
|  - Stage 0: RateLimiter(20 RPM) + PIIVault 双向脱敏 + ContentGuard L0 熔断  |
|  - Stage 1: MemoryStore 加载持久化账本 & 用户偏好 + 20 轮分级历史组装       |
|  - Stage 2: 并发感知: Jev System One (Fail-Closed) + ConstraintExtractor   |
|  - Stage 3: KG + RAG 双轨协同检索 / OrderTools 168h-360h + HybridArbitrator |
|  - Stage 4: CandidateLock 集合代数锁定 + TradeoffEngine 矩阵生成           |
|  - Stage 5: MMSP 流式生成 (`AutoLLMClient(client_type="mmsp")`)           |
|  - Stage 6: 线上 L3 幻觉门控 + 卡片序列原子对齐 (`ui_cards_sync`) + 落库    |
+-------------------------------------+-------------------------------------+
          |                           |                           |
          v                           v                           v
+-------------------+   +---------------------------+   +-------------------+
| 记忆持久化引擎     |   | 知识图谱与混合检索引擎     |   | MMSP 统一模型网关  |
| MemoryStore       |   | DomainKG + A* + HybridRAG |   | AutoLLMClient     |
| - SessionLedger   |   | - 场景->机理->约束推理     |   | - mmsp / deepseek |
| - UserPreferences |   | - 硬过滤 -> 双路径松弛     |   | - gemini-embedding|
| - 16~20轮滑窗摘要  |   | - BM25+halfvec+RRF+Rerank |   | - EWMA + 三态熔断 |
+-------------------+   +---------------------------+   +-------------------+
```

---

## 三、五大核心升级详细设计

### 1. 上下文与成熟记忆长度架构 (`MemoryStore` + `HierarchicalContextHarness`)
- **跨轮账本真实持久化**：每轮开始前从 SQLite `session_ledgers`（带内存热缓存）读取 `DecisionLedgerState`，演进后写回。彻底修复此前每轮传 `current_ledger=None` 导致的账本失忆。
- **合理记忆长度配比（目标 16~20 轮不衰减）**：
  - **Working Memory（工作账本，<120 tokens）**：锁定品类、预算上下限、硬规格槽位、负向排除项、当前焦点 SKU、已评估列表、已归档列表、KG 激活机理。
  - **Active Window（最近 8 轮 / 16 条高保真对话）**：作为标准 `messages` 列表送入 MMSP 模型，保留完整语境连贯性，消除此前 H5 `slice(-6)`（仅 3 轮）的健忘症，同时去除在 `user` 文本里重复拼接 `active_history` 的双倍 Token 浪费。
  - **Archived Summary（第 9~20 轮结构化压缩）**：对滑出 8 轮窗口的旧对话按轮提取 `{turn_id, intent, sub_category, constraints_delta, key_skus}` 极简事实备忘注入动态后缀，不占用多轮原始对话注意力。
- **跨会话用户偏好/禁忌记忆（`user_preference_memory`）**：
  - 仅在用户显式表达长期体征/禁忌（如“我是干敏皮”、“对水杨酸过敏”、“不习惯入耳式耳机”、“笔记本是 17 寸游戏本”）且未开启隐私无痕模式时记录（经 `PIIVault` 过滤）；
  - 新开会话同一 `user_id` 时作为软偏好或负向排除条件静默注入，并支持 `GET/DELETE /api/v1/memory/preferences` 在 H5 侧边抽屉透明查看与一键清除。

### 2. 知识图谱主链融合 (`HuigouDomainKG` + `AStarSearchKernel`)
- **编译与热重载**：系统启动编译 `spec_registry.json`（21 子类目）+ `ecommerce_catalog`（110 SKU）+ `platform_rules.json` + 25+ 领域场景因果公理（`scene -> mechanism -> spec/exclusion`），编译耗时 <5ms。
- **主链双向赋能**：
  1. **隐式需求因果补全**：用户输入“刷酸脸颊泛红怎么办”、“宿舍敲代码怕吵室友”、“游泳水下听歌”时，`KG` 自动识别场景并激活因果机理，推导隐式硬约束（如 `storage_gb >= 4`, `waterproof_rating in [ip68, ipx8]`, 排除 `clicky` / `salicylic_acid`）注入 `ConstraintExtractor` 结果。
  2. **多跳协同松弛**：当经典双路径松弛（Path A/B）在多维复杂约束下需要细粒度步进折中时，调用 `AStarSearchKernel` 沿 `RELAXES_TO` 阶梯求解最小归一化损失方案，并生成白盒路径 `kg_reasoning_card`（包含命中场景、物理机理、因果三元组路径与排除依据）。
  3. **多品权衡矩阵 (`tradeoff_engine.py`)**：针对候选 Top 2~3 款商品，基于 `spec_registry.json` 量纲自动计算物理差异与【首选 / 备选 1 / 备选 2】代价取舍，杜绝 LLM 张冠李戴。

### 3. 数据集系统性扩大（SSOT 驱动）
- **商品目录**：从 65 SKU / 18 子类目扩展至 **110 SKU / 21 子类目**：
  - `3c_digital`（9 子类目，48 SKU）：新增 `smart_watch`（智能运动手表，支持防水等级/续航/GPS），补齐 `power_bank`、`usb_hub_cable`、`mechanical_keyboard` 等 SKU 密度；
  - `apparel`（6 子类目，32 SKU）：新增 `sun_protection_clothing`（防晒衣，UPF/透气/克重），丰富各克重梯度；
  - `beauty`（6 子类目，30 SKU）：扩充 `lip_balm`、`b5_serum`、`salicylic_pads`、`sunscreen`、`facial_cream`、`amino_cleanser` SKU 梯度。
- **冲突对**：`conflict_pairs.json` 从 C1–C5 扩充至 **C1–C8**（覆盖新增类目与多维矛盾）。
- **订单与评测**：`mock_orders.json` 扩至 **20 笔订单**（覆盖 `pending`/`shipped`/`delivered`/`refunded` 终态防套利、`is_opened` 边界、168h/360h 临界）；评测集扩至 **80 单轮 + 15 组长多轮（含 10~15 轮跨类目/槽位修正/记忆追溯会话）+ 42 题 KG 多跳基准**。

### 4. 幻觉策略全链路闭环
- **事前**：`BOUNDARY_MARKER` 静态宪法冻结 + 候选真源（含 nullable “待核验”显式标记）注入。
- **事中**：MMSP 流式输出同时经过 `StreamOrderAligner`（剥离 `[[SKU:xxx]]` 并记录文本出场序）与 `SlidingWindowStreamFilter`（拦截 HTML/LaTeX/神券词/System 泄露）。
- **事后实时 L3 门控（`HallucinationGuard.verify_and_heal`）**：
  - 流式文本收尾前，执行在线 `assert_l3_semantic_grounding` 与能力越界校验：提取生成文本中的商业数值集合 $S_{\text{text}}$，校验 $S_{\text{text}} \subseteq S_{\text{context}}$（含候选价/原价/直降/规格/订单实付/标准规则常数）；
  - 若发现未接地数值、虚构券、越权承诺或违背 nullable 规则，记录一条真实 `hallucination_audit_logs` 拦截事件，立即下发 `event: grounding_patch` 对错误片段做确定性安全纠偏，并下发 `event: ui_cards_sync` 将已呈现的 `product_cards` 顺序原子同步至与正文 100% 一致；
  - 降级时，增强版 `synthesizer.py` 输出符合沙利文 U2 的【首选/备选1/备选2】+【代价与注意事项】+【条件改变句】，从根源消除离线合成低分问题。

### 5. 双端 UI/UX 升级（严格遵循 `DESIGN.md`）
- **C 端 H5 (`/h5/`)**：
  - 样式表迁移为 `huigou-mobile.css`，移除 `backdrop-filter` 玻璃拟态与 Emoji，保留 `oklch()` 暖橙白设计语言、横滑吸附与无障碍对比度；
  - 新增 **「会话记忆与偏好」抽屉**（实时查看当前锁定类目/预算/排除项、长期偏好及一键清空按钮）；
  - 新增 **`KGCausalCard`**（展示因果推导路径与排除机理）、**`TradeoffMatrixCard`**（确定性参数差异对比表）、**真源核验角标**（展示 `L3 核验通过` / `图谱推导` 状态，无开发者底层字段）；
  - 修复历史滑窗限制：发送完整必要会话标识与最近 16 轮上下文给后端 `MemoryStore`。
- **B 端 Admin (`/admin/`)**：
  - 拆分为 7 个职责清晰的 React 组件，保留核心业务观测闭环并新增 **「知识图谱、记忆与幻觉治理」驾驶舱**：展示 21 子类目/110 SKU 覆盖度、KG 场景机理命中统计、长对话记忆槽位压缩率、线上 L3 幻觉拦截次数与审计明细。

---

## 四、边界、健壮性与可维护性保证

1. **边界**：单个核心 Python 文件控制目标 ≤ 700 行（生成器/全量校验脚本除外）；接口边界严格以 Pydantic Schema 校验；跨用户订单访问强制 PBAC `403`。
2. **健壮性**：MMSP 网关遇到 `UpstreamError`、`IncompleteStreamError`、`EmptyResponseError` 或网络超时，最多重试 1 次（仅首 Token 前）随后立即触发熔断并平滑切换至增强确定性合成器，保证 **0 未捕获异常**。
3. **可维护性**：所有新增子类目、规格枚举、冲突对、KG 场景公理均遵循 **SSOT 单点注册原则**（改 `spec_registry.json` + 重新编译即可自动反映到提取器、KG、校验脚本与前后端文案映射）。
