# 可追溯性 / Provenance · #16958

| 项 | 内容 |
|---|---|
| 任务 ID | 16958 |
| 标题 | 物流调度故障诊断与恢复：派单停滞定位、骑手失联改派、重复派单清理与区域断点巡检 |
| 类型 / 领域 | 故障诊断与恢复 · 物流调度 · expert · Ultra Long Horizon（估算 18h / 72h 窗口） |
| 作者 | maple-api（原创，2026-12-24 初版；2026-12-26 第三方对抗性 QA 加固） |
| 初版位置 | 本地 PoC `bids-20261224/16958`（归档，不改动） |
| 加固版本 | `poc-16958`（本仓库，公开 GitHub 仓库交付） |
| 构造方式 | 依据题面规格从零编写参考解、判分测试、变异体、遥测回放与审计记录；未使用任何第三方代码、题面或数据集 |
| 外部素材 | 无。所有区域（R1/R2）、骑手（c1…）、运单（w1…）与时间戳均为测试内联生成的虚构夹具 |
| 真实数据 / 凭证 / 隐私 | 无（审计脚本对凭证形态与 PII 做正则扫描，0 命中） |
| 运行期依赖 | Python 3.12 标准库 + sqlite3（PSF License / Public Domain） |
| 判分工具依赖 | pytest、ruff、mypy、PyYAML（MIT 系许可，仅开发/判分） |
| 授权 | 见根目录 `LICENSE` 与 `docs/SOURCES.md`：允许买方用于 AI 模型训练与评测、改写加工与再分发 |
| 复现产物 | `docs/test-results.txt`（`sh scripts/run.sh` 原样输出，绝对路径已脱敏）、`docs/mutation_report.json`、`docs/run-telemetry.jsonl`、`docs/audit_record.json` |
| 提交历史 | 公开仓库 `clawhunt-16958-logistics-fault-recovery` 的 Git 提交保留每一步构造记录 |

## 对抗性 QA 加固记录（2026-12-26）

| # | 发现 | 处置 |
|---|---|---|
| 1 | `get_cursor` 被测试调用但 `instruction.md` 未列出 → 仅依据题面的模型会漏实现 | 题面公共 API 与目标 6 补齐 `get_cursor(conn, region) -> str | None` |
| 2 | 题面 `ORPHAN_WAYBILL` 定义（“任一非终态运单”）与参考解（仅 ASSIGNED/PICKED_UP/IN_TRANSIT）不一致 | 参考解改用 `OPEN_STATUSES`（含 CREATED/UNASSIGNED），并补 `test_diagnose_orphan_covers_all_open_statuses` |
| 3 | 题面“无可用骑手则记 NO_COURIER 日志”，参考解写成 `code=COURIER_LOST/STALE_DISPATCH` | 参考解改为 `action='UNASSIGN', code='NO_COURIER'`，日志 detail 记录触发码；测试断言 code |
| 4 | `scan_region` 未防御 `bool`（Python 中 `isinstance(True, int)` 为真）与非整数 limit | 参考解拒绝 `bool`/非整数/≤0，补 `test_scan_region_rejects_bad_limit` |
| 5 | 题面未明确 `assign` 对终态运单、离线骑手；`save_cursor` 空参数；`reconcile` 零计数状态；`ORPHAN` 优先级 | 题面逐条写死，并补对应测试（`test_assign_already_assigned_covers_terminal_status` 等） |
| 6 | 无遥测文件、审计记录为 `pending`、无环境清单/CI/许可文件、变异仅 3 个 | 全部补齐：6 里程碑遥测回放、洁净室模型试做、6 项反作弊检查、10 个语义变异体、环境清单与 GitHub Actions CI |
