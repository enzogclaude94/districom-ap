"""W2-C10, review of PR #98 (Enzo, 2026-11-30): repo2 never keeps C10, and the operations lock it holds, past its
time limit. A hung transfer is killed with every process it started; an interruption of C10 kills it too; the
files not checked are named as such (never as missing); and a ``services stop`` asked during C10's **local** phase
(operations.lock held) is refused at once and names C10. During repo2 itself C10 no longer holds that lock and a
stop interrupts it (design of 2026-11-30, ``test_c10_phases.py``). A stand-in for rclone (a Python script) hangs
or answers."""

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from districom_backup.offsite import CryptRemote

from districom_ops import services, tasklock
from districom_ops import wal_shutdown as ws
from districom_ops.oplock import OperationLock
from tests.test_c10_units import cut, target, wal_folder

pytestmark = pytest.mark.criterion("C10-U")

STAND_IN = """
import json, os, subprocess, sys, time
from pathlib import Path
if "obscure" in sys.argv[1:]:  # CryptRemote's key, before any transfer
    print("obscured")
    sys.exit(0)
folder = Path(os.environ["C10_STAND_IN"])
(folder / "argv.json").write_text(json.dumps(sys.argv[1:]))
if os.environ["C10_MODE"] == "answer":
    print("[]")
    sys.exit(0)
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
(folder / "pids").write_text(f"{os.getpid()} {child.pid}")
time.sleep(600)
"""


@dataclass(frozen=True)
class StandIn(ws.BoundedRemote):
    folder: str = ""
    mode: str = "hang"

    def _env(self) -> dict[str, str]:
        return {**os.environ, "C10_STAND_IN": self.folder, "C10_MODE": self.mode}


def stand_in(tmp_path: Path, seconds: float, mode: str = "hang") -> StandIn:
    script = tmp_path / "rclone_stand_in.py"
    script.write_text(STAND_IN, encoding="utf-8")
    return StandIn("unused", "unused", "unused", ws.Repo2Budget(seconds), (sys.executable, str(script)),
                   folder=str(tmp_path), mode=mode)  # fmt: skip


def alive(pid: int) -> bool:
    if sys.platform == "win32":
        found = subprocess.run(["tasklist.exe", "/FI", f"PID eq {pid}", "/NH"],  # noqa: S603, S607
                               capture_output=True, text=True, check=False).stdout  # fmt: skip
        return str(pid) in found.split()
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return state != "Z"


def pids(tmp_path: Path) -> list[int]:
    return [int(p) for p in (tmp_path / "pids").read_text().split()]


def test_a_hung_transfer_is_killed_at_the_time_limit_with_every_process_it_started(tmp_path: Path) -> None:
    remote = stand_in(tmp_path, 3)
    started = time.monotonic()
    answer = remote.run("copy", "repo1", "DISTRICOMOFFSITE:")
    elapsed = time.monotonic() - started
    assert 3 <= elapsed < 30, elapsed
    assert answer.returncode == ws.TIME_LIMIT_EXIT
    assert "repo2's time limit of 3 s was reached: rclone was stopped" in answer.stderr
    assert remote.budget.expired
    assert len(pids(tmp_path)) == 2
    assert not any(alive(p) for p in pids(tmp_path)), "rclone or its child outlived the limit"
    # Every later call of the step fails at once, without starting rclone again.
    (tmp_path / "argv.json").unlink()
    started = time.monotonic()
    again = remote.run("lsjson", "DISTRICOMOFFSITE:wal")
    assert again.returncode == ws.TIME_LIMIT_EXIT
    assert time.monotonic() - started < 1
    assert not (tmp_path / "argv.json").exists()


def test_rclone_gets_its_network_timeouts_and_the_time_left(tmp_path: Path) -> None:
    remote = stand_in(tmp_path, 60, mode="answer")
    answer = remote.run("lsjson", "--files-only", "DISTRICOMOFFSITE:wal")
    assert answer.returncode == 0
    assert answer.stdout.strip() == "[]"
    assert json.loads((tmp_path / "argv.json").read_text()) == [*ws.RCLONE_NETWORK, "lsjson", "--files-only",
                                                               "DISTRICOMOFFSITE:wal"]  # fmt: skip
    assert not remote.budget.expired
    assert 0 < remote.budget.left() <= 60


def test_an_interruption_of_c10_during_repo2_kills_rclone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def interrupted(tree: object, seconds: float, budget: object, cancel: object) -> int:
        deadline = time.monotonic() + 30
        while not (tmp_path / "pids").exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        raise KeyboardInterrupt

    monkeypatch.setattr(ws, "_wait", interrupted)
    with pytest.raises(KeyboardInterrupt):
        stand_in(tmp_path, 600).run("copy", "repo1", "DISTRICOMOFFSITE:")
    assert not any(alive(p) for p in pids(tmp_path)), "rclone outlived the interruption of C10"


def test_files_not_reached_before_the_time_limit_are_named_as_not_checked_never_as_missing(tmp_path: Path) -> None:
    names = ["000000010000000000000005", "000000010000000000000006", "000000010000000000000007"]
    walset = ws.WalSet("base-b", names, [], ["000000010000000000000004"], "base-a")
    wal_folder(tmp_path / "repo1", {})
    remote = stand_in(tmp_path, 2)
    problems, summary, copies = ws.check_repo2(target(tmp_path, remote), cut(), walset, {}, set())
    assert problems == [
        "repo2's time limit of 2 s was reached: rclone was stopped; 3 files of the fixed set not checked",
        "1 older segments not checked in repo2 (repo2 stopped early)",
    ]
    assert summary["downloaded_and_compared"] == 0
    assert copies == []
    assert not any("missing" in p for p in problems)


def test_the_real_remote_is_bounded_with_the_time_limit_of_the_target() -> None:
    remote = CryptRemote("r2:bucket/repo2", "key", "C:/rclone/rclone.exe")
    bounded = ws.BoundedRemote.of(remote, 900)
    assert (bounded.base, bounded.password, bounded.rclone) == (remote.base, remote.password, remote.rclone)
    assert bounded.budget.seconds == 900
    assert not bounded.budget.expired
    assert ws.Target.__dataclass_fields__["repo2_seconds"].default == ws.REPO2_SECONDS


def test_a_services_stop_during_c10_s_local_phase_is_refused_at_once_and_names_c10(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """During the local phase C10 holds operations.lock (C9-A, unchanged): the stop is refused within LOCK_SECONDS,
    names the holder, stops nothing and leaves no request behind. The local phase has no network step; once C10
    is in repo2 the lock is free and the stop interrupts it (test_c10_phases.py)."""
    stopped: list[str] = []
    monkeypatch.setattr(services, "LOCK_SECONDS", 0.5)
    monkeypatch.setattr(services, "stop_all", lambda install: stopped.append("stop_all"))
    install = cast(Any, SimpleNamespace(layout=SimpleNamespace(state=tmp_path)))
    with OperationLock(tmp_path, ws.TASK).acquire(timeout=5):
        started = time.monotonic()
        with pytest.raises(services.ServicesError) as refused:
            services.stop_services(install, cancel_wait_seconds=0)
        assert time.monotonic() - started < 10
    assert ws.TASK in str(refused.value)
    assert stopped == []
    assert not list(tasklock.requests_dir(tmp_path).glob("*.json"))
