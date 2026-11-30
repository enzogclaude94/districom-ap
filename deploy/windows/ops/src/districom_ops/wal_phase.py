"""The phase of a running C10, for the operations that must not go on while it verifies repo2 without
``operations.lock`` (W2-C10, Enzo 2026-11-30).

C10 writes ``state\\wal-shutdown-phase.json`` at each phase: ``local`` (both locks), ``repo2`` (``backup.lock``
only), ``final`` (``operations.lock`` again), and at the end ``finished``, ``interrupted`` or ``lost``. It is kept
as the audit of the last run (the operations record has the steps too). **It never decides alone:** a ``repo2``
record counts only while the operating system says ``backup.lock`` is held and the running heavy task is that C10
(:func:`network_phase`). A record left by a C10 that died is reported as such, never taken as live.

Who checks it: the start of PostgreSQL (``services._start``), ``services start`` and the supervisor
(``safety.start_blockers``), ``maintenance close`` and ``resume``. Heavy backup tasks are kept out by
``backup.lock`` itself, ``maintenance open`` by the open window.
"""

import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from districom_backup.repo import write_atomic

from districom_ops import tasklock

PHASE_FILE = "wal-shutdown-phase.json"
TASK = "wal_verify_shutdown"
NETWORK = "repo2"


def path(state_dir: Path) -> Path:
    return state_dir / PHASE_FILE


def read(state_dir: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path(state_dir).read_text("utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {"phase": "unreadable"}
    return data if isinstance(data, dict) else {"phase": "unreadable"}


def token_digest(token: str) -> str:
    """What the record says about the lock: a digest, never the token itself."""
    return hashlib.sha256(token.encode("ascii")).hexdigest()[:16]


def write(state_dir: Path, owner: str, phase: str, token: str, **detail: Any) -> dict[str, Any]:
    now = datetime.now(UTC).isoformat()
    record = read(state_dir) or {}
    history = list(record.get("history", [])) if record.get("owner") == owner else []
    history.append({"phase": phase, "at": now})
    new = {"owner": owner, "pid": os.getpid(), "phase": phase, "at": now, "lock": token_digest(token),
           "history": history[-20:], **detail}  # fmt: skip
    write_atomic(path(state_dir), json.dumps(new, ensure_ascii=False).encode("utf-8"))
    return new


def network_phase(state_dir: Path) -> dict[str, Any] | None:
    """The record of a C10 verifying repo2 **now**: the record says ``repo2``, ``backup.lock`` is held (asked to the
    operating system) and the running heavy task is that C10. An unreadable record while a C10 holds
    ``backup.lock`` counts as live (fail safe)."""
    record = read(state_dir)
    if record is None or not tasklock.heavy_task_running(state_dir):
        return None
    running = tasklock.running_task(state_dir) or {}
    if record.get("phase") == "unreadable":
        return record if running.get("task") == TASK else None
    if record.get("phase") != NETWORK:
        return None
    if running.get("task") != TASK or running.get("run_id") != record.get("owner"):
        return None
    return record


def refusal(state_dir: Path, operation: str) -> str | None:
    record = network_phase(state_dir)
    if record is None:
        return None
    return (f"{operation} refused: C10 ({record.get('owner', 'unknown')}) is verifying repo2 without the operations "
            "lock; wait for it or stop it with services stop")  # fmt: skip
