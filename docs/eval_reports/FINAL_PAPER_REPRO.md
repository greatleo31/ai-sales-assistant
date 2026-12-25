# 《人工智能》期末课程论文实验与图表复现指南

本指南记录论文《面向垂直电商的可信神经-符号多跳推理与幻觉抑制系统》在分支 `feat/course-final-paper` 下的全部离线可复现命令。

## 1. 环境依赖

除主仓 `requirements.txt` 外，论文数值实验与学术图表生成需安装 `docs/eval_reports/requirements-paper.txt` 中列出的科学计算与绘图包（已在 Python 3.13.9 / Windows 11 实测通过）：

```bash
pip install -r requirements.txt
pip install -r docs/eval_reports/requirements-paper.txt
```

## 2. 复现四组量化实验

```bash
python -B scripts/run_final_paper_benchmarks.py
```

- 产物：`docs/eval_reports/final_paper_benchmark_results.json`
- 隔离约定：`run_final_paper_benchmarks.py` 与 `test_final_paper_modules.py` 在导入审计服务前自动将 `HUIGOU_ANALYTICS_DB_PATH` 重定向至临时目录 SQLite 并于结束时清理，不改动 `data/admin_analytics.db` 与 `data/eval_results_summary.json`。

## 3. 重新生成五张数据与架构配图

```bash
python -B scripts/generate_final_paper_figures.py
```

- 产物：`docs/eval_reports/paper_figures/fig1_*.png` 至 `fig5_*.png`（300 DPI，全部实验数字均直读 `final_paper_benchmark_results.json`）。
- 说明：`docs/eval_reports/paper_figures/fig6_dual_ui_showcase.png` 为启动双端 Web 服务后通过浏览器独立截取的实拍拼图，不由上述绘图脚本生成。

## 4. 回归测试与单一真源校验

```bash
python -B -m unittest scripts/test_final_paper_modules.py scripts/test_kg_search_stage1.py scripts/test_reasoning_core.py scripts/test_sdd_hallucination_and_mmsp.py
python -B scripts/validate_catalog.py
```

## 5. 启动双端 Web 系统体验

```bash
python -B -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

- 健康检查：`http://127.0.0.1:8000/health`
- C 端移动导购页：`http://127.0.0.1:8000/h5/`
- B 端运营治理中台：`http://127.0.0.1:8000/admin/`
