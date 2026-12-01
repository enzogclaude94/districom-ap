"""A child process and everything it starts, killed together and confirmed ended (W2-C10, Enzo 2026-11-30).

On Windows the child is created suspended, put in a **Job Object** with ``KILL_ON_JOB_CLOSE`` and only then
resumed: nothing it starts can escape the job, :meth:`Tree.kill` ends the whole job, :meth:`Tree.ended` asks the
job how many processes are still active, and if this process dies the operating system closes the job handle and
kills the tree with it. Elsewhere (the unit tests on Linux) a new session and its process group play that role.
Output goes to files given by the caller, never to pipes a stray child could hold open.
"""

import contextlib
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import IO, Any

POLL_SECONDS = 0.1


class TreeError(Exception):
    """The child could not be started inside its job (it is killed before this is raised)."""


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ntdll = ctypes.WinDLL("ntdll")

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IoCounters(ctypes.Structure):
        _fields_ = [
            (name, ctypes.c_uint64)
            for name in ("Read", "Write", "Other", "ReadTransfer", "WriteTransfer", "OtherTransfer")
        ]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimits),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class _Accounting(ctypes.Structure):
        _fields_ = [
            ("TotalUserTime", ctypes.c_int64),
            ("TotalKernelTime", ctypes.c_int64),
            ("ThisPeriodTotalUserTime", ctypes.c_int64),
            ("ThisPeriodTotalKernelTime", ctypes.c_int64),
            ("TotalPageFaultCount", wintypes.DWORD),
            ("TotalProcesses", wintypes.DWORD),
            ("ActiveProcesses", wintypes.DWORD),
            ("TotalTerminatedProcesses", wintypes.DWORD),
        ]

    _k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    _k32.CreateJobObjectW.restype = wintypes.HANDLE
    _k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    _k32.SetInformationJobObject.restype = wintypes.BOOL
    _k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _k32.AssignProcessToJobObject.restype = wintypes.BOOL
    _k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _k32.TerminateJobObject.restype = wintypes.BOOL
    _k32.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD, wintypes.LPDWORD,
    ]  # fmt: skip
    _k32.QueryInformationJobObject.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL
    _ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
    _ntdll.NtResumeProcess.restype = ctypes.c_long

    _ACCOUNTING = 1  # JobObjectBasicAccountingInformation
    _EXTENDED_LIMITS = 9  # JobObjectExtendedLimitInformation
    _KILL_ON_JOB_CLOSE = 0x2000
    _CREATE_SUSPENDED = 0x4

    def _error(what: str) -> TreeError:
        return TreeError(f"{what} failed (Windows error {ctypes.get_last_error()})")


class Tree:
    """``Tree(argv, env, out, err)`` starts the child; then :meth:`wait`, :meth:`kill`, :meth:`ended`,
    :meth:`close`. Use it as a context manager: leaving it kills whatever is left and closes the job."""

    def __init__(self, argv: list[str], env: dict[str, str], out: IO[bytes], err: IO[bytes]) -> None:
        self._job: Any = None
        if sys.platform == "win32":
            self._job = _k32.CreateJobObjectW(None, None)
            if not self._job:
                raise _error("CreateJobObject")
            limits = _ExtendedLimits()
            limits.BasicLimitInformation.LimitFlags = _KILL_ON_JOB_CLOSE
            if not _k32.SetInformationJobObject(self._job, _EXTENDED_LIMITS, ctypes.byref(limits),
                                                ctypes.sizeof(limits)):  # fmt: skip
                problem = _error("SetInformationJobObject")
                _k32.CloseHandle(self._job)
                raise problem
            flags = _CREATE_SUSPENDED | subprocess.CREATE_NEW_PROCESS_GROUP
            self.process = subprocess.Popen(  # noqa: S603 - a fixed program with fixed arguments
                argv, stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=env, creationflags=flags
            )
            handle = int(self.process._handle)  # type: ignore[attr-defined]  # the process handle Popen keeps
            if not _k32.AssignProcessToJobObject(self._job, handle):
                problem = _error("AssignProcessToJobObject")
                self.process.kill()
                self.close()
                raise problem
            if _ntdll.NtResumeProcess(handle) != 0:  # only now may it run, and start others, inside the job
                self.close()  # KILL_ON_JOB_CLOSE: the suspended child goes with the job
                raise TreeError("the child could not be resumed inside its job")
        else:
            self.process = subprocess.Popen(  # noqa: S603
                argv, stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=env, start_new_session=True
            )

    @property
    def pid(self) -> int:
        return self.process.pid

    def wait(self, timeout: float) -> int:
        return self.process.wait(timeout=timeout)

    def kill(self) -> None:
        if sys.platform == "win32":
            if self._job:
                _k32.TerminateJobObject(self._job, 1)
        else:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self.process.pid, signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.process.wait(timeout=10)

    def active(self) -> int:
        """How many processes of the tree are alive (the child included)."""
        if sys.platform == "win32":
            if not self._job:
                return 0
            info = _Accounting()
            if not _k32.QueryInformationJobObject(self._job, _ACCOUNTING, ctypes.byref(info), ctypes.sizeof(info),
                                                  None):  # fmt: skip
                return -1  # cannot tell: never taken as ended
            return int(info.ActiveProcesses)
        return _group_members(self.process.pid)

    def ended(self, timeout: float = 30) -> bool:
        """True only once the operating system says no process of the tree is left."""
        deadline = time.monotonic() + timeout
        while True:
            if self.active() == 0:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(POLL_SECONDS)

    def close(self) -> None:
        if sys.platform == "win32" and self._job:
            job, self._job = self._job, None
            _k32.CloseHandle(job)

    def __enter__(self) -> "Tree":
        return self

    def __exit__(self, *exc: object) -> None:
        try:
            if self.active() != 0:
                self.kill()
        finally:
            self.close()


def _group_members(group: int) -> int:
    """Processes of a process group that are not zombies (Linux ``/proc``; elsewhere a signal probe)."""
    if sys.platform == "win32":  # Windows asks its Job Object instead
        return -1
    proc = Path("/proc")
    if not proc.is_dir():
        try:
            os.killpg(group, 0)
        except ProcessLookupError:
            return 0
        except PermissionError:
            return -1
        return 1
    count = 0
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
        except (OSError, IndexError):
            continue
        if len(fields) > 2 and fields[0] != "Z" and int(fields[2]) == group:
            count += 1
    return count
