# 模型试做记录 · #16958

- **目的**：交付前验证 `instruction.md` 足以让模型从零实现任务并通过判分（AC5）。
- **试做模型**：`claude`（任务作者同系列模型；在隔离目录 `.trial-16958/` 中仅依据 `instruction.md` 与 `starter/` 桩重新实现，不参考 `solution/` 代码）。
- **试做时间**：2026-12-26T01:27:06Z（UTC）。
- **环境**：Python 3.12.16 · sqlite3 · 无网络（pytest 夹具禁用 socket）。
- **输入**：`instruction.md`（6,356 字符）+ `starter/app/*`（192 字符）；估算 `tokens_in = ceil(chars/4) = 1637`。
- **产出**：`.trial-16958/app/logistics_recovery.py`（348 行，13,781 字符）；估算 `tokens_out = ceil(chars/4) = 3446`。
- **判分（全量）**：`HARBOR_WORKDIR=.trial-16958 python3 -m pytest tests/test_outputs.py` → **38 passed in 0.18s**（exit 0，耗时 0.51 秒）。
- **结论**：`instruction.md` 中的常量、异常、表结构、四类诊断码与边界（120s / 600s 含等号）、重复派单保留规则、孤儿优先级、改派负载与并列规则、`NO_COURIER` 日志码、游标单调与 `reconcile` 八状态计数足以复现判分行为；无需查看参考解。
- **对抗性 QA 暴露的题面缺口（已在试做前修复）**：初版题面未列 `get_cursor`、`ORPHAN_WAYBILL` 未覆盖 CREATED/UNASSIGNED、`NO_COURIER` 日志码与参考解不一致、`scan_region` 未声明 `bool`/非整数 limit 拒绝 —— 见 `docs/PROVENANCE.md`。
- **局限**：不是第三方盲测模型；tokens 为字符数估算（未接真实分词器）。
