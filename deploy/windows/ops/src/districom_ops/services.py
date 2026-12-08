"""DistriCom as native Windows services (W2-C2, ADR 016 proposed).

Five services, each under its own virtual account ``NT SERVICE\\<name>`` (no password, not an administrator):

* ``DistriComPostgreSQL``: PostgreSQL 17 (``pg_ctl register``). Started only by the stack (or an administrator),
  after the backup disk check.
* ``DistriComBackend``: uvicorn (WinSW). Started by the stack once PostgreSQL accepts connections.
* ``DistriComFrontend``: ``node server.js`` (WinSW), SCM dependency on the backend. Started once the backend is live.
* ``DistriComCaddy``: Caddy (WinSW), SCM dependency on the frontend. Started once the frontend answers.
* ``DistriComStack``: ``districom-ops services supervise`` (WinSW). Started by Windows (automatic, delayed).

Why PostgreSQL is **not** an SCM dependency of anything and has no automatic start or SCM restart: Windows would
then start it without the backup disk check (at boot, as a dependency, or after a crash). Only the stack starts
it, and only after ``backup_disk.verify`` passes; the stack also restarts it after an unexpected stop, re-checking
the disk every time, a limited number of times. The order is enforced by readiness, not only by process start:
each service starts once the previous one answers.

WinSW restarts the backend, frontend and Caddy after a crash (``onfailure``: three times, then it stops trying;
the count resets after an hour). Stops are always in reverse order and graceful: WinSW sends Ctrl+C and waits.

Coordination (C9-A, ``docs/WINDOWS_W2C_PLAN.md``): starting, stopping and the supervisor's decision take the
exclusive operations lock (``districom_ops.oplock``), and the application never starts while
``safety.start_blockers`` reports a reason (maintenance window, invalid record, incomplete or uncertain operation).
The start protocol never lets two processes wait for each other on the lock:

1. ``services start`` takes the lock, checks (early check), writes ``start-request.json`` with a new nonce and
   asks the Service Control Manager to start the stack (which does not wait for the supervisor), then **releases
   the lock** and only then waits for the supervisor, without the lock.
2. The supervisor takes the lock (bounded wait), checks again (the check that counts) and keeps the lock until
   it has recorded its phase for that nonce: ``running``, ``failed`` or ``blocked`` (PostgreSQL only, no app).
3. ``services start`` accepts only the supervisor's record with its nonce (or, if the stack was already running,
   the record of the live service): ``running`` passes, ``blocked``, ``failed`` or the timeout fail.

So no maintenance can begin between the check that counts and the start, and an old record never passes.
"""

import hashlib
import http.client
import json
import logging
import os
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from districom_backup.repo import write_atomic

from districom_ops import (
    artifacts,
    backup_disk,
    database,
    firewall,
    integrity,
    ntfs,
    permissions,
    pg_leftovers,
    pg_maintenance,
    tasklock,
    wal_phase,
    winservice,
    write_block,
)
from districom_ops.install import Install
from districom_ops.maintenance import MaintenanceWindow
from districom_ops.oplock import LockBusy, OperationLock
from districom_ops.oplog import OperationsLog
from districom_ops.safety import start_blockers
from districom_ops.winservice import ServiceError, State, account, service_sid

PG = database.PG_SERVICE
BACKEND = "DistriComBackend"
FRONTEND = "DistriComFrontend"
CADDY = "DistriComCaddy"
STACK = "DistriComStack"
CHAIN = (PG, BACKEND, FRONTEND, CADDY)
WINSW = (BACKEND, FRONTEND, CADDY, STACK)
ALL = (*CHAIN, STACK)

BACKEND_PORT = 8000
FRONTEND_PORT = 3000
START_SECONDS = 180
STOP_SECONDS = 180
PG_RESTARTS = 3
PG_RESTART_WINDOW_SECONDS = 3600
LOCK_SECONDS = 10  # a command that does not get the operations lock fails after this
SUPERVISOR_LOCK_SECONDS = 60  # the supervisor's bounded wait for it, then ``blocked``
log = logging.getLogger("districom_ops")


class ServicesError(Exception):
    pass


class PostgresStartError(ServicesError):
    """A start of PostgreSQL refused before it began, or failed, with what was found of an earlier instance
    (incident C10-4, P1). ``scan`` is ``None`` when nothing could be looked at (the service was not stopped)."""

    def __init__(self, message: str, scan: pg_leftovers.Scan | None, *, refused_before_start: bool) -> None:
        super().__init__(message)
        self.scan = scan
        self.refused_before_start = refused_before_start


# --- service definitions -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class WinswSpec:
    id: str
    name: str
    description: str
    executable: Path
    arguments: list[str]
    workdir: Path
    start_mode: Literal["Automatic", "Manual"] = "Manual"
    delayed: bool = False
    depends: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    stop_seconds: int = 60
    restart_delays: tuple[int, ...] = (5, 5, 5)


def specs(install: Install) -> dict[str, WinswSpec]:
    release = install.release_dir()
    caddy = install.artifact("caddy").path(install.runtime)
    node = install.artifact("node").path(install.runtime) / "node.exe"
    config_file = install.layout.config_file
    return {
        BACKEND: WinswSpec(
            id=BACKEND,
            name="DistriCom backend",
            description="DistriCom API (uvicorn on 127.0.0.1:8000). Started by DistriComStack.",
            executable=install.backend_python,
            arguments=[
                "-m",
                "uvicorn",
                "app.main:app",
                "--app-dir",
                str(release / "backend"),
                "--host",
                "127.0.0.1",
                "--port",
                str(BACKEND_PORT),
                "--proxy-headers",
                "--forwarded-allow-ips",
                "127.0.0.1",
                "--timeout-graceful-shutdown",
                "30",
            ],
            # pydantic reads `.env` from the working directory: the secrets stay in config\, not in the release.
            workdir=install.backend_env.parent,
            env={"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
        ),
        FRONTEND: WinswSpec(
            id=FRONTEND,
            name="DistriCom frontend",
            description="DistriCom web (Next.js standalone on 127.0.0.1:3000). Started by DistriComStack.",
            executable=node,
            arguments=["server.js"],
            workdir=install.frontend_dir,
            depends=(BACKEND,),
            env={"NODE_ENV": "production", "HOSTNAME": "127.0.0.1", "PORT": str(FRONTEND_PORT)},
        ),
        CADDY: WinswSpec(
            id=CADDY,
            name="DistriCom Caddy",
            description=(
                f"DistriCom entry point (HTTPS :{install.services.https_port}, HTTP :{install.services.http_port}). "
                "Started by DistriComStack."
            ),
            executable=caddy,
            arguments=["run", "--config", str(install.caddyfile), "--adapter", "caddyfile"],
            workdir=install.caddy_state,
            depends=(FRONTEND,),
            env={
                "DISTRICOM_HOST": install.ops.host,
                "CADDY_TLS_MODE": "internal",  # C5 switches to the Cloudflare build
                "CADDY_HTTP_PORT": str(install.services.http_port),
                "CADDY_HTTPS_PORT": str(install.services.https_port),
                "XDG_DATA_HOME": str(install.caddy_state / "data"),
                "XDG_CONFIG_HOME": str(install.caddy_state / "config"),
            },
        ),
        STACK: WinswSpec(
            id=STACK,
            name="DistriCom",
            description="Checks the backup disk and starts PostgreSQL, backend, frontend and Caddy in order.",
            executable=install.ops_python,
            arguments=["-m", "districom_ops", "--config", str(config_file), "services", "supervise"],
            workdir=install.root / "state",
            start_mode="Automatic",
            delayed=True,
            env={"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
            stop_seconds=600,
            restart_delays=(60, 60, 60),
        ),
    }


def render(spec: WinswSpec, logpath: Path) -> bytes:
    """The WinSW 2.12 XML of a service; ElementTree escapes every value."""
    root = ET.Element("service")

    def add(tag: str, text: str | None = None, **attributes: str) -> ET.Element:
        element = ET.SubElement(root, tag, attributes)
        if text is not None:
            element.text = text
        return element

    add("id", spec.id)
    add("name", spec.name)
    add("description", spec.description)
    add("executable", str(spec.executable))
    add("arguments", subprocess.list2cmdline(spec.arguments))
    add("workingdirectory", str(spec.workdir))
    add("startmode", spec.start_mode)
    if spec.delayed:
        add("delayedAutoStart", "true")
    for dependency in spec.depends:
        add("depend", dependency)
    for name, value in sorted(spec.env.items()):
        add("env", name=name, value=value)
    add("logpath", str(logpath))
    log_element = add("log", mode="roll-by-size")
    ET.SubElement(log_element, "sizeThreshold").text = "10240"
    ET.SubElement(log_element, "keepFiles").text = "8"
    for delay in spec.restart_delays:
        add("onfailure", action="restart", delay=f"{delay} sec")
    add("onfailure", action="none")  # after the last restart WinSW stops trying: the monitor alerts instead
    add("resetfailure", "1 hour")
    add("stoptimeout", f"{spec.stop_seconds} sec")
    add("stopparentprocessfirst", "true")
    ET.indent(root)
    document: bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    return document + b"\n"


def backend_env(install: Install) -> str:
    """``config\\backend\\.env``: what the backend reads in production. Values are single-quoted (literal)."""
    url = install.ops.database_url.reveal()
    scheme, _, rest = url.partition("://")
    url = f"postgresql+psycopg://{rest}" if scheme in ("postgres", "postgresql") else url
    values = {
        "APP_ENV": "production",
        "DATABASE_URL": url,
        "SECRET_KEY": install.services.secret_key.reveal(),
        "COOKIE_SECURE": "true",
        "CORS_ORIGINS": "",
        "ARGON2_PROFILE": "standard",
        "LOG_LEVEL": "INFO",
        "UPLOAD_DIR": str(install.uploads),
    }
    lines = ["# Written by districom-ops services install (W2-C2). Do not edit: change districom.env instead."]
    lines += [f"{key}='{value}'" for key, value in values.items()]
    return "\n".join(lines) + "\n"


def pg_binary_path(install: Install) -> str:
    return f'"{install.pg_bin("pg_ctl")}" runservice -N "{PG}" -D "{install.pg_data}" -w -t {START_SECONDS}'


# --- install / uninstall ---------------------------------------------------------------------------------------


def _write_if_changed(path: Path, content: bytes) -> bool:
    if path.exists() and path.read_bytes() == content:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".new")
    partial.write_bytes(content)
    partial.replace(path)
    return True


def _check_release(install: Install) -> None:
    required = {
        "backend python": install.backend_python,
        "backend app": install.release_dir() / "backend" / "app" / "main.py",
        "frontend server.js": install.frontend_dir / "server.js",
        "ops python": install.ops_python,
    }
    missing = [name for name, path in required.items() if not path.exists()]
    if missing:
        raise ServicesError(f"release {install.release} is incomplete: {', '.join(missing)}")
    for name in ("winsw", "postgresql", "caddy", "node"):
        if not artifacts.verified(install.artifact(name), install.runtime):
            raise ServicesError(f"runtime {name} is missing or not verified: run `runtime fetch` first")
    if not (install.pg_data / "PG_VERSION").exists():
        raise ServicesError("the PostgreSQL cluster does not exist: run `database init` first")


def _register_pg(install: Install) -> bool:
    wanted_account = account(PG)
    current = winservice.config(PG)
    if current is not None:
        same = current.binary_path.lower() == pg_binary_path(install).lower()
        if same and current.account.lower() == wanted_account.lower() and current.start_type == 3:
            return False
        if winservice.status(PG).state is not State.STOPPED:
            raise ServicesError(f"{PG} must be stopped to change its registration")
        _pg_ctl(install, ["unregister", "-N", PG])
        winservice.wait_for(PG, {State.MISSING}, 60)
    _pg_ctl(
        install,
        ["register", "-N", PG, "-U", wanted_account, "-D", str(install.pg_data), "-S", "demand", "-w", "-t",
         str(START_SECONDS)],
    )  # fmt: skip
    winservice.sc("description", PG, "DistriCom PostgreSQL 17. Started only by DistriComStack after the disk check.")
    winservice.sc("failure", PG, "reset=", "0", "actions=", "")  # no SCM restarts: the stack re-checks the disk
    return True


def _pg_ctl(install: Install, args: list[str]) -> None:
    result = winservice.run([str(install.pg_bin("pg_ctl")), *args])
    if result.returncode != 0:
        raise ServicesError(f"pg_ctl {args[0]} failed with {result.returncode}")


def _install_winsw(install: Install, spec: WinswSpec) -> list[str]:
    changes: list[str] = []
    exe = install.service_dir / f"{spec.id}.exe"
    winsw = install.artifact("winsw").path(install.runtime)
    if _write_if_changed(exe, winsw.read_bytes()):
        changes.append(f"{spec.id}: wrapper copied")
    xml_changed = _write_if_changed(
        install.service_dir / f"{spec.id}.xml", render(spec, install.service_log_dir(spec.id))
    )
    current = winservice.config(spec.id)
    if current is None:
        result = winservice.run([str(exe), "install"])
        if result.returncode != 0:
            raise ServicesError(f"WinSW install of {spec.id} failed with {result.returncode}")
        changes.append(f"{spec.id}: installed")
    elif xml_changed:
        result = winservice.run([str(exe), "refresh"])
        if result.returncode != 0:
            raise ServicesError(f"WinSW refresh of {spec.id} failed with {result.returncode}")
        changes.append(f"{spec.id}: definition updated")
    current = winservice.config(spec.id)
    if current is None or current.account.lower() != account(spec.id).lower():
        winservice.sc("config", spec.id, "obj=", account(spec.id))
        changes.append(f"{spec.id}: runs as {account(spec.id)}")
    return changes


def permission_policy(install: Install) -> permissions.Policy:
    """The C3 policy of this installation. The backup disk marker is included only when the disk verifies."""
    runtimes = {
        "python": (install.python_runtime, [BACKEND, STACK]),
        "postgresql": (install.artifact("postgresql").home(install.runtime), [PG, STACK]),
        "caddy": (install.artifact("caddy").home(install.runtime), [CADDY]),
        "node": (install.artifact("node").home(install.runtime), [FRONTEND]),
    }
    marker = None
    disk_ok = check_disk(install).ok
    if disk_ok:
        marker = install.services.backup_disk_root / backup_disk.MARKER
    release_readers: list[str] = []
    extra: list[permissions.Rule] = []
    if install.tasks_settings.is_file():  # W2-C6: only once tasks install ran
        release_readers, extra = _task_grants(install, runtimes, disk_ok)
    return permissions.policy(
        root=install.root,
        release=install.release_dir() if install.release else None,
        pg_data=install.pg_data,
        runtimes=runtimes,
        winsw=list(WINSW),
        names={"backend": BACKEND, "frontend": FRONTEND, "caddy": CADDY, "postgresql": PG, "stack": STACK},
        backup_marker=marker,
        release_readers=release_readers,
        extra_rules=extra,
    )


def _task_grants(
    install: Install, runtimes: dict[str, tuple[Path, list[str]]], disk_ok: bool
) -> tuple[list[str], list[permissions.Rule]]:
    """What the backup tasks (W2-C6, each with its own task SID) and the PostgreSQL archiver need, nothing more:

    * every task and PostgreSQL read and run the Python of the release (``releases\\…\\windows`` and the runtime);
    * the tasks that use PostgreSQL's tools read its runtime; the dump and off-site tasks read rclone;
    * every task reads ``config\\tasks.json``; base backup and dump read ``backup-db.secret``; the dump reads
      ``dump.secret``; the off-site copy reads ``offsite.secret``;
    * every task modifies ``state`` (the operations lock, its records, its work folder), like the stack, and its
      own log folder ``logs\\tasks\\<task>``;
    * ``repo1`` is protected: the heavy tasks modify it, the WAL check reads it, PostgreSQL only passes through it,
      reads its marker and modifies ``repo1\\wal``.
    """
    from districom_ops import schedule

    sids = {name: spec.sid for name, spec in schedule.TASKS.items()}
    every = sorted(sids.values())
    pg = service_sid(PG)
    pg_tools = [sids["base_backup"], sids["dump"], sids["retention"]]
    runtimes["python"][1].extend([PG, *every])
    runtimes["postgresql"][1].extend(pg_tools)
    rclone_home = install.artifact("rclone").home(install.runtime)
    runtimes["rclone"] = (rclone_home, [sids["dump"], sids["offsite"]])
    config = install.root / "config"
    rules = [
        permissions.Rule(install.tasks_settings, tuple((s, ntfs.READ) for s in every), protected=True),
        permissions.Rule(
            install.backup_secret,
            ((sids["base_backup"], ntfs.READ), (sids["dump"], ntfs.READ)),
            protected=True,
            required=False,
        ),
        permissions.Rule(config / "dump.secret", ((sids["dump"], ntfs.READ),), protected=True, required=False),
        permissions.Rule(config / "offsite.secret", ((sids["offsite"], ntfs.READ),), protected=True, required=False),
        permissions.Rule(install.root / "state", tuple((s, ntfs.MODIFY) for s in every)),
        *(
            permissions.Rule(install.root / "logs" / "tasks" / name, ((sid, ntfs.MODIFY),), protected=True)
            for name, sid in sids.items()
        ),
    ]
    if disk_ok:
        repo = install.repo1
        heavy = [sids[name] for name in schedule.HEAVY]
        grants = tuple(sorted([*((s, ntfs.MODIFY) for s in heavy), (sids["wal_gaps"], ntfs.READ_EXECUTE)]))
        rules += [
            permissions.Rule(repo, grants, protected=True, required=False, traverse=(pg,)),
            permissions.Rule(repo / ".districom-backup-repo", ((pg, ntfs.READ),), required=False),
            permissions.Rule(repo / "wal", ((pg, ntfs.MODIFY),), required=False),
        ]
    return [pg, *every], rules


def base_python(venv_python: Path) -> Path:
    """The interpreter that really runs (and listens) for a uv virtual environment: ``python.exe`` of a venv is
    a launcher that starts the one named by ``home`` in ``pyvenv.cfg``. The path is kept as written, links included
    (uv's ``cpython-3.12-…`` link): Windows reports the image of the process by the path it was started with, and
    that is the path a firewall rule must name."""
    config = venv_python.parent.parent / "pyvenv.cfg"
    for line in config.read_text("utf-8").splitlines():
        key, _, value = line.partition("=")
        if key.strip() == "home":
            return Path(value.strip()) / "python.exe"
    raise ServiceError("pyvenv.cfg has no home: is the backend environment installed?")


def firewall_plan(install: Install) -> firewall.Plan:
    """The C4 rules of this installation (``firewall.py``): what Caddy, Remote Desktop and the internal ports get."""
    internal = [
        firewall.Internal(install.database[3], install.pg_bin("postgres"), "PostgreSQL"),
        firewall.Internal(BACKEND_PORT, base_python(install.backend_python), "Backend"),
        firewall.Internal(FRONTEND_PORT, specs(install)[FRONTEND].executable, "Frontend"),
    ]
    return firewall.plan(
        str(install.ops.lan_subnet),
        install.services.http_port,
        install.services.https_port,
        install.artifact("caddy").path(install.runtime),
        internal,
    )


def _link_frontend_cache(install: Install) -> bool:
    """``<release>\\frontend\\.next\\cache`` → ``state\\frontend-cache`` (a junction), so the release stays read-only.
    A cache folder left by the build is removed: it is only a cache."""
    link = install.frontend_dir / ".next" / "cache"
    target = install.frontend_cache
    if ntfs.is_link(link):
        if ntfs.link_target(link) == target:
            return False
        link.rmdir() if sys.platform == "win32" else link.unlink()
    elif link.exists():
        shutil.rmtree(link)
    link.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)
    return True


def install_services(install: Install) -> list[str]:
    """Idempotent: a second run with the same release and configuration reports no change and touches nothing."""
    _check_release(install)
    changes: list[str] = []
    folders = [install.service_dir, install.uploads, install.caddy_state, install.frontend_cache,
               install.backend_env.parent, install.postgres_logs,
               *(install.service_log_dir(name) for name in WINSW)]  # fmt: skip
    for folder in folders:
        folder.mkdir(parents=True, exist_ok=True)
    if _link_frontend_cache(install):
        changes.append("frontend .next\\cache linked to state\\frontend-cache")
    if _write_if_changed(install.backend_env, backend_env(install).encode("utf-8")):
        changes.append("config\\backend\\.env written")
    template = (Path(__file__).parent / "templates" / "Caddyfile").read_bytes()
    if _write_if_changed(install.caddyfile, template):
        changes.append("config\\Caddyfile written")
    if _register_pg(install):
        changes.append(f"{PG}: registered")
    all_specs = specs(install)
    for name in WINSW:
        changes += _install_winsw(install, all_specs[name])

    if integrity.record(install):
        changes.append("config\\integrity.json written")
    # Definitive permissions (C3): exactly the policy, nothing inherited from C:\\. Last, so that every file
    # written above (including the integrity record) is covered.
    changes += permissions.apply(permission_policy(install))
    for name in CHAIN:
        if winservice.grant_control(name, service_sid(STACK)):
            changes.append(f"{name}: {STACK} may start and stop it")

    record = {
        "release": install.release,
        "artifacts": {name: install.artifact(name).version for name in ("winsw", "postgresql", "caddy", "node")},
        "definitions": {
            name: hashlib.sha256((install.service_dir / f"{name}.xml").read_bytes()).hexdigest() for name in WINSW
        },
        "postgresql": pg_binary_path(install),
    }
    if _write_if_changed(install.record, json.dumps(record, indent=2).encode("utf-8")):
        changes.append("state\\services.json written")
    log.info("services_installed", extra={"release": install.release, "changes": changes})
    return changes


def uninstall_services(install: Install) -> list[str]:
    """Stop everything in order and remove the five services. Data, configuration and logs stay."""
    removed: list[str] = []
    stop_all(install)
    for name in (STACK, CADDY, FRONTEND, BACKEND):
        if winservice.config(name) is None:
            continue
        exe = install.service_dir / f"{name}.exe"
        result = winservice.run([str(exe), "uninstall"]) if exe.exists() else winservice.run(["sc.exe", "delete", name])
        if result.returncode != 0:
            raise ServicesError(f"removing {name} failed with {result.returncode}")
        removed.append(name)
    if winservice.config(PG) is not None:
        _pg_ctl(install, ["unregister", "-N", PG])
        removed.append(PG)
    for name in ALL:
        winservice.wait_for(name, {State.MISSING}, 60)
    install.record.unlink(missing_ok=True)
    for name in WINSW:
        for suffix in (".exe", ".xml"):
            (install.service_dir / f"{name}{suffix}").unlink(missing_ok=True)
    log.info("services_uninstalled", extra={"removed": removed})
    return removed


# --- readiness ---------------------------------------------------------------------------------------------------


def http_status(port: int, path: str, timeout: float = 5) -> int:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        connection.request("GET", path)
        return connection.getresponse().status
    finally:
        connection.close()


def caddy_ca(install: Install) -> Path:
    return install.caddy_state / "data" / "caddy" / "pki" / "authorities" / "local" / "root.crt"


def _caddy_context(install: Install) -> ssl.SSLContext:
    """Verified against Caddy's own CA when this account can read it (administrators, the tests). The stack cannot:
    Caddy's keys sit next to that certificate and are Caddy's only (C3). For the stack this is a readiness probe
    on 127.0.0.1, not a trust decision, so it then checks only that TLS answers."""
    try:
        return ssl.create_default_context(cafile=str(caddy_ca(install)))
    except PermissionError:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        return context


def https_get(install: Install, path: str, timeout: float = 10) -> tuple[int, bytes]:
    """Through Caddy on 127.0.0.1 (HTTPS port) with the configured name, checking the certificate with Caddy's CA."""
    port = install.services.https_port
    context = _caddy_context(install)
    raw = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    connection = http.client.HTTPConnection(install.ops.host, port, timeout=timeout)
    try:
        connection.sock = context.wrap_socket(raw, server_hostname=install.ops.host)
        host = install.ops.host if port == 443 else f"{install.ops.host}:{port}"
        connection.request("GET", path, headers={"Host": host})
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def ready(install: Install, name: str) -> bool:
    try:
        if name == PG:
            return database.ready(install)
        if name == BACKEND:
            return http_status(BACKEND_PORT, "/api/v1/health/live") == 200
        if name == FRONTEND:
            return http_status(FRONTEND_PORT, "/") < 500
        if name == CADDY:
            return https_get(install, "/api/v1/health/live")[0] == 200
    except (OSError, http.client.HTTPException, ssl.SSLError):
        return False
    raise ValueError(name)


# --- start / stop -----------------------------------------------------------------------------------------------


def check_disk(install: Install) -> backup_disk.DiskCheck:
    return backup_disk.verify(install.services.backup_disk_root, install.services.backup_disk_id, install.pg_data)


def leftovers(install: Install) -> pg_leftovers.Scan:
    """What is left of an earlier PostgreSQL instance of DistriCom: looked at, never stopped or killed."""
    return pg_leftovers.scan(install.pg_data, install.pg_bin("postgres"))


def _refuse_with_leftovers(install: Install) -> None:
    """Before a start of PostgreSQL (the service not running): the segment of DistriCom's data directory still in
    use means the start would fail, so it is refused with the processes named, and nothing is killed."""
    found = leftovers(install)
    if found.blocks:
        log.critical("postgresql_start_refused", extra={"reason": "leftover_processes", "leftovers": found.record()})
        raise PostgresStartError(f"PostgreSQL not started: {found.describe()}", found, refused_before_start=True)
    if found.segment is pg_leftovers.Segment.UNKNOWN or found.unverified:
        log.warning("postgresql_leftovers_uncertain", extra={"leftovers": found.record()})
    elif found.ours:  # e.g. a disposable instance on another data directory: same binary, not in the way
        log.info("postgresql_runtime_processes", extra={"leftovers": found.record()})


def _start_failed(install: Install, name: str, message: str, state: State) -> ServicesError:
    """The error of a start that did not end ready; for PostgreSQL stopped, with what an administrator needs."""
    if name != PG:
        return ServicesError(message)
    if state is not State.STOPPED:  # an instance may still be running: blaming leftovers could be false
        return PostgresStartError(f"{message}; earlier instance not checked ({state.name})", None,
                                  refused_before_start=False)  # fmt: skip
    found = leftovers(install)
    log.error("postgresql_start_failed", extra={"leftovers": found.record()})
    if found.blocks or found.ours or found.unverified or found.segment is pg_leftovers.Segment.UNKNOWN:
        detail = found.describe()
    else:
        detail = "no process of an earlier instance found: PostgreSQL's reason is in the Application event log"
    return PostgresStartError(f"{message}: {detail}", found, refused_before_start=False)


def _start(install: Install, name: str) -> None:
    state_dir = install.layout.state
    if name == PG:
        refused = wal_phase.refusal(state_dir, "the start of PostgreSQL")  # W2-C10: it stays stopped during repo2
        if refused:
            log.error("postgresql_start_refused", extra={"reason": "c10_network_phase"})
            raise ServicesError(refused)
        disk = check_disk(install)
        if not disk.ok:
            log.error("postgresql_start_refused", extra={"reason": disk.code, "detail": disk.detail})
            raise ServicesError(disk.describe())
    current = winservice.status(name)
    if current.state is State.MISSING:
        raise ServicesError(f"{name} is not installed")
    started = time.monotonic()
    if current.state is not State.RUNNING:
        if name == PG:
            try:
                pg_maintenance.before_start(state_dir)  # W2-C10: never start with autovacuum suspended
            except pg_maintenance.SuspensionError as exc:
                log.critical("postgresql_start_refused", extra={"reason": "autovacuum_file", "detail": str(exc)})
                raise ServicesError(f"PostgreSQL not started: {exc}") from exc
            _refuse_with_leftovers(install)  # incident C10-4: a start that would fail is not attempted
        log.info("service_starting", extra={"service": name})
        winservice.start(name)
        winservice.wait_for(name, {State.RUNNING, State.STOPPED}, START_SECONDS)
    deadline = started + START_SECONDS
    while not ready(install, name):
        state = winservice.status(name).state
        if state is not State.RUNNING and state is not State.START_PENDING:
            raise _start_failed(install, name, f"{name} stopped while starting ({state.name})", state)
        if time.monotonic() > deadline:
            raise _start_failed(install, name, f"{name} did not become ready in {START_SECONDS} s", state)
        time.sleep(1)
    log.info("service_ready", extra={"service": name, "seconds": round(time.monotonic() - started, 1)})
    if name == PG:
        _autovacuum_after_start(install)


def _autovacuum_after_start(install: Install) -> None:
    """W2-C10: with a suspension journal, the effective value after the start must be the original one (read by the
    operations role, no superuser). If not, the journal stays and keeps the application blocked (an administrator's
    resume restores it with a reload); PostgreSQL is not stopped for it."""
    state_dir = install.layout.state
    if pg_maintenance.read_journal(state_dir) is None:
        return
    ops_user, ops_password, ops_db = install.ops_database

    def show() -> str:
        rows = database.query(install, "SHOW autovacuum;", role=ops_user, password=ops_password, dbname=ops_db)
        return rows[0] if rows else ""

    try:
        pg_maintenance.verify_after_start(state_dir, show)
    except Exception as exc:  # the journal stays: the application stays blocked; PostgreSQL keeps running
        reason = str(exc) if isinstance(exc, pg_maintenance.SuspensionError) else type(exc).__name__
        log.critical("autovacuum_not_restored", extra={"reason": reason})


def start_chain(install: Install, until: str = CADDY) -> None:
    """PostgreSQL (after the disk check), backend, frontend and Caddy; each one after the previous is ready."""
    for name in CHAIN:
        _start(install, name)
        if name == until:
            return


def _stop(name: str) -> None:
    current = winservice.status(name)
    if current.state in (State.MISSING, State.STOPPED):
        return
    log.info("service_stopping", extra={"service": name})
    started = time.monotonic()
    winservice.stop(name)
    winservice.wait_for(name, {State.STOPPED}, STOP_SECONDS)
    log.info("service_stopped", extra={"service": name, "seconds": round(time.monotonic() - started, 1)})


def stop_chain(install: Install) -> None:
    """Reverse order: Caddy, frontend, backend, and PostgreSQL last, once no application session is left."""
    for name in reversed(CHAIN):
        if name == PG and winservice.status(PG).state is State.RUNNING:
            deadline = time.monotonic() + 30
            sessions = database.app_connections(install)
            while sessions and time.monotonic() < deadline:
                time.sleep(1)
                sessions = database.app_connections(install)
            log.info("postgresql_sessions_before_stop", extra={"application_sessions": sessions})
        _stop(name)


def stop_all(install: Install) -> None:
    if winservice.config(STACK) is not None:
        _stop(STACK)  # the stack stops the chain itself, in order
    stop_chain(install)


# The supervisor's own word on a start: written by DistriComStack (``supervise``), read by ``start_stack``.
# ``start-request.json`` carries a new nonce for each ``services start``; the supervisor copies it into
# ``supervisor.json`` with its phase, so a record of an earlier run (another nonce) is never taken for this one.
START_REQUEST = "start-request.json"
SUPERVISOR_STATE = "supervisor.json"


def _write_json(path: Path, data: dict[str, object]) -> None:
    write_atomic(path, json.dumps(data).encode("utf-8"))


def _read_json(path: Path) -> dict[str, object] | None:
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def operations_lock(install: Install, operation: str) -> OperationLock:
    return OperationLock(install.layout.state, operation)


def _window(install: Install) -> MaintenanceWindow:
    return MaintenanceWindow(install.layout.state, OperationsLog(install.layout.state / "operations.jsonl"))


def blockers(install: Install, candidate_ok: bool = False) -> tuple[str, ...]:
    """Why the application must not start now (``safety.start_blockers``); empty when it may. ``candidate_ok``:
    a write block journal in ``closed_complete`` is left to the supervisor, which may recover it (C9-B)."""
    return start_blockers(_window(install), install.ops.maintenance_max_minutes, candidate_ok=candidate_ok)


def _locked(install: Install, operation: str) -> OperationLock:
    try:
        return operations_lock(install, operation).acquire(timeout=LOCK_SECONDS)
    except LockBusy as exc:
        raise ServicesError(str(exc)) from exc


def _refuse_if_blocked(operation: str, reasons: tuple[str, ...]) -> None:
    if reasons:
        log.error("start_refused", extra={"operation": operation, "reasons": list(reasons)})
        raise ServicesError(f"{operation} refused: " + "; ".join(reasons))


def start_direct(install: Install, until: str = CADDY) -> None:
    """``services start --direct`` (administrator): the chain without the stack, under the lock and the check."""
    with _locked(install, "services_start_direct"):
        _refuse_if_blocked("services start --direct", blockers(install))
        start_chain(install, until)


def stop_services(install: Install, cancel_wait_seconds: float | None = None) -> None:
    """``services stop``: under the lock. Stopping is always allowed, even with an unsafe state: it only moves
    towards safety, and refusing it would leave an operator unable to stop a blocked installation.

    W2-C6 (design AB): first the heavy backup tasks are asked to stop, with the bounded wait outside the lock
    (``tasklock.quiesce``). The C9-A guarantee above is kept: if a task does not confirm in time, the stop goes on
    and says so. That is safe for the copies: a task stopped by the stop of PostgreSQL fails before publishing,
    and nothing published earlier is touched."""
    wait = tasklock.DEFAULT_CANCEL_WAIT_SECONDS if cancel_wait_seconds is None else cancel_wait_seconds
    stopped: tasklock.Quiesce | None = None
    try:
        stopped = tasklock.quiesce(install.layout.state, "services_stop", "services stop", wait,
                                   lock_seconds=LOCK_SECONDS)  # fmt: skip
    except LockBusy as exc:
        raise ServicesError(str(exc)) from exc  # the stop itself needs the lock too (C9-A, unchanged)
    except Exception as exc:  # an unsafe state never prevents the stop
        log.warning("backup_tasks_not_asked_before_stop", extra={"error": type(exc).__name__})
    if stopped is not None:
        (log.info if stopped.stopped else log.warning)("backup_tasks_before_stop", extra={"detail": stopped.describe()})
    with _locked(install, "services_stop") as lock:
        try:
            stop_all(install)
        finally:
            if stopped is not None:
                stopped.request.clear(lock)  # its own request only


def supervisor_state(install: Install) -> dict[str, object] | None:
    return _read_json(install.layout.state / SUPERVISOR_STATE)


def _own_service_pid() -> int:
    try:
        return winservice.status(STACK).pid
    except ServiceError:
        return 0


def _record_phase(
    install: Install, run: dict[str, object], phase: str, reason: str | None = None, **extra: object
) -> None:
    _write_json(install.layout.state / SUPERVISOR_STATE, {**run, "phase": phase, "reason": reason, **extra})


def _note_leftovers(install: Install, found: pg_leftovers.Scan | None) -> None:
    """The supervisor's state carries the last diagnosis of an earlier instance (``None`` once PostgreSQL runs)."""
    record = supervisor_state(install) or {}
    value = found.record() if found is not None else None
    if record.get("postgresql_leftovers") != value:
        _write_json(install.layout.state / SUPERVISOR_STATE, {**record, "postgresql_leftovers": value})


def _pending_request(install: Install) -> str | None:
    """The nonce of a start that was requested and that the supervisor has not answered yet, if any."""
    request = (_read_json(install.layout.state / START_REQUEST) or {}).get("nonce")
    record = supervisor_state(install) or {}
    if request and (record.get("request") != request or record.get("phase") == "starting"):
        return str(request)
    return None


def start_stack(install: Install, poll_seconds: float = 1, timeout: float | None = None) -> None:
    """The normal start: the stack service, which checks the disk and starts the chain.

    Done only when the supervisor of *this* start says the whole chain is running (its record carries the nonce
    this call wrote; an older record never counts) and Caddy answers with its certificate verified. No fixed
    waits: it polls until then, and fails when the stack stops, reports a failed start, or the timeout passes.
    If the stack is already running there is no new start: the record must be the one of the live service
    (its WinSW process id), never one left by an earlier run."""
    with _locked(install, "services_start"):
        # The early check; the supervisor's counts. A closed_complete journal goes on: only the supervisor may
        # recover it (with its evidence), and it answers blocked otherwise.
        _refuse_if_blocked("services start", blockers(install, candidate_ok=True))
        current = winservice.status(STACK)
        if current.state is State.RUNNING:
            pending = _pending_request(install)
            if pending:
                # Another ``services start`` started the stack and its supervisor has not answered yet: two
                # starters must never both wait on one start.
                raise ServicesError(f"services start refused: another start is in progress (request {pending})")
            live = current.pid
            nonce = None
        elif current.state is not State.STOPPED:
            raise ServicesError(f"services start refused: {STACK} is {current.state.name}")
        else:
            nonce = uuid.uuid4().hex
            _write_json(install.layout.state / START_REQUEST, {"nonce": nonce})
            log.info("services_start_requested", extra={"request": nonce})
            # Asked of the Service Control Manager with the lock held, so no other start can overwrite the request
            # in between. StartService does not wait for the supervisor (WinSW reports running once it launched
            # it), so this is not a wait for another process on the lock.
            winservice.start(STACK)
    # Released here, before waiting: the supervisor needs the lock, and nobody waits for it while holding it.
    if nonce is None:
        log.info("services_start_already_running", extra={"service_pid": live})

        def ours(record: dict[str, object]) -> bool:
            return record.get("service_pid") == live
    else:

        def ours(record: dict[str, object]) -> bool:
            return record.get("request") == nonce

    limit = timeout if timeout is not None else install.services.backup_disk_wait_seconds + START_SECONDS * len(CHAIN)
    deadline = time.monotonic() + limit
    while True:
        record = supervisor_state(install)
        if record and ours(record):
            if record.get("phase") == "failed":
                raise ServicesError(f"{STACK} could not start the services ({record.get('reason')}): see logs\\ops.log")
            if record.get("phase") == "blocked":
                log.error("services_start_blocked", extra={"request": nonce, "reason": record.get("reason")})
                raise ServicesError(f"{STACK} is blocked, the application was not started: {record.get('reason')}")
            if record.get("phase") == "running" and ready(install, CADDY):
                log.info("services_start_done", extra={"request": nonce})
                return
        if winservice.status(STACK).state is State.STOPPED:
            raise ServicesError(f"{STACK} stopped while starting: see logs\\ops.log")
        if time.monotonic() > deadline:
            raise ServicesError("the services did not become ready in time")
        time.sleep(poll_seconds)


def status_report(install: Install) -> dict[str, object]:
    services: dict[str, object] = {}
    for name in ALL:
        current = winservice.status(name)
        cfg = winservice.config(name)
        services[name] = {
            "state": current.state.name,
            "account": cfg.account if cfg else None,
            "start_type": cfg.start_type if cfg else None,
            "depends": list(cfg.dependencies) if cfg else [],
        }
    disk = check_disk(install)
    record = supervisor_state(install) or {}
    supervisor = {"phase": record.get("phase"), "reason": record.get("reason"), "request": record.get("request"),
                  "postgresql_leftovers": record.get("postgresql_leftovers")}  # fmt: skip
    try:
        journal = write_block.read_journal(install.layout.state)
        block = {"state": journal.state.value, "operation": journal.owner, "step": journal.step}
    except write_block.JournalError as exc:
        block = {"state": "unreadable", "reason": str(exc)}
    return {"services": services, "backup_disk": {"ok": disk.ok, "code": disk.code}, "supervisor": supervisor,
            "write_block": block}  # fmt: skip


# --- supervisor (the DistriComStack service) -------------------------------------------------------------------


def _automatic_resume(install: Install, lock: OperationLock) -> tuple[str, ...]:
    """The automatic recovery of a ``closed_complete`` journal (C9-B), with the supervisor's lock: the evidence
    with PostgreSQL still stopped, then PostgreSQL alone, then ``write_block.resume``. The reasons left: empty
    only when writes were resumed and nothing else stands in the way."""
    try:
        write_block.resume(
            install, lock, "recuperación automática tras un cierre completo", automatic=True,
            account="DistriComStack", start_postgresql=lambda: start_chain(install, until=PG),
        )  # fmt: skip
    except Exception as exc:  # any failure, persistence included, keeps the application down
        reason = (
            str(exc)
            if isinstance(exc, write_block.WriteBlockError | ServicesError | ServiceError)
            else (type(exc).__name__)
        )
        log.critical("automatic_resume_failed", extra={"reason": reason})
        return (f"automatic recovery refused: {reason}", *blockers(install))
    return blockers(install)


def _decide_and_start(
    install: Install, run: dict[str, object], stop: threading.Event, poll_seconds: float, lock: OperationLock
) -> int | None:
    """Holding the lock: the check that counts, the disk, then the chain or PostgreSQL alone. ``None`` = watch."""
    deadline = time.monotonic() + install.services.backup_disk_wait_seconds
    disk = check_disk(install)
    while not disk.ok:
        if time.monotonic() >= deadline or stop.is_set():
            log.error("postgresql_start_refused", extra={"reason": disk.code, "detail": disk.detail})
            _record_phase(install, run, "failed", f"backup disk {disk.code}")
            return 3
        log.warning("backup_disk_waiting", extra={"reason": disk.code})
        stop.wait(poll_seconds)
        disk = check_disk(install)
    reasons = blockers(install)  # the check that counts: with the lock held, nothing can begin until the phase
    if reasons and blockers(install, candidate_ok=True) == ():  # only a closed_complete journal: try to recover
        reasons = _automatic_resume(install, lock)
    try:
        start_chain(install, until=PG if reasons else CADDY)
    except (ServicesError, ServiceError) as exc:
        log.error("services_start_failed", extra={"reason": str(exc)})
        stop_chain(install)
        if isinstance(exc, PostgresStartError):  # incident C10-4: the administrator reads why in the status
            found = exc.scan.record() if exc.scan is not None else None
            _record_phase(install, run, "failed", f"a service did not start: {exc}", postgresql_leftovers=found)
        else:
            _record_phase(install, run, "failed", "a service did not start")
        return 4
    if reasons:
        # A resume interrupted after ALLOW_CONNECTIONS true: the flag back to false, the rest for a resume.
        secured = write_block.secure_interrupted_resume(install)
        if secured is not None:
            reasons = (*reasons, f"interrupted resume: {secured}")
        log.error("supervisor_blocked", extra={"reasons": list(reasons)})
        _record_phase(install, run, "blocked", "; ".join(reasons))
        return None
    log.info("services_running")
    _record_phase(install, run, "running")  # after every service_ready, Caddy's included
    return None


def _pg_restart_allowed(install: Install) -> tuple[OperationLock | None, str]:
    """The lock for an automatic PostgreSQL restart, or why not (Enzo 2026-11-17, conservative policy).

    The supervisor restarts PostgreSQL by itself only when nothing says the stop could have been deliberate: the
    lock is free **and** ``blockers`` is empty, the same check as a start of the application. So a maintenance
    window open, overdue or unreadable, an unreadable or invalid operations record, or an operation incomplete
    or uncertain all hold the restart back, also when ``maintenance.json`` is missing (the window is removed
    before its operation's end is written). Only an operator brings PostgreSQL back then, by a new start of
    ``DistriComStack``, which leaves the application down while the reasons stand (``blocked``)."""
    lock = operations_lock(install, "supervisor_postgresql_restart")
    try:
        lock.acquire(timeout=0)
    except LockBusy as exc:
        return None, str(exc)
    reasons = blockers(install)
    if reasons:
        lock.release()
        return None, "; ".join(reasons)
    return lock, ""


def _watch(install: Install, stop: threading.Event, poll_seconds: float) -> None:
    restarts: list[float] = []
    disk_ok = True
    held_back = ""
    next_disk_check = time.monotonic() + 60
    while not stop.wait(poll_seconds):
        if time.monotonic() >= next_disk_check:
            next_disk_check = time.monotonic() + 60
            disk = check_disk(install)
            if disk.ok != disk_ok:
                (log.info if disk.ok else log.critical)(
                    "backup_disk_back" if disk.ok else "backup_disk_lost", extra={"reason": disk.code}
                )
                disk_ok = disk.ok
        if winservice.status(PG).state is not State.STOPPED:
            held_back = ""
            continue
        now = time.monotonic()
        restarts = [t for t in restarts if now - t < PG_RESTART_WINDOW_SECONDS]
        if len(restarts) >= PG_RESTARTS:
            log.critical("postgresql_not_restarted", extra={"reason": "restart limit reached"})
            stop.wait(60)
            continue
        lock, why = _pg_restart_allowed(install)
        if lock is None:
            if why != held_back:  # once per cause, not every poll
                log.warning("postgresql_not_restarted", extra={"reason": why})
                held_back = why
            continue
        try:
            found = leftovers(install)
            if found.blocks:  # incident C10-4: no restart while an earlier instance holds the segment
                why = f"PostgreSQL not started: {found.describe()}"
                if why != held_back:  # once per cause; an administrator ends the process, then it restarts
                    log.critical("postgresql_not_restarted", extra={"reason": why, "leftovers": found.record()})
                    _note_leftovers(install, found)
                    held_back = why
                continue
            held_back = ""
            log.error("postgresql_stopped_unexpectedly", extra={"restarts_last_hour": len(restarts)})
            restarts.append(now)
            try:
                _start(install, PG)
                log.info("postgresql_restarted")
                _note_leftovers(install, None)
            except (ServicesError, ServiceError) as exc:
                log.critical("postgresql_not_restarted", extra={"reason": str(exc)})
                if isinstance(exc, PostgresStartError) and exc.scan is not None:
                    _note_leftovers(install, exc.scan)
        finally:
            lock.release()


def supervise(install: Install, stop: threading.Event | None = None, poll_seconds: float = 5) -> int:
    """Run by ``DistriComStack``. Exit codes: 0 stopped on request, 3 backup disk unavailable, 4 start failed.

    Takes the operations lock (bounded wait) and, holding it, decides: with ``blockers`` it starts **only
    PostgreSQL** (needed for a recovery) and records ``blocked`` with the reasons; without them it starts the
    chain and records ``running``. It releases the lock once the phase is recorded. If it cannot get the lock it
    starts nothing and records ``blocked``. Retrying, a reboot or an expired wait never lift ``blocked``: only an
    explicit operation that resolves the state, then a new start.

    Waits up to ``BACKUP_DISK_WAIT_SECONDS`` for the disk (it may mount after the services start), then watches
    PostgreSQL: after an unexpected stop it re-checks the disk and restarts it, at most ``PG_RESTARTS`` times an
    hour, and **never** while the lock is held or ``blockers`` is not empty: a window open, overdue or unreadable,
    or an operation incomplete or uncertain (a day close or an update may have stopped it on purpose,
    ``_pg_restart_allowed``). Starting PostgreSQL in ``blocked`` at the start of the stack is different: it
    follows a start of ``DistriComStack`` (Windows' boot or an operator), keeps the application down, and is what
    lets a recovery connect. A disk lost while running is a critical log entry; PostgreSQL keeps
    running (ADR 013) and the monitor (C8) alerts. On Ctrl+C (service stop) the chain stops in reverse order."""
    stop = stop or threading.Event()

    def on_signal(signum: int, frame: object) -> None:
        stop.set()

    for name in ("SIGINT", "SIGBREAK", "SIGTERM"):
        if hasattr(signal, name) and threading.current_thread() is threading.main_thread():
            signal.signal(getattr(signal, name), on_signal)

    request = _read_json(install.layout.state / START_REQUEST) or {}
    run: dict[str, object] = {
        "run": uuid.uuid4().hex,
        "request": request.get("nonce"),
        "pid": os.getpid(),
        # The WinSW process the Service Control Manager reports for this service: how a later ``services start``
        # tells the record of the live run from one left by an earlier run (the parent is uv's launcher).
        "service_pid": _own_service_pid(),
    }
    _record_phase(install, run, "starting")
    log.info("supervisor_started", extra={"release": install.release, "run": run["run"]})
    lock = operations_lock(install, "supervisor_start")
    try:
        lock.acquire(timeout=SUPERVISOR_LOCK_SECONDS)
    except LockBusy as exc:
        log.error("supervisor_blocked", extra={"reason": str(exc)})
        _record_phase(install, run, "blocked", str(exc))
    else:
        try:
            code = _decide_and_start(install, run, stop, poll_seconds, lock)
        finally:
            lock.release()
        if code is not None:
            return code
    _watch(install, stop, poll_seconds)
    log.info("supervisor_stopping")
    _record_phase(install, run, "stopping")
    stop_chain(install)
    log.info("supervisor_stopped")
    _record_phase(install, run, "stopped")
    return 0
