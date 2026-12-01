"""W2-C10, the temporary suspension of autovacuum (protocol approved by Enzo on 2026-11-30), against a stand-in
for PostgreSQL that applies the include file only on a reload, as PostgreSQL does. The real thing (PostgreSQL 17.6,
``pg_settings``) is in ``backups_tests/test_wal_shutdown_c10.py``."""

from pathlib import Path
from typing import Any

import pytest

from districom_ops import database, safety, services, winservice, write_block
from districom_ops import pg_maintenance as pm
from districom_ops.backup_disk import DiskCheck
from districom_ops.winservice import State
from tests.test_c10_units import blocked  # noqa: F401 - the fixture

pytestmark = pytest.mark.criterion("C10-U")


class FakePostgres:
    """``autovacuum`` as PostgreSQL resolves it: the maintenance file if it existed at the last reload or start."""

    def __init__(self, state: Path, original: str = "on", source: str = "default", sourcefile: str = "") -> None:
        self.state, self.original, self.source, self.sourcefile = state, original, source, sourcefile
        self.from_file = False
        self.workers: list[tuple[int, int]] = [(0, 0)]
        self.statements: list[str] = []
        self.reload_works = True
        self.journal_at_first_change: dict[str, Any] | None = None
        self.reloaded = False

    def reload(self) -> None:
        if self.reload_works:
            self.from_file = pm.conf_file(self.state).exists()

    def value(self) -> str:
        return "off" if self.from_file else self.original

    def sql(self, text: str) -> list[str]:
        self.statements.append(text)
        if text == pm.SETTING_SQL:
            if self.from_file:
                return [f"off|configuration file|{pm.conf_file(self.state).as_posix()}"]
            return [f"{self.original}|{self.source}|{self.sourcefile}"]
        if text == "SELECT pg_reload_conf();":
            if not self.reloaded:  # what the journal said when the first change reached PostgreSQL
                self.reloaded = True
                self.journal_at_first_change = pm.read_journal(self.state)
            self.reload()
            return ["t"]
        if text == pm.WORKERS_SQL:
            workers = self.workers.pop(0) if len(self.workers) > 1 else self.workers[0]
            return [f"{workers[0]}|{workers[1]}"]
        raise AssertionError(f"unexpected SQL: {text}")


@pytest.fixture(autouse=True)
def quick_reload(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pm, "RELOAD_SECONDS", 1)


@pytest.fixture
def pg(tmp_path: Path) -> FakePostgres:
    return FakePostgres(tmp_path)


def test_the_journal_comes_first_the_value_and_its_origin_are_checked_and_the_file_ends_it(
    tmp_path: Path, pg: FakePostgres
) -> None:
    journal = pm.suspend(tmp_path, "manual-1", pg.sql, include_present=True)
    assert pg.journal_at_first_change is not None  # written before the reload that applies the file
    assert pg.journal_at_first_change["state"] == "suspending"
    assert pg.journal_at_first_change["original"] == {"value": "on", "source": "default", "sourcefile": ""}
    assert pg.journal_at_first_change["owner"] == "manual-1"
    assert journal["state"] == "suspended"
    assert pg.value() == "off"
    assert pm.conf_file(tmp_path).read_bytes().endswith(b"autovacuum = off\n")
    assert pm.blocker(tmp_path) is not None  # writes may not come back while it stands
    pm.remove_file(tmp_path)  # after the shutdown, PostgreSQL stopped: no SQL
    assert not pm.conf_file(tmp_path).exists()
    assert pm.read_journal(tmp_path)["state"] == "file_removed"  # type: ignore[index]
    pg.reload()  # the next start reads the configuration again
    pm.verify_after_start(tmp_path, pg.value)
    assert pm.read_journal(tmp_path) is None
    assert pm.blocker(tmp_path) is None
    assert not any("terminate" in s or "ALTER SYSTEM" in s for s in pg.statements)


def test_workers_that_do_not_end_refuse_the_cut_are_never_terminated_and_the_suspension_is_restored(
    tmp_path: Path, pg: FakePostgres
) -> None:
    pg.workers = [(2, 1)]
    with pytest.raises(pm.SuspensionError, match=r"2 autovacuum workers still running after 1 s \(1 to prevent "):
        pm.suspend(tmp_path, "manual-1", pg.sql, include_present=True, wait_seconds=1, poll_seconds=0.2)
    assert not any("pg_terminate_backend" in s or "pg_cancel_backend" in s for s in pg.statements)
    assert pg.value() == "on"  # restored with a reload, and shown restored
    assert not pm.conf_file(tmp_path).exists()
    assert pm.read_journal(tmp_path) is None


def test_workers_that_end_within_the_wait_let_the_cut_go_on(tmp_path: Path, pg: FakePostgres) -> None:
    pg.workers = [(1, 0), (1, 0), (0, 0)]
    pm.suspend(tmp_path, "manual-1", pg.sql, include_present=True, wait_seconds=10, poll_seconds=0.05)
    assert pg.value() == "off"


def test_it_refuses_without_the_include_with_an_earlier_suspension_or_with_alter_system(
    tmp_path: Path, pg: FakePostgres
) -> None:
    with pytest.raises(pm.SuspensionError, match="does not include the maintenance file"):
        pm.suspend(tmp_path, "manual-1", pg.sql, include_present=False)
    auto = FakePostgres(tmp_path, "on", "configuration file", "C:/DistriCom/pgdata/postgresql.auto.conf")
    with pytest.raises(pm.SuspensionError, match=r"postgresql\.auto\.conf"):
        pm.suspend(tmp_path, "manual-1", auto.sql, include_present=True)
    assert auto.statements == [pm.SETTING_SQL]  # nothing changed, auto.conf never touched
    assert pm.read_journal(tmp_path) is None
    pm.suspend(tmp_path, "manual-1", pg.sql, include_present=True)
    with pytest.raises(pm.SuspensionError, match="earlier autovacuum suspension"):
        pm.suspend(tmp_path, "manual-2", pg.sql, include_present=True)


def test_a_value_that_does_not_come_from_the_file_after_the_reload_is_refused_and_restored(
    tmp_path: Path, pg: FakePostgres
) -> None:
    pg.reload_works = False  # e.g. the service cannot read the file: PostgreSQL keeps its value
    with pytest.raises(pm.SuspensionError, match=r"autovacuum is on, set elsewhere, after the reload"):
        pm.suspend(tmp_path, "manual-1", pg.sql, include_present=True)
    assert not pm.conf_file(tmp_path).exists()
    assert pm.read_journal(tmp_path) is None  # restored: it was never off


def test_off_set_elsewhere_is_not_taken_for_the_suspension(tmp_path: Path) -> None:
    """The origin counts, not only the value: ``off`` from districom.conf (or anywhere but the maintenance file)
    after a reload that did not apply the file is refused, and the original is shown back."""
    pg = FakePostgres(tmp_path, "off", "configuration file", "C:/DistriCom/pgdata/districom.conf")
    pg.reload_works = False
    with pytest.raises(pm.SuspensionError, match=r"autovacuum is off, set elsewhere, after the reload"):
        pm.suspend(tmp_path, "manual-1", pg.sql, include_present=True)
    assert pm.read_journal(tmp_path) is None


def test_an_original_value_that_cannot_be_shown_restored_keeps_the_journal_and_blocks(
    tmp_path: Path, pg: FakePostgres
) -> None:
    pm.suspend(tmp_path, "manual-1", pg.sql, include_present=True)
    pg.reload_works = False  # the reload does not take the file away
    with pytest.raises(pm.SuspensionError, match="could not be shown restored"):
        pm.restore_running(tmp_path, pg.sql)
    assert pm.read_journal(tmp_path)["state"] == "restore_failed"  # type: ignore[index]
    assert pm.blocker(tmp_path) is not None
    # After a start that left it off (PostgreSQL was not restarted), the start does not accept it either.
    with pytest.raises(pm.SuspensionError, match="after the start"):
        pm.verify_after_start(tmp_path, lambda: "off")
    assert pm.read_journal(tmp_path) is not None
    pg.reload_works = True
    pm.restore_running(tmp_path, pg.sql)  # an administrator's resume
    assert pm.read_journal(tmp_path) is None


def test_a_file_that_cannot_be_removed_keeps_the_journal_and_the_start_refuses(
    tmp_path: Path, pg: FakePostgres, monkeypatch: pytest.MonkeyPatch
) -> None:
    pm.suspend(tmp_path, "manual-1", pg.sql, include_present=True)
    real_unlink = Path.unlink

    def refuse(self: Path, missing_ok: bool = False) -> None:
        if self == pm.conf_file(tmp_path):
            raise PermissionError("denied")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", refuse)
    with pytest.raises(pm.SuspensionError, match="could not be removed"):
        pm.remove_file(tmp_path)
    assert pm.read_journal(tmp_path)["state"] == "remove_failed"  # type: ignore[index]
    with pytest.raises(pm.SuspensionError):
        pm.before_start(tmp_path)  # the start of PostgreSQL is refused: never with autovacuum off
    monkeypatch.setattr(Path, "unlink", real_unlink)
    pm.before_start(tmp_path)
    assert not pm.conf_file(tmp_path).exists()
    assert pm.read_journal(tmp_path)["state"] == "file_removed"  # type: ignore[index]


def test_an_interruption_after_the_suspension_is_restored_by_every_start_path(
    blocked: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A C10 that died after suspending: the window and the block stand, and the suspension blocks on its own;
    a start of PostgreSQL by DistriCom (the supervisor, services start, the trial, the automatic recovery: all
    ``services._start``) removes the file before starting and shows the value restored before the journal goes."""
    install, _, _, _ = blocked
    state = install.layout.state
    pg = FakePostgres(state)
    pm.suspend(state, "manual-1", pg.sql, include_present=True)
    reasons = safety.start_blockers(write_block._window(install), install.ops.maintenance_max_minutes)
    assert any("autovacuum suspension of manual-1 not restored" in r for r in reasons)
    events: list[str] = []
    status = {"state": State.STOPPED}

    def start(name: str) -> None:
        events.append(f"start {name} with the file: {pm.conf_file(state).exists()}")
        pg.reload()  # the server reads its configuration
        status["state"] = State.RUNNING

    monkeypatch.setattr(services, "check_disk", lambda _: DiskCheck(True, "ok", ""))
    monkeypatch.setattr(winservice, "status", lambda name: winservice.Status(status["state"], 1, 0))
    monkeypatch.setattr(winservice, "start", start)
    monkeypatch.setattr(winservice, "wait_for", lambda *a, **k: None)
    monkeypatch.setattr(services, "ready", lambda *a: True)
    monkeypatch.setattr(database, "query", lambda *a, **k: [pg.value()])
    services._start(install, services.PG)
    assert events == [f"start {services.PG} with the file: False"]
    assert pm.read_journal(state) is None
    assert pm.blocker(state) is None


def test_a_start_with_postgresql_already_running_cannot_show_it_restored_and_stays_blocked(
    blocked: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PostgreSQL kept running after an interruption: removing the file is not enough without a reload, which only an
    administrator's path does (trial, resume). The journal stays and the application stays blocked."""
    install, _, _, _ = blocked
    state = install.layout.state
    pg = FakePostgres(state)
    pm.suspend(state, "manual-1", pg.sql, include_present=True)
    monkeypatch.setattr(services, "check_disk", lambda _: DiskCheck(True, "ok", ""))
    monkeypatch.setattr(winservice, "status",
                        lambda name: winservice.Status(State.RUNNING, 1, 0))  # fmt: skip
    monkeypatch.setattr(services, "ready", lambda *a: True)
    monkeypatch.setattr(database, "query", lambda *a, **k: [pg.value()])
    services._start(install, services.PG)
    assert pm.read_journal(state)["state"] == "restore_failed"  # type: ignore[index]
    assert pm.blocker(state) is not None


def test_the_owner_s_revert_refuses_while_autovacuum_is_not_shown_restored(blocked: Any) -> None:  # noqa: F811
    """The trial reverts its own block only after the start showed autovacuum restored; ``revert`` itself refuses
    too (nothing changed: the block stays)."""
    install, lock, owner, _ = blocked
    state = install.layout.state
    pm.suspend(state, owner, FakePostgres(state).sql, include_present=True)
    with pytest.raises(write_block.WriteBlockError, match="autovacuum suspension"):
        write_block.revert(install, lock, owner)
    assert write_block.read_journal(state).state is write_block.State.BLOCKED
