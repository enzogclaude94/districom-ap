"""W2-C10 acceptance: the verification of the WAL at shutdown with the real PostgreSQL 17.6 service, the real
repo1 on the virtual backup disk and an encrypted repo2 (a local folder: the real bucket stays PENDIENTE).

Runs after ``test_c6_backups.py`` in the job «Windows backups (W2-C6)» (D4), with the same installation, and
reports its criteria separately (``w2c10-results``). Every C10 run is inside a maintenance window and a C9-B
block of its own operation; afterwards PostgreSQL is started again, the block reverted and the window closed.
Windows is never shut down. Timelines (C10-6, C10-7) and the immediate shutdown use a disposable cluster with
its own repositories, under ``DISTRICOM_C10_LAB``. Faults are injected only at the hooks of ``wal_shutdown``.
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from districom_backup import pgtools
from districom_backup.base_backup import list_backups, take_base_backup
from districom_backup.offsite import REMOTE_NAME, CryptRemote
from districom_backup.repo import init_repo
from districom_backup.restore import RestoreStatus, archive_command, restore

from backups_tests import lab_processes
from backups_tests.conftest import metrics
from backups_tests.test_c6_backups import app_sql, start, wait_result
from districom_ops import (
    backup_tasks,
    database,
    ntfs,
    permissions,
    pg_leftovers,
    pg_maintenance,
    safety,
    services,
    tasklock,
    wal_phase,
    winservice,
    write_block,
)
from districom_ops import wal_shutdown as ws
from districom_ops.maintenance import open_stopping_tasks
from districom_ops.oplock import LockBusy, OperationLock
from districom_ops.oplog import Event, Kind, OperationsLog
from services_tests.test_c2_services import CONFIG, CTX, ROOT, cli, powershell, superuser_sql, wait_until
from tests.test_c10_repo2_limits import STAND_IN, alive, pids, stand_in

STATE = ROOT / "state"
LAB = Path(os.environ.get("DISTRICOM_C10_LAB", r"C:\c10-lab"))
LAB_KEY = "c10-lab-key-only-for-this-disposable-remote"

pytestmark = pytest.mark.timeout(1800)


# --- helpers -----------------------------------------------------------------------------------------------------


def install() -> Any:
    return CTX.install()


def settings() -> backup_tasks.TaskSettings:
    return backup_tasks.TaskSettings.read(ROOT / "config" / "tasks.json")


def remote() -> CryptRemote:
    s = settings()
    assert s.offsite_remote
    assert s.rclone
    return CryptRemote(s.offsite_remote, (ROOT / "config" / "offsite.secret").read_text("utf-8").strip(), str(s.rclone))


def summary(result: ws.Result) -> dict[str, Any]:
    after = result.checks.get("wal_after_cut", {})
    return {
        "verdict": result.verdict,
        "failed": sorted(n for n, c in result.checks.items() if not c.get("ok")),
        "records_after_cut": sorted({f"{r['rmgr']}/{r['type']}" for r in after.get("records", [])}),
        "problems": result.problems()[:6],
    }


def incompatible(result: ws.Result) -> set[tuple[str, str]]:
    seen = result.checks["wal_after_cut"].get("by_category", {}).get("incompatible", [])
    return {(r["rmgr"], r["type"]) for r in seen}


def heap_inserts(found: set[tuple[str, str]]) -> set[str]:
    return {kind for rmgr, kind in found if rmgr == "Heap" and kind.startswith("INSERT")}


def allows_connections() -> bool:
    name = install().database[2]
    return superuser_sql(f"SELECT datallowconn FROM pg_database WHERE datname = '{name}';") == "t"


def journal_state() -> str:
    return write_block.read_journal(STATE).state.value


def operation_steps(owner: str) -> list[str]:
    entries = [json.loads(line) for line in (STATE / "operations.jsonl").read_text("utf-8").splitlines() if line]
    return [e["step"] for e in entries if e.get("operation") == owner and e.get("event") == "step"]


@contextmanager
def blocked(reason: str, *, block: bool = True) -> Iterator[tuple[Any, OperationLock, str]]:
    """What the trial command does, with the run left to the test: the window and the block of a new operation;
    afterwards PostgreSQL started again, the block reverted and the window closed as reverted."""
    inst = install()
    window = write_block._window(inst)
    owner = open_stopping_tasks(window, Kind.MANUAL, reason, 120)
    lock = OperationLock(STATE, ws.TASK).acquire(timeout=30)  # the name the trial command records
    try:
        if block:
            write_block.block(inst, lock, owner, wait_seconds=30)
        yield inst, lock, owner
    finally:
        try:
            ws.restore_autovacuum(inst, database.ready(inst))  # what the trial does before its start
            services.start_chain(inst, until=services.PG)
            if block:
                write_block.revert(inst, lock, owner)
        finally:
            window.close(owner, Event.REVERTED, lock=lock)
            lock.release()


def run(reason: str, hooks: ws.Hooks | None = None) -> ws.Result:
    with blocked(reason) as (inst, lock, owner):
        return ws.run(inst, lock, owner, hooks)


def back_to_normal() -> None:
    assert journal_state() == "none"
    assert not (STATE / "maintenance.json").exists()
    assert database.ready(install())
    assert allows_connections()
    assert not tasklock.heavy_task_running(STATE)


@pytest.fixture(scope="module", autouse=True)
def prepared() -> Iterator[None]:
    """A fresh base backup (as every day), so the fixed set is the WAL since it, and a table of the superuser in
    ``postgres`` for the faults (the application database refuses every connection while blocked)."""
    if not database.ready(install()):
        cli("services", "start")
    outcome = wait_result("base_backup", start("base_backup"))
    assert outcome["status"] == "succeeded", outcome
    superuser_sql("CREATE TABLE IF NOT EXISTS c10_late (n int)")
    # The C6 tests created and dropped large tables: vacuum now, so autovacuum has less pending that could write
    # WAL between a cut and its shutdown (that is a FAIL, rightly: C10-8 isolates itself from it).
    superuser_sql("VACUUM (ANALYZE)")
    app_sql("VACUUM (ANALYZE)")
    # C10-9's table, after the VACUUM (a manual VACUUM ignores autovacuum_enabled and sets the hint bits): written
    # now and never read until its test, so its hint bits are still unset then.
    superuser_sql("DROP TABLE IF EXISTS c10_fresh")
    superuser_sql("CREATE TABLE c10_fresh (n int, filler text) WITH (autovacuum_enabled = false)")
    superuser_sql("INSERT INTO c10_fresh SELECT g, repeat('x', 100) FROM generate_series(1, 20000) g")
    yield
    if not database.ready(install()):
        cli("services", "start", check=False)


# --- C10-1, C10-8: a clean shutdown ------------------------------------------------------------------------------


@pytest.mark.criterion("C10-1")
def test_the_trial_command_passes_with_a_clean_shutdown_and_both_repositories_verified_by_content() -> None:
    output = cli("wal", "verify-shutdown", "--reason", "prueba C10-1").stdout.strip().splitlines()[-1]
    answer = json.loads(output)
    assert answer["verdict"] == "PASS", answer
    result = json.loads((Path(answer["diagnostics"]) / "result.json").read_text("utf-8"))
    assert result["evidence_complete"] is True
    checks = result["checks"]
    assert all(checks[n]["ok"] for n in ("cut", "repo1", "shutdown", "wal_after_cut", "controldata", "repo2"))
    assert checks["repo1"]["set"] >= 1, checks["repo1"]
    assert checks["repo1"]["compared_with_server"] >= 1, checks["repo1"]
    assert checks["repo2"]["pushed"] is True
    assert checks["repo2"]["downloaded_and_compared"] == checks["repo2"]["set"] == checks["repo1"]["set"]
    assert {(r["rmgr"], r["type"]) for r in checks["wal_after_cut"]["records"]} <= ws.ALLOWED
    assert checks["controldata"]["state"] == "shut down"
    assert write_block.evidence_problems(result["evidence"]) == []
    back_to_normal()
    metrics["C10-1 prueba completa (comando)"] = {
        "corte": result["cut"]["cut_lsn"], "segmento": result["cut"]["cut_segment"],
        "conjunto fijo": result["cut"]["fixed_set"], "registros después del corte": checks["wal_after_cut"]["records"],
        "repo1": {k: checks["repo1"][k] for k in ("set", "compared_with_server", "older_continuity")},
        "repo2": {k: checks["repo2"][k] for k in ("pushed", "downloaded_and_compared", "continuity_checked")},
    }  # fmt: skip


@pytest.mark.criterion("C10-1")
def test_the_evidence_of_a_pass_is_the_one_c9b_verifies_against_the_stopped_cluster() -> None:
    with blocked("prueba C10-1 evidencia") as (inst, lock, owner):
        result = ws.run(inst, lock, owner)
        assert result.passed, summary(result)
        assert not database.ready(inst), "C10 leaves PostgreSQL stopped"
        assert write_block.verify_evidence(inst, result.evidence) == []
        repos = {c["repo"] for c in result.evidence["copies"]} if result.evidence else set()
        assert repos == {"repo1", "repo2"}
        assert {"wal_shutdown_started", "wal_shutdown_finished"} <= set(operation_steps(owner))
    back_to_normal()
    metrics["C10-1 evidencia verificada por C9-B"] = {k: v for k, v in (result.evidence or {}).items() if k != "copies"}


@pytest.mark.criterion("C10-8")
def test_the_allowed_list_is_exactly_what_postgresql_17_6_writes_after_the_cut_and_at_shutdown() -> None:
    assert superuser_sql("SHOW server_version").startswith("17.6"), superuser_sql("SHOW server_version")
    # 25 s after the cut: the background writer logs its snapshot (every 15 s after WAL activity), and then the
    # shutdown switches segment (archiving on, WAL since the cut) before its checkpoint.
    # In the first CI run of C10 an autovacuum worker vacuumed between the cut and the shutdown (Heap2/PRUNE_*,
    # Btree/VACUUM, XLOG/FPI_FOR_HINT...) and C10 failed, as it must (D3). The list is not widened: C10 itself
    # suspends autovacuum before the cut (pg_maintenance, Enzo 2026-11-30), so the baseline is PostgreSQL's own.
    result = run("prueba C10-8", ws.Hooks(after_cut=lambda: time.sleep(25)))
    assert result.passed, summary(result)
    assert result.checks["autovacuum"] == {"ok": True, "problems": [], "suspended": True, "file_removed": True}
    assert superuser_sql("SHOW autovacuum") == "on"
    seen = {(r["rmgr"], r["type"]) for r in result.checks["wal_after_cut"]["records"]}
    assert seen == ws.ALLOWED, seen
    categories = result.checks["wal_after_cut"]["by_category"]
    assert [r["type"] for r in categories["shutdown"]][-2:] == ["SWITCH", "CHECKPOINT_SHUTDOWN"]
    assert [r["type"] for r in categories["control"]] == ["RUNNING_XACTS"] * len(categories["control"])
    back_to_normal()
    metrics["C10-8 registros observados en PostgreSQL 17.6"] = {k: [f"{r['rmgr']}/{r['type']}" for r in v]
                                                               for k, v in categories.items()}  # fmt: skip


# --- C10-2, C10-3, C10-9: WAL after the cut -----------------------------------------------------------------------


@pytest.mark.criterion("C10-2")
def test_a_superuser_write_after_the_cut_fails_and_is_named() -> None:
    result = run("prueba C10-2", ws.Hooks(after_cut=lambda: superuser_sql("INSERT INTO c10_late VALUES (2)")))
    assert result.verdict == "FAIL"
    # The first insert into an empty page is INSERT+INIT in PostgreSQL 17.
    assert heap_inserts(incompatible(result)), summary(result)
    assert ("Transaction", "COMMIT") in incompatible(result)
    assert any("Heap/INSERT" in p for p in result.checks["wal_after_cut"]["problems"])
    assert result.evidence is None
    assert (Path(result.diagnostics) / "wal-after-cut").is_dir(), "the WAL after the cut is kept to diagnose"
    back_to_normal()
    metrics["C10-2 escritura después del corte"] = summary(result)


@pytest.mark.criterion("C10-3")
def test_a_transaction_opened_before_the_cut_and_committed_after_it_fails() -> None:
    inst = install()
    late = subprocess.Popen(
        [str(inst.pg_bin("psql")), "-X", "-q", "-h", "127.0.0.1", "-p", str(inst.database[3]), "-U", "postgres",
         "-d", "postgres"],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True,
        env={**os.environ, "PGPASSWORD": database.superuser_password(inst), "PGAPPNAME": "c10_late"},
    )  # fmt: skip
    assert late.stdin is not None
    try:
        late.stdin.write("BEGIN;\nINSERT INTO c10_late VALUES (3);\n")
        late.stdin.flush()
        xid_sql = (
            "SELECT backend_xid FROM pg_stat_activity WHERE application_name = 'c10_late' AND backend_xid IS NOT NULL"
        )
        wait_until(lambda: superuser_sql(xid_sql) != "", 60, "the late transaction did not start")
        xid = int(superuser_sql(xid_sql))

        def commit() -> None:
            assert late.stdin is not None
            late.stdin.write("COMMIT;\n")
            late.stdin.close()
            late.wait(timeout=60)

        result = run("prueba C10-3", ws.Hooks(after_cut=commit))
    finally:
        if late.poll() is None:
            late.kill()
    assert result.verdict == "FAIL"
    found = incompatible(result)
    assert ("Transaction", "COMMIT") in found, summary(result)
    assert not heap_inserts(found), "the insert was before the cut"
    commits = [r for r in result.checks["wal_after_cut"]["by_category"]["incompatible"] if r["type"] == "COMMIT"]
    assert commits[0]["tx"] == xid
    assert superuser_sql("SELECT count(*) FROM c10_late WHERE n = 3") == "1"
    back_to_normal()
    metrics["C10-3 COMMIT tardío"] = {**summary(result), "xid": xid}


@pytest.mark.criterion("C10-9")
def test_a_read_after_the_cut_writes_fpi_for_hint_and_fails() -> None:
    result = run("prueba C10-9", ws.Hooks(after_cut=lambda: superuser_sql("SELECT count(*) FROM c10_fresh")))
    assert result.verdict == "FAIL", summary(result)
    found = incompatible(result)
    assert ("XLOG", "FPI_FOR_HINT") in found, summary(result)  # a read: hint bits, with data checksums
    assert not heap_inserts(found), "a read changed no data"
    assert ("Transaction", "COMMIT") not in found, "a read changed no data"
    back_to_normal()
    metrics["C10-9 lectura después del corte"] = summary(result)


# --- C10-4: not a clean shutdown -------------------------------------------------------------------------------


EVIDENCE = Path(os.environ.get("DISTRICOM_C6_RESULTS", "test-results")) / "c10-kill-evidence.jsonl"
PROCESSES = (
    "ConvertTo-Json -Compress -InputObject @(Get-CimInstance Win32_Process"
    " -Filter \"Name='postgres.exe' OR Name='pg_ctl.exe'\" | ForEach-Object {"
    " [ordered]@{pid=$_.ProcessId; parent=$_.ParentProcessId; name=$_.Name;"
    " created=$_.CreationDate.ToUniversalTime().ToString('o')} })"
)


def postgres_processes() -> list[dict[str, Any]]:
    found = json.loads(powershell(PROCESSES) or "[]")
    return found if isinstance(found, list) else [found]


def service_record() -> dict[str, str]:
    """What the Service Control Manager says of PostgreSQL's service: state, PID and both exit codes."""
    out = subprocess.run(["sc.exe", "queryex", database.PG_SERVICE],  # noqa: S607
                         capture_output=True, text=True, check=False).stdout  # fmt: skip
    keys = ("STATE", "WIN32_EXIT_CODE", "SERVICE_EXIT_CODE", "PID")
    return {k: line.split(":", 1)[1].strip() for line in out.splitlines() for k in keys if line.strip().startswith(k)}


def kill_evidence(event: str, **detail: Any) -> None:
    """Diagnostics of the C10-4 incident (Enzo, 2026-12-05): observation only, the kill is the original one."""
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    record = {"at": datetime.now(UTC).isoformat(timespec="milliseconds"), "event": event, **detail}
    with EVIDENCE.open("a", encoding="utf-8") as out:
        out.write(json.dumps(record) + "\n")


KILLED_IN_THIS_TEST: list[int] = []
LAB_FAULTS: list[str] = []  # what made a cut of the laboratory not the cut it must be: the test fails with it
SAMPLING = threading.Event()


def sample_until_the_test_ends() -> None:
    """Through the recovery that follows a kill: every change of processes or service state, once a second."""
    last: Any = None
    while SAMPLING.is_set():
        now = (postgres_processes(), service_record())
        if now != last:
            kill_evidence("sample", processes=now[0], service=now[1])
            last = now
        time.sleep(1)


@pytest.fixture(autouse=True)
def after_a_kill(request: pytest.FixtureRequest) -> Iterator[None]:
    """After a test that killed PostgreSQL, what was left: the processes and the service, passed or failed. A fault
    of the cut fails the test here: a stop hook's exception is a FAIL verdict to C10, which C10-4 expects."""
    KILLED_IN_THIS_TEST.clear()
    LAB_FAULTS.clear()
    yield
    SAMPLING.clear()
    if KILLED_IN_THIS_TEST:
        kill_evidence("after_test", test=request.node.name, killed=list(KILLED_IN_THIS_TEST),
                      service=service_record(), processes=postgres_processes(), faults=list(LAB_FAULTS))  # fmt: skip
    if LAB_FAULTS:
        pytest.fail("the cut of the laboratory was not atomic (evidence in c10-kill-evidence.jsonl): "
                    + "; ".join(LAB_FAULTS))  # fmt: skip


def lab_fault(text: str, **evidence: Any) -> None:
    LAB_FAULTS.append(text)
    kill_evidence("lab_fault", fault=text, **evidence)


def instant(created: str) -> datetime:
    """CIM's ``CreationDate`` as written by ``PROCESSES`` (seven decimals and a Z)."""
    head, _, rest = created.rstrip("Z").partition(".")
    return datetime.fromisoformat(f"{head}.{(rest + '000000')[:6]}").replace(tzinfo=UTC)


def kill_postgresql() -> None:
    """The cut of C10-4 and C10-12 (L1, Enzo 2026-12-08): the postmaster is suspended, then ``taskkill /T``.

    Frozen, it can neither create a child nor resume one it created (on Windows a child is created suspended and
    resumed after its parameters are written), so the tree taskkill reads is the whole instance: no child is born
    between the read and the kill, which is the race of the incident. Then nothing of the instance may be left
    when the service reports STOPPED; if something is, the test fails with the evidence (``LAB_FAULTS``). Only
    after recording that, the leftovers are ended so the next tests start from a clean machine: never instead of
    failing. If the postmaster outlives taskkill it is resumed (the server back as it was) and the test fails."""
    lines = (install().pg_data / "postmaster.pid").read_text("utf-8").splitlines()
    pid = int(lines[0])
    KILLED_IN_THIS_TEST.append(pid)
    before = postgres_processes()
    pid_file = {"pid": lines[0], "start": lines[2:3], "port": lines[3:4]}
    postmaster = [p for p in before if p["pid"] == pid]
    kill_evidence("before_kill", pid_file=pid_file, postmaster=postmaster, processes=before, service=service_record())
    if not postmaster:
        lab_fault(f"postmaster.pid names {pid}, which is not a running postgres.exe")
        raise RuntimeError(f"no postmaster {pid} to cut")
    born = instant(postmaster[0]["created"])
    lab_processes.enable_debug_privilege()
    handle = lab_processes.open_process(pid)
    try:
        status = lab_processes.suspend(handle)
        suspended_at = datetime.now(UTC)
        kill_evidence("suspended", ntstatus=status, processes=postgres_processes())
        if status != 0:
            lab_fault(f"NtSuspendProcess of the postmaster {pid} returned 0x{status & 0xFFFFFFFF:08X}")
        command = ["taskkill.exe", "/T", "/F", "/PID", str(pid)]
        killed = subprocess.run(command, capture_output=True, text=True, check=False)
        out, err = killed.stdout.strip(), killed.stderr.strip()
        kill_evidence("taskkill", returncode=killed.returncode, stdout=out, stderr=err, processes=postgres_processes())
        if not lab_processes.ended(handle, 30):
            resumed = lab_processes.resume(handle)  # the environment back to a running server; the test fails
            lab_fault(f"the postmaster {pid} outlived taskkill (rc {killed.returncode}); resumed: 0x{resumed:08X}")
            raise RuntimeError(f"the postmaster {pid} outlived taskkill")
    finally:
        lab_processes.close(handle)
    wait_until(lambda: not database.ready(install()), 60, "PostgreSQL still answers after being killed")
    # The service notices that its server died and stops: only then can it be started again.
    winservice.wait_for(database.PG_SERVICE, {winservice.State.STOPPED}, 120)
    after = postgres_processes()
    # What is left of this instance: a child of the killed postmaster (its number, created after it).
    survivors = [p for p in after if p["parent"] == pid and instant(p["created"]) >= born]
    kill_evidence("service_stopped", service=service_record(), processes=after, survivors=survivors)
    late = [p for p in survivors if instant(p["created"]) >= suspended_at]
    if late:
        lab_fault("a child was created after the postmaster was suspended", late=late)
    if survivors:
        lab_fault("processes of the killed instance outlived the cut", survivors=survivors)
        for p in survivors:  # recorded above and failing: ended only so the next tests do not inherit them
            subprocess.run(["taskkill.exe", "/F", "/PID", str(p["pid"])], capture_output=True, check=False)  # noqa: S607
        wait_until(lambda: not any(alive(p["pid"]) for p in survivors), 60, "a survivor could not be ended")
        kill_evidence("lab_cleanup", ended=[p["pid"] for p in survivors], processes=postgres_processes())
    if not SAMPLING.is_set():
        SAMPLING.set()
        threading.Thread(target=sample_until_the_test_ends, daemon=True).start()


@pytest.mark.criterion("C10-4")
def test_a_killed_server_fails() -> None:
    result = run("prueba C10-4 proceso cortado", ws.Hooks(stop=kill_postgresql))
    assert result.verdict == "FAIL"
    assert not result.checks["controldata"]["ok"], summary(result)
    assert result.checks["controldata"]["state"] != "shut down"
    assert not result.checks["wal_after_cut"]["ok"]
    back_to_normal()  # PostgreSQL recovered from the crash when it was started again
    metrics["C10-4 proceso cortado"] = summary(result)


# --- C10-5, C10-6: the repositories ----------------------------------------------------------------------------


def first_needed() -> str:
    """The first segment of the next fixed set: the start of the newest base backup."""
    return list_backups(install().repo1)[-1].start_wal


@pytest.mark.criterion("C10-5")
def test_a_truncated_cut_segment_in_repo1_fails_and_is_not_sent_to_repo2() -> None:
    kept: dict[str, bytes] = {}

    def truncate() -> None:
        wal = install().repo1 / "wal"
        newest = max(p for p in wal.iterdir() if len(p.name) == 24)
        kept[newest.name] = newest.read_bytes()
        newest.write_bytes(kept[newest.name][:4096])

    try:
        result = run("prueba C10-5 repo1 truncado", ws.Hooks(after_archive=truncate))
    finally:
        for name, data in kept.items():
            (install().repo1 / "wal" / name).write_bytes(data)
    (name,) = kept
    assert name == result.cut["cut_segment"]
    problems = result.checks["repo1"]["problems"]
    assert f"{name} truncated in repo1 (4096 bytes)" in problems, problems
    assert f"{name} in repo1 differs from the server's" in problems
    assert result.checks["repo2"]["pushed"] is False  # a copy that does not verify is never sent
    assert any("never sent" in p for p in result.checks["repo2"]["problems"])
    back_to_normal()
    metrics["C10-5 repo1 truncado"] = summary(result)


@pytest.mark.criterion("C10-5")
def test_a_missing_segment_in_repo1_fails_and_is_named() -> None:
    name = first_needed()
    path = install().repo1 / "wal" / name
    moved = LAB / "moved" / name
    moved.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(path, moved)
    try:
        result = run("prueba C10-5 repo1 faltante")
    finally:
        shutil.move(moved, path)
    assert f"{name} missing from repo1" in result.checks["repo1"]["problems"], summary(result)
    assert result.verdict == "FAIL"
    back_to_normal()
    metrics["C10-5 repo1 faltante"] = summary(result)


@pytest.mark.criterion("C10-5")
def test_a_different_or_missing_segment_in_repo2_fails_with_repo1_still_verified() -> None:
    crypt = remote()
    altered = LAB / "altered.bin"
    altered.parent.mkdir(parents=True, exist_ok=True)
    altered.write_bytes(b"\x00" * (16 * 1024 * 1024))
    names: dict[str, str] = {}

    def remember_cut() -> None:  # right after the archiver copied it, the cut segment is repo1's newest
        names["different"] = max(p.name for p in (install().repo1 / "wal").iterdir() if len(p.name) == 24)

    def overwrite_cut() -> None:
        assert crypt.run("copyto", str(altered), f"{REMOTE_NAME}:wal/{names['different']}").returncode == 0

    def delete_first() -> None:
        names["missing"] = first_needed()
        assert crypt.run("deletefile", f"{REMOTE_NAME}:wal/{names['missing']}").returncode == 0

    def put_back(key: str) -> None:
        name = names.get(key)
        if name:
            source = install().repo1 / "wal" / name
            assert crypt.run("copyto", str(source), f"{REMOTE_NAME}:wal/{name}").returncode == 0

    try:
        different = run("prueba C10-5 repo2 distinto", ws.Hooks(after_archive=remember_cut, after_push=overwrite_cut))
    finally:
        put_back("different")
    try:
        missing = run("prueba C10-5 repo2 faltante", ws.Hooks(after_push=delete_first))
    finally:
        put_back("missing")
    assert different.checks["repo1"]["ok"], "the results of each repository apart"
    assert missing.checks["repo1"]["ok"]
    assert names["different"] == different.cut["cut_segment"]
    assert f"{names['different']} in repo2 differs from the reference" in different.checks["repo2"]["problems"]
    assert (Path(different.diagnostics) / "repo2" / names["different"]).is_file(), "the mismatch is kept"
    assert f"{names['missing']} missing from repo2" in missing.checks["repo2"]["problems"], summary(missing)
    assert different.verdict == missing.verdict == "FAIL"
    back_to_normal()
    metrics["C10-5 repo2 distinto y faltante"] = {"distinto": summary(different), "faltante": summary(missing)}


@pytest.mark.criterion("C10-5")
def test_an_unreachable_repo2_fails_with_its_reason_and_c10_decides_nothing_more() -> None:
    config = ROOT / "config" / "tasks.json"
    original = config.read_text("utf-8")
    data = json.loads(original)
    data["offsite_remote"] = ":sftp,host=127.0.0.1,port=9,user=nobody:repo2"
    config.write_text(json.dumps(data), "utf-8")
    try:
        result = run("prueba C10-5 sin repo2")
    finally:
        config.write_text(original, "utf-8")
    assert result.checks["repo1"]["ok"], summary(result)
    assert not result.checks["repo2"]["ok"]
    assert any("push to repo2 failed" in p for p in result.checks["repo2"]["problems"])
    assert result.verdict == "FAIL"
    assert result.evidence is None  # D2: incomplete evidence, no degraded mode
    back_to_normal()
    metrics["C10-5 repo2 inalcanzable (D2)"] = summary(result)


@pytest.mark.criterion("C10-5")
def test_a_hung_repo2_ends_at_its_time_limit_without_the_operations_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of PR #98: repo2 hangs (a stand-in for rclone that never answers). Since the design approved on
    2026-11-30 C10 verifies repo2 with backup.lock only; the transfer is killed at its time limit with every
    process it started, the final phase gets the lock back and C10 fails with that reason (D2)."""
    real = ws.target_for
    limit = 25

    def hung(install_: Any, diagnostics: Path) -> ws.Target:
        return replace(real(install_, diagnostics), remote=stand_in(tmp_path, limit), repo2_seconds=limit)

    monkeypatch.setattr(ws, "target_for", hung)
    seen: dict[str, Any] = {}

    def look() -> None:
        wait_until(lambda: (tmp_path / "pids").exists(), 900, "repo2 never started")
        seen["phase"] = wal_phase.network_phase(STATE)
        seen["lock_free"] = lock_free()

    thread = threading.Thread(target=look, daemon=True)
    thread.start()
    result = run("prueba C10-5 repo2 colgado")
    thread.join(60)
    assert seen["phase"] is not None, seen
    assert seen["phase"]["phase"] == "repo2", seen
    assert seen["lock_free"], "operations.lock was held during repo2"
    for name in ("cut", "repo1", "shutdown", "wal_after_cut", "controldata", "autovacuum", "final"):
        assert result.checks[name]["ok"], summary(result)
    problems = result.checks["repo2"]["problems"]
    assert any(f"repo2's time limit of {limit} s was reached" in p for p in problems), problems
    assert not any("missing from repo2" in p for p in problems), problems
    assert result.verdict == "FAIL"
    assert result.evidence is None
    assert not any(alive(p) for p in pids(tmp_path)), "the hung transfer outlived C10"
    back_to_normal()
    metrics["C10-5 repo2 colgado"] = summary(result)


@pytest.mark.criterion("C10-6")
def test_a_gap_since_the_oldest_base_backup_fails_and_is_named() -> None:
    backups = list_backups(install().repo1)
    assert len({b.start_wal for b in backups}) >= 2, [b.label for b in backups]
    name = backups[0].start_wal
    path = install().repo1 / "wal" / name
    moved = LAB / "moved" / name
    moved.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(path, moved)
    try:
        result = run("prueba C10-6 hueco")
    finally:
        shutil.move(moved, path)
    expected = f"{name} missing from repo1 (gap since the oldest base backup)"
    assert expected in result.checks["repo1"]["problems"], summary(result)
    back_to_normal()
    metrics["C10-6 hueco en repo1"] = summary(result)


# --- C10-6, C10-7, C10-4: a disposable cluster with two timelines -------------------------------------------------


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class Lab:
    def __init__(self, root: Path) -> None:
        self.root = root
        # initdb and pg_ctl, run by an administrator, drop to a restricted token (Administrators deny-only); the
        # installed runtime is readable only by its services (C3), so they could not load their DLLs from it. The
        # lab uses its own copy of the same PostgreSQL 17.6.
        home = install().artifact("postgresql").home(install().runtime)
        pg = LAB / "pg"
        if not pg.is_dir():
            shutil.copytree(home, pg)
        self.bin = pg / install().pg_bin("pg_ctl").parent.relative_to(home)
        self.repo = init_repo(root / "repo1")
        (root / "remote").mkdir()
        rclone = settings().rclone
        assert rclone is not None
        self.remote = CryptRemote(str(root / "remote"), LAB_KEY, str(rclone))
        self.instance = pgtools.Instance(root / "primary", free_port(), self.bin)

    def sql(self, text: str) -> str:
        psql = str(self.bin / "psql.exe")
        port = str(self.instance.port)
        return pgtools.run([psql, "-X", "-A", "-t", "-q", "-h", "127.0.0.1", "-p", port, "-U", "postgres", "-d",
                            "postgres", "-c", text]).strip()  # fmt: skip

    def target(self, name: str) -> ws.Target:
        return ws.Target(pg_bin=self.bin, data=self.instance.data_dir, port=self.instance.port, repo1=self.repo,
                         diagnostics=self.root / "diag" / name, stop=lambda: self.instance.stop("fast"),
                         remote=self.remote)  # fmt: skip


@pytest.fixture(scope="module")
def lab() -> Iterator[Lab]:
    """Timeline 1 with a base backup, a restore point and WAL lost after it; the restore to that point promoted
    as the new primary (timeline 2, ``00000002.history``), archiving into the same repository; a base backup on
    timeline 2. Fictitious data only."""
    shutil.rmtree(LAB / "timelines", ignore_errors=True)
    lab = Lab(LAB / "timelines")
    primary = lab.instance
    primary.initdb(extra=["--data-checksums"])
    primary.append_conf({"wal_level": "'replica'", "archive_mode": "'on'",
                         "archive_command": pgtools.conf_quote(archive_command(lab.repo))})  # fmt: skip
    primary.start()
    lab.sql("CREATE TABLE t (n int, note text)")
    lab.sql("INSERT INTO t SELECT g, md5(g::text) FROM generate_series(1, 20000) g")
    first = take_base_backup(lab.repo, port=primary.port, bin_dir=lab.bin)
    lab.sql("INSERT INTO t SELECT g, 'tl1' FROM generate_series(1, 5000) g")
    lab.sql("SELECT pg_create_restore_point('c10-lab')")
    lab.sql("INSERT INTO t SELECT g, 'lost' FROM generate_series(1, 5000) g")
    switched = lab.sql("SELECT pg_walfile_name(pg_switch_wal())")
    wait_until(lambda: (lab.repo / "wal" / switched).is_file(), 120, f"{switched} was not archived")
    primary.stop("fast")
    outcome = restore(lab.repo, first, lab.root / "timeline2", port=free_port(), target_name="c10-lab",
                      archive_into=lab.repo, bin_dir=lab.bin)  # fmt: skip
    assert outcome.status is RestoreStatus.COMPLETE, outcome.detail + "\n" + "\n".join(outcome.log_tail)
    lab.instance = outcome.instance
    lab.sql("INSERT INTO t SELECT g, 'tl2' FROM generate_series(1, 3000) g")
    lab.sql("SELECT pg_switch_wal()")
    wait_until(lambda: (lab.repo / "wal" / "00000002.history").is_file(), 60, "the history was not archived")
    take_base_backup(lab.repo, port=lab.instance.port, bin_dir=lab.bin)
    lab.sql("INSERT INTO t SELECT g, 'tl2b' FROM generate_series(1, 3000) g")
    yield lab
    if lab.instance.is_running():
        lab.instance.stop("immediate")


@pytest.mark.criterion("C10-7")
def test_a_legitimate_timeline_change_gives_no_false_fail(lab: Lab) -> None:
    result = ws.verify(lab.target("c10-7"), "manual-c10-7")
    assert result.passed, summary(result)
    assert result.cut["timeline"] == 2
    fixed = result.cut["fixed_set"]
    assert fixed["histories"] == ["00000002.history"]
    assert fixed["older_segments"] >= 1  # from the base backup of timeline 1, across the switch
    metrics["C10-7 cambio de timeline legítimo"] = {**summary(result), "conjunto fijo": fixed}


@pytest.mark.criterion("C10-6")
def test_a_missing_history_file_fails_in_repo1_and_in_repo2(lab: Lab) -> None:
    lab.instance.start()
    history = lab.repo / "wal" / "00000002.history"
    kept = history.read_bytes()
    history.unlink()
    try:
        in_repo1 = ws.verify(lab.target("c10-6-repo1"), "manual-c10-6a")
    finally:
        history.write_bytes(kept)
    assert "00000002.history missing from repo1" in in_repo1.checks["repo1"]["problems"], summary(in_repo1)
    lab.instance.start()

    def delete_history() -> None:
        assert lab.remote.run("deletefile", f"{REMOTE_NAME}:wal/00000002.history").returncode == 0

    in_repo2 = ws.verify(lab.target("c10-6-repo2"), "manual-c10-6b", ws.Hooks(after_push=delete_history))
    assert in_repo2.checks["repo1"]["ok"]
    assert "00000002.history missing from repo2" in in_repo2.checks["repo2"]["problems"], summary(in_repo2)
    metrics["C10-6 .history faltante"] = {"repo1": summary(in_repo1), "repo2": summary(in_repo2)}


@pytest.mark.criterion("C10-4")
def test_an_immediate_shutdown_fails(lab: Lab) -> None:
    lab.instance.start()
    result = ws.verify(lab.target("c10-4"), "manual-c10-4", ws.Hooks(stop=lambda: lab.instance.stop("immediate")))
    assert result.verdict == "FAIL"
    assert result.checks["controldata"]["state"] == "in production", summary(result)
    assert not result.checks["wal_after_cut"]["ok"]
    metrics["C10-4 apagado inmediato"] = summary(result)


# --- C10-10: preconditions ---------------------------------------------------------------------------------------


@pytest.mark.criterion("C10-10")
def test_c10_does_not_start_without_its_block_with_a_live_request_or_with_a_heavy_task() -> None:
    refused = []
    with blocked("prueba C10-10 sin bloqueo", block=False) as (inst, lock, owner):
        with pytest.raises(ws.WalShutdownError, match="write block of its own operation") as caught:
            ws.run(inst, lock, owner)
        refused.append(str(caught.value))
    with blocked("prueba C10-10 pedido y tarea") as (inst, lock, owner):
        request = tasklock._write_request(STATE, lock, "c10_other_operation", "prueba C10-10")
        try:
            with pytest.raises(ws.WalShutdownError, match="c10_other_operation asked") as caught:
                ws.run(inst, lock, owner)
            refused.append(str(caught.value))
        finally:
            request.clear(lock)
        task = tasklock.backup_lock(STATE)
        assert task.try_acquire()
        try:
            with pytest.raises(ws.WalShutdownError, match="heavy backup task is running") as caught:
                ws.run(inst, lock, owner)
            refused.append(str(caught.value))
        finally:
            task.release()
        assert database.ready(inst), "a refused C10 changed nothing: PostgreSQL still runs"
        assert not any(owner in p.name for p in (STATE / ws.DIAGNOSTICS).glob("*")), "a refused C10 wrote results"
        record = OperationsLog(STATE / "operations.jsonl").read().operations[owner]
        assert record.incomplete  # still the window's operation; C10 recorded no start
    back_to_normal()
    metrics["C10-10 rechazos"] = refused


# --- C10-11: three phases, operations.lock released during repo2 (design approved by Enzo on 2026-11-30) ----------


def lock_free() -> bool:
    probe = OperationLock(STATE, "c10_probe")
    try:
        probe.acquire(timeout=0)
    except LockBusy:
        return False
    probe.release()
    return True


def hung_repo2(monkeypatch: pytest.MonkeyPatch, folder: Path, limit: float) -> None:
    real = ws.target_for

    def hung(install_: Any, diagnostics: Path) -> ws.Target:
        return replace(real(install_, diagnostics), remote=stand_in(folder, limit), repo2_seconds=limit)

    monkeypatch.setattr(ws, "target_for", hung)


def left_for_the_administrator(owner: str) -> None:
    """What C10 leaves when its result may not be given back: the window and the block of ``owner``."""
    status = write_block._window(install()).status(install().ops.maintenance_max_minutes)
    assert status.window is not None, status
    assert status.window.operation_id == owner, status
    journal = write_block.read_journal(STATE)
    assert journal.state is write_block.State.BLOCKED
    assert journal.owner == owner
    if database.ready(install()):
        assert not allows_connections()
    assert "wal_shutdown_left_blocked" in operation_steps(owner)
    assert wal_phase.network_phase(STATE) is None
    assert lock_free()
    assert not tasklock.heavy_task_running(STATE)


def recover(owner: str) -> list[str]:
    """The administrator's path after an interrupted C10 (README): resume is refused while C10's window is open;
    services stop (always allowed); the window is closed as reverted; ``services start`` still refuses (the block
    stands), so the stack service is started as at boot: its supervisor starts PostgreSQL alone, records
    ``blocked`` and shows autovacuum restored; resume re-enables writes; a stop and start gives the stack back."""
    seen = []
    refused = cli("resume", "--operation", owner, "--reason", "C10 interrumpido", check=False)
    assert refused.returncode != 0, refused.stdout
    seen.append(f"resume con la ventana de C10 abierta: rechazado (rc {refused.returncode})")
    cli("services", "stop")
    cli("maintenance", "close", "--operation", owner, "--reverted")
    assert cli("services", "start", check=False).returncode == 2  # the block of the interrupted C10 stands
    winservice.start(services.STACK)
    wait_until(lambda: (services.supervisor_state(install()) or {}).get("phase") == "blocked", 300,
               "the supervisor did not record blocked")  # fmt: skip
    assert database.ready(install())
    assert not allows_connections()
    assert pg_maintenance.read_journal(STATE) is None, pg_maintenance.read_journal(STATE)
    assert superuser_sql("SHOW autovacuum") == "on"
    seen.append("Start-Service DistriComStack: bloqueado, PostgreSQL solo, autovacuum mostrado restaurado")
    cli("resume", "--operation", owner, "--reason", "C10 interrumpido, revisado por el administrador")
    cli("services", "stop")
    cli("services", "start")
    back_to_normal()
    seen.append("resume, services stop y start: normal")
    return seen


@pytest.mark.criterion("C10-11")
def test_a_services_stop_during_repo2_interrupts_c10_without_waiting_for_the_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Requirements 3, 4 and 7: services stop asks C10 to stop; C10 kills rclone's tree (Job Object), confirms it
    ended, releases backup.lock; the stop completes long before repo2's limit; C10 fails, never restarts
    PostgreSQL and leaves the block and the window for the administrator. Then resume is asked (situation 2)."""
    limit = 600
    hung_repo2(monkeypatch, tmp_path, limit)
    stop: dict[str, Any] = {}

    def stop_during_repo2() -> None:
        wait_until(lambda: (tmp_path / "pids").exists(), 900, "repo2 never started")
        stop["phase"] = wal_phase.network_phase(STATE)
        stop["lock_free"] = lock_free()
        stop["started"] = time.monotonic()
        stop["answer"] = cli("services", "stop", check=False)
        stop["seconds"] = time.monotonic() - stop["started"]

    thread = threading.Thread(target=stop_during_repo2, daemon=True)
    thread.start()
    started = time.monotonic()
    result = ws.trial(install(), "prueba C10-11 services stop en repo2", 120)
    elapsed = time.monotonic() - started
    after_stop = time.monotonic() - stop["started"]
    thread.join(120)
    assert stop["phase"] is not None, stop
    assert stop["lock_free"], stop
    assert stop["answer"].returncode == 0, stop["answer"].stderr
    assert stop["seconds"] < 60, stop["seconds"]
    assert after_stop < 120, after_stop  # C10 ended long before repo2's limit of 600 s
    assert not any(alive(p) for p in pids(tmp_path)), "rclone or its child outlived the interruption"
    assert result.verdict == "FAIL"
    assert result.evidence is None
    assert result.interrupted_by, summary(result)
    assert not result.lock_lost
    assert not result.may_give_back
    for name in ("cut", "repo1", "shutdown", "wal_after_cut", "controldata", "autovacuum"):
        assert result.checks[name]["ok"], summary(result)
    assert any("asked C10 to stop" in p for p in result.checks["final"]["problems"]), summary(result)
    assert any("stopped early" in p for p in result.checks["repo2"]["problems"]), summary(result)
    assert not database.ready(install()), "C10 restarted PostgreSQL after an interruption"
    assert (wal_phase.read(STATE) or {}).get("phase") == "interrupted"
    left_for_the_administrator(result.operation)
    steps = recover(result.operation)
    metrics["C10-11 services stop durante repo2"] = {
        **summary(result), "interrumpido por": result.interrupted_by, "services stop (s)": round(stop["seconds"], 1),
        "C10 (s)": round(elapsed),
        "C10 terminó después del pedido (s)": round(after_stop, 1), "recuperación": steps,
    }  # fmt: skip


@pytest.mark.criterion("C10-11")
def test_an_external_start_of_postgresql_during_repo2_is_refused_by_districom_and_found_by_the_final_phase(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Requirements 5, 6 and 8 (situation 7): services start --direct is refused and names C10; a start outside
    DistriCom (sc start) cannot be refused, so the final phase finds PostgreSQL running: FAIL, left blocked."""
    limit = 60
    hung_repo2(monkeypatch, tmp_path, limit)
    seen: dict[str, Any] = {}

    def start_during_repo2() -> None:
        wait_until(lambda: (tmp_path / "pids").exists(), 900, "repo2 never started")
        seen["direct"] = cli("services", "start", "--direct", "--until", services.PG, check=False)
        seen["close"] = cli("maintenance", "close", "--operation", "x", "--reverted", check=False)
        seen["running_before"] = database.ready(install())
        subprocess.run(["sc.exe", "start", database.PG_SERVICE], capture_output=True, check=False)  # noqa: S607
        wait_until(lambda: database.ready(install()), 120, "PostgreSQL did not start outside DistriCom")

    thread = threading.Thread(target=start_during_repo2, daemon=True)
    thread.start()
    result = ws.trial(install(), "prueba C10-11 arranque externo en repo2", 120)
    thread.join(180)
    assert seen["direct"].returncode != 0
    assert "verifying repo2" in seen["direct"].stdout + seen["direct"].stderr
    assert seen["close"].returncode != 0
    assert "verifying repo2" in seen["close"].stdout + seen["close"].stderr
    assert not seen["running_before"], "DistriCom started PostgreSQL during repo2"
    assert result.verdict == "FAIL"
    assert not result.may_give_back
    assert any("PostgreSQL is running" in p for p in result.checks["final"]["problems"]), summary(result)
    assert not result.interrupted_by
    assert not result.lock_lost
    left_for_the_administrator(result.operation)
    steps = recover(result.operation)
    metrics["C10-11 arranque externo durante repo2"] = {**summary(result), "recuperación": steps}


@pytest.mark.criterion("C10-11")
def test_a_c10_that_dies_during_repo2_takes_rclone_with_it_and_its_record_is_never_taken_as_live(
    tmp_path: Path,
) -> None:
    """Requirement 4 and situation 1: the trial command (a process of its own, rclone a stand-in through the
    installed tasks settings) is killed during repo2. The operating system closes its Job Object: rclone and its
    child end; backup.lock and operations.lock are free; the phase record still says repo2 but counts as dead; the
    window and the block stay for the administrator."""
    tasks_json = ROOT / "config" / "tasks.json"
    original = tasks_json.read_bytes()
    script = tmp_path / "rclone_stand_in.py"
    script.write_text(STAND_IN, encoding="utf-8")
    wrapper = tmp_path / "rclone.cmd"
    wrapper.write_text(f'@set "C10_STAND_IN={tmp_path}"\r\n@set "C10_MODE=hang"\r\n'
                       f'@"{sys.executable}" "{script}" %*\r\n', encoding="ascii")  # fmt: skip
    data = json.loads(original)
    data["rclone"] = str(wrapper)
    tasks_json.write_text(json.dumps(data), encoding="utf-8")
    c10 = None
    try:
        output = (tmp_path / "c10.out").open("wb")
        c10 = subprocess.Popen(
            [sys.executable, "-m", "districom_ops", "--config", str(CONFIG), "wal",
             "verify-shutdown", "--reason", "prueba C10-11 C10 muere en repo2"],
            stdout=output, stderr=subprocess.STDOUT, env={**os.environ, "PYTHONUTF8": "1"},
        )  # fmt: skip
        wait_until(lambda: (tmp_path / "pids").exists() or c10.poll() is not None, 900, "repo2 never started")
        assert c10.poll() is None, (tmp_path / "c10.out").read_text("utf-8", "replace")[-2000:]
        record = wal_phase.network_phase(STATE)
        assert record is not None
        owner = str(record["owner"])
        assert lock_free()
        subprocess.run(["taskkill.exe", "/F", "/PID", str(c10.pid)], capture_output=True, check=False)  # noqa: S607
        c10.wait(60)
        wait_until(lambda: not any(alive(p) for p in pids(tmp_path)), 30, "rclone outlived C10 (Job Object)")
    finally:
        tasks_json.write_bytes(original)
        if c10 is not None and c10.poll() is None:
            c10.kill()
    assert not tasklock.heavy_task_running(STATE)
    assert (wal_phase.read(STATE) or {}).get("phase") == wal_phase.NETWORK
    assert wal_phase.network_phase(STATE) is None, "a dead C10's record was taken as live"
    assert not database.ready(install()), "PostgreSQL was started after C10 died"
    assert "wal_shutdown_network_phase" in operation_steps(owner)
    status = write_block._window(install()).status(install().ops.maintenance_max_minutes)
    assert status.window is not None
    assert status.window.operation_id == owner
    assert write_block.read_journal(STATE).state is write_block.State.BLOCKED
    steps = recover(owner)
    metrics["C10-11 C10 muere durante repo2"] = {"rclone y su hijo": "terminados por el Job Object",
                                                 "recuperación": steps}  # fmt: skip


# --- C10-12: the autovacuum suspension on PostgreSQL 17.6 (design approved by Enzo on 2026-11-30) ------------------


def autovacuum_setting() -> tuple[str, str, str]:
    value, source, sourcefile = superuser_sql(pg_maintenance.SETTING_SQL).split("|")
    return value, source, sourcefile


def same_file(a: str, b: Path) -> bool:
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(str(b)))


@pytest.mark.criterion("C10-12")
def test_the_suspension_is_effective_from_its_own_file_and_restored_without_touching_auto_conf() -> None:
    auto_conf = install().pg_data / "postgresql.auto.conf"
    before_auto = auto_conf.read_bytes()
    before = autovacuum_setting()
    assert database.has_maintenance_include(install())
    assert not pg_maintenance.conf_file(STATE).exists()  # the include is inert: the value is the original
    assert before[0] == "on", before
    assert not same_file(before[2], pg_maintenance.conf_file(STATE)), before
    with blocked("prueba C10-12 suspensión") as (inst, _, owner):
        ws.suspend_autovacuum(inst, owner)
        journal = pg_maintenance.read_journal(STATE) or {}
        during = autovacuum_setting()
        assert journal["state"] == "suspended"
        assert journal["owner"] == owner
        assert journal["original"] == {"value": before[0], "source": before[1], "sourcefile": before[2]}
        assert during[0] == "off", during
        assert during[1] == "configuration file", during
        assert same_file(during[2], pg_maintenance.conf_file(STATE)), during
        # C3 (absolute include accepted on 2026-12-04): the effective lists of the folder and of its file are the
        # policy's, PostgreSQL READ and the stack READ_DELETE, protected.
        acl = [p.describe() for p in permissions.verify(services.permission_policy(inst))
               if "pg-maintenance" in p.path]  # fmt: skip
        assert acl == [], acl
        assert ntfs.read(pg_maintenance.folder(STATE)).protected
        workers = "SELECT count(*) FROM pg_stat_activity WHERE backend_type = 'autovacuum worker'"
        assert superuser_sql(workers) == "0"
        reasons = safety.start_blockers(write_block._window(inst), inst.ops.maintenance_max_minutes)
        assert any("autovacuum suspension" in r for r in reasons)
        ws.restore_autovacuum(inst, True)
        after = autovacuum_setting()
        assert after == before, after
        assert pg_maintenance.read_journal(STATE) is None
        assert not pg_maintenance.conf_file(STATE).exists()
    assert auto_conf.read_bytes() == before_auto, "postgresql.auto.conf changed"
    back_to_normal()
    metrics["C10-12 autovacuum en PostgreSQL 17.6"] = {
        "antes": list(before), "suspendido": [during[0], during[1], r"state\pg-maintenance\districom-maintenance.conf"],
        "después": list(after), "postgresql.auto.conf": "sin cambios",
    }  # fmt: skip


@pytest.mark.criterion("C10-12")
def test_an_exception_after_the_suspension_and_before_the_cut_restores_it_and_gives_everything_back() -> None:
    """Situation 3."""

    def boom() -> None:
        raise RuntimeError("fallo inyectado después de suspender autovacuum")

    with pytest.raises(RuntimeError, match="fallo inyectado"):
        ws.trial(install(), "prueba C10-12 excepción antes del corte", 120, ws.Hooks(after_suspend=boom))
    assert autovacuum_setting()[0] == "on"
    assert pg_maintenance.read_journal(STATE) is None
    back_to_normal()


@pytest.mark.criterion("C10-12")
def test_an_exception_after_the_cut_with_postgresql_running_is_restored_with_a_reload_before_writes_return() -> None:
    """Situation 4 (requirement 10): the result is already lost; the trial removes the file, reloads and shows
    autovacuum restored before it reverts the block."""

    def boom() -> None:
        raise RuntimeError("fallo inyectado después del corte")

    with pytest.raises(RuntimeError, match="fallo inyectado"):
        ws.trial(install(), "prueba C10-12 excepción después del corte", 120, ws.Hooks(after_cut=boom))
    assert autovacuum_setting()[0] == "on"
    assert pg_maintenance.read_journal(STATE) is None
    back_to_normal()


@pytest.mark.criterion("C10-12")
def test_a_maintenance_file_that_cannot_be_removed_keeps_the_system_blocked_until_it_can() -> None:
    """Situation 5: an open handle without delete sharing makes the removal fail (Windows)."""
    with blocked("prueba C10-12 archivo no borrable") as (inst, _, owner):
        ws.suspend_autovacuum(inst, owner)
        with pg_maintenance.conf_file(STATE).open("rb"):
            with pytest.raises(ws.WalShutdownError, match="could not be removed"):
                ws.restore_autovacuum(inst, True)
            assert (pg_maintenance.read_journal(STATE) or {}).get("state") == "remove_failed"
            assert autovacuum_setting()[0] == "off"
            reasons = safety.start_blockers(write_block._window(inst), inst.ops.maintenance_max_minutes)
            assert any("autovacuum suspension" in r for r in reasons)
        ws.restore_autovacuum(inst, True)
        assert autovacuum_setting()[0] == "on"
        assert pg_maintenance.read_journal(STATE) is None
    back_to_normal()


@pytest.mark.criterion("C10-12")
def test_a_restart_after_a_crash_with_the_file_present_starts_with_autovacuum_restored() -> None:
    """Requirement 9, a simulated restart: C10 left the file and PostgreSQL died. The start by DistriCom removes the
    file before PostgreSQL reads its configuration and shows the original value before the journal goes."""
    with blocked("prueba C10-12 reinicio") as (inst, _, owner):
        ws.suspend_autovacuum(inst, owner)
        kill_postgresql()
        assert pg_maintenance.conf_file(STATE).exists()
        services.start_chain(inst, until=services.PG)
        assert not pg_maintenance.conf_file(STATE).exists()
        assert autovacuum_setting()[0] == "on"
        assert pg_maintenance.read_journal(STATE) is None
    back_to_normal()


@pytest.mark.criterion("C10-12")
def test_a_manual_start_outside_districom_is_detected_and_keeps_the_application_blocked() -> None:
    """Requirement 12, the documented risk: ``sc start`` skips the removal, so PostgreSQL starts with autovacuum
    off. DistriCom cannot prevent it; it detects it (the journal stays, the start of the application and resume
    refuse) until an administrator restores it."""
    with blocked("prueba C10-12 arranque manual") as (inst, _, owner):
        ws.suspend_autovacuum(inst, owner)
        kill_postgresql()
        subprocess.run(["sc.exe", "start", database.PG_SERVICE], capture_output=True, check=False)  # noqa: S607
        wait_until(lambda: database.ready(inst), 120, "PostgreSQL did not start outside DistriCom")
        assert autovacuum_setting()[0] == "off", "the risk did not show: the file was not read"
        reasons = safety.start_blockers(write_block._window(inst), inst.ops.maintenance_max_minutes)
        assert any("autovacuum suspension" in r for r in reasons)
        ws.restore_autovacuum(inst, True)  # the administrator's path (resume does the same)
        assert autovacuum_setting()[0] == "on"
        assert pg_maintenance.read_journal(STATE) is None
    back_to_normal()
    metrics["C10-12 riesgo: arranque manual fuera de DistriCom"] = (
        "sc start con el archivo presente arranca con autovacuum off; DistriCom lo detecta (journal) y mantiene la "
        "aplicación bloqueada hasta que un administrador lo restaura"
    )


# --- incident C10-4, L2: an earlier instance that still holds the shared memory (P1, Enzo 2026-12-08) -------------
# The orphan of the incident without its race: a process of DistriCom's runtime, created suspended (it never runs),
# the only holder of the segment PostgreSQL 17.6 creates for DistriCom's data directory.

PG_STATE = winservice.State


def scan_now() -> pg_leftovers.Scan:
    return services.leftovers(install())


def pg_state() -> winservice.State:
    return winservice.status(database.PG_SERVICE).state


def segment_freed() -> None:
    """After a clean stop the last handle closes with the last process: the laboratory's holder needs it free."""
    wait_until(lambda: scan_now().segment is pg_leftovers.Segment.FREE, 30, "the segment was not freed by the stop")


def stack_stopped() -> None:
    cli("services", "stop")
    assert pg_state() is PG_STATE.STOPPED
    assert not database.ready(install())
    segment_freed()


def ops_log_lines(event: str, needle: str) -> int:
    lines = (ROOT / "logs" / "ops.log").read_text("utf-8", errors="replace").splitlines()
    return sum(1 for line in lines if f'"event": "{event}"' in line and needle in line)


@pytest.mark.criterion("C10-4")
def test_the_segment_looked_for_is_the_one_postgresql_17_6_creates_for_districom_s_data() -> None:
    assert database.ready(install())
    assert scan_now().segment is pg_leftovers.Segment.IN_USE  # the running instance's own: the name is right
    cli("services", "stop")
    try:
        found = scan_now()
        assert found.segment is pg_leftovers.Segment.FREE, found.record()  # a clean stop leaves nothing
        assert not found.blocks
    finally:
        cli("services", "start")
    back_to_normal()


@pytest.mark.criterion("C10-4")
def test_an_orphan_holding_the_segment_refuses_start_chain_and_the_supervisor_is_named_and_left_alive() -> None:
    inst = install()
    stack_stopped()
    try:
        with lab_processes.segment_holder(inst.pg_bin("postgres"), pg_leftovers.segment_name(inst.pg_data)) as orphan:
            found = scan_now()
            assert found.blocks, found.record()
            assert [p.pid for p in found.ours] == [orphan.pid], found.record()
            # start_chain: what services start, the trial, C10's final phase and the automatic recovery run.
            with pytest.raises(services.PostgresStartError) as caught:
                services.start_chain(inst, until=services.PG)
            assert caught.value.refused_before_start
            assert f"PID {orphan.pid}" in str(caught.value)
            assert pg_state() is PG_STATE.STOPPED  # never started
            assert orphan.poll() is None  # detection killed nothing
            # The supervisor, as at boot (Start-Service DistriComStack).
            winservice.start(services.STACK)
            wait_until(lambda: (services.supervisor_state(inst) or {}).get("phase") == "failed", 300,
                       "the supervisor did not record failed")  # fmt: skip
            record = services.supervisor_state(inst) or {}
            assert "PostgreSQL not started" in str(record.get("reason")), record
            assert [p["pid"] for p in record["postgresql_leftovers"]["ours"]] == [orphan.pid], record  # type: ignore[index]
            status = json.loads(cli("services", "status").stdout)
            assert status["supervisor"]["postgresql_leftovers"]["ours"][0]["pid"] == orphan.pid, status
            assert pg_state() is PG_STATE.STOPPED
            assert orphan.poll() is None
            cli("services", "stop")  # before WinSW restarts the supervisor (60 s)
        # Without the orphan (ended by the test, its owner) the same start goes through.
        assert not scan_now().blocks
        cli("services", "start")
    finally:
        if not database.ready(inst):
            cli("services", "start")
    back_to_normal()
    metrics["C10-4 huérfano retenido (P1)"] = {"start_chain": str(caught.value)[:300],
                                              "supervisor": str(record.get("reason"))[:300]}  # fmt: skip


@pytest.mark.criterion("C10-4")
def test_the_automatic_restart_waits_while_an_orphan_holds_the_segment_and_restarts_once_it_is_gone() -> None:
    inst = install()
    assert database.ready(inst)
    held = OperationLock(STATE, "prueba C10-4 reinicio automático").acquire(timeout=30)  # holds the restart back
    try:
        subprocess.run(["sc.exe", "stop", database.PG_SERVICE], capture_output=True, check=False)  # noqa: S607
        winservice.wait_for(database.PG_SERVICE, {PG_STATE.STOPPED}, 120)
        segment_freed()
        orphan_cm = lab_processes.segment_holder(inst.pg_bin("postgres"), pg_leftovers.segment_name(inst.pg_data))
        orphan = orphan_cm.__enter__()
    finally:
        held.release()
    try:
        needle = f'"pid": {orphan.pid}'
        wait_until(lambda: needle in json.dumps((services.supervisor_state(inst) or {}).get("postgresql_leftovers")),
                   120, "the supervisor did not record the orphan")  # fmt: skip
        time.sleep(20)  # four polls of the supervisor: still refused, logged once
        assert ops_log_lines("postgresql_not_restarted", needle) == 1
        assert pg_state() is PG_STATE.STOPPED
        assert orphan.poll() is None
    finally:
        orphan_cm.__exit__(None, None, None)
    wait_until(lambda: database.ready(inst), 180, "the supervisor did not restart PostgreSQL once the orphan was gone")
    wait_until(lambda: (services.supervisor_state(inst) or {}).get("postgresql_leftovers") is None, 60,
               "the diagnosis was not cleared after the restart")  # fmt: skip
    back_to_normal()


@pytest.mark.criterion("C10-4")
def test_another_installation_and_a_disposable_instance_never_block_a_start() -> None:
    """Store Sys's PostgreSQL (another executable) and a disposable instance of DistriCom's runtime on another
    data directory (the dump's restore test) each hold their own segment: neither is DistriCom's."""
    inst = install()
    foreign = LAB / "foreign-postgresql" / "bin" / "postgres.exe"
    foreign.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(inst.pg_bin("postgres"), foreign)
    stack_stopped()
    try:
        with (
            lab_processes.segment_holder(foreign, pg_leftovers.segment_name(LAB / "foreign-data")) as other,
            lab_processes.segment_holder(inst.pg_bin("postgres"), pg_leftovers.segment_name(LAB / "disposable")) as own,
        ):
            found = scan_now()
            assert not found.blocks, found.record()
            assert own.pid in [p.pid for p in found.ours]
            assert other.pid not in [p.pid for p in (*found.ours, *found.unverified)]
            assert found.foreign >= 1
            cli("services", "start")  # the whole start, as before
            assert database.ready(inst)
            assert other.poll() is None
            assert own.poll() is None
    finally:
        if not database.ready(inst):
            cli("services", "start")
    back_to_normal()
