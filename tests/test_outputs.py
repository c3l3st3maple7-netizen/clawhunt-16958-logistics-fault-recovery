"""Grading tests for Harbor task #16958 (物流调度 · 故障诊断与恢复)."""
from __future__ import annotations

import ast
import importlib
import json
import os
import socket
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

TASK_ROOT = Path(__file__).resolve().parents[1]
WORKDIR = Path(os.environ.get("HARBOR_WORKDIR", TASK_ROOT / "solution")).resolve()
if str(WORKDIR) not in sys.path:
    sys.path.insert(0, str(WORKDIR))

lr: Any = importlib.import_module("app.logistics_recovery")

R1 = "R1"
R2 = "R2"

REQUIRED_FILES = (
    "task.yaml", "instruction.md", "milestones.json", "README.md", "pyproject.toml", "LICENSE",
    "starter/app/__init__.py", "starter/app/logistics_recovery.py",
    "solution/solve.sh", "solution/app/__init__.py", "solution/app/logistics_recovery.py",
    "tests/test_outputs.py", "scripts/run.sh", "scripts/validate_structure.py",
    "scripts/mutation_check.py", "scripts/run_milestones.py",
    "environment/README.md", "environment/requirements-dev.txt", "environment/check_env.py",
    "docs/SOURCES.md", "docs/PROVENANCE.md", "docs/audit_record.json", "docs/mutation_report.json",
    "docs/run-telemetry.jsonl", "docs/test-results.txt", "docs/dag.md",
    "docs/model-trial.md", "docs/anti-cheat-audit.md",
    ".github/workflows/ci.yml", ".gitignore",
)
TELEMETRY_FIELDS = ("milestone_id", "timestamp", "started_at", "finished_at",
                    "wait_ms", "tokens_in", "tokens_out", "agent_turns")
PUBLIC_SYMBOLS = (
    "DISPATCH_TIMEOUT_SEC", "HEARTBEAT_TIMEOUT_SEC", "MAX_REASSIGN", "STATUSES", "OPEN_STATUSES",
    "Issue", "RecoveryReport", "UnknownCourier", "UnknownWaybill", "CourierUnavailable",
    "AlreadyAssigned", "CursorRegression", "InvalidArgument",
    "init_db", "add_courier", "heartbeat", "set_offline", "create_waybill", "assign",
    "diagnose", "recover", "scan_region", "save_cursor", "get_cursor", "reconcile",
)
FORBIDDEN_IMPORTS = {"socket", "urllib", "http", "requests", "httpx", "ftplib", "smtplib"}
NON_DETERMINISTIC_IMPORTS = {"time", "datetime", "random", "secrets", "uuid"}
GATE_RUN = os.environ.get("HARBOR_GATE_RUN") == "1"
BOOTSTRAP = os.environ.get("HARBOR_TELEMETRY_BOOTSTRAP") == "1"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("network is disabled for this Harbor task")

    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)


def _fresh() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    lr.init_db(conn)
    return conn


def _insert_waybill(conn: sqlite3.Connection, wid: str, region: str, courier: str | None, status: str,
                    attempts: int, updated_at: float) -> None:
    conn.execute(
        "INSERT INTO waybills (waybill_id, region, courier_id, status, attempts, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (wid, region, courier, status, attempts, updated_at),
    )


def _insert_attempt(conn: sqlite3.Connection, wid: str, cid: str, outcome: str, created_at: float) -> None:
    conn.execute(
        "INSERT INTO dispatch_attempts (waybill_id, courier_id, outcome, created_at) VALUES (?, ?, ?, ?)",
        (wid, cid, outcome, created_at),
    )


def _outcomes(conn: sqlite3.Connection, wid: str) -> list[tuple[str, str]]:
    rows = conn.execute(
        "SELECT courier_id, outcome FROM dispatch_attempts WHERE waybill_id = ? ORDER BY attempt_id", (wid,)
    ).fetchall()
    return [(str(r[0]), str(r[1])) for r in rows]


def _logs(conn: sqlite3.Connection) -> list[tuple[str, str, str]]:
    rows = conn.execute("SELECT waybill_id, action, code FROM recovery_log ORDER BY id").fetchall()
    return [(str(r[0]), str(r[1]), str(r[2])) for r in rows]


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


# -- package-level checks (AC1 / AC3 / AC4 / AC5 / AC6) ----------------------
def test_task_yaml_and_layout() -> None:
    meta = yaml.safe_load((TASK_ROOT / "task.yaml").read_text(encoding="utf-8"))
    assert meta["format"] == "harbor"
    assert str(meta["id"]) == "16958"
    for rel in REQUIRED_FILES:
        if (GATE_RUN or BOOTSTRAP) and rel in ("docs/test-results.txt", "docs/mutation_report.json",
                                               "docs/run-telemetry.jsonl"):
            continue
        assert (TASK_ROOT / rel).exists(), rel
    assert (os.stat(TASK_ROOT / "scripts" / "run.sh").st_mode & 0o777) == 0o755
    assert os.access(TASK_ROOT / "solution" / "solve.sh", os.X_OK)
    assert len((TASK_ROOT / "instruction.md").read_text(encoding="utf-8")) >= 300
    assert (TASK_ROOT / "environment" / "README.md").read_text(encoding="utf-8").strip()


def test_milestones_dag() -> None:
    ms = json.loads((TASK_ROOT / "milestones.json").read_text(encoding="utf-8"))
    nodes = {n["id"]: n for n in ms["milestones"]}
    assert len(nodes) >= 5
    assert {"M1", "M6"} <= set(nodes)
    for node in nodes.values():
        assert node["checkpoint"] and node["check"]
        assert all(dep in nodes for dep in node["depends_on"])
    derived_edges = {(dep, k) for k, v in nodes.items() for dep in v["depends_on"]}
    explicit_edges = {(e["from"], e["to"]) for e in ms["edges"]}
    assert explicit_edges == derived_edges, "edges must match depends_on"
    indeg = {k: len(v["depends_on"]) for k, v in nodes.items()}
    children: dict[str, list[str]] = {k: [] for k in nodes}
    for k, v in nodes.items():
        for dep in v["depends_on"]:
            children[dep].append(k)
    stack = [k for k, d in indeg.items() if d == 0]
    visited = 0
    while stack:
        cur = stack.pop()
        visited += 1
        for nxt in children[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                stack.append(nxt)
    assert visited == len(nodes)
    fields = " ".join(ms["telemetry"]["fields"]).lower()
    for need in ("milestone_id", "timestamp", "started_at", "finished_at", "wait_ms", "token"):
        assert need in fields, need
    assert ms["telemetry"]["log_path"] == "docs/run-telemetry.jsonl"


def test_telemetry_records() -> None:
    ms = json.loads((TASK_ROOT / "milestones.json").read_text(encoding="utf-8"))
    telemetry_path = TASK_ROOT / "docs" / "run-telemetry.jsonl"
    if (GATE_RUN or BOOTSTRAP) and not telemetry_path.exists():
        return
    lines = [json.loads(line) for line in telemetry_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    ids = {m["id"] for m in ms["milestones"]}
    if not GATE_RUN and not BOOTSTRAP:
        assert len(lines) == len(ids)
        assert {row["milestone_id"] for row in lines} == ids
    for row in lines:
        for field in TELEMETRY_FIELDS:
            assert field in row, field
        for field in ("tokens_in", "tokens_out", "agent_turns"):
            assert isinstance(row[field], int) and row[field] >= 0
        assert isinstance(row["wait_ms"], int) and row["wait_ms"] >= 0
        assert datetime.fromisoformat(str(row["started_at"]).replace("Z", "+00:00"))
        assert datetime.fromisoformat(str(row["finished_at"]).replace("Z", "+00:00"))
        assert datetime.fromisoformat(str(row["timestamp"]).replace("Z", "+00:00"))
        assert isinstance(row.get("exit_code"), int)


def test_mutation_report() -> None:
    report = json.loads((TASK_ROOT / "docs" / "mutation_report.json").read_text(encoding="utf-8"))
    assert report["mutants"] >= 6
    assert report["killed"] == report["mutants"] and report["kill_rate"] == 1.0
    assert all(r["status"] == "killed" for r in report["results"])
    assert len({r["label"] for r in report["results"]}) == report["mutants"]
    assert all(r.get("description") and r.get("module") for r in report["results"])
    assert all(r.get("failed_tests") for r in report["results"])
    assert report.get("python", "").startswith("3.12")


def test_audit_record_schema() -> None:
    audit = json.loads((TASK_ROOT / "docs" / "audit_record.json").read_text(encoding="utf-8"))
    assert audit["task_id"] == "16958"
    trial = audit["model_trial"]
    assert trial["status"] == "completed"
    assert trial["result"] == "passed"
    assert trial["run_at"]
    assert trial["duration_sec"] > 0
    assert trial["tokens_in"] > 0 and trial["tokens_out"] > 0
    assert "passed" in trial["pytest"]
    assert trial.get("notes")
    anti = audit["anti_cheat"]
    assert anti["status"] == "passed"
    assert len(anti["checks"]) >= 5
    assert all(c["result"] == "pass" and c["method"] for c in anti["checks"])


def test_sources_license() -> None:
    text = (TASK_ROOT / "docs" / "SOURCES.md").read_text(encoding="utf-8")
    for kw in ("原创", "AI 训练", "授权", "许可", "不含任何真实生产数据"):
        assert kw in text, kw
    lic = (TASK_ROOT / "LICENSE").read_text(encoding="utf-8")
    for kw in ("AI", "training", "evaluation", "modify", "redistribute"):
        assert kw.lower() in lic.lower(), kw
    prov = (TASK_ROOT / "docs" / "PROVENANCE.md").read_text(encoding="utf-8")
    assert "16958" in prov and "原创" in prov


def test_instruction_documents_public_api() -> None:
    text = (TASK_ROOT / "instruction.md").read_text(encoding="utf-8")
    for sym in PUBLIC_SYMBOLS:
        assert sym in text, sym
    for phrase in ("Python 3.12", "HARBOR_WORKDIR", "SQLite", "InvalidArgument", "NO_COURIER"):
        assert phrase in text, phrase


def test_environment_manifest() -> None:
    readme = (TASK_ROOT / "environment" / "README.md").read_text(encoding="utf-8")
    req = (TASK_ROOT / "environment" / "requirements-dev.txt").read_text(encoding="utf-8")
    for kw in ("3.12", "无网络", "no network"):
        assert kw in readme, kw
    for pkg in ("pytest", "ruff", "mypy", "PyYAML"):
        assert pkg.lower() in req.lower(), pkg
    ci = (TASK_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "scripts/run.sh" in ci and "3.12" in ci and "run_milestones.py" in ci


def test_no_network_dependencies() -> None:
    modules = [p for p in (WORKDIR / "app").glob("*.py") if p.name != "__init__.py"]
    assert len(modules) >= 1
    for mod in modules:
        imports = _imports(mod)
        assert not imports & FORBIDDEN_IMPORTS, mod.name
        assert not imports & NON_DETERMINISTIC_IMPORTS, mod.name
        text = mod.read_text(encoding="utf-8")
        assert "tests" not in text, mod.name
        assert "HARBOR_WORKDIR" not in text, mod.name


def test_starter_is_stub() -> None:
    stub = (TASK_ROOT / "starter" / "app" / "logistics_recovery.py").read_text(encoding="utf-8")
    assert "NotImplementedError" in stub and len(stub) < 300
    for sym in ("def init_db", "def diagnose", "def recover", "class RecoveryReport"):
        assert sym not in stub


def test_test_results_artifact() -> None:
    if GATE_RUN or BOOTSTRAP:
        return
    text = (TASK_ROOT / "docs" / "test-results.txt").read_text(encoding="utf-8")
    assert "ALL GATES PASSED" in text
    assert "passed" in text
    assert "/workspace" not in text and "bounty-work" not in text
    assert "FAIL:" not in text


# -- couriers & assignment ---------------------------------------------------
def test_courier_lifecycle_and_unknowns() -> None:
    conn = _fresh()
    lr.add_courier(conn, "c1", R1, 1000.0)
    lr.heartbeat(conn, "c1", 1050.0)
    row = conn.execute("SELECT status, last_heartbeat_at FROM couriers WHERE courier_id = 'c1'").fetchone()
    assert tuple(row) == ("ONLINE", 1050.0)
    lr.set_offline(conn, "c1")
    assert conn.execute("SELECT status FROM couriers WHERE courier_id = 'c1'").fetchone()[0] == "OFFLINE"
    lr.heartbeat(conn, "c1", 1060.0)
    assert conn.execute("SELECT status FROM couriers WHERE courier_id = 'c1'").fetchone()[0] == "ONLINE"
    with pytest.raises(lr.UnknownCourier):
        lr.heartbeat(conn, "ghost", 1050.0)
    with pytest.raises(lr.UnknownCourier):
        lr.set_offline(conn, "ghost")
    with pytest.raises(lr.InvalidArgument):
        lr.add_courier(conn, "c1", R1, 1050.0)
    with pytest.raises(lr.InvalidArgument):
        lr.add_courier(conn, "", R1, 1050.0)
    with pytest.raises(lr.InvalidArgument):
        lr.add_courier(conn, "c9", "", 1050.0)


def test_create_waybill_defaults_and_duplicate() -> None:
    conn = _fresh()
    lr.create_waybill(conn, "w1", R1, 1000.0)
    row = conn.execute(
        "SELECT region, courier_id, status, attempts, updated_at FROM waybills WHERE waybill_id = 'w1'"
    ).fetchone()
    assert tuple(row) == (R1, None, "CREATED", 0, 1000.0)
    with pytest.raises(lr.InvalidArgument):
        lr.create_waybill(conn, "w1", R1, 1000.0)
    with pytest.raises(lr.InvalidArgument):
        lr.create_waybill(conn, "", R1, 1000.0)
    with pytest.raises(lr.InvalidArgument):
        lr.create_waybill(conn, "w2", "", 1000.0)


def test_assign_rules_and_heartbeat_boundary() -> None:
    conn = _fresh()
    lr.create_waybill(conn, "w1", R1, 1000.0)
    lr.create_waybill(conn, "w2", R1, 1000.0)
    lr.create_waybill(conn, "w3", R1, 1000.0)
    lr.add_courier(conn, "c1", R1, 1000.0)
    lr.add_courier(conn, "c2", R2, 1000.0)
    lr.assign(conn, "w1", "c1", 1000.0)
    row = conn.execute("SELECT courier_id, status, updated_at FROM waybills WHERE waybill_id = 'w1'").fetchone()
    assert tuple(row) == ("c1", "ASSIGNED", 1000.0)
    assert _outcomes(conn, "w1") == [("c1", "PENDING")]
    with pytest.raises(lr.AlreadyAssigned):
        lr.assign(conn, "w1", "c1", 1000.0)
    lr.assign(conn, "w1", "c1", 1000.0, force=True)
    assert len(_outcomes(conn, "w1")) == 2
    with pytest.raises(lr.CourierUnavailable):
        lr.assign(conn, "w2", "c2", 1000.0)
    with pytest.raises(lr.CourierUnavailable):
        lr.assign(conn, "w2", "c1", 1120.0)
    lr.assign(conn, "w2", "c1", 1119.9)
    with pytest.raises(lr.UnknownWaybill):
        lr.assign(conn, "nope", "c1", 1000.0)
    with pytest.raises(lr.UnknownCourier):
        lr.assign(conn, "w3", "ghost", 1000.0)
    lr.set_offline(conn, "c1")
    with pytest.raises(lr.CourierUnavailable):
        lr.assign(conn, "w3", "c1", 1120.0, force=True)
    lr.heartbeat(conn, "c1", 1120.0)
    lr.assign(conn, "w3", "c1", 1120.0)
    assert conn.execute("SELECT status, courier_id FROM waybills WHERE waybill_id = 'w3'").fetchone()[0] == "ASSIGNED"


def test_assign_offline_fresh_courier_rejected() -> None:
    conn = _fresh()
    lr.add_courier(conn, "c1", R1, 1000.0)
    lr.create_waybill(conn, "w1", R1, 1000.0)
    lr.set_offline(conn, "c1")
    with pytest.raises(lr.CourierUnavailable):
        lr.assign(conn, "w1", "c1", 1000.0)
    lr.heartbeat(conn, "c1", 1000.0)
    lr.assign(conn, "w1", "c1", 1000.0)
    row = conn.execute("SELECT courier_id, status FROM waybills WHERE waybill_id = 'w1'").fetchone()
    assert tuple(row) == ("c1", "ASSIGNED")


def test_assign_already_assigned_covers_terminal_status() -> None:
    conn = _fresh()
    lr.add_courier(conn, "c1", R1, 1000.0)
    for wid, status in (("w1", "PICKED_UP"), ("w2", "IN_TRANSIT"), ("w3", "DELIVERED"), ("w4", "CANCELLED")):
        _insert_waybill(conn, wid, R1, "c1", status, 0, 1000.0)
    conn.commit()
    for wid in ("w1", "w2", "w3", "w4"):
        with pytest.raises(lr.AlreadyAssigned):
            lr.assign(conn, wid, "c1", 1000.0)


# -- diagnosis ---------------------------------------------------------------
def test_diagnose_stale_dispatch_boundary() -> None:
    conn = _fresh()
    lr.create_waybill(conn, "w1", R1, 1000.0)
    lr.add_courier(conn, "c1", R1, 1000.0)
    lr.assign(conn, "w1", "c1", 1000.0)
    lr.heartbeat(conn, "c1", 1599.9)
    assert lr.diagnose(conn, 1599.9) == []
    lr.heartbeat(conn, "c1", 1600.0)
    issues = lr.diagnose(conn, 1600.0)
    assert [(i.code, i.waybill_id) for i in issues] == [("STALE_DISPATCH", "w1")]
    assert issues[0].detail


def test_diagnose_courier_lost_heartbeat_boundary() -> None:
    conn = _fresh()
    lr.create_waybill(conn, "w1", R1, 1000.0)
    lr.add_courier(conn, "c1", R1, 1000.0)
    lr.assign(conn, "w1", "c1", 1000.0)
    assert lr.diagnose(conn, 1119.9) == []
    issues = lr.diagnose(conn, 1120.0)
    assert [(i.code, i.waybill_id) for i in issues] == [("COURIER_LOST", "w1")]
    lr.heartbeat(conn, "c1", 1120.0)
    lr.set_offline(conn, "c1")
    assert [i.code for i in lr.diagnose(conn, 1120.0)] == ["COURIER_LOST"]


def test_diagnose_courier_lost_null_courier_and_picked_up() -> None:
    conn = _fresh()
    _insert_waybill(conn, "w1", R1, None, "ASSIGNED", 0, 1000.0)
    lr.add_courier(conn, "c1", R1, 1000.0)
    _insert_waybill(conn, "w2", R1, "c1", "PICKED_UP", 0, 1000.0)
    conn.commit()
    lr.set_offline(conn, "c1")
    got = [(i.code, i.waybill_id) for i in lr.diagnose(conn, 1000.0)]
    assert got == [("COURIER_LOST", "w1"), ("COURIER_LOST", "w2")]


def test_diagnose_picked_up_not_stale_and_in_transit_not_courier_lost() -> None:
    conn = _fresh()
    lr.add_courier(conn, "c1", R1, 1000.0)
    _insert_waybill(conn, "w1", R1, "c1", "PICKED_UP", 0, 0.0)
    _insert_waybill(conn, "w2", R1, "c1", "IN_TRANSIT", 0, 0.0)
    conn.commit()
    lr.set_offline(conn, "c1")
    got = [(i.code, i.waybill_id) for i in lr.diagnose(conn, 5000.0)]
    assert got == [("COURIER_LOST", "w1")]


def test_diagnose_duplicate_and_orphan_sorted() -> None:
    conn = _fresh()
    lr.create_waybill(conn, "w1", R1, 1000.0)
    lr.add_courier(conn, "c1", R1, 1000.0)
    lr.add_courier(conn, "c2", R1, 1000.0)
    lr.assign(conn, "w1", "c1", 1000.0)
    lr.assign(conn, "w1", "c2", 1000.0, force=True)
    _insert_waybill(conn, "w0", R1, "ghost", "ASSIGNED", 1, 1000.0)
    got = [(i.code, i.waybill_id) for i in lr.diagnose(conn, 1000.0)]
    assert got == [
        ("COURIER_LOST", "w0"),
        ("ORPHAN_WAYBILL", "w0"),
        ("DUPLICATE_ASSIGNMENT", "w1"),
    ]


def test_diagnose_orphan_covers_all_open_statuses() -> None:
    conn = _fresh()
    _insert_waybill(conn, "w1", R1, "ghost", "CREATED", 0, 0.0)
    _insert_waybill(conn, "w2", R1, "ghost", "UNASSIGNED", 0, 0.0)
    _insert_waybill(conn, "w3", R1, "ghost", "IN_TRANSIT", 0, 0.0)
    _insert_waybill(conn, "w4", R1, "ghost", "DELIVERED", 0, 0.0)
    _insert_waybill(conn, "w5", R1, "ghost", "FAILED_MANUAL", 4, 0.0)
    _insert_waybill(conn, "w6", R1, None, "CREATED", 0, 0.0)
    conn.commit()
    got = [(i.code, i.waybill_id) for i in lr.diagnose(conn, 1000.0)]
    assert got == [("ORPHAN_WAYBILL", "w1"), ("ORPHAN_WAYBILL", "w2"), ("ORPHAN_WAYBILL", "w3")]


# -- recovery ----------------------------------------------------------------
def test_recover_reassigns_least_loaded_courier() -> None:
    conn = _fresh()
    for cid in ("c1", "c2", "c3", "c4"):
        lr.add_courier(conn, cid, R1, 1000.0)
    lr.create_waybill(conn, "w1", R1, 1000.0)
    lr.assign(conn, "w1", "c4", 1000.0)
    lr.create_waybill(conn, "w_other", R1, 1000.0)
    lr.assign(conn, "w_other", "c2", 1000.0)
    lr.set_offline(conn, "c4")
    report = lr.recover(conn, 1100.0)
    assert report.reassigned == ("w1",)
    row = conn.execute("SELECT courier_id, status, attempts FROM waybills WHERE waybill_id = 'w1'").fetchone()
    assert tuple(row) == ("c1", "ASSIGNED", 1)
    assert _outcomes(conn, "w1") == [("c4", "FAILED_REASSIGNED"), ("c1", "PENDING")]
    assert _logs(conn)[-1] == ("w1", "REASSIGN", "COURIER_LOST")


def test_recover_reassign_tie_break_and_skips_stale_heartbeat() -> None:
    conn = _fresh()
    lr.add_courier(conn, "c1", R1, 900.0)
    lr.add_courier(conn, "c2", R1, 1000.0)
    lr.add_courier(conn, "c3", R1, 1120.0)
    lr.add_courier(conn, "c4", R1, 1120.0)
    lr.add_courier(conn, "c9", R2, 1120.0)
    lr.create_waybill(conn, "w1", R1, 1000.0)
    lr.assign(conn, "w1", "c2", 1000.0)
    lr.set_offline(conn, "c2")
    report = lr.recover(conn, 1120.0)
    assert report.reassigned == ("w1",)
    row = conn.execute("SELECT courier_id, attempts FROM waybills WHERE waybill_id = 'w1'").fetchone()
    assert tuple(row) == ("c3", 1)


def test_recover_stale_dispatch_reassigns_and_logs_trigger() -> None:
    conn = _fresh()
    lr.add_courier(conn, "c1", R1, 1000.0)
    lr.add_courier(conn, "c2", R1, 1000.0)
    lr.create_waybill(conn, "w1", R1, 1000.0)
    lr.assign(conn, "w1", "c1", 1000.0)
    lr.heartbeat(conn, "c1", 1700.0)
    lr.heartbeat(conn, "c2", 1700.0)
    report = lr.recover(conn, 1700.0)
    assert report.reassigned == ("w1",)
    row = conn.execute("SELECT courier_id, status, attempts FROM waybills WHERE waybill_id = 'w1'").fetchone()
    assert tuple(row) == ("c2", "ASSIGNED", 1)
    assert _logs(conn) == [("w1", "REASSIGN", "STALE_DISPATCH")]


def test_recover_no_courier_unassigns_and_logs_no_courier() -> None:
    conn = _fresh()
    lr.add_courier(conn, "c1", R1, 1000.0)
    lr.create_waybill(conn, "w1", R1, 1000.0)
    lr.assign(conn, "w1", "c1", 1000.0)
    lr.set_offline(conn, "c1")
    report = lr.recover(conn, 1100.0)
    assert report.unassigned == ("w1",)
    assert report.reassigned == ()
    row = conn.execute("SELECT status, courier_id, attempts FROM waybills WHERE waybill_id = 'w1'").fetchone()
    assert tuple(row) == ("UNASSIGNED", None, 1)
    assert _logs(conn) == [("w1", "UNASSIGN", "NO_COURIER")]


def test_recover_manual_failure_boundary() -> None:
    conn = _fresh()
    lr.add_courier(conn, "c1", R1, 1000.0)
    _insert_waybill(conn, "w_dead", R1, "c1", "ASSIGNED", 3, 0.0)
    _insert_attempt(conn, "w_dead", "c1", "PENDING", 0.0)
    _insert_waybill(conn, "w_ok", R1, "c1", "ASSIGNED", 2, 0.0)
    _insert_attempt(conn, "w_ok", "c1", "PENDING", 0.0)
    conn.commit()
    report = lr.recover(conn, 1000.0)
    assert report.manual_failed == ("w_dead",)
    assert report.reassigned == ("w_ok",)
    dead = conn.execute("SELECT status, courier_id, attempts FROM waybills WHERE waybill_id = 'w_dead'").fetchone()
    assert tuple(dead) == ("FAILED_MANUAL", None, 4)
    ok = conn.execute("SELECT status, courier_id, attempts FROM waybills WHERE waybill_id = 'w_ok'").fetchone()
    assert tuple(ok) == ("ASSIGNED", "c1", 3)
    assert _outcomes(conn, "w_dead") == [("c1", "FAILED_REASSIGNED")]
    assert ("w_dead", "MANUAL_REVIEW", "STALE_DISPATCH") in _logs(conn)


def test_recover_duplicate_keeps_waybill_courier_attempt() -> None:
    conn = _fresh()
    lr.add_courier(conn, "c1", R1, 1000.0)
    lr.add_courier(conn, "c2", R1, 1000.0)
    lr.create_waybill(conn, "w1", R1, 1000.0)
    lr.assign(conn, "w1", "c1", 1000.0)
    lr.assign(conn, "w1", "c2", 1000.0, force=True)
    report = lr.recover(conn, 1000.0)
    assert report.duplicates_cancelled == ("w1",)
    assert report.reassigned == () and report.unassigned == ()
    assert _outcomes(conn, "w1") == [("c1", "CANCELLED_DUPLICATE"), ("c2", "PENDING")]
    assert ("w1", "CANCEL_DUPLICATE", "DUPLICATE_ASSIGNMENT") in _logs(conn)
    assert lr.diagnose(conn, 1000.0) == []


def test_recover_duplicate_no_match_keeps_earliest_attempt() -> None:
    conn = _fresh()
    _insert_waybill(conn, "w1", R1, None, "CREATED", 0, 1000.0)
    _insert_attempt(conn, "w1", "c2", "PENDING", 10.0)
    _insert_attempt(conn, "w1", "c1", "PENDING", 20.0)
    conn.commit()
    report = lr.recover(conn, 1000.0)
    assert report.duplicates_cancelled == ("w1",)
    assert _outcomes(conn, "w1") == [("c2", "PENDING"), ("c1", "CANCELLED_DUPLICATE")]


def test_recover_orphan_waybill_unassigns() -> None:
    conn = _fresh()
    _insert_waybill(conn, "w1", R1, "ghost", "ASSIGNED", 1, 1000.0)
    conn.commit()
    report = lr.recover(conn, 1000.0)
    assert report.unassigned == ("w1",)
    assert report.reassigned == ()
    row = conn.execute("SELECT status, courier_id FROM waybills WHERE waybill_id = 'w1'").fetchone()
    assert tuple(row) == ("UNASSIGNED", None)
    assert _logs(conn) == [("w1", "UNASSIGN_ORPHAN", "ORPHAN_WAYBILL")]
    assert lr.diagnose(conn, 1000.0) == []


def test_recover_orphan_open_status_ghost_courier() -> None:
    conn = _fresh()
    lr.add_courier(conn, "c1", R1, 1000.0)
    _insert_waybill(conn, "w1", R1, "ghost", "CREATED", 0, 0.0)
    _insert_waybill(conn, "w2", R1, "ghost", "UNASSIGNED", 0, 0.0)
    conn.commit()
    report = lr.recover(conn, 1000.0)
    assert report.unassigned == ("w1", "w2")
    assert report.reassigned == ()
    rows = conn.execute("SELECT waybill_id, status, courier_id FROM waybills ORDER BY waybill_id").fetchall()
    assert [tuple(r) for r in rows] == [("w1", "UNASSIGNED", None), ("w2", "UNASSIGNED", None)]


def test_recover_multi_waybill_report_sorted() -> None:
    conn = _fresh()
    lr.add_courier(conn, "c1", R1, 1000.0)
    for wid in ("w3", "w1", "w2"):
        _insert_waybill(conn, wid, R1, "ghost", "ASSIGNED", 0, 1000.0)
        _insert_attempt(conn, wid, "ghost", "PENDING", 5.0)
        _insert_attempt(conn, wid, "c1", "PENDING", 6.0)
    conn.commit()
    report = lr.recover(conn, 1000.0)
    assert report.unassigned == ("w1", "w2", "w3")
    assert report.duplicates_cancelled == ("w1", "w2", "w3")
    assert [i.waybill_id for i in report.diagnosed] == ["w1", "w1", "w1", "w2", "w2", "w2", "w3", "w3", "w3"]


def test_recover_second_call_is_idempotent() -> None:
    conn = _fresh()
    for cid in ("c1", "c2"):
        lr.add_courier(conn, cid, R1, 1000.0)
    _insert_waybill(conn, "w1", R1, "c1", "ASSIGNED", 0, 0.0)
    _insert_attempt(conn, "w1", "c1", "PENDING", 0.0)
    lr.create_waybill(conn, "w2", R1, 1000.0)
    lr.assign(conn, "w2", "c1", 1000.0)
    lr.assign(conn, "w2", "c2", 1000.0, force=True)
    lr.set_offline(conn, "c1")
    conn.commit()
    first = lr.recover(conn, 1000.0)
    assert first.reassigned == ("w1",)
    assert first.duplicates_cancelled == ("w2",)
    log_count = conn.execute("SELECT COUNT(*) FROM recovery_log").fetchone()[0]
    assert log_count == 2
    second = lr.recover(conn, 1000.0)
    assert second.diagnosed == ()
    assert (second.reassigned, second.unassigned, second.duplicates_cancelled,
            second.manual_failed) == ((), (), (), ())
    assert conn.execute("SELECT COUNT(*) FROM recovery_log").fetchone()[0] == log_count


# -- cursor scan & reconcile -------------------------------------------------
def test_scan_region_filters_terminal_and_paginates() -> None:
    conn = _fresh()
    for wid, status in (("w1", "DELIVERED"), ("w2", "ASSIGNED"), ("w3", "CREATED"),
                        ("w4", "CANCELLED"), ("w5", "UNASSIGNED")):
        _insert_waybill(conn, wid, R1, None, status, 0, 0.0)
    _insert_waybill(conn, "w6", R2, None, "CREATED", 0, 0.0)
    conn.commit()
    assert lr.scan_region(conn, R1, "", 1) == [("w2", "ASSIGNED")]
    assert lr.scan_region(conn, R1, "w2", 2) == [("w3", "CREATED"), ("w5", "UNASSIGNED")]
    assert lr.scan_region(conn, R1, "w5", 5) == []
    with pytest.raises(lr.InvalidArgument):
        lr.scan_region(conn, R1, "", 0)


def test_scan_region_rejects_bad_limit() -> None:
    conn = _fresh()
    for bad in (0, -1, True, False, "2", 1.5, None):
        with pytest.raises(lr.InvalidArgument):
            lr.scan_region(conn, R1, "", bad)


def test_cursor_monotonic() -> None:
    conn = _fresh()
    assert lr.get_cursor(conn, R1) is None
    assert lr.save_cursor(conn, R1, "w2", 1.0) == "w2"
    assert lr.save_cursor(conn, R1, "w2", 2.0) == "w2"
    with pytest.raises(lr.CursorRegression):
        lr.save_cursor(conn, R1, "w1", 3.0)
    assert lr.get_cursor(conn, R1) == "w2"
    assert lr.save_cursor(conn, R1, "w3", 4.0) == "w3"
    assert lr.get_cursor(conn, R1) == "w3"


def test_cursor_invalid_arguments() -> None:
    conn = _fresh()
    with pytest.raises(lr.InvalidArgument):
        lr.save_cursor(conn, "", "w1", 1.0)
    with pytest.raises(lr.InvalidArgument):
        lr.save_cursor(conn, R1, "", 1.0)
    assert lr.get_cursor(conn, R1) is None


def test_reconcile_counts() -> None:
    conn = _fresh()
    lr.add_courier(conn, "c1", R1, 1000.0)
    lr.create_waybill(conn, "w1", R1, 1000.0)
    lr.assign(conn, "w1", "c1", 1000.0)
    lr.create_waybill(conn, "w2", R1, 1000.0)
    _insert_waybill(conn, "w3", R1, "c1", "DELIVERED", 1, 1000.0)
    conn.commit()
    rec = lr.reconcile(conn)
    assert rec["pending_attempts"] == 1
    assert rec["recovered_actions"] == 0
    by_status = rec["by_status"]
    assert by_status == {
        "ASSIGNED": 1, "CANCELLED": 0, "CREATED": 1, "DELIVERED": 1,
        "FAILED_MANUAL": 0, "IN_TRANSIT": 0, "PICKED_UP": 0, "UNASSIGNED": 0,
    }
    assert list(by_status) == sorted(by_status)
    lr.set_offline(conn, "c1")
    lr.recover(conn, 1000.0)
    rec2 = lr.reconcile(conn)
    assert rec2["recovered_actions"] == 1
    assert rec2["pending_attempts"] == 0
