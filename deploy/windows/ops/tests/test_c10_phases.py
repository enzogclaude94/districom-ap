"""W2-C10, the three phases approved by Enzo on 2026-11-30: repo2 with ``backup.lock`` only, cancellable by a
``services stop``, and a final phase that takes ``operations.lock`` back and checks everything again before any
result is accepted. Real locks, real cancellation requests and a stand-in for rclone (a Python script)."""

import json
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from districom_ops import maintenance, safety, services, tasklock, wal_phase, write_block
from districom_ops import wal_shutdown as ws
from districom_ops.oplock import OperationLock
from districom_ops.oplog import Kind
from tests.test_c10_repo2_limits import alive, pids, stand_in
from tests.test_c10_units import blocked  # noqa: F401 - the fixture

pytestmark = pytest.mark.criterion("C10-U")


def result_for(owner: str) -> ws.Result:
    result = ws.Result(owner, "now")
    for name in ws.REQUIRED:
        result.checks[name] = {"ok": True, "problems": []}
    return result


def hung_work(tmp_path: Path, seconds: float = 120) -> Any:
    remote = stand_in(tmp_path, seconds)

    def work(cancel: Any) -> ws.Repo2Budget:
        bounded = replace(remote, cancel=cancel)
        bounded.run("copy", "repo1", "DISTRICOMOFFSITE:")
        return bounded.budget

    return work


def start_c10(install: Any, lock: OperationLock, owner: str) -> tasklock.FileLock:
    heavy = ws.preconditions(install, lock, owner)
    running = {"task": ws.TASK, "run_id": owner, "started_at": "now", "pid": 1}
    (tasklock.tasks_dir(install.layout.state) / tasklock.RUNNING).write_text(json.dumps(running), "utf-8")
    return heavy


def test_during_repo2_operations_lock_is_free_backup_lock_held_and_the_phase_is_live(blocked: Any) -> None:  # noqa: F811
    install, lock, owner, _ = blocked
    state = install.layout.state
    heavy = start_c10(install, lock, owner)
    seen: dict[str, Any] = {}

    def work(cancel: Any) -> None:
        probe = OperationLock(state, "probe").acquire(timeout=0)  # free: another operation could take it
        probe.release()
        seen["heavy"] = tasklock.heavy_task_running(state)
        seen["phase"] = (wal_phase.network_phase(state) or {}).get("owner")
        seen["cancel"] = cancel()

    result = result_for(owner)
    ws.network_phase(state, lock, heavy, owner, result, work, list, ws.Hooks())
    assert seen == {"heavy": True, "phase": owner, "cancel": None}
    assert lock.held
    assert result.checks["final"] == {"ok": True, "problems": []}
    assert result.passed
    assert result.may_give_back
    heavy.release()


def test_a_services_stop_during_repo2_interrupts_it_kills_rclone_and_completes_without_waiting(
    blocked: Any,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install, lock, owner, _ = blocked
    state = install.layout.state
    heavy = start_c10(install, lock, owner)
    stopped: list[float] = []
    monkeypatch.setattr(services, "stop_all", lambda _: stopped.append(time.monotonic()))
    outcome: dict[str, Any] = {}

    def stop_when_hung() -> None:
        deadline = time.monotonic() + 60
        while not (tmp_path / "pids").exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        started = time.monotonic()
        services.stop_services(install, cancel_wait_seconds=60)
        outcome["seconds"] = time.monotonic() - started

    thread = threading.Thread(target=stop_when_hung)
    thread.start()
    result = result_for(owner)
    ws.network_phase(state, lock, heavy, owner, result, hung_work(tmp_path, 600), list, ws.Hooks())
    took_it_back = lock.held
    released_early = not heavy.held
    lock.release()  # what the trial does next: it leaves (no give back) and frees the lock for the stop
    thread.join(90)
    assert outcome["seconds"] < 30, outcome  # never the 1800 s of the time limit
    assert len(stopped) == 1
    assert result.interrupted_by == "services_stop"
    assert not result.passed
    assert not result.may_give_back  # the trial neither starts PostgreSQL nor reverts the block
    assert any("services_stop asked C10 to stop" in p for p in result.checks["final"]["problems"])
    assert not any(alive(p) for p in pids(tmp_path))
    assert released_early  # backup.lock, once rclone was confirmed ended, so the stop could go on
    assert took_it_back  # the final phase took operations.lock back
    assert tasklock.cancel_request(state) is None  # the stop cleared its own request
    assert write_block.read_journal(state).state is write_block.State.BLOCKED  # the block stays


def test_while_c10_verifies_repo2_every_incompatible_operation_is_refused(
    blocked: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install, lock, owner, _ = blocked
    state = install.layout.state
    heavy = start_c10(install, lock, owner)
    refused: dict[str, str] = {}
    monkeypatch.setattr(services, "check_disk", lambda _: pytest.fail("the start went past the C10 check"))

    def work(cancel: Any) -> None:
        other = OperationLock(state, "admin").acquire(timeout=0)
        try:
            with pytest.raises(services.ServicesError) as start:
                services._start(install, services.PG)
            refused["postgresql start"] = str(start.value)
            reasons = safety.start_blockers(write_block._window(install), install.ops.maintenance_max_minutes)
            refused["services start"] = "; ".join(reasons)
            with pytest.raises(maintenance.MaintenanceError) as close:
                write_block._window(install).close(owner, lock=other)
            refused["maintenance close"] = str(close.value)
            with pytest.raises(write_block.WriteBlockError) as resume:
                write_block.resume(install, other, "prueba", target=owner)
            refused["resume"] = str(resume.value)
            with pytest.raises(maintenance.MaintenanceError):
                write_block._window(install).open(Kind.MANUAL, "otra", other)
            refused["heavy task"] = "backup.lock held" if tasklock.heavy_task_running(state) else ""
        finally:
            other.release()

    result = result_for(owner)
    ws.network_phase(state, lock, heavy, owner, result, work, list, ws.Hooks())
    for name in ("postgresql start", "services start", "maintenance close", "resume"):
        assert f"C10 ({owner}) is verifying repo2" in refused[name], (name, refused[name])
    assert refused["heavy task"] == "backup.lock held"
    assert write_block._window(install).status(60).window.operation_id == owner  # type: ignore[union-attr]
    # Afterwards (phase final) nothing of it stands any more.
    assert wal_phase.network_phase(state) is None
    heavy.release()


def test_a_dead_c10_leaves_a_record_that_never_counts_as_live(blocked: Any) -> None:  # noqa: F811
    install, lock, owner, _ = blocked
    state = install.layout.state
    wal_phase.write(state, owner, wal_phase.NETWORK, lock.token)
    assert wal_phase.network_phase(state) is None  # backup.lock is free: the operating system says nobody holds it
    assert wal_phase.refusal(state, "resume") is None
    record = wal_phase.read(state)
    assert record is not None
    assert record["phase"] == "repo2"
    assert record["lock"] == wal_phase.token_digest(lock.token)
    assert lock.token not in json.dumps(record)  # never the token itself


def test_the_record_counts_only_while_the_operating_system_says_backup_lock_is_held(blocked: Any) -> None:  # noqa: F811
    """The record and running.json say C10 is in repo2; without backup.lock held (C10 died) it is not live."""
    install, lock, owner, _ = blocked
    state = install.layout.state
    heavy = start_c10(install, lock, owner)
    wal_phase.write(state, owner, wal_phase.NETWORK, lock.token)
    assert wal_phase.network_phase(state) is not None
    heavy.release()
    assert tasklock.running_task(state)["run_id"] == owner  # type: ignore[index]
    assert wal_phase.network_phase(state) is None


class StuckTree:
    pid = 1

    def kill(self) -> None:
        pass

    def ended(self, timeout: float = 30) -> bool:
        return False


def test_a_tree_whose_end_is_not_confirmed_keeps_backup_lock(blocked: Any) -> None:  # noqa: F811
    """Requirement 4: backup.lock is released early (the stop goes on) only once the operating system confirmed
    that rclone and its children ended; otherwise C10 keeps it and running.json until it exits."""
    budget = ws.Repo2Budget(10, cancelled="services_stop")
    ws._end(StuckTree(), budget)  # type: ignore[arg-type]
    assert budget.unconfirmed
    install, lock, owner, _ = blocked
    state = install.layout.state
    for unconfirmed, released in ((True, False), (False, True)):
        heavy = start_c10(install, lock, owner)
        result = result_for(owner)
        stopped = ws.Repo2Budget(10, cancelled="services_stop", unconfirmed=unconfirmed)

        def work(cancel: Any, budget: ws.Repo2Budget = stopped) -> ws.Repo2Budget:
            return budget

        ws.network_phase(state, lock, heavy, owner, result, work, list, ws.Hooks())
        assert result.interrupted_by == "services_stop"
        assert (not heavy.held) is released
        assert (tasklock.running_task(state) is None) is released
        heavy.release()


def test_an_interrupted_result_is_never_given_back_even_with_every_check_ok() -> None:
    result = result_for("manual-1")
    result.checks["final"] = {"ok": True, "problems": []}
    assert result.may_give_back
    result.interrupted_by = "services_stop"
    assert not result.may_give_back


def test_a_state_changed_while_the_lock_was_free_fails_and_leaves_everything(blocked: Any) -> None:  # noqa: F811
    install, lock, owner, _ = blocked
    state = install.layout.state
    heavy = start_c10(install, lock, owner)
    result = result_for(owner)
    ws.network_phase(state, lock, heavy, owner, result, lambda cancel: None,
                     lambda: ["the maintenance window is no longer the open window"], ws.Hooks())  # fmt: skip
    assert result.checks["final"]["problems"] == ["the maintenance window is no longer the open window"]
    assert not result.passed
    assert not result.may_give_back
    heavy.release()


def test_without_the_lock_back_in_time_nothing_is_accepted_or_touched(blocked: Any) -> None:  # noqa: F811
    install, lock, owner, _ = blocked
    state = install.layout.state
    heavy = start_c10(install, lock, owner)
    holder: dict[str, OperationLock] = {}

    def take_it() -> None:
        holder["lock"] = OperationLock(state, "services_stop").acquire(timeout=0)

    result = result_for(owner)
    revalidated: list[bool] = []

    def revalidate() -> list[str]:
        revalidated.append(True)
        return []

    ws.network_phase(state, lock, heavy, owner, result, lambda cancel: None, revalidate,
                     ws.Hooks(before_reacquire=take_it), reacquire_seconds=0.5)  # fmt: skip
    holder["lock"].release()
    assert result.lock_lost
    assert not lock.held
    assert revalidated == []
    assert not result.passed
    assert not result.may_give_back
    assert "operations.lock was not recovered" in result.checks["final"]["problems"][0]
    heavy.release()


def test_a_request_arriving_while_c10_takes_the_lock_back_is_not_missed(blocked: Any) -> None:  # noqa: F811
    install, lock, owner, _ = blocked
    state = install.layout.state
    heavy = start_c10(install, lock, owner)
    request: dict[str, Any] = {}

    def ask_to_stop() -> None:
        with OperationLock(state, "services_stop").acquire(timeout=5) as other:
            request["it"] = tasklock._write_request(state, other, "services_stop", "services stop")

    result = result_for(owner)
    ws.network_phase(state, lock, heavy, owner, result, lambda cancel: None, list,
                     ws.Hooks(before_reacquire=ask_to_stop))  # fmt: skip
    assert result.interrupted_by == "services_stop"
    assert not result.passed
    assert not result.may_give_back
    request["it"].abandon()
    heavy.release()


def test_the_final_phase_checks_the_same_token_and_everything_else_again(
    blocked: Any,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The same token is the C9-B owner again, but proves nothing about the interval: every check runs."""
    install, lock, owner, _ = blocked
    state = install.layout.state
    token = lock.token
    snapshot = ws.Snapshot("shut down", "0/3000028", "1")
    monkeypatch.setattr(ws.Snapshot, "read", classmethod(lambda cls, target: snapshot))
    target = ws.Target(pg_bin=tmp_path, data=tmp_path / "data", port=1, repo1=tmp_path, diagnostics=tmp_path,
                       stop=lambda: None, running=lambda: False)  # fmt: skip
    (tmp_path / "data").mkdir()
    lock.release()
    lock.acquire(timeout=5)
    assert lock.token == token
    wal_phase.write(state, owner, "final", lock.token)
    assert ws.revalidation(install, lock, owner, target, snapshot) == []
    # Another lock object (another token) is not the owner of the block, whatever the window says.
    other = OperationLock(state, "other")
    lock.release()
    other.acquire(timeout=5)
    try:
        problems = ws.revalidation(install, other, owner, target, snapshot)
    finally:
        other.release()
        lock.acquire(timeout=5)
    assert "the C9-B block is no longer" in " ".join(problems)
    assert "the phase record is not this C10's" in problems
    # The lock held by this object but its holder record says another token: not exclusive, not accepted.
    holder = json.loads(lock.holder_path.read_text("utf-8"))
    lock.holder_path.write_text(json.dumps({**holder, "token": "0" * 16}), "utf-8")
    assert "the operations lock is not held by this C10" in ws.revalidation(install, lock, owner, target, snapshot)
    lock.holder_path.write_text(json.dumps(holder), "utf-8")
    # PostgreSQL started meanwhile, by anybody: the service, its pid file or its control file says so.
    (tmp_path / "data" / "postmaster.pid").write_text("1", "utf-8")
    running = ws.Target(**{**target.__dict__, "running": lambda: True})
    problems = ws.revalidation(install, lock, owner, running, ws.Snapshot("shut down", "0/2000028", "1"))
    assert "PostgreSQL is running: it was started while C10 verified repo2" in problems
    pid_file = "postmaster.pid exists: PostgreSQL was started while C10 verified repo2, or it did not stop cleanly"
    assert pid_file in problems
    assert any(p.startswith("the control file changed") for p in problems)


@pytest.mark.skipif(sys.platform != "win32", reason="the Job Object is Windows'; elsewhere a process group")
def test_on_windows_the_job_object_kills_the_whole_tree_also_when_c10_dies(tmp_path: Path) -> None:
    import subprocess

    parent = tmp_path / "c10_stand_in.py"
    parent.write_text(
        "import sys, time\n"
        "from districom_ops import proctree\n"
        "out = open(sys.argv[2], 'wb')\n"
        "tree = proctree.Tree([sys.executable, sys.argv[1]], {**__import__('os').environ}, out, out)\n"
        "time.sleep(600)\n",
        "utf-8",
    )
    remote = stand_in(tmp_path, 600)  # writes the stand-in script
    script = tmp_path / "rclone_stand_in.py"
    env = {**__import__("os").environ, "C10_STAND_IN": str(tmp_path), "C10_MODE": "hang"}
    c10 = subprocess.Popen([sys.executable, str(parent), str(script), str(tmp_path / "out.txt")], env=env)  # noqa: S603
    deadline = time.monotonic() + 60
    while not (tmp_path / "pids").exists() and time.monotonic() < deadline:
        time.sleep(0.2)
    tree = pids(tmp_path)
    assert all(alive(p) for p in tree)
    c10.kill()  # TerminateProcess: no finally, no clean up; the system closes the job handle
    c10.wait(30)
    deadline = time.monotonic() + 30
    while any(alive(p) for p in tree) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not any(alive(p) for p in tree), "rclone or its child outlived C10"
    assert remote.budget.seconds == 600  # only its script was used
