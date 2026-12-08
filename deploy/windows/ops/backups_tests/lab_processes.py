"""Windows process tools of the C10 laboratory only (incident C10-4, L1 and L2; Enzo, 2026-12-08). Never imported by
the product: suspending a postmaster or making a process hold a segment exists only to reproduce, in CI, what a
real cut and a real orphan do.

* **L1, an atomic cut.** ``taskkill /T`` reads the tree, kills the children and the postmaster last; a postmaster
  still running creates a child in between that nobody kills (corridas 1 y 3 del 2026-12-05). Suspending the
  postmaster first (``NtSuspendProcess``) freezes it: no new child can be created or resumed, and a child already
  created (suspended) is in the tree taskkill reads. The result of every call is checked by the caller.
* **L2, an orphan on demand.** A process of a given executable, created suspended, holding a named file mapping
  (the shared memory name PostgreSQL gives a data directory): what the orphan of the incident was, without a race.
"""

import subprocess
import sys
from pathlib import Path

if sys.platform != "win32":  # pragma: no cover - the Windows backups job only
    raise ImportError("the C10 laboratory is Windows'")

import ctypes
from ctypes import wintypes

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_ntdll = ctypes.WinDLL("ntdll")
_advapi = ctypes.WinDLL("advapi32", use_last_error=True)

SUSPEND_RESUME = 0x0800
SYNCHRONIZE = 0x00100000
QUERY_LIMITED = 0x1000
_CREATE_SUSPENDED = 0x4
_PAGE_READWRITE = 0x4
_ALREADY_EXISTS = 183
_INVALID = wintypes.HANDLE(-1)


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", wintypes.LPVOID),
                ("bInheritHandle", wintypes.BOOL)]  # fmt: skip


class _Luid(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class _Privileges(ctypes.Structure):
    _fields_ = [("PrivilegeCount", wintypes.DWORD), ("Luid", _Luid), ("Attributes", wintypes.DWORD)]


_k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_k32.WaitForSingleObject.restype = wintypes.DWORD
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.CreateFileMappingW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_SecurityAttributes), wintypes.DWORD,
                                    wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR]  # fmt: skip
_k32.CreateFileMappingW.restype = wintypes.HANDLE
_k32.GetCurrentProcess.restype = wintypes.HANDLE
_ntdll.NtSuspendProcess.argtypes = [wintypes.HANDLE]
_ntdll.NtSuspendProcess.restype = ctypes.c_long
_ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
_ntdll.NtResumeProcess.restype = ctypes.c_long
_advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
_advapi.LookupPrivilegeValueW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.POINTER(_Luid)]
_advapi.AdjustTokenPrivileges.argtypes = [wintypes.HANDLE, wintypes.BOOL, ctypes.POINTER(_Privileges),
                                          wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID]  # fmt: skip


def enable_debug_privilege() -> None:
    """An elevated administrator has SeDebugPrivilege but disabled: needed to open a service's process."""
    token = wintypes.HANDLE()
    if not _advapi.OpenProcessToken(_k32.GetCurrentProcess(), 0x0020 | 0x0008, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        privileges = _Privileges(1, _Luid(), 0x2)
        if not _advapi.LookupPrivilegeValueW(None, "SeDebugPrivilege", ctypes.byref(privileges.Luid)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not _advapi.AdjustTokenPrivileges(token, False, ctypes.byref(privileges), 0, None, None):
            raise ctypes.WinError(ctypes.get_last_error())
        if ctypes.get_last_error() != 0:  # ERROR_NOT_ALL_ASSIGNED
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        _k32.CloseHandle(token)


def open_process(pid: int) -> int:
    handle = _k32.OpenProcess(SUSPEND_RESUME | SYNCHRONIZE | QUERY_LIMITED, False, pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    return int(handle)


def suspend(handle: int) -> int:
    """The NTSTATUS of ``NtSuspendProcess``: 0 when every thread of the process was suspended."""
    return int(_ntdll.NtSuspendProcess(handle))


def resume(handle: int) -> int:
    return int(_ntdll.NtResumeProcess(handle))


def ended(handle: int, seconds: float) -> bool:
    return int(_k32.WaitForSingleObject(handle, int(seconds * 1000))) == 0


def close(handle: int) -> None:
    _k32.CloseHandle(handle)


class segment_holder:  # noqa: N801 - used as a function: ``with segment_holder(...) as holder``
    """A process of ``executable``, created suspended (it never runs a line), the only holder of the file mapping
    ``Global\\<segment>`` (the services' namespace). Ended when the ``with`` ends (it is the test's own)."""

    def __init__(self, executable: Path, segment: str) -> None:
        self.executable = executable
        self.segment = segment
        self.holder: subprocess.Popen[bytes] | None = None

    def __enter__(self) -> subprocess.Popen[bytes]:
        attributes = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), None, True)
        mapping = _k32.CreateFileMappingW(_INVALID, ctypes.byref(attributes), _PAGE_READWRITE, 0, 65536,
                                          "Global\\" + self.segment)  # fmt: skip
        if not mapping:
            raise ctypes.WinError(ctypes.get_last_error())
        if ctypes.get_last_error() == _ALREADY_EXISTS:
            _k32.CloseHandle(mapping)
            raise RuntimeError(f"{self.segment} already exists: the laboratory needs it free")
        try:
            self.holder = subprocess.Popen(  # the runtime's own binary, never resumed
                [str(self.executable), "--version"], creationflags=_CREATE_SUSPENDED, close_fds=False,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )  # fmt: skip
        finally:
            _k32.CloseHandle(mapping)  # from here the suspended process is the only holder
        return self.holder

    def __exit__(self, *exc: object) -> None:
        if self.holder is not None:
            self.holder.kill()
            self.holder.wait(30)
