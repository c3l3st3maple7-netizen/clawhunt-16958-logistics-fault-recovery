# Harbor 任务环境 · #16958 物流调度故障诊断与恢复：派单停滞定位、骑手失联改派、重复派单清理与区域断点巡检

- 类型：故障诊断与恢复 · 领域：物流调度 · 难度：expert · 超长程（Ultra Long Horizon，估算 18h / 72h 窗口）
- 运行时：Python 3.12.16 + SQLite（标准库 `sqlite3` 单文件），**无网络、无第三方运行期依赖**
- 入口：`sh scripts/run.sh`（版本 → 结构校验 → 空提交必失败 → 参考解注入 → 变异测试 → 参考解 pytest -v → ruff → mypy）

## 目录（1:1 文件清单）

| 路径 | 说明 |
|---|---|
| `task.yaml` | Harbor 任务定义（id=16958、expert、harbor、grading 开关） |
| `instruction.md` | 完整任务说明（背景、逐字公共 API 与常量、6 条目标、异常与边界、判分、交付物） |
| `milestones.json` | 6 个里程碑拆解、`depends_on` + 显式 `edges`（7 条）、每里程碑检查点/检查命令、遥测字段与 `log_path` |
| `docs/dag.md` | 依赖图（Mermaid）+ 里程碑检查点表 + 遥测说明 |
| `environment/README.md` | 运行时/网络/依赖说明与复现步骤 |
| `environment/requirements-dev.txt` | 仅判分工具：`pytest>=8`、`ruff>=0.5`、`mypy>=1.10`、`PyYAML>=6.0` |
| `environment/check_env.py` | 运行时自检（Python ≥ 3.12、sqlite ≥ 3.35、关键文件与判分工具齐全） |
| `starter/app/{__init__,logistics_recovery}.py` | 空提交骨架（`NotImplementedError` 桩） |
| `solution/solve.sh` + `solution/app/{__init__,logistics_recovery}.py` | 参考解注入脚本与完整参考实现 |
| `tests/test_outputs.py` | 判分测试（包级检查 + 行为/边界/对抗性用例，含禁网夹具） |
| `scripts/run.sh` | 一键 gates（`100755`），结果写入 `docs/test-results.txt`（已脱敏绝对路径） |
| `scripts/validate_structure.py` | 结构/DAG/遥测/审计/许可/变异/确定性/参数化 SQL 静态校验 |
| `scripts/mutation_check.py` | 变异测试：12 个语义变异体全部被杀 → `docs/mutation_report.json` |
| `scripts/run_milestones.py` | 按拓扑序回放里程碑检查并写 `docs/run-telemetry.jsonl` |
| `docs/SOURCES.md` / `docs/PROVENANCE.md` / `LICENSE` | 来源与授权说明、可追溯性与授权全文 |
| `docs/audit_record.json` / `docs/model-trial.md` / `docs/anti-cheat-audit.md` | 模型试做（completed/passed）与反作弊审计（6 项 pass） |
| `docs/test-results.txt` / `docs/mutation_report.json` / `docs/run-telemetry.jsonl` | 实测产物（每次 gate 重新生成） |
| `.github/workflows/ci.yml` | GitHub Actions：Python 3.12 上跑 `check_env.py` + `sh scripts/run.sh` + 遥测回放 |
| `.gitignore` | 排除缓存、venv、试做目录、临时 DB |

## 复现（干净环境）

```sh
python3 -m venv .venv && . .venv/bin/activate
python -m pip install -r environment/requirements-dev.txt
python environment/check_env.py
sh scripts/run.sh
python3 scripts/run_milestones.py
```

## 实测结果（Python 3.12.16，见 `docs/test-results.txt`）

- 结构校验：`ok: true`（6 milestones / 7 dag_edges / acyclic / telemetry_rows 6 / mutants 12）
- 空提交：退出码非 0 — `27 failed, 11 passed`（starter 桩全部行为用例报错）
- 参考解：`38 passed in 0.16s`（见 `docs/test-results.txt`）
- 变异测试：**12/12 killed，kill_rate 1.0**
- `ruff`：`All checks passed!` · `mypy`：`Success: no issues found in 2 source files`
- 模型试做（洁净室，仅依据 `instruction.md` + `starter/`）：`38 passed in 0.18s`（tokens 估算 in 1637 / out 3446，见 `docs/audit_record.json`）

## 验收标准（AC）1:1 对照

| # | 验收标准 | 交付物 / 机制 | 测试 / 证据 |
|---|---|---|---|
| 1 | Harbor 任务环境：说明、环境、参考解、判分测试齐全，环境可稳定复现 | `task.yaml`、`instruction.md`、`environment/`、`solution/`、`tests/`、`scripts/run.sh`（100755） | `test_task_yaml_and_layout`、`test_environment_manifest`、`test_instruction_documents_public_api`；`sh scripts/run.sh` 退出 0 |
| 2 | 参考解通过判分，空提交不通过 | `solution/solve.sh` 注入参考实现；starter 为 `NotImplementedError` 桩 | `scripts/run.sh` 第 2/7 步（空提交 27 failed, 11 passed，exit 1）与第 5/7 步（参考解 38 passed） |
| 3 | 测试经变异测试验证并附结果 | `scripts/mutation_check.py` 12 个语义变异体 → `docs/mutation_report.json`（含每个变异体失败用例） | `test_mutation_report`（mutants 12, killed 12, kill_rate 1.0） |
| 4 | 附里程碑拆解、依赖图、各里程碑检查点 | `milestones.json`（6 里程碑 + 7 条显式 `edges`）、`docs/dag.md`（Mermaid）、`docs/run-telemetry.jsonl`（6 行 8 字段） | `test_milestones_dag`、`test_telemetry_records`、`scripts/run_milestones.py` 6/6 exit 0 |
| 5 | 交付前完成一次模型试做与反作弊审计并附记录 | `docs/audit_record.json`、`docs/model-trial.md`、`docs/anti-cheat-audit.md` | `test_audit_record_schema`（completed/passed、tokens、6 项检查全 pass） |
| 6 | 附来源与授权说明 | `docs/SOURCES.md`、`docs/PROVENANCE.md`、`LICENSE` | `test_sources_license`（原创/AI 训练/授权/许可/不含任何真实生产数据；LICENSE 含 AI training/evaluation/modify/redistribute） |

## 任务实现摘要（参考解 · `app/logistics_recovery.py`）

- 表：`couriers`、`waybills`、`dispatch_attempts`、`cursors`、`recovery_log`（`init_db` 建表；全部 SQL 参数化）。
- `assign`：同区域 + `ONLINE` + `now - last_heartbeat_at < 120`（等于 120 拒绝）；运单须 `CREATED`/`UNASSIGNED`（否则非 force 抛 `AlreadyAssigned`）；插入 `PENDING` 记录并置 `ASSIGNED`。
- `diagnose`：`STALE_DISPATCH`（ASSIGNED 且 ≥600s）、`COURIER_LOST`（ASSIGNED/PICKED_UP 且骑手缺失/离线/心跳 ≥120s）、`DUPLICATE_ASSIGNMENT`（>1 条 PENDING）、`ORPHAN_WAYBILL`（非终态 + courier_id 非空但不在 couriers）；按 `(waybill_id, code)` 排序。
- `recover`：重复派单只留匹配 `waybills.courier_id` 的一条（无匹配留最早），其余 `CANCELLED_DUPLICATE`；孤儿置 `UNASSIGNED` 并优先于改派；停滞/失联旧 PENDING → `FAILED_REASSIGNED`、`attempts+1`，>3 进 `FAILED_MANUAL`，否则选同区域在线且心跳新鲜的在途负载最少骑手（并列取 id 字典序靠前）改派，无骑手置 `UNASSIGNED` 并记 `NO_COURIER`；二次调用幂等。
- `scan_region`/`save_cursor`/`get_cursor`/`reconcile`：游标分页过滤终态、拒绝回退、`by_status` 固定 8 状态升序。

## 已知范围与限制

- 本任务为离线环境（SQLite 单文件、无网络），不含真实物流平台接口、消息队列或分布式锁；并发安全依赖 SQLite 事务语义，未考核多进程竞争。
- 仅提供 Python 3.12 目标环境（CI 与本地均为 3.12.x）。
- 模型试做由任务作者同系列模型在隔离目录完成，非第三方盲测；token 数为字符数估算。
