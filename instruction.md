# 任务：物流调度故障诊断与恢复：派单停滞定位、骑手失联改派、重复派单清理与区域断点巡检

## 背景
物流调度系统在骑手端大规模掉线后乱成一团：已派单的运单几十分钟没人揽收也没人管，骑手离线超时了运单还挂在他名下，同一运单被派给了两个骑手且两条都是待取状态，有的运单指着一个不存在的骑手，区域巡检场景每次都从头扫。团队需要可复现的故障诊断与恢复环境来考核定位、改派与留痕。

## 目标（交付的参考解须全部满足）

实现模块 `app/logistics_recovery.py`，对外公共接口如下（判分测试按名称导入并断言）：

- 常量：`DISPATCH_TIMEOUT_SEC = 600.0`、`HEARTBEAT_TIMEOUT_SEC = 120.0`、`MAX_REASSIGN = 3`；
  `STATUSES = ("CREATED", "UNASSIGNED", "ASSIGNED", "PICKED_UP", "IN_TRANSIT", "DELIVERED", "CANCELLED", "FAILED_MANUAL")`；
  `OPEN_STATUSES = ("CREATED", "UNASSIGNED", "ASSIGNED", "PICKED_UP", "IN_TRANSIT")`（非终态）。
- 数据结构（frozen dataclass）：`Issue(code, waybill_id, detail)`；
  `RecoveryReport(diagnosed, reassigned, unassigned, duplicates_cancelled, manual_failed)`，
  其中 `diagnosed` 为 `tuple[Issue, ...]`，其余四者为 `tuple[str, ...]`（waybill_id）。
- 异常：`UnknownCourier`、`UnknownWaybill`、`CourierUnavailable`、`AlreadyAssigned`、`CursorRegression`、`InvalidArgument`。
- 函数：`init_db(conn)`、`add_courier(conn, courier_id, region, now)`、`heartbeat(conn, courier_id, now)`、
  `set_offline(conn, courier_id)`、`create_waybill(conn, waybill_id, region, now)`、
  `assign(conn, waybill_id, courier_id, now, force=False)`、`diagnose(conn, now) -> list[Issue]`、
  `recover(conn, now) -> RecoveryReport`、`scan_region(conn, region, cursor, limit) -> list[tuple[str, str]]`、
  `save_cursor(conn, region, cursor, now) -> str`、`get_cursor(conn, region) -> str | None`、
  `reconcile(conn) -> dict[str, object]`。

1. **表结构与基础操作**：`init_db(conn)` 建表
   `couriers(courier_id TEXT PK, region TEXT, status TEXT, last_heartbeat_at REAL)`、
   `waybills(waybill_id TEXT PK, region TEXT, courier_id TEXT NULL, status TEXT, attempts INTEGER DEFAULT 0, updated_at REAL)`、
   `dispatch_attempts(attempt_id INTEGER PK AUTOINCREMENT, waybill_id TEXT, courier_id TEXT, outcome TEXT, created_at REAL)`、
   `cursors(region TEXT PK, cursor TEXT, updated_at REAL)`、
   `recovery_log(id INTEGER PK AUTOINCREMENT, waybill_id TEXT, action TEXT, code TEXT, detail TEXT, at REAL)`。
   - `add_courier`：`courier_id`/`region` 为空或 `courier_id` 已存在抛 `InvalidArgument`；成功插入 `status='ONLINE'`、`last_heartbeat_at=now`。
   - `heartbeat`：未知骑手抛 `UnknownCourier`；置 `status='ONLINE'` 并把 `last_heartbeat_at` 更新为 `now`（可让 OFFLINE 骑手重新上线）。
   - `set_offline`：未知骑手抛 `UnknownCourier`；置 `status='OFFLINE'`（保留 `last_heartbeat_at`）。
   - `create_waybill`：`waybill_id`/`region` 为空或 `waybill_id` 已存在抛 `InvalidArgument`；成功插入 `courier_id=NULL`、`status='CREATED'`、`attempts=0`、`updated_at=now`。
2. **assign(conn, waybill_id, courier_id, now, force=False)**：未知运单抛 `UnknownWaybill`，未知骑手抛 `UnknownCourier`；骑手必须与运单同区域、`status == 'ONLINE'` 且 `now - last_heartbeat_at < HEARTBEAT_TIMEOUT_SEC(120)`（等于 120.0 即视为超时），否则抛 `CourierUnavailable`；运单须处于 `CREATED` 或 `UNASSIGNED`，否则非 `force` 时抛 `AlreadyAssigned`（`force=True` 只跳过运单状态检查，仍校验骑手可用性）；成功则插入一条 `outcome='PENDING'` 的 `dispatch_attempts` 记录，并把运单置为 `courier_id=courier_id`、`status='ASSIGNED'`、`updated_at=now`。
3. **diagnose(conn, now) -> list[Issue]**：按 `(waybill_id, code)` 升序返回四类问题，`detail` 为非空说明文本：
   - `STALE_DISPATCH`：`status == 'ASSIGNED'` 且 `now - updated_at >= DISPATCH_TIMEOUT_SEC(600)`（含等号）；
   - `COURIER_LOST`：`status` 属于 `ASSIGNED`/`PICKED_UP`，且 `courier_id` 为空、不在 `couriers` 表、骑手 `status != 'ONLINE'`，或 `now - last_heartbeat_at >= HEARTBEAT_TIMEOUT_SEC(120)`（含等号）；
   - `DUPLICATE_ASSIGNMENT`：同一运单存在多于一条 `outcome='PENDING'` 的派单记录；
   - `ORPHAN_WAYBILL`：任一非终态运单（`status` 属于 `OPEN_STATUSES`）的 `courier_id` 非空但不在 `couriers` 表。
4. **recover(conn, now) -> RecoveryReport**：先 `diagnose(conn, now)`，按 `waybill_id` 升序逐个处理该运单命中的问题集合：
   - `DUPLICATE_ASSIGNMENT`：在 `outcome='PENDING'` 的记录中只保留与 `waybills.courier_id` 一致的那条；没有匹配则保留 `attempt_id` 最小（最早）一条；其余置 `outcome='CANCELLED_DUPLICATE'`，每取消一条写 `recovery_log(action='CANCEL_DUPLICATE', code='DUPLICATE_ASSIGNMENT')`，运单计入 `duplicates_cancelled`。
   - `ORPHAN_WAYBILL`（优先于停滞/失联处理）：把运单置 `status='UNASSIGNED'`、`courier_id=NULL`、`updated_at=now`，写 `recovery_log(action='UNASSIGN_ORPHAN', code='ORPHAN_WAYBILL')`，计入 `unassigned`，该运单不再做改派。
   - `STALE_DISPATCH`/`COURIER_LOST`：把该运单旧的 `PENDING` 记录置 `outcome='FAILED_REASSIGNED'`，`attempts+1`；若新 `attempts` 超过 `MAX_REASSIGN(3)`（即 >3）则运单置 `status='FAILED_MANUAL'`、`courier_id=NULL`、`attempts` 更新、`updated_at=now`，写 `recovery_log(action='MANUAL_REVIEW', code=触发码)`（触发码为 `STALE_DISPATCH` 或 `COURIER_LOST`），计入 `manual_failed`；否则在同区域、`status='ONLINE'` 且心跳新鲜（`now - last_heartbeat_at < 120`）的骑手中选当前在途（`status` 属于 `ASSIGNED`/`PICKED_UP`/`IN_TRANSIT`）运单数量最少者（并列取 `courier_id` 字典序靠前者）改派：插入新 `PENDING` 记录，运单置 `status='ASSIGNED'`、`courier_id=候选`、`attempts` 更新、`updated_at=now`，写 `recovery_log(action='REASSIGN', code=触发码)`，计入 `reassigned`；无可用骑手则运单置 `status='UNASSIGNED'`、`courier_id=NULL`、`attempts` 更新、`updated_at=now`，写 `recovery_log(action='UNASSIGN', code='NO_COURIER')`，计入 `unassigned`。
   - `reassigned`/`unassigned`/`duplicates_cancelled`/`manual_failed` 均按 `waybill_id` 升序；`diagnosed` 为本次 `diagnose` 返回的完整问题列表；结束前提交事务。
5. **recover 幂等**：对同一数据库第二次调用 `recover` 时 `diagnosed` 为空、四个结果元组均为空，且 `recovery_log` 行数不变。
6. **断点巡检、游标与对账**：
   - `scan_region(conn, region, cursor, limit) -> list[tuple[str, str]]`：返回该区域 `waybill_id` 大于 `cursor` 的非终态（`OPEN_STATUSES`）运单 `(waybill_id, status)`，按 `waybill_id` 升序至多 `limit` 条；`limit` 必须是正整数（`bool`、0、负数、非整数均抛 `InvalidArgument`）。
   - `get_cursor(conn, region) -> str | None`：返回已存游标，不存在返回 `None`。
   - `save_cursor(conn, region, cursor, now) -> str`：`region`/`cursor` 为空抛 `InvalidArgument`；新游标小于已存游标抛 `CursorRegression`（相等允许，视为幂等更新）；upsert 写入并返回 `cursor`。
   - `reconcile(conn) -> dict`：返回 `{"by_status": {状态: 计数}}`（按状态名升序，**包含 `STATUSES` 全部 8 个状态**，无记录的状态计数为 0）、`"pending_attempts"`（`outcome='PENDING'` 的派单记录数）、`"recovered_actions"`（`recovery_log` 行数）。

## 环境约定
- Python 3.12，仅标准库 + sqlite3（SQLite 物流调度故障库 waybills / couriers / dispatch_attempts / cursors / recovery_log），无网络访问，无第三方 SDK，不得读取或导入判分测试。
- 交付目录 `app/`（包内模块 `logistics_recovery.py`），`HARBOR_WORKDIR` 指向提交根目录。
- 金额统一用整数分（cents）；时间戳用 Unix 秒（float）；时区无关；所有时间由调用方以 `now` 传入，实现不得依赖系统时钟或随机数。
- SQL 一律参数化绑定；运行期配置只读环境变量，代码内不得出现任何真实凭证、真实个人数据或生产数据。

## 判分
```sh
HARBOR_WORKDIR=<submission> python3 -m pytest tests/test_outputs.py -v
```
判分包含：结构检查（task.yaml / 里程碑 DAG / 遥测 / 审计记录 / 来源授权 / 环境清单）、参考解全量通过、空提交必须失败、变异测试全部被杀、ruff 与 mypy 0 错误。

## 交付物
- `app/logistics_recovery.py` 实现全部接口与 SQLite 表结构
- `tests/test_outputs.py` 判分测试全部通过
- `scripts/run.sh` 一键复现 gates
