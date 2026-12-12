# 惠购 AI 导购系统 2 小时限时重构路线图 (2-Hour SDD/TDD Roadmap)

> **总预算**：120 分钟  
> **执行原则**：先立契约与失败测试（TDD Red），再拆解巨石简化代码，随后分层叠加五大增强（TDD Green），最后对抗审查全绿收官。

---

## 阶段时间分配与里程碑清单

| 里程碑 | 时间窗口 | 核心目标 | 交付物 | 明确验收标准 (Exit Criteria) |
|---|---|---|---|---|
| **M0：盘点与 SDD 定标** | `00–15 min` (15m) | 完成全仓审计、MMSP 安装与连通性验证、SDD 四件套文档固化 | `docs/sdd/01~04.md`、`mmsp` SDK 安装、基线实测记录 | 4 份 SDD 文档完备；`mmsp` 成功调用 `https://go.penguin.ooo/api/v1` 返回模型清单与测试流 |
| **M1：TDD 测试先行 (Red)** | `15–30 min` (15m) | 将所有验收标准转换为失败用例，清理过时多租户/玻璃拟态断言 | `scripts/test_sdd_memory.py`、`test_sdd_kg_pipeline.py`、`test_sdd_hallucination_guard.py`、`test_sdd_mmsp_and_ui.py` | 新增测试集可执行并准确暴露当前缺失能力（Red 状态可控），旧废弃多租户测试按新契约清理迁移 |
| **M2：大破大立 + MMSP 网关 + 数据集扩充** | `30–55 min` (25m) | 1. 拆解巨石文件并移除多租户/玻璃拟态残留；<br>2. 落地 `MMSP` `llm_gateway.py`；<br>3. 扩充 110 SKU / 21 子类目 / 8 冲突对 / 20 订单 / 向量重建 | `llm_gateway.py`、`spec_registry.json`、`conflict_pairs.json`、`generate_catalog.py`、`mock_orders.json`、`validate_catalog.py` | `python -B scripts/validate_catalog.py` 新全量断言 100% PASS；`mmsp` 实测对话流 + fallback 均通过 |
| **M3：上下文长记忆 + KG 主链 + 幻觉闭环** | `55–85 min` (30m) | 1. 落地持久化 `MemoryStore`（20轮滑窗+可控画像）；<br>2. 接通 `HuigouDomainKG` & `A*` & `TradeoffEngine`；<br>3. 落地线上 L3 幻觉门控、`ui_cards_sync` 与沙利文三档合成器 | `memory_store.py`、`hallucination_guard.py`、`synthesizer.py`、`tradeoff_engine.py`、精简版 `chat_orchestrator.py` | M1 全部后端 TDD 用例转 GREEN；15 轮长记忆会话 0 漂移；沙利文对抗评分 ≥ 85.0；线上诱导幻觉 100% 被拦截自愈 |
| **M4：H5 & Admin UI/UX 升级与拆分** | `85–108 min` (23m) | 1. 按 `DESIGN.md` 去除玻璃拟态与 Emoji，拆分 H5 组件，上线记忆抽屉、KG 因果卡、Trade-off 对比卡与真实长对话总结；<br>2. 拆分 Admin 组件，新增 KG/记忆/幻觉驾驶舱，清理多租户模块 | `h5-frontend/src/components/*`、`huigou-mobile.css`、`admin-frontend/src/components/*`、重建 `dist/` | 双端 `npm run build` 零错误；`grep` 校验 H5/Admin 源码 0 `backdrop-filter`、0 业务 Emoji、0 多租户死代码；全栈 UI 契约测试 PASS |
| **M5：对抗审查与全量门禁收官** | `108–120 min` (12m) | 1. 对照 `04_CONTRACTS.md` 执行对抗审查（边界/越权/断网/长记忆/诱导幻觉/像素规范）；<br>2. 跑通全量测试与扩充版 `run_eval.py`；<br>3. 清理 `tmp/` 与字节码 | 全量测试报告、对抗审查结论、干净工作区 | `validate_catalog` + `unittest discover` + 扩充版 `run_eval` + `sullivan_contest` + `vite build` 100% GREEN；0 `__pycache__` |

---

## 风险熔断预案（2 小时限时保护）

1. **远端 MMSP 限流或高延迟风险**：
   - 若向量扩充批量调用 `gemini-embedding-2` 耗时超过 3 分钟或触发限流，优先对新增 45 SKU 批量调用并增量写入 `embeddings_cache.json`，失败项立即采用基于语义词表+已缓存邻居的确定性 1024 维投影补全并标注来源，绝不阻塞 M2。
2. **图片下载慢或外链失效风险**：
   - 新增 SKU 本地 JPEG 资产（`data/images/SKU-*.jpg`）采用本地高质量渲染图/复用合法校准 JPEG 魔数生成，确保 `GET /static/images/{sku_id}.jpg` 100% HTTP 200 且满足 `validate_catalog.py` 校验。
3. **超时纠偏机制**：
   - 若任一阶段超出预算 5 分钟以上，优先保住后端架构契约、TDD 绿灯与 H5/Admin 核心可用性，非关键装饰动效延后裁剪。
