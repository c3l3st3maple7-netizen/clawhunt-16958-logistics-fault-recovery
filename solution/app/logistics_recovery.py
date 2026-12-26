"""Logistics dispatch incident diagnosis and recovery (Harbor task #16958).

Public API
----------
Issue, RecoveryReport
DISPATCH_TIMEOUT_SEC, HEARTBEAT_TIMEOUT_SEC, MAX_REASSIGN, STATUSES, OPEN_STATUSES
UnknownCourier, UnknownWaybill, CourierUnavailable, AlreadyAssigned, CursorRegression, InvalidArgument
init_db(conn)
add_courier(conn, courier_id, region, now)
heartbeat(conn, courier_id, now)
set_offline(conn, courier_id)
create_waybill(conn, waybill_id, region, now)
assign(conn, waybill_id, courier_id, now, force=False)
diagnose(conn, now) -> list[Issue]
recover(conn, now) -> RecoveryReport
scan_region(conn, region, cursor, limit) -> list[tuple[str, str]]
save_cursor(conn, region, cursor, now) -> str
get_cursor(conn, region) -> str | None
reconcile(conn) -> dict[str, object]
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any

DISPATCH_TIMEOUT_SEC = 600.0
HEARTBEAT_TIMEOUT_SEC = 120.0
MAX_REASSIGN = 3
STATUSES = (
    "CREATED",
    "UNASSIGNED",
    "ASSIGNED",
    "PICKED_UP",
    "IN_TRANSIT",
    "DELIVERED",
    "CANCELLED",
    "FAILED_MANUAL",
)
OPEN_STATUSES = ("CREATED", "UNASSIGNED", "ASSIGNED", "PICKED_UP", "IN_TRANSIT")
ACTIVE_STATUSES = ("ASSIGNED", "PICKED_UP", "IN_TRANSIT")


class UnknownCourier(KeyError):
    """Raised when a courier does not exist."""


class UnknownWaybill(KeyError):
    """Raised when a waybill does not exist."""


class CourierUnavailable(ValueError):
    """Raised when a courier is offline, stale or from another region."""


class AlreadyAssigned(ValueError):
    """Raised when assigning a waybill that is already in an active delivery state."""


class CursorRegression(ValueError):
    """Raised when a region cursor would move backwards."""


class InvalidArgument(ValueError):
    """Raised for caller mistakes such as a non-positive limit."""


@dataclass(frozen=True)
class Issue:
    code: str
    waybill_id: str
    detail: str


@dataclass(frozen=True)
class RecoveryReport:
    diagnosed: tuple[Issue, ...]
    reassigned: tuple[str, ...]
    unassigned: tuple[str, ...]
    duplicates_cancelled: tuple[str, ...]
    manual_failed: tuple[str, ...]


_SCHEMA = """
CREATE TABLE IF NOT EXISTS couriers (
    courier_id TEXT PRIMARY KEY,
    region TEXT NOT NULL,
    status TEXT NOT NULL,
    last_heartbeat_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS waybills (
    waybill_id TEXT PRIMARY KEY,
    region TEXT NOT NULL,
    courier_id TEXT,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS dispatch_attempts (
    attempt_id INTEGER PRIMARY KEY AUTOINCREMENT,
    waybill_id TEXT NOT NULL,
    courier_id TEXT NOT NULL,
    outcome TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_attempts_waybill ON dispatch_attempts(waybill_id);
CREATE TABLE IF NOT EXISTS cursors (
    region TEXT PRIMARY KEY,
    cursor TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS recovery_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    waybill_id TEXT NOT NULL,
    action TEXT NOT NULL,
    code TEXT NOT NULL,
    detail TEXT NOT NULL,
    at REAL NOT NULL
);
"""


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA)
    conn.commit()


def _log(conn: sqlite3.Connection, waybill_id: str, action: str, code: str, detail: str, at: float) -> None:
    conn.execute(
        "INSERT INTO recovery_log (waybill_id, action, code, detail, at) VALUES (?, ?, ?, ?, ?)",
        (waybill_id, action, code, detail, at),
    )


def add_courier(conn: sqlite3.Connection, courier_id: str, region: str, now: float) -> None:
    if not courier_id or not region:
        raise InvalidArgument("courier_id and region are required")
    exists = conn.execute("SELECT 1 FROM couriers WHERE courier_id = ?", (courier_id,)).fetchone()
    if exists is not None:
        raise InvalidArgument(f"courier {courier_id} already exists")
    conn.execute(
        "INSERT INTO couriers (courier_id, region, status, last_heartbeat_at) VALUES (?, ?, 'ONLINE', ?)",
        (courier_id, region, now),
    )
    conn.commit()


def heartbeat(conn: sqlite3.Connection, courier_id: str, now: float) -> None:
    cur = conn.execute(
        "UPDATE couriers SET status = 'ONLINE', last_heartbeat_at = ? WHERE courier_id = ?", (now, courier_id)
    )
    if cur.rowcount == 0:
        raise UnknownCourier(courier_id)
    conn.commit()


def set_offline(conn: sqlite3.Connection, courier_id: str) -> None:
    cur = conn.execute("UPDATE couriers SET status = 'OFFLINE' WHERE courier_id = ?", (courier_id,))
    if cur.rowcount == 0:
        raise UnknownCourier(courier_id)
    conn.commit()


def create_waybill(conn: sqlite3.Connection, waybill_id: str, region: str, now: float) -> None:
    if not waybill_id or not region:
        raise InvalidArgument("waybill_id and region are required")
    exists = conn.execute("SELECT 1 FROM waybills WHERE waybill_id = ?", (waybill_id,)).fetchone()
    if exists is not None:
        raise InvalidArgument(f"waybill {waybill_id} already exists")
    conn.execute(
        "INSERT INTO waybills (waybill_id, region, courier_id, status, attempts, updated_at) "
        "VALUES (?, ?, NULL, 'CREATED', 0, ?)",
        (waybill_id, region, now),
    )
    conn.commit()


def _waybill(conn: sqlite3.Connection, waybill_id: str) -> tuple[str, str | None, str, int, float]:
    row = conn.execute(
        "SELECT region, courier_id, status, attempts, updated_at FROM waybills WHERE waybill_id = ?",
        (waybill_id,),
    ).fetchone()
    if row is None:
        raise UnknownWaybill(waybill_id)
    return str(row[0]), (None if row[1] is None else str(row[1])), str(row[2]), int(row[3]), float(row[4])


def assign(conn: sqlite3.Connection, waybill_id: str, courier_id: str, now: float, force: bool = False) -> None:
    region, _, status, _, _ = _waybill(conn, waybill_id)
    crow = conn.execute(
        "SELECT region, status, last_heartbeat_at FROM couriers WHERE courier_id = ?", (courier_id,)
    ).fetchone()
    if crow is None:
        raise UnknownCourier(courier_id)
    if str(crow[0]) != region:
        raise CourierUnavailable(f"courier {courier_id} serves another region")
    if str(crow[1]) != "ONLINE":
        raise CourierUnavailable(f"courier {courier_id} is {crow[1]}")
    if now - float(crow[2]) >= HEARTBEAT_TIMEOUT_SEC:
        raise CourierUnavailable(f"courier {courier_id} heartbeat is stale")
    if status not in ("CREATED", "UNASSIGNED") and not force:
        raise AlreadyAssigned(f"waybill {waybill_id} is {status}")
    conn.execute(
        "INSERT INTO dispatch_attempts (waybill_id, courier_id, outcome, created_at) VALUES (?, ?, 'PENDING', ?)",
        (waybill_id, courier_id, now),
    )
    conn.execute(
        "UPDATE waybills SET courier_id = ?, status = 'ASSIGNED', updated_at = ? WHERE waybill_id = ?",
        (courier_id, now, waybill_id),
    )
    conn.commit()


def diagnose(conn: sqlite3.Connection, now: float) -> list[Issue]:
    couriers = {
        str(r[0]): (str(r[1]), float(r[2]))
        for r in conn.execute("SELECT courier_id, status, last_heartbeat_at FROM couriers").fetchall()
    }
    pending_counts = {
        str(r[0]): int(r[1])
        for r in conn.execute(
            "SELECT waybill_id, COUNT(*) FROM dispatch_attempts WHERE outcome = 'PENDING' GROUP BY waybill_id"
        ).fetchall()
    }
    issues: list[Issue] = []
    rows = conn.execute(
        "SELECT waybill_id, courier_id, status, updated_at FROM waybills ORDER BY waybill_id"
    ).fetchall()
    for waybill_id_raw, courier_raw, status_raw, updated_raw in rows:
        waybill_id = str(waybill_id_raw)
        courier_id = None if courier_raw is None else str(courier_raw)
        status = str(status_raw)
        age = now - float(updated_raw)
        if status == "ASSIGNED" and age >= DISPATCH_TIMEOUT_SEC:
            issues.append(Issue("STALE_DISPATCH", waybill_id, f"assigned {int(age)}s ago"))
        if status in ("ASSIGNED", "PICKED_UP"):
            if courier_id is None or courier_id not in couriers:
                issues.append(Issue("COURIER_LOST", waybill_id, "courier record missing"))
            else:
                c_status, c_hb = couriers[courier_id]
                if c_status != "ONLINE" or now - c_hb >= HEARTBEAT_TIMEOUT_SEC:
                    issues.append(Issue("COURIER_LOST", waybill_id, f"courier {courier_id} is not reachable"))
        if pending_counts.get(waybill_id, 0) > 1:
            issues.append(Issue("DUPLICATE_ASSIGNMENT", waybill_id,
                                f"{pending_counts[waybill_id]} pending attempts"))
        if status in OPEN_STATUSES and courier_id is not None and courier_id not in couriers:
            issues.append(Issue("ORPHAN_WAYBILL", waybill_id, f"courier {courier_id} does not exist"))
    issues.sort(key=lambda item: (item.waybill_id, item.code))
    return issues


def _pick_courier(conn: sqlite3.Connection, region: str, now: float) -> str | None:
    candidates = conn.execute(
        "SELECT courier_id, last_heartbeat_at FROM couriers WHERE region = ? AND status = 'ONLINE' "
        "ORDER BY courier_id",
        (region,),
    ).fetchall()
    loads: dict[str, int] = {}
    for row in conn.execute(
        "SELECT courier_id, COUNT(*) FROM waybills WHERE status IN ('ASSIGNED', 'PICKED_UP', 'IN_TRANSIT') "
        "AND courier_id IS NOT NULL GROUP BY courier_id"
    ).fetchall():
        loads[str(row[0])] = int(row[1])
    best: str | None = None
    best_key: tuple[int, str] | None = None
    for cid_raw, hb_raw in candidates:
        cid = str(cid_raw)
        if now - float(hb_raw) >= HEARTBEAT_TIMEOUT_SEC:
            continue
        key = (loads.get(cid, 0), cid)
        if best_key is None or key < best_key:
            best, best_key = cid, key
    return best


def recover(conn: sqlite3.Connection, now: float) -> RecoveryReport:
    issues = diagnose(conn, now)
    by_waybill: dict[str, set[str]] = {}
    for issue in issues:
        by_waybill.setdefault(issue.waybill_id, set()).add(issue.code)
    reassigned: list[str] = []
    unassigned: list[str] = []
    duplicates_cancelled: list[str] = []
    manual_failed: list[str] = []
    for waybill_id in sorted(by_waybill):
        codes = by_waybill[waybill_id]
        region, courier_id, _, attempts, _ = _waybill(conn, waybill_id)
        if "DUPLICATE_ASSIGNMENT" in codes:
            rows = conn.execute(
                "SELECT attempt_id, courier_id FROM dispatch_attempts WHERE waybill_id = ? "
                "AND outcome = 'PENDING' ORDER BY attempt_id",
                (waybill_id,),
            ).fetchall()
            parsed = [(int(r[0]), str(r[1])) for r in rows]
            keep = next((aid for aid, cid in parsed if cid == courier_id), parsed[0][0])
            for aid, cid in parsed:
                if aid == keep:
                    continue
                conn.execute(
                    "UPDATE dispatch_attempts SET outcome = 'CANCELLED_DUPLICATE' WHERE attempt_id = ?", (aid,)
                )
                _log(conn, waybill_id, "CANCEL_DUPLICATE", "DUPLICATE_ASSIGNMENT",
                     f"cancelled attempt {aid} for {cid}", now)
            duplicates_cancelled.append(waybill_id)
        if "ORPHAN_WAYBILL" in codes:
            conn.execute(
                "UPDATE waybills SET status = 'UNASSIGNED', courier_id = NULL, updated_at = ? WHERE waybill_id = ?",
                (now, waybill_id),
            )
            _log(conn, waybill_id, "UNASSIGN_ORPHAN", "ORPHAN_WAYBILL", "unknown courier cleared", now)
            unassigned.append(waybill_id)
            continue
        if "STALE_DISPATCH" in codes or "COURIER_LOST" in codes:
            trigger = "STALE_DISPATCH" if "STALE_DISPATCH" in codes else "COURIER_LOST"
            conn.execute(
                "UPDATE dispatch_attempts SET outcome = 'FAILED_REASSIGNED' WHERE waybill_id = ? "
                "AND outcome = 'PENDING'",
                (waybill_id,),
            )
            new_attempts = attempts + 1
            if new_attempts > MAX_REASSIGN:
                conn.execute(
                    "UPDATE waybills SET status = 'FAILED_MANUAL', courier_id = NULL, attempts = ?, "
                    "updated_at = ? WHERE waybill_id = ?",
                    (new_attempts, now, waybill_id),
                )
                _log(conn, waybill_id, "MANUAL_REVIEW", trigger,
                     f"attempts={new_attempts} exceeded", now)
                manual_failed.append(waybill_id)
                continue
            candidate = _pick_courier(conn, region, now)
            if candidate is None:
                conn.execute(
                    "UPDATE waybills SET status = 'UNASSIGNED', courier_id = NULL, attempts = ?, "
                    "updated_at = ? WHERE waybill_id = ?",
                    (new_attempts, now, waybill_id),
                )
                _log(conn, waybill_id, "UNASSIGN", "NO_COURIER",
                     f"no reachable courier (trigger={trigger})", now)
                unassigned.append(waybill_id)
                continue
            conn.execute(
                "INSERT INTO dispatch_attempts (waybill_id, courier_id, outcome, created_at) "
                "VALUES (?, ?, 'PENDING', ?)",
                (waybill_id, candidate, now),
            )
            conn.execute(
                "UPDATE waybills SET status = 'ASSIGNED', courier_id = ?, attempts = ?, updated_at = ? "
                "WHERE waybill_id = ?",
                (candidate, new_attempts, now, waybill_id),
            )
            _log(conn, waybill_id, "REASSIGN", trigger,
                 f"reassigned to {candidate} attempts={new_attempts}", now)
            reassigned.append(waybill_id)
    conn.commit()
    return RecoveryReport(
        diagnosed=tuple(issues),
        reassigned=tuple(reassigned),
        unassigned=tuple(unassigned),
        duplicates_cancelled=tuple(duplicates_cancelled),
        manual_failed=tuple(manual_failed),
    )


def scan_region(conn: sqlite3.Connection, region: str, cursor: str, limit: int) -> list[tuple[str, str]]:
    if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
        raise InvalidArgument("limit must be a positive integer")
    placeholders = ",".join("?" for _ in OPEN_STATUSES)
    rows = conn.execute(
        f"SELECT waybill_id, status FROM waybills WHERE region = ? AND waybill_id > ? "
        f"AND status IN ({placeholders}) ORDER BY waybill_id LIMIT ?",
        (region, cursor, *OPEN_STATUSES, limit),
    ).fetchall()
    return [(str(r[0]), str(r[1])) for r in rows]


def get_cursor(conn: sqlite3.Connection, region: str) -> str | None:
    row = conn.execute("SELECT cursor FROM cursors WHERE region = ?", (region,)).fetchone()
    return None if row is None else str(row[0])


def save_cursor(conn: sqlite3.Connection, region: str, cursor: str, now: float) -> str:
    if not region or not cursor:
        raise InvalidArgument("region and cursor are required")
    current = get_cursor(conn, region)
    if current is not None and cursor < current:
        raise CursorRegression(f"cursor {cursor!r} < stored {current!r}")
    conn.execute(
        "INSERT INTO cursors (region, cursor, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(region) DO UPDATE SET cursor = excluded.cursor, updated_at = excluded.updated_at",
        (region, cursor, now),
    )
    conn.commit()
    return cursor


def reconcile(conn: sqlite3.Connection) -> dict[str, Any]:
    counts: dict[str, int] = dict.fromkeys(STATUSES, 0)
    for status_raw, n_raw in conn.execute("SELECT status, COUNT(*) FROM waybills GROUP BY status").fetchall():
        counts[str(status_raw)] = int(n_raw)
    pending_attempts = int(conn.execute(
        "SELECT COUNT(*) FROM dispatch_attempts WHERE outcome = 'PENDING'").fetchone()[0])
    recovered_actions = int(conn.execute("SELECT COUNT(*) FROM recovery_log").fetchone()[0])
    return {
        "by_status": dict(sorted(counts.items())),
        "pending_attempts": pending_attempts,
        "recovered_actions": recovered_actions,
    }
