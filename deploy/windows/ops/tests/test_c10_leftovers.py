"""Incident C10-4, P1 (Enzo, 2026-12-08): an earlier PostgreSQL instance of DistriCom that still holds the shared
memory refuses the start, names its processes and kills nothing; another installation never blocks. The Windows
calls are injected here; the real ones (a suspended orphan holding the real segment) are in the Windows backups
job (``backups_tests/test_wal_shutdown_c10.py``, L2)."""

import json
import threading
import time
from pathlib import Path, PureWindowsPath
from typing import Any

import pytest

from districom_ops import backup_disk, pg_leftovers, services, winservice, write_block
from districom_ops.install import Install
from districom_ops.pg_leftovers import Process, Segment
from districom_ops.services import SUPERVISOR_STATE, PostgresStartError
from districom_ops.winservice import State, Status
from tests.test_services_units import make_install

RUNTIME = PureWindowsPath(r"C:\DistriCom\runtime\postgresql-17.6\pgsql\bin\postgres.exe")
ORPHAN = Process(7756, 3592, r"c:\districom\RUNTIME\postgresql-17.6\pgsql\bin\postgres.exe",
                 "2026-12-05T15:42:25.460311+00:00", parent_alive=False)  # fmt: skip
STORE_SYS = Process(5100, 4000, r"C:\Program Files\PostgreSQL\12\bin\postgres.exe", "2026-12-01T08:00:00+00:00", True)
UNREADABLE = Process(6200, 6100, None, None, None)


def scan(segment: Segment, *processes: Process, detail: str = "") -> pg_leftovers.Scan:
    return pg_leftovers.scan(
        Path(r"C:\DistriCom\pgdata"), Path(str(RUNTIME)),
        probe=lambda name: (segment, detail), list_processes=lambda: list(processes),
    )  # fmt: skip


def test_the_segment_name_is_the_one_postgresql_17_6_gives_the_data_directory() -> None:
    assert pg_leftovers.segment_name(Path(r"C:\DistriCom\pgdata")) == "Global/PostgreSQL:C:/DistriCom/pgdata"
    assert pg_leftovers.segment_name(Path("C:/DistriCom/pgdata/")) == "Global/PostgreSQL:C:/DistriCom/pgdata"
    assert pg_leftovers.segment_name(Path(r"D:\StoreSys\data")) != pg_leftovers.segment_name(
        Path(r"C:\DistriCom\pgdata")
    )


def test_the_segment_in_use_blocks_and_the_orphan_of_the_runtime_is_named_with_its_parent_and_creation() -> None:
    found = scan(Segment.IN_USE, ORPHAN, STORE_SYS)
    assert found.blocks
    assert found.ours == (ORPHAN,)  # the executable compared as Windows does: case and separators aside
    assert found.foreign == 1
    text = found.describe()
    assert "still in use by an earlier instance" in text
    assert "PID 7756 (parent 3592, gone; created 2026-12-05T15:42:25.460311+00:00)" in text
    assert "5100" not in text
    assert "Program Files" not in text
    record = found.record()
    assert record["segment"] == "in_use"
    assert record["ours"] == [{"pid": 7756, "parent": 3592, "image": ORPHAN.image,
                               "created": ORPHAN.created, "parent_alive": False}]  # fmt: skip
    json.dumps(record)  # it goes to the log and to the supervisor's state as it is


def test_the_segment_in_use_with_no_holder_identified_still_blocks_and_says_so() -> None:
    found = scan(Segment.IN_USE)
    assert found.blocks
    assert "no postgres.exe of DistriCom's runtime identified as its holder" in found.describe()


def test_an_executable_that_cannot_be_read_is_named_as_unverified_never_as_ours() -> None:
    found = scan(Segment.IN_USE, UNREADABLE)
    assert found.ours == ()
    assert found.unverified == (UNREADABLE,)
    assert "could not be read (not verified as DistriCom's): PID 6200 (parent 6100, unknown; created unknown)" in (
        found.describe()
    )


@pytest.mark.parametrize("others", [(), (STORE_SYS,), (ORPHAN,), (STORE_SYS, ORPHAN)])
def test_with_the_segment_free_nothing_blocks_not_even_a_process_of_the_runtime(others: tuple[Process, ...]) -> None:
    """A disposable instance on another data directory (the dump's restore test) runs the same binary."""
    assert not scan(Segment.FREE, *others).blocks


def test_a_segment_that_cannot_be_checked_never_blocks_and_the_uncertainty_is_written_down() -> None:
    found = scan(Segment.UNKNOWN, detail="OpenFileMapping error 1314")
    assert not found.blocks
    assert "could not be checked (OpenFileMapping error 1314)" in found.describe()

    def broken(name: str) -> tuple[Segment, str]:
        raise OSError("no access")

    failed = pg_leftovers.scan(Path("C:/d"), Path(str(RUNTIME)), probe=broken, list_processes=lambda: [])
    assert failed.segment is Segment.UNKNOWN
    assert not failed.blocks
    assert "OSError" in failed.detail


# --- the start paths --------------------------------------------------------------------------------------------


class Pg:
    """PostgreSQL's service and what the scan finds, scripted; every action is recorded."""

    def __init__(self, found: list[pg_leftovers.Scan]) -> None:
        self.state = State.STOPPED
        self.found = found
        self.actions: list[str] = []
        self.fail_after_start = False

    def status(self, name: str) -> Status:
        return Status(self.state, 1 if self.state is State.RUNNING else 0, 0)

    def start(self, name: str) -> None:
        self.actions.append(f"start {name}")
        self.state = State.STOPPED if self.fail_after_start else State.RUNNING

    def scan(self, install: Install) -> pg_leftovers.Scan:
        self.actions.append("scan")
        return self.found.pop(0) if len(self.found) > 1 else self.found[0]


@pytest.fixture
def pg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Install, Pg]:
    install = make_install(tmp_path)
    install.layout.ensure()
    fake = Pg([scan(Segment.FREE)])
    monkeypatch.setattr(services, "check_disk", lambda _: backup_disk.DiskCheck(True, "ok", ""))
    monkeypatch.setattr(winservice, "status", fake.status)
    monkeypatch.setattr(winservice, "start", fake.start)
    monkeypatch.setattr(winservice, "wait_for", lambda *a, **k: None)
    monkeypatch.setattr(services, "ready", lambda install, name: fake.state is State.RUNNING)
    monkeypatch.setattr(services, "leftovers", fake.scan)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    return install, fake


def test_start_chain_refuses_before_starting_with_the_orphan_named(pg: tuple[Install, Pg]) -> None:
    install, fake = pg
    fake.found = [scan(Segment.IN_USE, ORPHAN)]
    with pytest.raises(PostgresStartError) as caught:
        services.start_chain(install, until=services.PG)
    assert caught.value.refused_before_start
    assert "PostgreSQL not started" in str(caught.value)
    assert "PID 7756" in str(caught.value)
    assert fake.actions == ["scan"]  # never started; the scan only looks (the lister and the probe are read-only)


def test_without_an_earlier_instance_postgresql_starts_as_before(pg: tuple[Install, Pg]) -> None:
    install, fake = pg
    fake.found = [scan(Segment.FREE, STORE_SYS, ORPHAN)]  # a process of the runtime alone does not refuse
    services.start_chain(install, until=services.PG)
    assert fake.actions == ["scan", f"start {services.PG}"]


def test_an_already_running_postgresql_is_never_scanned(pg: tuple[Install, Pg]) -> None:
    """The segment of the running instance is its own: it must never be taken for an orphan."""
    install, fake = pg
    fake.state = State.RUNNING
    fake.found = [scan(Segment.IN_USE)]
    services.start_chain(install, until=services.PG)
    assert fake.actions == []


def test_a_start_that_fails_is_scanned_again_and_the_error_says_what_was_found(pg: tuple[Install, Pg]) -> None:
    install, fake = pg
    fake.fail_after_start = True
    fake.found = [scan(Segment.FREE), scan(Segment.IN_USE, ORPHAN)]  # it appeared during the start
    with pytest.raises(PostgresStartError) as caught:
        services.start_chain(install, until=services.PG)
    assert not caught.value.refused_before_start
    assert str(caught.value).startswith(f"{services.PG} stopped while starting (STOPPED): ")
    assert "PID 7756" in str(caught.value)
    assert fake.actions == ["scan", f"start {services.PG}", "scan"]


def test_a_failed_start_with_nothing_left_points_to_the_event_log(pg: tuple[Install, Pg]) -> None:
    install, fake = pg
    fake.fail_after_start = True
    with pytest.raises(PostgresStartError, match="PostgreSQL's reason is in the Application event log"):
        services.start_chain(install, until=services.PG)


def test_a_failure_while_the_service_is_not_stopped_does_not_blame_leftovers(
    pg: tuple[Install, Pg], monkeypatch: pytest.MonkeyPatch
) -> None:
    install, fake = pg
    fake.found = [scan(Segment.FREE)]

    def stuck(name: str) -> None:
        fake.actions.append(f"start {name}")
        fake.state = State.STOP_PENDING

    monkeypatch.setattr(winservice, "start", stuck)
    with pytest.raises(PostgresStartError, match=r"earlier instance not checked \(STOP_PENDING\)") as caught:
        services.start_chain(install, until=services.PG)
    assert caught.value.scan is None
    assert fake.actions == ["scan", f"start {services.PG}"]


def test_the_supervisor_records_failed_with_the_diagnosis(pg: tuple[Install, Pg], monkeypatch: Any) -> None:
    install, fake = pg
    fake.found = [scan(Segment.IN_USE, ORPHAN)]
    monkeypatch.setattr(services, "stop_chain", lambda install: fake.actions.append("stop_chain"))
    assert services.supervise(install, threading.Event(), poll_seconds=0) == 4
    record = services.supervisor_state(install)
    assert record is not None
    assert record["phase"] == "failed"
    assert "a service did not start: PostgreSQL not started" in str(record["reason"])
    assert record["postgresql_leftovers"]["ours"][0]["pid"] == 7756  # type: ignore[index]
    assert f"start {services.PG}" not in fake.actions


def test_the_status_report_carries_the_diagnosis(pg: tuple[Install, Pg], monkeypatch: Any) -> None:
    install, _fake = pg
    found = scan(Segment.IN_USE, ORPHAN).record()
    services._write_json(install.layout.state / SUPERVISOR_STATE, {"phase": "failed", "postgresql_leftovers": found})
    monkeypatch.setattr(winservice, "config", lambda name: None)
    assert services.status_report(install)["supervisor"]["postgresql_leftovers"] == found  # type: ignore[index]


def test_the_automatic_restart_waits_for_the_orphan_logs_once_and_restarts_once_it_is_gone(
    pg: tuple[Install, Pg], monkeypatch: Any
) -> None:
    install, fake = pg
    services._write_json(install.layout.state / SUPERVISOR_STATE, {"phase": "running"})
    blocked = scan(Segment.IN_USE, ORPHAN)
    fake.found = [blocked, blocked, blocked, scan(Segment.FREE), scan(Segment.FREE)]
    stop = threading.Event()
    logged: list[str] = []
    real_critical = services.log.critical

    def critical(msg: str, *args: Any, **kwargs: Any) -> None:
        logged.append(msg)
        real_critical(msg, *args, **kwargs)

    monkeypatch.setattr(services.log, "critical", critical)
    original = fake.start

    def start(name: str) -> None:
        original(name)
        stop.set()

    monkeypatch.setattr(winservice, "start", start)
    services._watch(install, stop, poll_seconds=0)
    assert logged == ["postgresql_not_restarted"]  # once per cause, not every poll
    assert fake.actions.count(f"start {services.PG}") == 1  # only after the scan came back free
    assert fake.actions[:3] == ["scan", "scan", "scan"]
    record = services.supervisor_state(install)
    assert record is not None
    assert record["postgresql_leftovers"] is None


def test_the_automatic_recovery_refuses_with_the_diagnosis_and_starts_nothing(
    pg: tuple[Install, Pg], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``resume`` of a closed_complete journal by the supervisor starts PostgreSQL through the same ``_start``."""
    install, fake = pg
    fake.found = [scan(Segment.IN_USE, ORPHAN)]

    def resume(install: Install, lock: object, reason: str, **kwargs: Any) -> None:
        kwargs["start_postgresql"]()

    monkeypatch.setattr(write_block, "resume", resume)
    reasons = services._automatic_resume(install, lock=None)  # type: ignore[arg-type]
    assert reasons[0].startswith("automatic recovery refused: PostgreSQL not started")
    assert "PID 7756" in reasons[0]
    assert fake.actions == ["scan"]


def test_the_nt_path_of_an_executable_is_read_through_its_drive_letter() -> None:
    """From the system's process list (the supervisor cannot open PostgreSQL's processes): an NT path."""
    devices = {"C:": r"\Device\HarddiskVolume3", "D:": r"\Device\HarddiskVolume30"}
    nt = r"\Device\HarddiskVolume3\DistriCom\runtime\postgresql-17.6\pgsql\bin\postgres.exe"
    assert pg_leftovers.dos_path(nt, devices) == str(RUNTIME)
    assert pg_leftovers.dos_path(r"\Device\HarddiskVolume30\x\postgres.exe", devices) == r"D:\x\postgres.exe"
    assert pg_leftovers.dos_path(r"\Device\HarddiskVolume7\x\postgres.exe", devices) is None
