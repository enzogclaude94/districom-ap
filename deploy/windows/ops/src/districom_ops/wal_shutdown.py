"""Verification of the WAL at shutdown (W2-C10, ``docs/WINDOWS_W2C_PLAN.md`` §C10; decisions D1 to D4 of Enzo,
2026-11-27): after the recorded cut LSN nothing but the shutdown itself wrote WAL, the shutdown was clean, and the
WAL up to the cut is in ``repo1`` and in ``repo2``, verified by content.

C10 is a **verifier**. It runs inside the maintenance window of its own operation, with the C9-B write block of
that same operation in place (journal ``blocked``, same owner, same lock) and no heavy backup task (it holds
``backup.lock`` itself while it works). It does not shut Windows down, does not decide what happens after a FAIL
(C11 does) and does not prove that the copies restore (C7). It leaves PostgreSQL **stopped**.

Steps (:func:`verify`):

1. **Cut.** In one session of the superuser, on the ``postgres`` database: ``CHECKPOINT`` (so no timed checkpoint
   falls right after the cut), the restore point of the day and ``pg_switch_wal()``. Its result is the **cut LSN**:
   the end of the switch record, in the **cut segment**. No SQL runs after it: a new session would read the
   catalogs and could write WAL (hint bits) after the cut.
2. **Fixed set.** Before anything else, the exact set of files the cut needs, from the newest retained base backup
   of ``repo1`` to the cut segment, following the timeline history, plus every ``.history`` file of that history.
   The older segments, from the oldest retained base backup, are checked for continuity (presence and size).
3. **repo1.** Wait for the archiver to put the cut segment there (the file, not a query). Every file of the set must
   be there; its SHA-256 must be that of the server's file while the server still has it (``pg_wal``), and a
   segment must be whole. The archived cut segment must end with this run's restore point and switch.
4. **Clean shutdown** (fast mode: the Windows service, or ``pg_ctl -m fast``) and wait until it is stopped.
5. **The WAL after the cut**, every record from the first byte after the cut segment to the end of the WAL, read
   with ``pg_waldump`` from the server's files or, when the shutdown already archived and removed one, from its copy
   in ``repo1``. Only a closed list is allowed (:data:`ALLOWED`); anything else is a FAIL that names its resource
   manager, type, LSN and transaction (never data). The last record must be the shutdown checkpoint.
6. **pg_controldata**: «shut down», the latest checkpoint is that last record (its redo too) and the timeline is
   the one of the cut.
7. **repo2** (D1): only after repo1 verified (a copy that does not verify is never sent), a synchronous
   ``offsite push``; then every file of the fixed set is **downloaded** from the encrypted remote, decrypted by
   rclone and compared by SHA-256 with the reference (the server's file, else repo1's). The upload's success and the
   remote's metadata are not evidence. Unreachable or unverifiable: FAIL with its reason (D2).

Results are kept per check (``cut``, ``repo1``, ``shutdown``, ``wal_after_cut``, ``controldata``, ``repo2``) and
in ``state\\wal-shutdown\\<operation>-<time>\\``, readable by administrators only: ``result.json``, the dumps of
``pg_waldump`` and ``pg_controldata``, the WAL after the cut on a FAIL, and the files downloaded from repo2 that
the evidence lists (the cut segment and the history files) or that did not match. PASS only when every check
passes; then ``evidence`` is the evidence of the close that C9-B verifies (:func:`write_block.evidence_problems`).

**The list of allowed records** (D3; fixed on PostgreSQL 17.6, C10-8): ``XLOG/SWITCH`` (the shutdown itself
switches segment when archiving is on and WAL was written since the cut; also ``archive_timeout``),
``XLOG/CHECKPOINT_SHUTDOWN`` and ``Standby/RUNNING_XACTS`` (the background writer's snapshot of running
transactions). ``XLOG/FPI_FOR_HINT`` is a FAIL: with data checksums a mere read after the cut writes it. Widening
the list needs evidence and Enzo's approval, never a green CI.
"""

import contextlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from districom_backup.base_backup import BaseBackupInfo, list_backups
from districom_backup.offsite import REMOTE_NAME, CryptRemote, OffsiteError, push
from districom_backup.repo import RepoUnavailableError, sha256_file, wal_dir, write_atomic
from districom_backup.walnames import (
    HistoryEntry,
    Segment,
    format_lsn,
    is_history_name,
    parse_history,
    parse_lsn,
    parse_segment,
    segment_name,
    segno_of_lsn,
)

from districom_ops import pg_maintenance, proctree, tasklock, wal_phase
from districom_ops.install import Install
from districom_ops.logs import REDACTOR
from districom_ops.oplock import LockBusy, OperationLock

log = logging.getLogger("districom_ops")

DIAGNOSTICS = "wal-shutdown"
TASK = "wal_verify_shutdown"  # how a refused backup task names C10 while it holds backup.lock
ALLOWED = frozenset({("XLOG", "SWITCH"), ("XLOG", "CHECKPOINT_SHUTDOWN"), ("Standby", "RUNNING_XACTS")})
# Between this run's restore point and its switch (before the cut): only the switch and the background writer's
# snapshot may stand there.
ALLOWED_IN_TAIL = frozenset({("XLOG", "SWITCH"), ("Standby", "RUNNING_XACTS")})
SHUTDOWN_CHECKPOINT = ("XLOG", "CHECKPOINT_SHUTDOWN")
REQUIRED = ("cut", "repo1", "shutdown", "wal_after_cut", "controldata", "repo2")
ARCHIVE_WAIT_SECONDS = 300
STOP_SECONDS = 300
MAX_SEGMENTS_AFTER_CUT = 64
DOWNLOAD_BATCH = 32
MAX_PROBLEMS = 40  # per check; the dumps in the diagnostics folder have everything
OWNER = re.compile(r"^[A-Za-z0-9_.:-]{1,48}$")
_RECORD = re.compile(
    r"^rmgr: (?P<rmgr>\S+)\s+len \(rec/tot\):\s*\d+/\s*\d+, tx:\s*(?P<tx>\d+), "
    r"lsn: (?P<lsn>[0-9A-F]+/[0-9A-F]+), prev (?P<prev>[0-9A-F]+/[0-9A-F]+), desc: (?P<desc>.*)$"
)
# Where PostgreSQL itself stops reading: an invalid record (or none valid at all after the start).
_END = re.compile(r"error in WAL record at [0-9A-F]+/[0-9A-F]+|could not find a valid record after")
_MISSING = re.compile(r'could not find file "([0-9A-F]{24})"')
_CHECKPOINT = re.compile(r"redo ([0-9A-F]+/[0-9A-F]+); tli (\d+);")
_TOOL_TIMEOUT = 600
# repo2 (D1) has one time limit for the whole step: the push, every download and the listing. A hung link never
# keeps C10, and the operations lock it holds, past it; rclone also gives up a dead connection by itself.
REPO2_SECONDS = 1800
RCLONE_NETWORK = ("--contimeout", "30s", "--timeout", "120s", "--retries", "2", "--low-level-retries", "5")
TIME_LIMIT_EXIT = 124
CANCEL_POLL_SECONDS = 0.5  # how often the network phase looks for a cancellation request (services stop)
REACQUIRE_SECONDS = 300  # the final phase's bounded wait for operations.lock (a services stop may hold it)


class WalShutdownError(Exception):
    """C10 did not start (a precondition) or could not go on; the message names the reason, never a value."""


# --- pg_waldump --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Record:
    lsn: int
    prev: int
    rmgr: str
    kind: str
    tx: int
    desc: str  # kept only in the diagnostic dump (administrators), never logged nor in result.json

    @property
    def key(self) -> tuple[str, str]:
        return self.rmgr, self.kind

    def name(self) -> str:
        return f"{self.rmgr}/{self.kind} at {format_lsn(self.lsn)} (tx {self.tx})"

    def to_json(self) -> dict[str, Any]:
        return {"lsn": format_lsn(self.lsn), "rmgr": self.rmgr, "type": self.kind, "tx": self.tx}


def parse_records(text: str) -> list[Record]:
    records = []
    for line in text.splitlines():
        match = _RECORD.match(line.strip())
        if match is None:
            continue
        desc = match.group("desc").strip()
        kind = desc.split()[0] if desc else ""
        records.append(Record(parse_lsn(match.group("lsn")), parse_lsn(match.group("prev")), match.group("rmgr"),
                              kind, int(match.group("tx")), desc))  # fmt: skip
    return records


@dataclass(frozen=True)
class Dump:
    """One run of ``pg_waldump``: its records and how it ended. ``end`` is ``complete`` (the end bound was reached),
    ``end_of_wal`` (an invalid record: where PostgreSQL itself stops), ``missing`` (it needs ``missing``) or
    ``error``."""

    records: list[Record]
    end: str
    missing: str | None
    text: str


def classify_end(returncode: int, stderr: str) -> tuple[str, str | None]:
    if returncode == 0:
        return "complete", None
    missing = _MISSING.search(stderr)
    if missing:
        return "missing", missing.group(1)
    if _END.search(stderr):
        return "end_of_wal", None
    return "error", None


def checkpoint_fields(record: Record) -> tuple[int, int] | None:
    """``(redo, timeline)`` of a checkpoint record, from its description."""
    match = _CHECKPOINT.search(record.desc)
    return (parse_lsn(match.group(1)), int(match.group(2))) if match else None


def judge_after_cut(records: list[Record], timeline: int) -> tuple[list[str], dict[str, Any]]:
    """The closed list (D3) and the shape of a clean shutdown. Returns the problems and what was seen, by category:
    ``shutdown`` (the checkpoint and the switch right before it), ``control`` (allowed, not from the shutdown) and
    ``incompatible`` (everything else)."""
    problems: list[str] = []
    seen: dict[str, list[dict[str, Any]]] = {"shutdown": [], "control": [], "incompatible": []}
    if not records:
        return ["no WAL record after the cut: the shutdown checkpoint is missing"], seen
    for index, record in enumerate(records):
        following = records[index + 1] if index + 1 < len(records) else None
        if record.key not in ALLOWED:
            seen["incompatible"].append(record.to_json())
            problems.append(f"record not allowed after the cut: {record.name()}")
        elif record.key == SHUTDOWN_CHECKPOINT or (
            record.key == ("XLOG", "SWITCH") and following is not None and following.key == SHUTDOWN_CHECKPOINT
        ):
            seen["shutdown"].append(record.to_json())
        else:
            seen["control"].append(record.to_json())
    checkpoints = [r for r in records if r.key == SHUTDOWN_CHECKPOINT]
    last = records[-1]
    if last.key != SHUTDOWN_CHECKPOINT:
        problems.append(f"the last record is not the shutdown checkpoint but {last.name()}")
    if len(checkpoints) > 1:
        problems.append(f"{len(checkpoints)} shutdown checkpoints after the cut")
    if last.key == SHUTDOWN_CHECKPOINT:
        fields = checkpoint_fields(last)
        if fields is None:
            problems.append("the shutdown checkpoint's description could not be read")
        else:
            redo, tli = fields
            if redo != last.lsn:
                problems.append("the shutdown checkpoint's redo is not the checkpoint itself")
            if tli != timeline:
                problems.append(f"the shutdown checkpoint is on timeline {tli}, not {timeline}")
    return problems, seen


def judge_tail(tail: list[Record], before: list[Record], restore_point: str) -> list[str]:
    """Before the cut, from the end of this run's restore point to the cut: only the switch (and the background
    writer's snapshot), ending with the switch; and the record before them is this run's restore point."""
    problems = []
    if not tail or tail[-1].key != ("XLOG", "SWITCH"):
        problems.append("the archived cut segment does not end with this run's switch")
    problems += [f"record between the restore point and the switch: {r.name()}" for r in tail
                 if r.key not in ALLOWED_IN_TAIL]  # fmt: skip
    named = before[0].desc.split(maxsplit=1)[1:] if len(before) == 1 else []
    if len(before) != 1 or before[0].key != ("XLOG", "RESTORE_POINT") or named != [restore_point]:
        problems.append("the restore point of this run is not right before the switch")
    return problems


def judge_controldata(fields: dict[str, str], checkpoint: Record | None, timeline: int) -> list[str]:
    if not fields:
        return ["pg_controldata could not be read"]
    problems = []
    if fields.get("Database cluster state") != "shut down":
        problems.append(f"the cluster state is {fields.get('Database cluster state')!r}, not 'shut down'")
    location = fields.get("Latest checkpoint location")
    if checkpoint is None or location != format_lsn(checkpoint.lsn):
        problems.append("the latest checkpoint is not the last record after the cut")
    if location is not None and fields.get("Latest checkpoint's REDO location") != location:
        problems.append("the latest checkpoint's redo is not the checkpoint itself")
    if fields.get("Latest checkpoint's TimeLineID") != str(timeline):
        problems.append(f"the latest checkpoint is not on timeline {timeline}")
    return problems


# --- the fixed set of WAL the cut needs ----------------------------------------------------------------------------


@dataclass
class WalSet:
    """Fixed before the shutdown: ``needed`` (content-verified in both repositories), ``histories`` (also content)
    and ``older`` (from the oldest retained base backup: continuity, presence and size)."""

    base: str
    needed: list[str]
    histories: list[str]
    older: list[str]
    oldest_base: str

    @property
    def content(self) -> list[str]:
        return [*self.histories, *self.needed]


def timeline_path(timeline: int, history: list[HistoryEntry]) -> list[tuple[int, int | None, int | None]]:
    """``(timeline, begin LSN, end LSN)`` from the oldest ancestor to ``timeline`` (None: open)."""
    path: list[tuple[int, int | None, int | None]] = []
    begin: int | None = None
    for entry in history:
        path.append((entry.timeline, begin, entry.switch_lsn))
        begin = entry.switch_lsn
    path.append((timeline, begin, None))
    return path


def segments_between(
    start: Segment, cut: Segment, path: list[tuple[int, int | None, int | None]], segment_size: int
) -> tuple[list[str], list[str]]:
    """The segment names from ``start`` to ``cut``, each on the newest timeline of ``path`` that holds it (what
    recovery reads: the segment of a switch point exists on both timelines and the child's copy is the one).
    Returns the names and the problems."""
    timelines = [tli for tli, _, _ in path]
    if start.timeline not in timelines:
        return [], [f"the base backup's timeline {start.timeline} is not in the history of timeline {cut.timeline}"]
    ranges = []
    for tli, begin, end in path[timelines.index(start.timeline) :]:
        first = segno_of_lsn(begin, segment_size) if begin is not None else 0
        last = segno_of_lsn(end - 1, segment_size) if end is not None else cut.segno
        ranges.append((tli, first, last))
    names, problems = [], []
    for segno in range(start.segno, cut.segno + 1):
        covering = [tli for tli, first, last in ranges if first <= segno <= last]
        if not covering:
            problems.append(f"no timeline of the history holds segment number {segno}")
            continue
        names.append(segment_name(Segment(max(covering), segno), segment_size))
    return names, problems


def fix_set(
    backups: list[BaseBackupInfo], cut: Segment, history: list[HistoryEntry], segment_size: int
) -> tuple[WalSet | None, list[str]]:
    """The set is fixed from what repo1 says about its base backups and from the server's history of the cut's
    timeline: never from which WAL files happen to be present."""
    path = timeline_path(cut.timeline, history)
    on_path = {tli for tli, _, _ in path}
    usable = [b for b in backups if b.timeline in on_path and b.start_segment().segno <= cut.segno]
    if not usable:
        return None, ["repo1 has no base backup from which the cut can be recovered"]
    newest, oldest = usable[-1], usable[0]
    needed, problems = segments_between(newest.start_segment(), cut, path, segment_size)
    older: list[str] = []
    if newest.start_segment().segno > oldest.start_segment().segno:
        before_newest = Segment(cut.timeline, newest.start_segment().segno - 1)
        older, more = segments_between(oldest.start_segment(), before_newest, path, segment_size)
        problems += more
    histories = [f"{tli:08X}.history" for tli, _, _ in path if tli > 1]
    return WalSet(newest.label, needed, histories, older, oldest.label), problems


# --- what C10 works on ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Target:
    """The cluster and the repositories. ``stop`` shuts the server down cleanly and returns once it is stopped;
    ``remote`` is None when repo2 is not configured (``remote_problem`` says why)."""

    pg_bin: Path
    data: Path
    port: int
    repo1: Path
    diagnostics: Path
    stop: Callable[[], None]
    remote: CryptRemote | None = None
    remote_problem: str | None = None
    password: str | None = None
    superuser: str = "postgres"
    repo2_seconds: float = REPO2_SECONDS
    running: Callable[[], bool] | None = None  # whether PostgreSQL runs, asked to the system (the service)

    def tool(self, name: str) -> str:
        return str(self.pg_bin / (name + (".exe" if sys.platform == "win32" else "")))


@dataclass
class Repo2Budget:
    """The time left to the repo2 step, shared by every rclone call of one run; it counts from the first call. It
    also records why the step stopped early: the time limit, or a cancellation request of another operation."""

    seconds: float
    started: float | None = None
    expired: bool = False
    cancelled: str | None = None  # the operation that asked to stop (services stop), if any
    unconfirmed: bool = False  # rclone was told to end and the operating system did not confirm it

    def left(self) -> float:
        if self.started is None:
            self.started = time.monotonic()
        return self.seconds - (time.monotonic() - self.started)

    def message(self) -> str:
        if self.cancelled:
            return f"repo2 interrupted by {self.cancelled}: rclone was stopped"
        return f"repo2's time limit of {self.seconds:.0f} s was reached: rclone was stopped"

    def stopped(self) -> str | None:
        return self.message() if self.cancelled or self.expired else None


@dataclass(frozen=True)
class BoundedRemote(CryptRemote):
    """The encrypted remote with the time limit of the step: each rclone call gets what is left, with its own
    network timeouts. At the limit, on a cancellation request of another operation (``cancel`` answers its name)
    or on any interruption of C10, rclone and every process it started are killed together (a Job Object on
    Windows, :mod:`proctree`) and the end is confirmed by the operating system; every later call fails at once.
    ``command`` is how rclone is started (empty: ``rclone``; the tests start a stand-in)."""

    budget: Repo2Budget = field(default_factory=lambda: Repo2Budget(REPO2_SECONDS))
    command: tuple[str, ...] = ()
    cancel: Callable[[], str | None] | None = field(default=None, compare=False)

    @classmethod
    def of(cls, remote: CryptRemote, seconds: float, cancel: Callable[[], str | None] | None = None) -> "BoundedRemote":
        return cls(remote.base, remote.password, remote.rclone, Repo2Budget(seconds), cancel=cancel)

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        stopped = self.budget.stopped()
        if stopped is None and self.cancel is not None:
            asked = self.cancel()
            if asked:
                self.budget.cancelled = asked
                stopped = self.budget.message()
        left = self.budget.left()
        if stopped is None and left <= 0:
            self.budget.expired = True
            stopped = self.budget.message()
        if stopped is not None:
            return subprocess.CompletedProcess(list(args), TIME_LIMIT_EXIT, "", stopped)
        argv = [*(self.command or (self.rclone,)), *RCLONE_NETWORK, *args]
        return _bounded(argv, self._env(), left, self.budget, self.cancel)


def _wait(
    tree: proctree.Tree, seconds: float, budget: Repo2Budget, cancel: Callable[[], str | None] | None
) -> int | None:
    """The exit code, or None when the step must stop (time limit or a cancellation request)."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            return tree.wait(min(CANCEL_POLL_SECONDS, max(deadline - time.monotonic(), 0.01)))
        except subprocess.TimeoutExpired:
            pass
        if time.monotonic() >= deadline:
            budget.expired = True
            return None
        asked = cancel() if cancel is not None else None
        if asked:
            budget.cancelled = asked
            return None


def _end(tree: proctree.Tree, budget: Repo2Budget) -> None:
    tree.kill()
    if not tree.ended():
        budget.unconfirmed = True
        log.critical("wal_shutdown_rclone_not_ended", extra={"pid": tree.pid})


def _bounded(
    argv: list[str], env: dict[str, str], seconds: float, budget: Repo2Budget,
    cancel: Callable[[], str | None] | None = None,
) -> subprocess.CompletedProcess[str]:  # fmt: skip
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        try:
            tree = proctree.Tree(argv, env, out, err)
        except (OSError, proctree.TreeError) as exc:
            return subprocess.CompletedProcess(argv, 1, "", f"rclone could not start ({type(exc).__name__}: {exc})")
        with tree:
            try:
                code = _wait(tree, seconds, budget, cancel)
            except BaseException:  # C10 interrupted (Ctrl+C, an error): rclone never outlives it
                _end(tree, budget)
                raise
            if code is None:
                _end(tree, budget)
                log.error("wal_shutdown_repo2_stopped", extra={"reason": "cancelled" if budget.cancelled
                                                               else "time_limit"})  # fmt: skip
                code = TIME_LIMIT_EXIT
            elif tree.active() != 0:  # rclone ended but left something behind: never kept
                _end(tree, budget)
        out.seek(0)
        err.seek(0)
        stdout = out.read().decode("utf-8", "replace")
        stderr = err.read().decode("utf-8", "replace")
    stopped = budget.stopped()
    if stopped:
        stderr = (stderr.rstrip() + "\n" + stopped).lstrip()
    return subprocess.CompletedProcess(argv, code, stdout, stderr)


def _stopped(remote: CryptRemote) -> str | None:
    return remote.budget.stopped() if isinstance(remote, BoundedRemote) else None


@dataclass
class Hooks:
    """Points where the tests inject a fault (C10-2 to C10-9 and the phases). Production passes none."""

    after_suspend: Callable[[], object] | None = None
    after_cut: Callable[[], object] | None = None
    after_archive: Callable[[], object] | None = None
    after_push: Callable[[], object] | None = None
    stop: Callable[[], object] | None = None
    network: Callable[[], object] | None = None  # in the network phase, operations.lock released
    before_reacquire: Callable[[], object] | None = None


@dataclass
class Result:
    operation: str
    started_at: str
    checks: dict[str, dict[str, Any]] = field(default_factory=dict)
    cut: dict[str, Any] = field(default_factory=dict)
    evidence: dict[str, Any] | None = None
    diagnostics: str = ""
    finished_at: str | None = None
    interrupted_by: str | None = None  # another operation (services stop) asked C10 to stop
    lock_lost: bool = False  # the final phase did not get operations.lock back

    def check(self, name: str) -> dict[str, Any]:
        return self.checks.setdefault(name, {"ok": False, "problems": []})

    def fail(self, name: str, problem: str) -> None:
        entry = self.check(name)
        entry["ok"] = False
        entry["problems"].append(problem)

    @property
    def passed(self) -> bool:
        # ``autovacuum`` and ``final`` exist only in an installation run (its suspension and its network phase).
        names = (*REQUIRED, *(n for n in ("autovacuum", "final") if n in self.checks))
        return (
            not self.interrupted_by
            and not self.lock_lost
            and all(self.checks.get(n, {}).get("ok") is True for n in names)
        )

    @property
    def may_give_back(self) -> bool:
        """Whether the trial may start PostgreSQL again and revert the block: never after a stop asked by another
        operation, a lost lock or a state that changed while the lock was released (the safe state stays for an
        administrator)."""
        return not self.interrupted_by and not self.lock_lost and self.checks.get("final", {"ok": True})["ok"]

    @property
    def verdict(self) -> str:
        return "PASS" if self.passed else "FAIL"

    def problems(self) -> list[str]:
        return [f"{name}: {p}" for name, check in self.checks.items() for p in check.get("problems", [])]

    def to_json(self) -> dict[str, Any]:
        return {
            "operation": self.operation,
            "verdict": self.verdict,
            "evidence_complete": self.passed,
            "interrupted_by": self.interrupted_by,
            "lock_lost": self.lock_lost,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "cut": self.cut,
            "checks": self.checks,
            "evidence": self.evidence,
            "diagnostics": self.diagnostics,
            "allowed_after_cut": sorted("/".join(k) for k in ALLOWED),
        }


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _env(target: Target) -> dict[str, str]:
    env = {**os.environ, "PGCLIENTENCODING": "UTF8", "PGCONNECT_TIMEOUT": "10", "LC_MESSAGES": "C", "LANG": "C",
           "LC_ALL": "C", "PGAPPNAME": "districom_wal_shutdown"}  # fmt: skip
    if target.password:
        env["PGPASSWORD"] = target.password
    return env


def _sql(target: Target, sql: str) -> list[str]:
    """One superuser session on ``postgres``; the statements go by stdin and the output is never logged."""
    try:
        result = subprocess.run(  # noqa: S603
            [target.tool("psql"), "-X", "-A", "-t", "-q", "-v", "ON_ERROR_STOP=1", "-h", "127.0.0.1", "-p",
             str(target.port), "-U", target.superuser, "-d", "postgres", "-f", "-"],
            input=sql.encode("utf-8"), capture_output=True, env=_env(target), timeout=_TOOL_TIMEOUT, check=False,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise WalShutdownError(f"the superuser session could not run ({type(exc).__name__})") from None
    if result.returncode != 0:
        raise WalShutdownError(f"the superuser session failed ({result.returncode})")
    return [line for line in result.stdout.decode("utf-8", "replace").splitlines() if line.strip()]


def _waldump(target: Target, directory: Path, timeline: int, start: int, end: int | None = None) -> Dump:
    args = [target.tool("pg_waldump"), "-p", str(directory), "-t", str(timeline), "-s", format_lsn(start)]
    if end is not None:
        args += ["-e", format_lsn(end)]
    try:
        result = subprocess.run(args, capture_output=True, env=_env(target), timeout=_TOOL_TIMEOUT, check=False)  # noqa: S603
    except (OSError, subprocess.TimeoutExpired) as exc:
        return Dump([], "error", None, f"pg_waldump could not run ({type(exc).__name__})")
    out = result.stdout.decode("utf-8", "replace")
    err = result.stderr.decode("utf-8", "replace")
    end_kind, missing = classify_end(result.returncode, err)
    return Dump(parse_records(out), end_kind, missing, out + err)


def controldata(target: Target) -> tuple[dict[str, str], str]:
    try:
        result = subprocess.run(  # noqa: S603
            [target.tool("pg_controldata"), "-D", str(target.data)], capture_output=True, env=_env(target),
            timeout=60, check=False,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        return {}, ""
    text = result.stdout.decode("utf-8", "replace")
    if result.returncode != 0:
        return {}, text
    fields = {}
    for line in text.splitlines():
        name, sep, value = line.partition(":")
        if sep:
            fields[name.strip()] = value.strip()
    return fields, text


def _sha(path: Path) -> str | None:
    try:
        return sha256_file(path)
    except OSError:
        return None


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, text.encode("utf-8"))


# --- the steps -----------------------------------------------------------------------------------------------------


@dataclass
class Cut:
    restore_point: str
    restore_point_lsn: int
    cut_lsn: int
    segment: Segment
    segment_size: int

    @property
    def timeline(self) -> int:
        return self.segment.timeline

    @property
    def segment_name(self) -> str:
        return segment_name(self.segment, self.segment_size)

    def to_json(self) -> dict[str, Any]:
        return {"restore_point": self.restore_point, "restore_point_lsn": format_lsn(self.restore_point_lsn),
                "cut_lsn": format_lsn(self.cut_lsn), "cut_segment": self.segment_name, "timeline": self.timeline,
                "segment_size": self.segment_size}  # fmt: skip


def take_cut(target: Target, owner: str) -> Cut:
    if not OWNER.match(owner):
        raise WalShutdownError("the operation id is not a plain identifier")
    name = f"districom-c10-{datetime.now(UTC):%Y%m%d}-{owner}"
    # The name is a checked identifier (OWNER) and a fixed prefix: nothing else reaches the SQL text.
    sql = (
        "SELECT setting FROM pg_settings WHERE name = 'wal_segment_size';\n"  # noqa: S608
        "SELECT pg_is_in_recovery();\n"
        "SELECT pg_walfile_name(pg_current_wal_lsn());\n"
        "CHECKPOINT;\n"
        f"SELECT pg_create_restore_point('{name}');\n"
        "SELECT pg_switch_wal();\n"
    )
    rows = _sql(target, sql)
    if len(rows) != 5 or rows[1] != "f" or not rows[0].isdigit():
        raise WalShutdownError("the cluster did not answer the cut as a primary")
    size = int(rows[0])
    timeline = parse_segment(rows[2], size).timeline
    point, cut = parse_lsn(rows[3]), parse_lsn(rows[4])
    if not point < cut:
        raise WalShutdownError("the switch did not follow the restore point (no WAL was switched)")
    # The end of the switch record lies inside the segment it closed (``pg_switch_wal``); never on its boundary.
    return Cut(name, point, cut, Segment(timeline, segno_of_lsn(cut - 1, size)), size)


def _local_history(target: Target, timeline: int) -> list[HistoryEntry]:
    if timeline == 1:
        return []
    path = target.data / "pg_wal" / f"{timeline:08X}.history"
    try:
        return parse_history(path.read_text("utf-8"))
    except (OSError, ValueError) as exc:
        raise WalShutdownError(f"the server's history of timeline {timeline} cannot be read") from exc


def _wait_archived(target: Target, name: str, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    path = target.repo1 / "wal" / name
    while not path.is_file():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.5)
    return True


def check_repo1(target: Target, cut: Cut, walset: WalSet, local: dict[str, str]) -> tuple[list[str], dict[str, str]]:
    """Content of the fixed set and continuity of the older segments. Returns the problems and repo1's hashes."""
    problems, hashes = [], {}
    folder = wal_dir(target.repo1)
    for name in walset.content:
        path = folder / name
        digest = _sha(path) if path.is_file() else None
        if digest is None:
            problems.append(f"{name} missing from repo1")
            continue
        hashes[name] = digest
        if not is_history_name(name) and path.stat().st_size != cut.segment_size:
            problems.append(f"{name} truncated in repo1 ({path.stat().st_size} bytes)")
        if name in local and local[name] != digest:
            problems.append(f"{name} in repo1 differs from the server's")
    for name in walset.older:
        path = folder / name
        if not path.is_file():
            problems.append(f"{name} missing from repo1 (gap since the oldest base backup)")
        elif path.stat().st_size != cut.segment_size:
            problems.append(f"{name} truncated in repo1 ({path.stat().st_size} bytes)")
    return problems, hashes


def check_tail(target: Target, cut: Cut) -> tuple[list[str], str]:
    """The archived cut segment ends with this run's restore point and switch (read from repo1)."""
    folder = target.repo1 / "wal"
    tail = _waldump(target, folder, cut.timeline, cut.restore_point_lsn, cut.cut_lsn)
    if tail.end != "complete" or not tail.records:
        return ["the archived cut segment could not be read up to the cut"], tail.text
    before = _waldump(target, folder, cut.timeline, tail.records[0].prev, cut.restore_point_lsn)
    if before.end != "complete":
        return ["the restore point could not be read in the archived cut segment"], tail.text + before.text
    return judge_tail(tail.records, before.records, cut.restore_point), before.text + tail.text


def read_after_cut(target: Target, cut: Cut, staging: Path) -> tuple[Dump, list[str]]:
    """Every record after the cut segment, staging the segments one by one from the server's ``pg_wal`` or, when the
    shutdown already archived and removed one, from repo1. A segment in both must be the same."""
    staging.mkdir(parents=True, exist_ok=True)
    problems: list[str] = []
    start = (cut.segment.segno + 1) * cut.segment_size
    segno = cut.segment.segno + 1
    for _ in range(MAX_SEGMENTS_AFTER_CUT):
        name = segment_name(Segment(cut.timeline, segno), cut.segment_size)
        local, archived = target.data / "pg_wal" / name, target.repo1 / "wal" / name
        if local.is_file() and archived.is_file() and _sha(local) != _sha(archived):
            problems.append(f"{name} after the cut differs between the server and repo1")
        source = local if local.is_file() else archived
        if not source.is_file():
            return Dump([], "missing", name, ""), [*problems, f"{name} (WAL after the cut) is neither on the server "
                                                               "nor in repo1"]  # fmt: skip
        shutil.copyfile(source, staging / name)
        dump = _waldump(target, staging, cut.timeline, start)
        if dump.end != "missing":
            if dump.end == "error":
                problems.append("pg_waldump could not read the WAL after the cut")
            return dump, problems
        segno += 1
    return dump, [*problems, f"more than {MAX_SEGMENTS_AFTER_CUT} segments after the cut"]


def _download(remote: CryptRemote, names: list[str], folder: Path) -> str | None:
    """Download ``wal/<name>`` for every name into ``folder`` (rclone decrypts). Returns an error, or None."""
    folder.mkdir(parents=True, exist_ok=True)
    listing = folder.parent / "repo2-files.txt"
    listing.write_text("\n".join(names) + "\n", encoding="utf-8")
    try:
        result = remote.run("copy", "--files-from-raw", str(listing), "--no-traverse", f"{REMOTE_NAME}:wal",
                            str(folder))  # fmt: skip
    finally:
        listing.unlink(missing_ok=True)
    if result.returncode != 0:
        return REDACTOR.text(result.stderr.strip().splitlines()[-1] if result.stderr.strip() else "rclone failed")
    return None


def _remote_sizes(remote: CryptRemote) -> dict[str, int] | None:
    result = remote.run("lsjson", "--files-only", f"{REMOTE_NAME}:wal")
    if result.returncode != 0:
        return None
    try:
        return {item["Name"]: int(item["Size"]) for item in json.loads(result.stdout)}
    except (ValueError, KeyError, TypeError):
        return None


def check_repo2(
    target: Target, cut: Cut, walset: WalSet, reference: dict[str, str], keep: set[str]
) -> tuple[list[str], dict[str, Any], list[dict[str, str]]]:
    """Download every file of the fixed set and compare it with the reference. Returns the problems, a summary and
    the copies kept for the evidence."""
    remote = target.remote
    assert remote is not None
    problems: list[str] = []
    folder = target.diagnostics / "repo2"
    copies, compared, errors = [], 0, []
    # In batches, each one compared and removed before the next: the day's WAL never sits whole on the disk twice.
    for index in range(0, len(walset.content), DOWNLOAD_BATCH):
        batch = walset.content[index : index + DOWNLOAD_BATCH]
        error = _download(remote, batch, folder) if not _stopped(remote) else None
        stopped = _stopped(remote)
        if stopped is not None:  # the files not downloaded are not checked, not "missing"
            problems.append(f"{stopped}; {len(walset.content) - index} files of the fixed set not checked")
            break
        if error and error not in errors:
            errors.append(error)
        for name in batch:
            path = folder / name
            digest = _sha(path) if path.is_file() else None
            if digest is None:
                problems.append(f"{name} missing from repo2")
                continue
            compared += 1
            if digest != reference.get(name):
                problems.append(f"{name} in repo2 differs from the reference")
                continue  # kept for the diagnosis
            if name in keep:
                copies.append({"repo": "repo2", "path": str(path), "sha256": digest})
            else:
                path.unlink(missing_ok=True)
    problems[:0] = [f"the download from repo2 failed: {e}" for e in errors]
    sizes = _remote_sizes(remote) if walset.older and not _stopped(remote) else {}
    if walset.older and _stopped(remote):
        problems.append(f"{len(walset.older)} older segments not checked in repo2 (repo2 stopped early)")
    elif sizes is None:
        problems.append("repo2's WAL listing could not be read (continuity)")
    else:
        for name in walset.older:
            if name not in sizes:
                problems.append(f"{name} missing from repo2 (gap since the oldest base backup)")
            elif sizes[name] != cut.segment_size:
                problems.append(f"{name} truncated in repo2")
    summary = {"downloaded_and_compared": compared, "set": len(walset.content), "continuity_checked": len(walset.older)}
    return problems, summary, copies


@dataclass
class Pending:
    """What the repo2 step needs from the local steps."""

    cut: Cut
    walset: WalSet
    reference: dict[str, str]
    keep: set[str]
    repo1_hashes: dict[str, str]
    last: Record | None
    staging: Path


def verify(target: Target, owner: str, hooks: Hooks | None = None) -> Result:
    """Run every step on ``target`` in one go (no installation: no lock phases); never raises for a FAIL (the result
    says it). Leaves PostgreSQL stopped (or as the failing step left it)."""
    hooks = hooks or Hooks()
    result = Result(owner, _now(), diagnostics=str(target.diagnostics))
    target.diagnostics.mkdir(parents=True, exist_ok=True)
    pending = _guarded(result, lambda: _verify_local(target, owner, hooks, result))
    if pending is not None:
        copies2 = _guarded(result, lambda: _verify_remote(target, pending, hooks, result)) or []
        _finalize(result, target, pending, copies2)
    return _conclude(result, target)


def _guarded(result: Result, step: "Callable[[], Any]") -> Any:
    try:
        return step()
    except WalShutdownError as exc:
        result.fail("run", str(exc))
    except (OSError, RepoUnavailableError) as exc:
        result.fail("run", f"{type(exc).__name__} while verifying")
    return None


def _conclude(result: Result, target: Target) -> Result:
    result.finished_at = _now()
    for name in REQUIRED:
        entry = result.checks.setdefault(name, {"ok": False, "problems": ["not reached"]})
        if not entry["problems"] and entry.get("ok") is not True:
            entry["problems"].append("not reached")
    if not result.passed:
        result.evidence = None
    _write(target.diagnostics / "result.json", json.dumps(result.to_json(), indent=1, ensure_ascii=False))
    return result


def _ok(result: Result, name: str, problems: list[str], **detail: Any) -> None:
    entry = result.check(name)
    entry.update(detail)
    every = [*entry["problems"], *problems]
    entry["ok"] = not every
    entry["problems"] = every[:MAX_PROBLEMS] + ([f"... and {len(every) - MAX_PROBLEMS} more"]
                                                if len(every) > MAX_PROBLEMS else [])  # fmt: skip


def _verify_local(
    target: Target, owner: str, hooks: Hooks, result: Result, after_stop: Callable[[], None] | None = None
) -> "Pending | None":
    """Steps 1 to 6, on the machine. Returns what repo2 needs, or None when repo2 cannot be checked (its check is
    then already failed with the reason)."""
    diag = target.diagnostics
    cut = take_cut(target, owner)
    result.cut = cut.to_json()
    log.info("wal_shutdown_cut", extra={"operation": owner, **{k: v for k, v in result.cut.items()
                                                               if k != "restore_point"}})  # fmt: skip
    if hooks.after_cut:
        hooks.after_cut()

    # 2. The fixed set, before the server can change anything more.
    history = _local_history(target, cut.timeline)
    try:
        backups = list_backups(target.repo1)
    except RepoUnavailableError:
        backups = []
        result.fail("repo1", "repo1 is not available (backup disk absent or not prepared)")
    walset, set_problems = fix_set(backups, cut.segment, history, cut.segment_size)
    if walset is not None:
        result.cut["fixed_set"] = {"from_base": walset.base, "segments": len(walset.needed),
                                   "first": walset.needed[0] if walset.needed else None,
                                   "histories": walset.histories, "older_segments": len(walset.older),
                                   "oldest_base": walset.oldest_base}  # fmt: skip
        _write(diag / "fixed-set.json", json.dumps({"needed": walset.needed, "histories": walset.histories,
                                                    "older": walset.older}, indent=1))  # fmt: skip

    # 3. repo1: the archiver's copy of the cut segment, then the set against the server's files.
    archived = _wait_archived(target, cut.segment_name, ARCHIVE_WAIT_SECONDS)
    if hooks.after_archive:
        hooks.after_archive()
    local: dict[str, str] = {}
    for name in walset.content if walset else []:
        digest = _sha(target.data / "pg_wal" / name)
        if digest is not None:
            local[name] = digest
    repo1_problems = list(set_problems)
    repo1_hashes: dict[str, str] = {}
    if not archived:
        repo1_problems.append(f"{cut.segment_name} (the cut segment) did not reach repo1 in {ARCHIVE_WAIT_SECONDS} s")
    if walset is not None and backups:
        more, repo1_hashes = check_repo1(target, cut, walset, local)
        repo1_problems += more
    elif walset is None and not set_problems:
        repo1_problems.append("the fixed set could not be computed")
    tail_problems, tail_text = check_tail(target, cut) if archived else (["not read: the cut segment is not in "
                                                                          "repo1"], "")  # fmt: skip
    _write(diag / "waldump-cut-tail.txt", tail_text)
    _ok(result, "cut", tail_problems)
    _ok(result, "repo1", repo1_problems, set=len(walset.content) if walset else 0,
        compared_with_server=len(local), older_continuity=len(walset.older) if walset else 0)  # fmt: skip

    # 4. Clean shutdown.
    try:
        (hooks.stop or target.stop)()
        _ok(result, "shutdown", [], mode="fast" if hooks.stop is None else "test hook")
    except Exception as exc:  # the stop failed: what the WAL and the control file say is still read
        _ok(result, "shutdown", [f"the clean shutdown failed ({type(exc).__name__}: {REDACTOR.text(str(exc))[:200]})"])
    if after_stop is not None:
        after_stop()  # the autovacuum suspension ends here, with PostgreSQL stopped and no SQL

    # 5. The WAL after the cut.
    staging = diag / "wal-after-cut"
    dump, read_problems = read_after_cut(target, cut, staging)
    _write(diag / "waldump-after-cut.txt", dump.text)
    judged, seen = judge_after_cut(dump.records, cut.timeline)
    last = dump.records[-1] if dump.records else None
    _ok(result, "wal_after_cut", [*read_problems, *judged], records=[r.to_json() for r in dump.records][:200],
        by_category=seen, read_until=dump.end)  # fmt: skip

    # 6. pg_controldata.
    fields, text = controldata(target)
    _write(diag / "controldata.txt", text)
    checkpoint = last if last is not None and last.key == SHUTDOWN_CHECKPOINT else None
    _ok(result, "controldata", judge_controldata(fields, checkpoint, cut.timeline),
        state=fields.get("Database cluster state"), checkpoint=fields.get("Latest checkpoint location"),
        timeline=fields.get("Latest checkpoint's TimeLineID"))  # fmt: skip

    # What repo2 needs, fixed before anything is sent.
    reference = {**repo1_hashes, **local}
    keep = {cut.segment_name, *(walset.histories if walset else [])}
    if target.remote is None:
        _ok(result, "repo2", [target.remote_problem or "repo2 is not configured"])
        return None
    if walset is None:
        _ok(result, "repo2", ["not checked: the fixed set could not be computed"])
        return None
    return Pending(cut, walset, reference, keep, repo1_hashes, last, staging)


def bounded(target: Target, cancel: Callable[[], str | None] | None = None) -> Target:
    """The real remote with its time limit (and the cancellation check of the network phase); a test's own remote
    stays as it is."""
    if type(target.remote) is CryptRemote:
        return replace(target, remote=BoundedRemote.of(target.remote, target.repo2_seconds, cancel))
    if isinstance(target.remote, BoundedRemote) and cancel is not None and target.remote.cancel is None:
        return replace(target, remote=replace(target.remote, cancel=cancel))
    return target


def _verify_remote(target: Target, pending: Pending, hooks: Hooks, result: Result) -> list[dict[str, str]]:
    """Step 7, repo2: pushed only after repo1 verified, then downloaded and compared by content (D1, D2). Returns
    the copies for the evidence (used only if the result is accepted)."""
    target = bounded(target)
    assert target.remote is not None
    pushed, push_problems = False, []
    if result.checks["repo1"]["ok"]:
        try:
            push(target.repo1, target.remote)
            pushed = True
        except (OffsiteError, OSError, subprocess.SubprocessError) as exc:
            push_problems.append(f"the push to repo2 failed: {REDACTOR.text(str(exc)).splitlines()[-1][:300]}")
    else:
        push_problems.append("not pushed: repo1 did not verify (a copy that does not verify is never sent)")
    if hooks.after_push:
        hooks.after_push()
    problems, summary, copies2 = check_repo2(target, pending.cut, pending.walset, pending.reference, pending.keep)
    _ok(result, "repo2", [*push_problems, *problems], pushed=pushed, time_limit_seconds=target.repo2_seconds,
        **summary)  # fmt: skip
    if isinstance(target.remote, BoundedRemote):
        if target.remote.budget.cancelled:
            result.interrupted_by = target.remote.budget.cancelled
        if target.remote.budget.unconfirmed:
            _ok(result, "repo2", ["the operating system did not confirm the end of rclone"])
    return copies2


def _finalize(result: Result, target: Target, pending: Pending, copies2: list[dict[str, str]]) -> None:
    """The evidence, only once every check passed (in an installation, after the final phase revalidated)."""
    if not result.passed:
        return
    cut, last = pending.cut, pending.last
    copies1 = [{"repo": "repo1", "path": str(target.repo1 / "wal" / n), "sha256": pending.repo1_hashes[n]}
               for n in sorted(pending.keep)]  # fmt: skip
    assert last is not None  # a PASS has the shutdown checkpoint as its last record
    result.evidence = {"cut_lsn": format_lsn(cut.cut_lsn), "checkpoint_lsn": format_lsn(last.lsn),
                       "timeline": cut.timeline, "restore_point": cut.restore_point,
                       "copies": copies1 + copies2}  # fmt: skip
    shutil.rmtree(pending.staging, ignore_errors=True)  # the WAL after the cut is only kept to diagnose a FAIL


# --- in an installation: preconditions, the target and the trial command ------------------------------------------


def preconditions(install: Install, lock: OperationLock, owner: str) -> tasklock.FileLock:
    """C10-10. With ``lock`` (``operations.lock``) held: the open window of ``owner`` and its active operation, the
    C9-B block of ``owner`` with this lock, the database closed to connections, no valid cancellation request of
    another operation and no heavy backup task. Returns ``backup.lock``, held: no heavy task starts until it is
    released (:func:`run` does it)."""
    from districom_ops import write_block
    from districom_ops.maintenance import WindowState

    if not lock.held:
        raise WalShutdownError("C10 needs the operations lock held")
    state = install.layout.state
    status = write_block._window(install).status(install.ops.maintenance_max_minutes)
    if status.state is not WindowState.OPEN or status.window is None or status.window.operation_id != owner:
        raise WalShutdownError("C10 needs the open (not overdue) maintenance window of its own operation")
    op = write_block._record(install).read().operations.get(owner)
    if op is None or not op.incomplete or op.uncertain:
        raise WalShutdownError(f"operation {owner} is not active in the operations record")
    journal = write_block.read_journal(state)
    if journal.state is not write_block.State.BLOCKED or journal.owner != owner or journal.owner_lock != lock.token:
        raise WalShutdownError("C10 needs the verified write block of its own operation, held by this lock")
    try:
        if write_block.Database(install).allows_connections():
            raise WalShutdownError("the application database still accepts connections")
    except write_block.WriteBlockError as exc:
        raise WalShutdownError(f"the write block cannot be confirmed in PostgreSQL: {exc}") from exc
    for orphan in tasklock.reconcile(state, lock):
        log.warning("cancel_request_orphan_reconciled", extra={"request": orphan.request_id,
                                                                "operation": orphan.operation})  # fmt: skip
    live = [r for r in tasklock.cancel_requests(state) if r.live]
    if live:
        raise WalShutdownError(f"operation {live[0].operation} asked the backup tasks to stop: not starting")
    heavy = tasklock.backup_lock(state)
    if not heavy.try_acquire():
        raise WalShutdownError(f"a heavy backup task is running ({tasklock.describe_running(state)})")
    return heavy


def _restrict(folder: Path) -> None:
    """Administrators and SYSTEM only (the policy of C3 for ``state\\wal-shutdown``): it holds WAL."""
    if sys.platform != "win32":
        folder.chmod(0o700)
        return
    from districom_ops import ntfs, permissions

    ntfs.write(folder, True, permissions.Rule(folder, protected=True).aces(True))


def target_for(install: Install, diagnostics: Path) -> Target:
    from districom_ops import backup_tasks, database, winservice
    from districom_ops.winservice import State

    try:
        settings = backup_tasks.TaskSettings.read(install.tasks_settings)
    except backup_tasks.TaskSettingsError as exc:
        raise WalShutdownError("the backup tasks are not installed (config\\tasks.json): run tasks install") from exc
    remote, remote_problem = None, None
    if not settings.offsite_remote or settings.rclone is None:
        remote_problem = "repo2 is not configured (OFFSITE_REMOTE and rclone)"
    else:
        try:
            password = backup_tasks.read_secret(settings.offsite_secret)
            remote = CryptRemote(settings.offsite_remote, password, str(settings.rclone))
        except backup_tasks.TaskFailedError as exc:
            remote_problem = f"repo2's key cannot be read: {exc}"

    def stop() -> None:
        winservice.stop(database.PG_SERVICE)
        winservice.wait_for(database.PG_SERVICE, {State.STOPPED}, STOP_SECONDS)

    def running() -> bool:
        return winservice.status(database.PG_SERVICE).state is not State.STOPPED

    return Target(
        pg_bin=install.pg_bin("pg_ctl").parent,
        data=install.pg_data,
        port=install.database[3],
        repo1=settings.repo,
        diagnostics=diagnostics,
        stop=stop,
        remote=remote,
        remote_problem=remote_problem,
        password=database.superuser_password(install),
        running=running,
    )


# --- the three phases (Enzo, 2026-11-30) -------------------------------------------------------------------------
#
# 1. Local, with operations.lock and backup.lock: preconditions, the autovacuum suspension, the cut, the fixed set,
#    repo1, the shutdown (the suspension file goes), pg_waldump and pg_controldata.
# 2. Network, with backup.lock only: repo2, bounded, cancellable by a request of another operation (services stop).
#    The window and the C9-B block stay; services start, the start of PostgreSQL, maintenance close and resume are
#    refused (wal_phase), heavy tasks by backup.lock, maintenance open by the window.
# 3. Final, operations.lock again (the same lock object, so the same token): everything is checked again, because
#    the same token says nothing about what happened while the lock was free. Only then is the result accepted.


def foreign_request(state_dir: Path) -> str | None:
    """The operation of a valid cancellation request, if any (C10 itself never writes one; at its start none was
    valid, preconditions)."""
    request = tasklock.cancel_request(state_dir)
    return request.operation if request is not None else None


@dataclass
class Snapshot:
    """What the local phase left: PostgreSQL stopped with this control file."""

    state: str | None
    checkpoint: str | None
    timeline: str | None

    @classmethod
    def read(cls, target: Target) -> "Snapshot":
        fields, _ = controldata(target)
        return cls(fields.get("Database cluster state"), fields.get("Latest checkpoint location"),
                   fields.get("Latest checkpoint's TimeLineID"))  # fmt: skip


def postgresql_problems(target: Target, before: Snapshot) -> list[str]:
    """PostgreSQL still stopped and its control file unchanged since the local phase (nobody started it)."""
    problems = []
    if target.running is not None and target.running():
        problems.append("PostgreSQL is running: it was started while C10 verified repo2")
    if (target.data / "postmaster.pid").exists():
        # Neutral: a start by anybody during repo2, or a server that did not stop cleanly (the crash leaves it).
        problems.append(
            "postmaster.pid exists: PostgreSQL was started while C10 verified repo2, or it did not stop cleanly"
        )
    now = Snapshot.read(target)
    if now != before:
        problems.append(f"the control file changed while C10 verified repo2 (state {now.state}, checkpoint "
                        f"{now.checkpoint}; before {before.state}, {before.checkpoint})")  # fmt: skip
    return problems


def network_phase(
    state_dir: Path,
    lock: OperationLock,
    heavy: tasklock.FileLock,
    owner: str,
    result: Result,
    work: Callable[[Callable[[], str | None]], "Repo2Budget | None"],
    revalidate: Callable[[], list[str]],
    hooks: Hooks,
    reacquire_seconds: float = REACQUIRE_SECONDS,
    **detail: Any,
) -> None:
    """Phases 2 and 3. ``work(cancel)`` runs repo2 and returns its budget; ``revalidate`` lists what changed. The
    result's ``final`` check, ``interrupted_by`` and ``lock_lost`` say how it ended. ``heavy`` is released early
    only after a cancellation, once the operating system confirmed rclone ended (the stop waits for it)."""
    token = lock.token
    wal_phase.write(state_dir, owner, wal_phase.NETWORK, token, **detail)
    lock.release()
    budget: Repo2Budget | None = None
    try:
        if hooks.network:
            hooks.network()
        budget = work(lambda: foreign_request(state_dir))
    finally:
        if budget is not None and budget.cancelled:
            result.interrupted_by = budget.cancelled
            if not budget.unconfirmed:  # let the stop go on: nothing of C10's transfer is left
                _drop_running(state_dir, owner)
                heavy.release()
        wal_phase.write(state_dir, owner, "final", token)
        if hooks.before_reacquire:
            hooks.before_reacquire()
        try:
            lock.acquire(timeout=reacquire_seconds)
        except LockBusy:
            result.lock_lost = True
    if result.lock_lost:
        _ok(result, "final", [f"operations.lock was not recovered in {reacquire_seconds:.0f} s: nothing is "
                              "accepted and nothing is touched"])  # fmt: skip
        return
    problems = revalidate()
    late = foreign_request(state_dir)
    if late and not result.interrupted_by:
        result.interrupted_by = late
    if result.interrupted_by:
        problems.append(f"{result.interrupted_by} asked C10 to stop: the result is not accepted, PostgreSQL stays "
                        "stopped and the block stays")  # fmt: skip
    _ok(result, "final", problems)


def revalidation(install: Install, lock: OperationLock, owner: str, target: Target, before: Snapshot) -> list[str]:
    """Phase 3: the lock really held by this object, the holder record its own, the window and the C9-B block still
    those of ``owner`` with this token, the phase record its own, PostgreSQL still stopped as it was left."""
    from districom_ops import write_block
    from districom_ops.maintenance import WindowState

    state = install.layout.state
    problems = []
    if not lock._really_held() or (lock.holder() or {}).get("token") != lock.token:
        problems.append("the operations lock is not held by this C10")
    status = write_block._window(install).status(install.ops.maintenance_max_minutes)
    if status.state is not WindowState.OPEN or status.window is None or status.window.operation_id != owner:
        problems.append(f"the maintenance window is no longer the open window of {owner} ({status.state.value})")
    try:
        journal = write_block.read_journal(state)
        if journal.state is not write_block.State.BLOCKED or journal.owner != owner or journal.owner_lock != lock.token:
            problems.append(f"the C9-B block is no longer {owner}'s with this lock ({journal.state.value})")
    except write_block.WriteBlockError as exc:
        problems.append(f"the C9-B journal cannot be read: {exc}")
    record = wal_phase.read(state) or {}
    if record.get("owner") != owner or record.get("lock") != wal_phase.token_digest(lock.token):
        problems.append("the phase record is not this C10's")
    return problems + postgresql_problems(target, before)


def _drop_running(state_dir: Path, owner: str) -> None:
    with contextlib.suppress(OSError):
        running_now = tasklock.running_task(state_dir) or {}
        if running_now.get("task") == TASK and running_now.get("run_id") == owner:
            (tasklock.tasks_dir(state_dir) / tasklock.RUNNING).unlink(missing_ok=True)


def _superuser_sql(install: Install) -> Callable[[str], list[str]]:
    from districom_ops import database

    password = database.superuser_password(install)

    def sql(text: str) -> list[str]:
        try:
            return database.query(install, text, role="postgres", password=password, dbname="postgres")
        except database.QueryError as exc:
            raise pg_maintenance.SuspensionError(f"the superuser session failed ({exc})") from exc

    return sql


def suspend_autovacuum(install: Install, owner: str, wait_seconds: float = pg_maintenance.WORKERS_WAIT_SECONDS) -> None:
    """Before the cut (SQL allowed): the protocol of :mod:`pg_maintenance`. Raises :class:`WalShutdownError` (no cut)
    after restoring what it changed."""
    from districom_ops import database

    state = install.layout.state
    pg_maintenance.folder(state).mkdir(parents=True, exist_ok=True)
    _restrict_maintenance(install)
    try:
        pg_maintenance.suspend(state, owner, _superuser_sql(install),
                               include_present=database.has_maintenance_include(install),
                               wait_seconds=wait_seconds)  # fmt: skip
    except (pg_maintenance.SuspensionError, database.DatabaseError) as exc:
        raise WalShutdownError(f"autovacuum: {exc}") from exc


def _restrict_maintenance(install: Install) -> None:
    """The C3 rule of ``state\\pg-maintenance``: PostgreSQL reads, the stack reads and deletes, nobody else."""
    if sys.platform != "win32":
        return
    from districom_ops import ntfs, services

    folder = pg_maintenance.folder(install.layout.state)
    rule = services.permission_policy(install).rule_for(folder)
    if rule is None:
        raise WalShutdownError("the permission policy has no rule for the maintenance folder")
    ntfs.write(folder, rule.protected, rule.aces(True))


def _end_suspension(install: Install, result: Result) -> None:
    """After the shutdown: the file goes (no SQL). A failure keeps the journal, and the result fails."""
    try:
        pg_maintenance.remove_file(install.layout.state)
        _ok(result, "autovacuum", [], suspended=True, file_removed=True)
    except pg_maintenance.SuspensionError as exc:
        _ok(result, "autovacuum", [str(exc)], suspended=True, file_removed=False)


def restore_autovacuum(install: Install, postgresql_running: bool) -> None:
    """For an administrator's path after an interruption: with PostgreSQL running, remove and reload and show it
    restored; with it stopped, remove the file (the start checks the value). Raises :class:`WalShutdownError`."""
    state = install.layout.state
    if pg_maintenance.read_journal(state) is None and not pg_maintenance.conf_file(state).exists():
        return
    try:
        if postgresql_running:
            pg_maintenance.restore_running(state, _superuser_sql(install))
        else:
            pg_maintenance.remove_file(state)
    except (pg_maintenance.SuspensionError, OSError) as exc:
        raise WalShutdownError(f"autovacuum could not be restored: {exc}") from exc


def run(install: Install, lock: OperationLock, owner: str, hooks: Hooks | None = None) -> Result:
    """C10 in an installation, by the owner of the window and of the block, in three phases. Raises
    :class:`WalShutdownError` when it does not start (the autovacuum suspension restored, no cut); otherwise
    returns the result, PASS or FAIL, with PostgreSQL stopped. On return ``lock`` is held again unless
    ``result.lock_lost``."""
    from districom_ops import write_block

    hooks = hooks or Hooks()
    state = install.layout.state
    heavy = preconditions(install, lock, owner)
    oplog = write_block._record(install)
    token = lock.token
    try:
        running = {"task": TASK, "run_id": owner, "started_at": _now(), "pid": os.getpid()}
        write_atomic(tasklock.tasks_dir(state) / tasklock.RUNNING, json.dumps(running).encode("utf-8"))
        folder = state / DIAGNOSTICS
        folder.mkdir(parents=True, exist_ok=True)
        _restrict(folder)
        diagnostics = folder / f"{owner}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}"
        target = target_for(install, diagnostics)
        wal_phase.write(state, owner, "local", token, diagnostics=str(diagnostics))
        oplog.step(owner, "wal_shutdown_started")
        log.info("wal_shutdown_started", extra={"operation": owner})
        suspend_autovacuum(install, owner)
        oplog.step(owner, "autovacuum_suspended")
        if hooks.after_suspend:
            hooks.after_suspend()
        result = Result(owner, _now(), diagnostics=str(diagnostics))
        diagnostics.mkdir(parents=True, exist_ok=True)

        def end_suspension() -> None:
            _end_suspension(install, result)

        pending = _guarded(result, lambda: _verify_local(target, owner, hooks, result, after_stop=end_suspension))
        if "autovacuum" not in result.checks:  # the local steps ended before the shutdown
            _ok(result, "autovacuum", ["the suspension did not end with the shutdown: see restore"])
        copies2: list[dict[str, str]] = []
        if pending is not None:
            before = Snapshot.read(target)
            oplog.step(owner, "wal_shutdown_network_phase")

            def work(cancel: Callable[[], str | None]) -> Repo2Budget | None:
                bounded_target = bounded(target, cancel)
                copies2.extend(_guarded(result, lambda: _verify_remote(bounded_target, pending, hooks, result)) or [])
                remote = bounded_target.remote
                return remote.budget if isinstance(remote, BoundedRemote) else None

            network_phase(state, lock, heavy, owner, result, work,
                          lambda: revalidation(install, lock, owner, target, before), hooks,
                          checkpoint=before.checkpoint, repo2_seconds=target.repo2_seconds)  # fmt: skip
            _finalize(result, target, pending, copies2)
        _conclude(result, target)
        end = "lost" if result.lock_lost else "interrupted" if result.interrupted_by else "finished"
        wal_phase.write(state, owner, end, token, verdict=result.verdict)
        failed = [name for name, check in result.checks.items() if not check.get("ok")]
        oplog.step(owner, "wal_shutdown_finished", verdict=result.verdict, failed=",".join(failed),
                   interrupted_by=result.interrupted_by or "", lock_lost=str(result.lock_lost).lower())  # fmt: skip
        (log.info if result.passed else log.error)(
            "wal_shutdown_finished", extra={"operation": owner, "verdict": result.verdict, "failed": failed,
                                            "problems": [p[:200] for p in result.problems()][:20]})  # fmt: skip
        return result
    except BaseException:
        with contextlib.suppress(OSError):
            record = wal_phase.read(state) or {}
            if record.get("owner") == owner and record.get("phase") not in ("finished", "interrupted", "lost"):
                wal_phase.write(state, owner, "aborted", token)
        raise
    finally:
        _drop_running(state, owner)
        heavy.release()  # nothing if the network phase already released it; the OS frees it at exit otherwise


def trial(install: Install, reason: str, cancel_wait_seconds: float, hooks: Hooks | None = None) -> Result:
    """``districom-ops wal verify-shutdown``: C10 inside a window and a block of its own operation, then everything
    back as it was (autovacuum shown restored, PostgreSQL started again, the block reverted, the window closed as
    reverted). It never shuts Windows down and never repairs a FAIL: the diagnostics stay.

    Nothing is given back (the window, the block and PostgreSQL stopped stay for an administrator: ``maintenance
    close``, ``services start``, ``resume``) when another operation asked C10 to stop, when the final phase did not
    get the lock back or found the state changed, when C10 was interrupted after its local phase, or when
    autovacuum cannot be shown restored."""
    from districom_ops import services, write_block
    from districom_ops.maintenance import open_stopping_tasks
    from districom_ops.oplog import Event, Kind

    window = write_block._window(install)
    owner = open_stopping_tasks(window, Kind.MANUAL, reason, cancel_wait_seconds)
    lock = services.operations_lock(install, TASK).acquire(timeout=services.LOCK_SECONDS)
    try:
        try:
            write_block.block(install, lock, owner)
        except write_block.WriteBlockError:
            window.close(owner, Event.REVERTED, lock=lock)
            raise
        result: Result | None = None
        try:
            result = run(install, lock, owner, hooks)
            return result
        finally:
            record = wal_phase.read(install.layout.state) or {}
            reached_network = any(h.get("phase") == wal_phase.NETWORK for h in record.get("history", []))
            if result is not None and not result.may_give_back:
                _leave(install, owner, "interrupted" if result.interrupted_by else "state not revalidated")
            elif result is None and reached_network:
                _leave(install, owner, "interrupted after its local phase")
            elif not lock.held:
                _leave(install, owner, "operations lock not held")
            else:
                restore_autovacuum(install, services.ready(install, services.PG))
                services.start_chain(install, until=services.PG)
                if pg_maintenance.read_journal(install.layout.state) is not None:
                    _leave(install, owner, "autovacuum not shown restored after the start")
                    raise WalShutdownError("autovacuum could not be shown restored: the block and the window stay")
                write_block.revert(install, lock, owner)
                window.close(owner, Event.REVERTED, lock=lock)
    finally:
        lock.release()


def _leave(install: Install, owner: str, why: str) -> None:
    from districom_ops import write_block

    log.critical("wal_shutdown_left_blocked", extra={"operation": owner, "reason": why})
    with contextlib.suppress(OSError, ValueError):
        write_block._record(install).step(owner, "wal_shutdown_left_blocked", reason=why)
