# 里程碑拆解与依赖图 · #16958

## 依赖图（Mermaid）

```mermaid
graph TD
  M1["M1 环境与表结构骨架<br/>check_env.py + validate_structure.py"]
  M2["M2 派单与四类诊断<br/>pytest -k 'diagnose or stale or courier_lost or duplicate or orphan'"]
  M3["M3 重复派单清理与孤儿解绑<br/>pytest -k 'duplicate or orphan or cancel'"]
  M4["M4 改派与人工封顶<br/>pytest -k 'reassign or manual or no_courier'"]
  M5["M5 断点巡检、对账与幂等<br/>pytest -k 'scan or cursor or reconcile or idempotent'"]
  M6["M6 判分测试、变异、审计与文档<br/>sh scripts/run.sh"]
  M1 --> M2
  M2 --> M3
  M2 --> M4
  M3 --> M5
  M4 --> M5
  M4 --> M6
  M5 --> M6
```

## 里程碑与检查点

| 里程碑 | 依赖 | 检查点 | 检查命令 | 估算（分钟） |
|---|---|---|---|---|
| M1 环境与表结构骨架 | — | Python ≥ 3.12、SQLite ≥ 3.35、关键文件齐全；task.yaml / instruction.md / validate_structure.py 通过 | `python3 environment/check_env.py && python3 scripts/validate_structure.py` | 90 |
| M2 派单与四类诊断 | M1 | 心跳 120 等号边界、停滞 600 等号边界、四类诊断码精确、(waybill_id, code) 排序稳定 | `python3 -m pytest tests/test_outputs.py -k 'diagnose or stale or courier_lost or duplicate or orphan' -q` | 90 |
| M3 重复派单清理与孤儿解绑 | M2 | 只留匹配 courier_id 的 PENDING（无匹配留最早）、其余 CANCELLED_DUPLICATE、孤儿置 UNASSIGNED | `python3 -m pytest tests/test_outputs.py -k 'duplicate or orphan or cancel' -q` | 90 |
| M4 改派与人工封顶 | M2 | 最少负载改派、并列按 id、无骑手 UNASSIGNED + NO_COURIER、attempts>3 进 FAILED_MANUAL | `python3 -m pytest tests/test_outputs.py -k 'reassign or manual or no_courier' -q` | 90 |
| M5 断点巡检、对账与幂等 | M3, M4 | scan_region 分页过滤终态、CursorRegression、reconcile 八状态计数、recover 二次幂等 | `python3 -m pytest tests/test_outputs.py -k 'scan or cursor or reconcile or idempotent' -q` | 90 |
| M6 判分测试、变异、审计与文档 | M4, M5 | 空提交失败、参考解通过、全部变异被杀、ruff/mypy 0 | `sh scripts/run.sh` | 150 |

依赖边（7 条）：M1→M2, M2→M3, M2→M4, M3→M5, M4→M5, M4→M6, M5→M6（与 `milestones.json` 的 `edges` 一致）。

## 遥测记录

`scripts/run_milestones.py` 按拓扑序回放每个里程碑的检查命令，并写出 `docs/run-telemetry.jsonl`；
每行包含 `milestone_id, timestamp, started_at, finished_at, wait_ms, tokens_in, tokens_out, agent_turns`
（另附 `check`, `exit_code`, `duration_ms`, `mode`）。回放为确定性 shell / pytest 工作，不调用 LLM，
因此 token 与 turn 计数为 0；`wait_ms` 记录检查前的外部等待（回放无等待，为 0）；
`started_at`/`finished_at`/`timestamp` 为真实 UTC 时间戳，`duration_ms` 为实测耗时。
