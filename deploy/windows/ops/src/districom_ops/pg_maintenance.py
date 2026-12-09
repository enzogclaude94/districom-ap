"""The temporary suspension of autovacuum around the C10 cut (W2-C10, protocol approved by Enzo on 2026-11-30).

Autovacuum between the cut and the shutdown writes WAL that is not on the closed list: a FAIL, rightly (D3). The
list is never widened; instead C10 suspends autovacuum **before** the cut and the suspension never outlives the
operation:

* ``districom.conf`` ends with ``include_if_exists = '<state>\\pg-maintenance\\districom-maintenance.conf'``. While
  that file does not exist the line changes nothing. ``postgresql.auto.conf`` is never touched.
* :func:`suspend` (superuser SQL, before the cut): the journal ``autovacuum-suspension.json`` first, with the
  owner and the original value and its origin; then the file with ``autovacuum = off``; ``pg_reload_conf()``; the
  effective value **and its origin** checked in ``pg_settings``; then at most 120 s for the workers to end.
  Workers are never terminated, normal or anti-wraparound: if one is left the cut is refused and the suspension
  restored.
* After the clean shutdown, with PostgreSQL stopped, :func:`remove_file` deletes the file: the next start reads
  the original configuration, whoever starts it. No SQL runs after the cut.
* Every start of PostgreSQL by DistriCom (``services.start_chain``: the supervisor, ``services start``, the
  trial, the automatic recovery) removes a file left behind **before** starting, then checks the effective value
  against the journal (:func:`verify_after_start`) and only then deletes the journal. With PostgreSQL still
  running after an interruption, an administrator path (trial, ``resume``) restores with a reload
  (:func:`restore_running`) before writes may come back.
* While the journal exists, ``safety.start_blockers`` refuses the application and ``resume`` refuses: a
  suspension that cannot be shown restored keeps the system blocked until an administrator acts.

A start of PostgreSQL outside DistriCom (``sc start``, ``pg_ctl``) skips the removal: autovacuum stays off until
the next start by DistriCom (anti-wraparound vacuums still run), and the journal keeps the application blocked.
"""

import json
import logging
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from districom_backup.repo import write_atomic

log = logging.getLogger("districom_ops")

FOLDER = "pg-maintenance"
CONF = "districom-maintenance.conf"
JOURNAL = "autovacuum-suspension.json"
WORKERS_WAIT_SECONDS = 120
RELOAD_SECONDS = 15
SETTING_SQL = "SELECT setting, source, coalesce(sourcefile, '') FROM pg_settings WHERE name = 'autovacuum';"
WORKERS_SQL = (
    "SELECT count(*), count(*) FILTER (WHERE query LIKE '%to prevent wraparound%') "
    "FROM pg_stat_activity WHERE backend_type = 'autovacuum worker';"
)
CONTENT = (
    b"# Written by districom-ops (W2-C10) for one C10 run, removed once PostgreSQL is stopped.\nautovacuum = off\n"
)

Sql = Callable[[str], list[str]]


class SuspensionError(Exception):
    """The suspension could not be applied, checked or restored. The message names the reason, never a value."""


def folder(state_dir: Path) -> Path:
    return state_dir / FOLDER


def conf_file(state_dir: Path) -> Path:
    return folder(state_dir) / CONF


def journal_file(state_dir: Path) -> Path:
    return folder(state_dir) / JOURNAL


def include_line(state_dir: Path) -> str:
    return f"include_if_exists = '{conf_file(state_dir).as_posix()}'"


def _same(a: str, b: Path) -> bool:
    return bool(a) and os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(str(b)))


def read_journal(state_dir: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(journal_file(state_dir).read_text("utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {"state": "unreadable"}
    return data if isinstance(data, dict) else {"state": "unreadable"}


def _note(state_dir: Path, journal: dict[str, Any], state: str, **detail: Any) -> None:
    """A state change recorded when possible: the stack may read and delete in this folder, never write (C3), so
    its transitions are best effort; what decides is the file, the journal's presence and the effective value."""
    try:
        _save(state_dir, journal, state, **detail)
    except OSError:
        log.warning("autovacuum_suspension_not_recorded", extra={"state": state})


def _save(state_dir: Path, journal: dict[str, Any], state: str, **detail: Any) -> dict[str, Any]:
    now = datetime.now(UTC).isoformat()
    new = {**journal, **detail, "state": state, "history": [*journal.get("history", []), {"state": state, "at": now}]}
    write_atomic(journal_file(state_dir), json.dumps(new, ensure_ascii=False).encode("utf-8"))
    log.info("autovacuum_suspension", extra={"state": state, "operation": journal.get("owner")})
    return new


def blocker(state_dir: Path) -> str | None:
    """Why writes must not come back while a suspension is not shown restored."""
    journal = read_journal(state_dir)
    if journal is None:
        return None
    return (f"autovacuum suspension of {journal.get('owner', 'unknown')} not restored ({journal.get('state')}): "
            "a start by DistriCom or an administrator's resume restores it")  # fmt: skip


def _setting(sql: Sql) -> tuple[str, str, str]:
    rows = sql(SETTING_SQL)
    if len(rows) != 1 or rows[0].count("|") < 2:
        raise SuspensionError("pg_settings did not answer for autovacuum")
    value, source, sourcefile = rows[0].split("|", 2)
    return value, source, sourcefile


def _expect(state_dir: Path, sql: Sql, value: str, *, ours: bool) -> None:
    """The effective value and its origin after a reload: from the maintenance file (``ours``) or not."""
    deadline = time.monotonic() + RELOAD_SECONDS
    while True:
        current, _, sourcefile = _setting(sql)
        if current == value and _same(sourcefile, conf_file(state_dir)) == ours:
            return
        if time.monotonic() >= deadline:
            origin = "the maintenance file" if _same(sourcefile, conf_file(state_dir)) else "elsewhere"
            raise SuspensionError(f"autovacuum is {current}, set {origin}, after the reload (expected {value})")
        time.sleep(0.5)


def suspend(state_dir: Path, owner: str, sql: Sql, *, include_present: bool,
            wait_seconds: float = WORKERS_WAIT_SECONDS, poll_seconds: float = 1.0) -> dict[str, Any]:  # fmt: skip
    """Before the cut, with PostgreSQL running and the superuser's ``sql``. Raises :class:`SuspensionError` (the
    cut must not happen) after restoring what it changed; if even that fails, the journal stays (blocked)."""
    if not include_present:
        raise SuspensionError("districom.conf does not include the maintenance file: run tasks install")
    if read_journal(state_dir) is not None:
        raise SuspensionError("an earlier autovacuum suspension is not restored: not starting another")
    if conf_file(state_dir).exists():
        raise SuspensionError("a maintenance file exists without its journal: not touching it")
    value, source, sourcefile = _setting(sql)
    if Path(sourcefile.replace("\\", "/")).name == "postgresql.auto.conf":
        raise SuspensionError("autovacuum is set in postgresql.auto.conf (ALTER SYSTEM), which would override the "
                              "suspension: not touching it")  # fmt: skip
    folder(state_dir).mkdir(parents=True, exist_ok=True)
    journal = _save(state_dir, {"owner": owner, "created_at": datetime.now(UTC).isoformat(),
                                "original": {"value": value, "source": source, "sourcefile": sourcefile}},
                    "suspending")  # fmt: skip
    try:
        write_atomic(conf_file(state_dir), CONTENT)
        sql("SELECT pg_reload_conf();")
        _expect(state_dir, sql, "off", ours=True)
        journal = _save(state_dir, journal, "suspended")
        _wait_workers(sql, wait_seconds, poll_seconds)
    except BaseException:
        restore_running(state_dir, sql)  # raises its own error when the restoration fails (the journal stays)
        raise
    return journal


def _wait_workers(sql: Sql, wait_seconds: float, poll_seconds: float) -> None:
    deadline = time.monotonic() + wait_seconds
    while True:
        rows = sql(WORKERS_SQL)
        try:
            workers, wraparound = (int(x) for x in rows[0].split("|"))
        except (IndexError, ValueError):
            raise SuspensionError("pg_stat_activity did not answer for the autovacuum workers") from None
        if workers == 0:
            return
        if time.monotonic() >= deadline:
            raise SuspensionError(f"{workers} autovacuum workers still running after {wait_seconds:.0f} s "
                                  f"({wraparound} to prevent wraparound); none is terminated: no cut")  # fmt: skip
        time.sleep(poll_seconds)


def remove_file(state_dir: Path) -> None:
    """Delete the maintenance file (PostgreSQL stopped, or before a reload). Raises when it cannot: the journal
    then records it and the system stays blocked."""
    journal = read_journal(state_dir)
    try:
        conf_file(state_dir).unlink(missing_ok=True)
    except OSError as exc:
        if journal is not None:
            _note(state_dir, journal, "remove_failed")
        raise SuspensionError(f"the maintenance file could not be removed ({type(exc).__name__})") from exc
    if journal is not None and journal.get("state") in ("suspending", "suspended", "remove_failed"):
        _note(state_dir, journal, "file_removed")


def _finish(state_dir: Path, journal: dict[str, Any]) -> None:
    journal_file(state_dir).unlink(missing_ok=True)
    log.info("autovacuum_restored", extra={"operation": journal.get("owner")})


def restore_running(state_dir: Path, sql: Sql) -> None:
    """PostgreSQL running (an interruption before the shutdown, or a resume): remove the file, reload, and check
    the original value is effective again and does not come from the maintenance file."""
    journal = read_journal(state_dir)
    remove_file(state_dir)
    if journal is None:
        return
    original = str((journal.get("original") or {}).get("value", "on"))
    try:
        sql("SELECT pg_reload_conf();")
        _expect(state_dir, sql, original, ours=False)
    except Exception as exc:
        _note(state_dir, read_journal(state_dir) or journal, "restore_failed", reason=str(exc)[:200])
        raise SuspensionError(f"autovacuum could not be shown restored: {exc}") from exc
    _finish(state_dir, journal)


def before_start(state_dir: Path) -> None:
    """Before PostgreSQL starts (any DistriCom path): a maintenance file left behind is removed first."""
    if conf_file(state_dir).exists():
        owner = (read_journal(state_dir) or {}).get("owner")
        log.warning("autovacuum_maintenance_file_left", extra={"operation": owner})
        remove_file(state_dir)


def verify_after_start(state_dir: Path, show: Callable[[], str]) -> None:
    """After PostgreSQL started (any DistriCom path, no superuser needed): with no maintenance file, the effective
    value must be the original one; only then the journal goes. Raises otherwise (the journal stays: blocked)."""
    journal = read_journal(state_dir)
    if journal is None:
        return
    if conf_file(state_dir).exists():  # PostgreSQL was already running: only a reload (administrator) restores it
        _note(state_dir, journal, "restore_failed", reason="the maintenance file is still there after the start")
        raise SuspensionError("the maintenance file is still there after the start")
    original = (journal.get("original") or {}).get("value")
    current = show()
    if original is None or current != original:
        _note(state_dir, journal, "restore_failed", reason=f"autovacuum is {current} after the start")
        raise SuspensionError(f"autovacuum is {current} after the start, not the original {original}")
    _finish(state_dir, journal)
