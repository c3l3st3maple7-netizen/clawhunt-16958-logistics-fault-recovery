#!/usr/bin/env python3
"""Mutation testing for #16958: apply semantic mutants to the reference module and require every one to be killed.

Writes docs/mutation_report.json with per-mutant label, module, description, status and failing tests.
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

TASK_ROOT = Path(__file__).resolve().parents[1]
MODULE = "app/logistics_recovery.py"
MUTANTS = [
    {
        "label": "heartbeat_boundary_strict",
        "description": "assign treats now - last_heartbeat_at == 120 as still fresh (> instead of >=)",
        "old": "    if now - float(crow[2]) >= HEARTBEAT_TIMEOUT_SEC:",
        "new": "    if now - float(crow[2]) > HEARTBEAT_TIMEOUT_SEC:",
    },
    {
        "label": "stale_boundary_strict",
        "description": "diagnose STALE_DISPATCH excludes the exact 600s boundary (> instead of >=)",
        "old": "        if status == \"ASSIGNED\" and age >= DISPATCH_TIMEOUT_SEC:",
        "new": "        if status == \"ASSIGNED\" and age > DISPATCH_TIMEOUT_SEC:",
    },
    {
        "label": "reassign_limit_off_by_one",
        "description": "attempts == MAX_REASSIGN is sent to manual review instead of being reassigned",
        "old": "            if new_attempts > MAX_REASSIGN:",
        "new": "            if new_attempts >= MAX_REASSIGN:",
    },
    {
        "label": "duplicate_keep_wrong_attempt",
        "description": "duplicate cleanup always keeps the earliest PENDING attempt and ignores waybills.courier_id",
        "old": "            keep = next((aid for aid, cid in parsed if cid == courier_id), parsed[0][0])",
        "new": "            keep = parsed[0][0]",
    },
    {
        "label": "duplicate_keep_latest_fallback",
        "description": "when no PENDING attempt matches the waybill courier, keeps the latest attempt instead of the earliest",
        "old": "            keep = next((aid for aid, cid in parsed if cid == courier_id), parsed[0][0])",
        "new": "            keep = next((aid for aid, cid in parsed if cid == courier_id), parsed[-1][0])",
    },
    {
        "label": "orphan_scope_narrowed",
        "description": "ORPHAN_WAYBILL only covers ASSIGNED/PICKED_UP/IN_TRANSIT and misses CREATED/UNASSIGNED with a ghost courier",
        "old": "        if status in OPEN_STATUSES and courier_id is not None and courier_id not in couriers:",
        "new": "        if status in ACTIVE_STATUSES and courier_id is not None and courier_id not in couriers:",
    },
    {
        "label": "offline_courier_allowed",
        "description": "assign no longer rejects an OFFLINE courier",
        "old": "    if str(crow[1]) != \"ONLINE\":",
        "new": "    if False:",
    },
    {
        "label": "pick_courier_reversed_tiebreak",
        "description": "reassign picks the most-loaded (and lexicographically largest) courier instead of the least-loaded",
        "old": "        if best_key is None or key < best_key:",
        "new": "        if best_key is None or key > best_key:",
    },
    {
        "label": "cursor_regression_allowed",
        "description": "save_cursor accepts a cursor smaller than the stored cursor",
        "old": "    if current is not None and cursor < current:",
        "new": "    if False:",
    },
    {
        "label": "scan_cursor_inclusive",
        "description": "scan_region uses waybill_id >= cursor so pages overlap",
        "old": "        f\"SELECT waybill_id, status FROM waybills WHERE region = ? AND waybill_id > ? \"",
        "new": "        f\"SELECT waybill_id, status FROM waybills WHERE region = ? AND waybill_id >= ? \"",
    },
    {
        "label": "no_courier_log_code_wrong",
        "description": "UNASSIGN log writes the trigger code instead of NO_COURIER when no courier is reachable",
        "old": "                _log(conn, waybill_id, \"UNASSIGN\", \"NO_COURIER\",",
        "new": "                _log(conn, waybill_id, \"UNASSIGN\", trigger,",
    },
    {
        "label": "reconcile_pending_counts_all",
        "description": "reconcile counts every dispatch attempt as pending regardless of outcome",
        "old": "        \"SELECT COUNT(*) FROM dispatch_attempts WHERE outcome = 'PENDING'\").fetchone()[0])",
        "new": "        \"SELECT COUNT(*) FROM dispatch_attempts\").fetchone()[0])",
    },
]

_FAILED = re.compile(r"FAILED (tests/[^\s:]+::[^\s]+)")


def main() -> int:
    workdir = Path(sys.argv[1]).resolve()
    source = (workdir / MODULE).read_text(encoding="utf-8")
    results: list[dict[str, object]] = []
    for mutant in MUTANTS:
        label = str(mutant["label"])
        old = str(mutant["old"])
        new = str(mutant["new"])
        if old not in source:
            results.append({"label": label, "module": MODULE, "description": mutant["description"],
                            "status": "invalid", "reason": "pattern not found"})
            continue
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "work"
            shutil.copytree(workdir, copy)
            (copy / MODULE).write_text(source.replace(old, new, 1), encoding="utf-8")
            env = dict(os.environ)
            env["HARBOR_WORKDIR"] = str(copy)
            env["HARBOR_GATE_RUN"] = "1"
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", "tests/test_outputs.py", "-q", "-p", "no:cacheprovider"],
                cwd=TASK_ROOT, env=env, capture_output=True, text=True,
            )
            killed = proc.returncode != 0
            failed = sorted(set(_FAILED.findall(proc.stdout + proc.stderr)))[:6]
            results.append({
                "label": label,
                "module": MODULE,
                "description": mutant["description"],
                "status": "killed" if killed else "survived",
                "returncode": proc.returncode,
                "failed_tests": failed,
            })
    total = len(MUTANTS)
    killed_count = sum(1 for r in results if r["status"] == "killed")
    report = {
        "task_id": "16958",
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "python": platform.python_version(),
        "mutants": total,
        "killed": killed_count,
        "kill_rate": round(killed_count / total, 3),
        "results": results,
    }
    out = TASK_ROOT / "docs" / "mutation_report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
    return 0 if killed_count == total else 1


if __name__ == "__main__":
    sys.exit(main())
