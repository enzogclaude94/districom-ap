"""Processes left by an earlier PostgreSQL instance of DistriCom (incident C10-4, P1; Enzo, 2026-12-08).

A postmaster that dies while it creates a child (on Windows the child is created suspended, inherits the
shared memory and is resumed afterwards) can leave that child alive and holding the segment. The service still
reports ``STOPPED`` (``pg_ctl`` waits only for the postmaster), and every new start then ends with ``FATAL:
pre-existing shared memory block is still in use`` before the logging collector, so PostgreSQL's own log says
nothing. DistriCom therefore looks before starting PostgreSQL, and again when a start fails:

* **What refuses the start** is the same thing PostgreSQL checks: the shared memory segment of DistriCom's own
  data directory (``Global\\PostgreSQL:<data dir>`` with ``/`` for ``\\``; PostgreSQL 17.6, ``win32_shmem.c``)
  still exists while the service is not running. That name is the identity of the instance: another PostgreSQL
  installation (Store Sys's, a disposable instance on another directory) has another segment and never blocks.
* **What is reported**, never killed: the ``postgres.exe`` processes whose executable is DistriCom's runtime
  (PID, parent, whether the parent is alive, creation time), and the ones whose executable could not be read,
  named as unverified. A process of the runtime is not by itself a reason to refuse: a disposable instance on
  another data directory runs the same binary.
* If the segment cannot be checked, the start is not refused for it; the uncertainty is written down, and
  PostgreSQL's own check still protects the data.
"""

import ntpath
import sys
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from enum import Enum
from pathlib import Path

PROCESS_NAME = "postgres.exe"


class Segment(Enum):
    IN_USE = "in_use"
    FREE = "free"
    UNKNOWN = "unknown"  # it could not be checked: never a reason to refuse, always written down


@dataclass(frozen=True)
class Process:
    """A ``postgres.exe`` as Windows lists it. ``image`` and ``created`` are ``None`` when they could not be read."""

    pid: int
    parent: int
    image: str | None
    created: str | None
    parent_alive: bool | None = None


@dataclass(frozen=True)
class Scan:
    segment: Segment
    segment_name: str
    detail: str = ""
    ours: tuple[Process, ...] = ()  # executable confirmed as DistriCom's runtime
    unverified: tuple[Process, ...] = ()  # executable not readable: maybe ours, maybe not
    foreign: int = 0  # executables of another installation: counted, never named or blamed
    processes: list[Process] = field(default_factory=list, repr=False, compare=False)

    @property
    def blocks(self) -> bool:
        """A start would fail: the segment of DistriCom's data directory is still in use."""
        return self.segment is Segment.IN_USE

    def describe(self) -> str:
        if self.segment is Segment.FREE and not self.ours:
            return "no process of an earlier PostgreSQL instance of DistriCom"
        parts: list[str] = []
        if self.segment is Segment.IN_USE:
            parts.append("the shared memory of DistriCom's data directory is still in use by an earlier instance")
        elif self.segment is Segment.UNKNOWN:
            parts.append(f"the shared memory of DistriCom's data directory could not be checked ({self.detail})")
        if self.ours:
            parts.append("postgres.exe of DistriCom's runtime still running: " + ", ".join(map(_named, self.ours)))
        elif self.segment is Segment.IN_USE:
            parts.append("no postgres.exe of DistriCom's runtime identified as its holder")
        if self.unverified:
            parts.append("postgres.exe whose executable could not be read (not verified as DistriCom's): "
                         + ", ".join(map(_named, self.unverified)))  # fmt: skip
        return "; ".join(parts)

    def record(self) -> dict[str, object]:
        """For the operations log and the supervisor's state: no data of anybody, only processes and paths."""
        return {
            "segment": self.segment.value,
            "detail": self.detail,
            "ours": [asdict(p) for p in self.ours],
            "unverified": [asdict(p) for p in self.unverified],
            "foreign": self.foreign,
        }


def _named(p: Process) -> str:
    parent = {True: "alive", False: "gone", None: "unknown"}[p.parent_alive]
    return f"PID {p.pid} (parent {p.parent}, {parent}; created {p.created or 'unknown'})"


def segment_name(data_dir: Path) -> str:
    """The name PostgreSQL 17.6 gives the segment: ``Global\\PostgreSQL:`` + the full data directory, every ``\\``
    turned into ``/`` (so it lives in the namespace of the session that created it: the services' session 0)."""
    full = "Global\\PostgreSQL:" + ntpath.abspath(str(data_dir))  # Windows paths, also in the unit tests
    return full.replace("\\", "/")


def classify(
    processes: Iterable[Process], runtime_postgres: Path, segment: Segment, name: str, detail: str = ""
) -> Scan:
    found = list(processes)
    ours_path = ntpath.normcase(ntpath.normpath(str(runtime_postgres)))
    ours: list[Process] = []
    unverified: list[Process] = []
    foreign = 0
    for p in found:
        if p.image is None:
            unverified.append(p)
        elif ntpath.normcase(ntpath.normpath(p.image)) == ours_path:
            ours.append(p)
        else:
            foreign += 1
    return Scan(segment, name, detail, tuple(ours), tuple(unverified), foreign, found)


def scan(
    data_dir: Path,
    runtime_postgres: Path,
    *,
    probe: Callable[[str], tuple[Segment, str]] | None = None,
    list_processes: Callable[[], list[Process]] | None = None,
) -> Scan:
    """Looks only: nothing is opened for writing, nothing is stopped or killed."""
    name = segment_name(data_dir)
    probe = probe or _probe
    list_processes = list_processes or _processes
    try:
        segment, detail = probe(name)
    except OSError as exc:
        segment, detail = Segment.UNKNOWN, f"{type(exc).__name__}: {exc}"
    try:
        processes = list_processes()
    except OSError as exc:
        processes = []
        detail = f"{detail}; processes not listed ({type(exc).__name__}: {exc})".lstrip("; ")
    return classify(processes, runtime_postgres, segment, name, detail)


# --- Windows -----------------------------------------------------------------------------------------------------

_EPOCH = datetime(1601, 1, 1, tzinfo=UTC)


def _filetime(ticks: int) -> str:
    return (_EPOCH + timedelta(microseconds=ticks // 10)).isoformat(timespec="microseconds")


def dos_path(nt_path: str, devices: dict[str, str]) -> str | None:
    """``\\Device\\HarddiskVolume3\\DistriCom\\...`` as ``C:\\DistriCom\\...``, from the drive letters' devices;
    ``None`` when no drive letter maps to it (the executable is then not verified)."""
    for letter, device in devices.items():
        if device and nt_path.lower().startswith(device.lower() + "\\"):
            return letter + nt_path[len(device) :]
    return None


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ntdll = ctypes.WinDLL("ntdll")

    class _UnicodeString(ctypes.Structure):
        _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT), ("Buffer", ctypes.c_void_p)]

    class _ProcessIdInfo(ctypes.Structure):
        _fields_ = [("ProcessId", ctypes.c_void_p), ("ImageName", _UnicodeString)]

    _ntdll.NtQuerySystemInformation.argtypes = [ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong,
                                                ctypes.POINTER(ctypes.c_ulong)]  # fmt: skip
    _ntdll.NtQuerySystemInformation.restype = ctypes.c_long
    _k32.QueryDosDeviceW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    _k32.QueryDosDeviceW.restype = wintypes.DWORD

    class _Entry(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    _k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Entry)]
    _k32.Process32FirstW.restype = wintypes.BOOL
    _k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Entry)]
    _k32.Process32NextW.restype = wintypes.BOOL
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]  # fmt: skip
    _k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    _k32.GetProcessTimes.restype = wintypes.BOOL
    _k32.OpenFileMappingW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    _k32.OpenFileMappingW.restype = wintypes.HANDLE
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL

    _SNAPPROCESS = 0x2
    _QUERY_LIMITED = 0x1000
    _FILE_MAP_READ = 0x4
    _NOT_FOUND = 2
    _ACCESS_DENIED = 5
    _INVALID = ctypes.c_void_p(-1).value

    def _probe(name: str) -> tuple[Segment, str]:
        # "Global\" + the name: the services' session 0 from any session (an administrator's runs in another).
        handle = _k32.OpenFileMappingW(_FILE_MAP_READ, False, "Global\\" + name)
        if handle:
            _k32.CloseHandle(handle)
            return Segment.IN_USE, ""
        error = ctypes.get_last_error()
        if error == _NOT_FOUND:
            return Segment.FREE, ""
        if error == _ACCESS_DENIED:
            return Segment.IN_USE, "it exists (access denied to this account)"
        return Segment.UNKNOWN, f"OpenFileMapping error {error}"

    def _details(pid: int) -> tuple[str | None, str | None]:
        handle = _k32.OpenProcess(_QUERY_LIMITED, False, pid)
        if not handle:
            return None, None
        try:
            size = wintypes.DWORD(32768)
            buffer = ctypes.create_unicode_buffer(size.value)
            image = buffer.value if _k32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)) else None
            times = [wintypes.FILETIME() for _ in range(4)]
            created = None
            if _k32.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
                created = _filetime((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime)
            return image, created
        finally:
            _k32.CloseHandle(handle)

    # The supervisor's account cannot open another account's process (the orphan runs as PostgreSQL's service). The
    # system's process list gives anybody the creation time and the executable without opening the process.
    _MISMATCH = -1073741820  # STATUS_INFO_LENGTH_MISMATCH

    def _created_times() -> dict[int, str]:
        """SystemProcessInformation (5): creation time by process, 64-bit layout (CreateTime +32, PID +80)."""
        if ctypes.sizeof(ctypes.c_void_p) != 8:
            return {}
        size = 1 << 20
        for _ in range(8):
            buffer = ctypes.create_string_buffer(size)
            needed = ctypes.c_ulong()
            status = _ntdll.NtQuerySystemInformation(5, buffer, size, ctypes.byref(needed))
            if status == _MISMATCH:
                size = max(size * 2, needed.value + 65536)
                continue
            if status != 0:
                return {}
            break
        else:
            return {}
        found: dict[int, str] = {}
        offset = 0
        while True:
            following = ctypes.c_ulong.from_buffer(buffer, offset).value
            ticks = ctypes.c_int64.from_buffer(buffer, offset + 32).value
            pid = ctypes.c_size_t.from_buffer(buffer, offset + 80).value
            if ticks > 0:
                found[pid] = _filetime(ticks)
            if not following:
                return found
            offset += following

    def _devices() -> dict[str, str]:
        devices: dict[str, str] = {}
        target = ctypes.create_unicode_buffer(1024)
        for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            if _k32.QueryDosDeviceW(f"{letter}:", target, 1024):
                devices[f"{letter}:"] = target.value
        return devices

    def _nt_image(pid: int, devices: dict[str, str]) -> str | None:
        """SystemProcessIdInformation (88): the executable of any process, as an NT path."""
        name = ctypes.create_unicode_buffer(1024)
        info = _ProcessIdInfo(pid, _UnicodeString(0, ctypes.sizeof(name), ctypes.addressof(name)))
        if _ntdll.NtQuerySystemInformation(88, ctypes.byref(info), ctypes.sizeof(info), None) != 0:
            return None
        return dos_path(ctypes.wstring_at(info.ImageName.Buffer, info.ImageName.Length // 2), devices)

    def _processes() -> list[Process]:
        snapshot = _k32.CreateToolhelp32Snapshot(_SNAPPROCESS, 0)
        if not snapshot or snapshot == _INVALID:
            raise OSError(ctypes.get_last_error(), "CreateToolhelp32Snapshot failed")
        parents: dict[int, int] = {}
        listed: list[tuple[int, int]] = []
        try:
            entry = _Entry()
            entry.dwSize = ctypes.sizeof(_Entry)
            more = _k32.Process32FirstW(snapshot, ctypes.byref(entry))
            while more:
                parents[entry.th32ProcessID] = entry.th32ParentProcessID
                if entry.szExeFile.lower() == PROCESS_NAME:
                    listed.append((entry.th32ProcessID, entry.th32ParentProcessID))
                more = _k32.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            _k32.CloseHandle(snapshot)
        found: list[Process] = []
        times = _created_times()
        devices = _devices() if listed else {}
        for pid, parent in listed:
            image, created = _details(pid)
            image = image or _nt_image(pid, devices)
            created = created or times.get(pid)
            alive: bool | None = False
            if parent in parents:  # a process with that number: the parent, or a newer one that reused it
                parent_created = times.get(parent) or _details(parent)[1]
                alive = None if parent_created is None or created is None else parent_created <= created
            found.append(Process(pid, parent, image, created, alive))
        return found

else:  # the unit tests on Linux inject both; there is no Windows segment to look for here

    def _probe(name: str) -> tuple[Segment, str]:
        return Segment.UNKNOWN, "not Windows"

    def _processes() -> list[Process]:
        return []
