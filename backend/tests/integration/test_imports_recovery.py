"""F1.8: recovery from every failure of the import pipeline (docs/IMPORTS.md §7.3). Whatever fails, the job ends in a
state with a way out, nothing is half written, and the same file can be imported again safely:

- a reader or an adapter that raises while analyzing, and a staging that fails half way → `failed`, no staged row;
- a confirmation that fails, or whose outcomes break the contract → `failed`, nothing canonical (and its rollback);
- a process that died with the job `processing` → an admin marks it `interrupted` (screen or CLI), never a job that
  is still confirming;
- a file whose job failed → a new upload or a reprocess imports it, once.
"""

import io
from datetime import date, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

import app.api.v1.router  # noqa: F401  (composition root: installs the modules)
from app.core.config import Settings, get_settings
from app.core.errors import AppError
from app.core.logging import JsonFormatter
from app.db.session import get_db
from app.platform.audit.models import AuditEvent
from app.platform.auth.models import User
from app.platform.imports import service
from app.platform.imports.models import ImportJob, ImportRow
from tests.conftest import PASSWORD
from tests.imports.adapter import TYPE_KEY
from tests.imports.files import biff7_xls
from tests.imports.fixtures import SyntheticTypes

pytestmark = pytest.mark.usefixtures("synthetic_types")

REPORT = biff7_xls(
    [
        ["codigo", "nombre", "cantidad", "fecha"],
        [1001, "Almacén", 6, date(2026, 10, 23)],
        [1002, "Kiosco", 2, date(2026, 10, 23)],
        [1003, "Despensa", 1, date(2026, 10, 24)],
    ]
)


@pytest.fixture
def settings() -> Settings:
    return get_settings()


@pytest.fixture
def operator(db: Session, make_user, grant) -> User:  # type: ignore[no-untyped-def]
    user = make_user(email="operator@districom.test", role="viewer")
    grant("operator", "commercial", "operator")
    db.refresh(user)
    return user  # type: ignore[no-any-return]


@pytest.fixture
def module_admin(db: Session, make_user, grant) -> User:  # type: ignore[no-untyped-def]
    user = make_user(email="boss@districom.test", role="viewer")
    grant("boss", "commercial", "admin")
    db.refresh(user)
    return user  # type: ignore[no-any-return]


def upload(db: Session, user: User, settings: Settings, data: bytes = REPORT) -> ImportJob:
    return service.upload(db, user, settings, service.Upload(io.BytesIO(data), "items.xls", None), None)


def items(db: Session) -> int:
    count = db.scalar(text("SELECT count(*) FROM test_import_items")) or 0
    db.rollback()
    return count


def staged(db: Session, job_id: int) -> int:
    return db.scalar(select(func.count()).select_from(ImportRow).where(ImportRow.job_id == job_id)) or 0


def events(db: Session, job_id: int) -> list[str]:
    return list(
        db.scalars(select(AuditEvent.event_type).where(AuditEvent.entity_id == str(job_id)).order_by(AuditEvent.id))
    )


def interrupt(db: Session, job_id: int, *, minutes: int = 31) -> None:
    """What a process that died leaves behind: the job `processing`, untouched since."""
    db.execute(
        update(ImportJob)
        .where(ImportJob.id == job_id)
        .values(status="processing", updated_at=func.now() - timedelta(minutes=minutes))
    )
    db.commit()


def imports_again(db: Session, user: User, settings: Settings) -> None:
    """The way out: the same file imports, once; a third upload is a duplicate."""
    job = service.confirm(db, user, settings, upload(db, user, settings).id)
    assert job.status == "completed"
    assert items(db) == 3
    assert upload(db, user, settings).status == "duplicate"
    assert items(db) == 3


# --- analysis -----------------------------------------------------------------------------------------------------


def test_a_reader_that_raises_fails_the_job_instead_of_leaving_it_processing(  # type: ignore[no-untyped-def]
    db: Session, operator: User, settings: Settings, monkeypatch
) -> None:
    def broken(*_: Any) -> None:
        raise RuntimeError("reader bug")

    monkeypatch.setattr(service, "read_workbook", broken)
    job = upload(db, operator, settings)
    assert (job.status, job.failure_reason) == ("failed", "unexpected_error")
    assert staged(db, job.id) == 0
    monkeypatch.undo()
    imports_again(db, operator, settings)


def test_an_adapter_that_raises_while_analyzing_fails_the_job(  # type: ignore[no-untyped-def]
    db: Session, operator: User, settings: Settings, synthetic_types: SyntheticTypes, monkeypatch
) -> None:
    def broken(*_: Any) -> None:
        raise ValueError("adapter bug")

    monkeypatch.setattr(synthetic_types.items, "analyze", broken)
    job = upload(db, operator, settings)
    assert (job.status, job.failure_reason) == ("failed", "unexpected_error")
    assert staged(db, job.id) == 0
    monkeypatch.undo()
    imports_again(db, operator, settings)


def test_a_staging_that_fails_half_way_leaves_no_row_behind(  # type: ignore[no-untyped-def]
    db: Session, operator: User, settings: Settings, monkeypatch
) -> None:
    calls = {"n": 0}
    encode = service.encode_cells

    def fails_on_the_third_row(cells: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("staging bug")
        return encode(cells)

    monkeypatch.setattr(service, "STAGE_BATCH", 1)  # the first rows are already inserted when it fails
    monkeypatch.setattr(service, "encode_cells", fails_on_the_third_row)
    job = upload(db, operator, settings)
    assert (job.status, job.failure_reason) == ("failed", "unexpected_error")
    assert staged(db, job.id) == 0
    assert events(db, job.id)[-1] == "platform.import.failed"
    monkeypatch.undo()
    imports_again(db, operator, settings)


SECRET = "20-12345678-9 ALMACEN PRIVADO"  # what a row value looks like inside an exception message


@pytest.mark.parametrize("where", ["reader", "adapter"])
def test_a_failure_never_carries_the_rows_content_to_the_job_the_audit_or_the_logs(  # type: ignore[no-untyped-def]
    db: Session, operator: User, settings: Settings, synthetic_types: SyntheticTypes, monkeypatch, caplog, where: str
) -> None:
    def broken(*_: Any) -> None:
        raise ValueError(f"cannot parse {SECRET}")

    if where == "reader":
        monkeypatch.setattr(service, "read_workbook", broken)
    else:
        monkeypatch.setattr(synthetic_types.items, "analyze", broken)
    job = upload(db, operator, settings)
    assert job.status == "failed"
    shown = f"{job.failure_reason} {job.failure_detail}"
    payloads = db.scalars(select(AuditEvent.payload).where(AuditEvent.entity_id == str(job.id))).all()
    logged = [JsonFormatter().format(r) for r in caplog.records]
    assert any("import_" in line for line in logged)
    for text_ in (shown, str(payloads), *logged):
        assert "12345678" not in text_, text_
        assert "PRIVADO" not in text_, text_


# --- confirmation -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("knob", "value", "reason"),
    [
        ("fail_after_writes", 2, "unexpected_error"),
        ("structural_error_on_write", True, "source_conflict"),
        ("report_only", 1, "adapter_contract_violation"),
    ],
)
def test_a_confirmation_that_fails_writes_nothing_and_the_file_imports_again(
    db: Session,
    operator: User,
    settings: Settings,
    synthetic_types: SyntheticTypes,
    knob: str,
    value: Any,
    reason: str,
) -> None:
    setattr(synthetic_types.items.knobs, knob, value)
    job = service.confirm(db, operator, settings, upload(db, operator, settings).id)
    assert (job.status, job.failure_reason) == ("failed", reason)
    assert items(db) == 0
    assert all(r.outcome is None for r in db.scalars(select(ImportRow).where(ImportRow.job_id == job.id)))
    assert "platform.import.confirmed" not in events(db, job.id)
    setattr(synthetic_types.items.knobs, knob, None if knob != "structural_error_on_write" else False)
    imports_again(db, operator, settings)


def test_a_failed_job_is_reprocessed_and_applies_once(
    db: Session, operator: User, module_admin: User, settings: Settings, synthetic_types: SyntheticTypes
) -> None:
    synthetic_types.items.knobs.fail_after_writes = 1
    failed = service.confirm(db, operator, settings, upload(db, operator, settings).id)
    assert failed.status == "failed"
    synthetic_types.items.knobs.fail_after_writes = None
    again = service.confirm(db, module_admin, settings, service.reprocess(db, module_admin, settings, failed.id).id)
    assert (again.status, again.reprocess_of_job_id, again.rows_inserted) == ("completed", failed.id, 3)
    assert items(db) == 3
    assert db.get_one(ImportJob, failed.id).status == "failed"  # the original attempt stays as it was


# --- a process that died ------------------------------------------------------------------------------------------


def test_an_admin_marks_a_job_left_processing_as_interrupted(
    db: Session, operator: User, module_admin: User, settings: Settings
) -> None:
    job = upload(db, operator, settings)
    interrupt(db, job.id)  # the process died while confirming: claimed, nothing committed
    db.expire_all()
    assert service.can_recover(db, module_admin, db.get_one(ImportJob, job.id))
    assert not service.can_recover(db, operator, db.get_one(ImportJob, job.id))
    with pytest.raises(AppError) as error:
        service.recover_job(db, operator, job.id)
    assert error.value.status_code == 403
    recovered = service.recover_job(db, module_admin, job.id)
    assert (recovered.status, recovered.failure_reason) == ("failed", "interrupted")
    assert events(db, job.id)[-2:] == ["platform.import.recovered", "platform.import.failed"]
    assert items(db) == 0
    imports_again(db, operator, settings)


def test_a_job_that_may_still_be_running_is_never_marked_interrupted(
    db: Session, operator: User, module_admin: User, settings: Settings
) -> None:
    fresh = upload(db, operator, settings)
    interrupt(db, fresh.id, minutes=5)
    with pytest.raises(AppError) as error:
        service.recover_job(db, module_admin, fresh.id)
    assert error.value.code == "import_job_not_interrupted"

    pending = upload(db, operator, settings, biff7_xls([["codigo", "nombre", "cantidad"], [9, "x", 1]]))
    with pytest.raises(AppError) as error:
        service.recover_job(db, module_admin, pending.id)
    assert (error.value.code, error.value.details) == ("import_job_not_interrupted", {"status": "pending"})

    interrupt(db, fresh.id)
    holder = next(get_db())  # a confirmation of the type is running: it holds the type's lock
    try:
        holder.execute(
            text("SELECT pg_advisory_xact_lock(:ns, hashtext(:key))"), {"ns": service.LOCK_NAMESPACE, "key": TYPE_KEY}
        )
        with pytest.raises(AppError) as error:
            service.recover_job(db, module_admin, fresh.id)
        assert error.value.code == "import_in_progress"
        db.rollback()
    finally:
        holder.rollback()
        holder.close()
    assert service.recover_job(db, module_admin, fresh.id).failure_reason == "interrupted"


def test_the_cli_recovers_after_a_restart_too(db: Session, operator: User, settings: Settings) -> None:
    job = upload(db, operator, settings)
    interrupt(db, job.id)
    assert service.recover(db) == [job.id]
    db.expire_all()
    assert db.get_one(ImportJob, job.id).failure_reason == "interrupted"
    assert service.recover(db) == []  # nothing left: running it again is harmless


# --- reprocess ----------------------------------------------------------------------------------------------------


def test_one_open_job_per_file_so_a_reprocess_never_applies_twice(
    db: Session, operator: User, module_admin: User, settings: Settings
) -> None:
    original = service.confirm(db, operator, settings, upload(db, operator, settings).id)
    first = service.reprocess(db, module_admin, settings, original.id)
    with pytest.raises(AppError) as error:
        service.reprocess(db, module_admin, settings, original.id)
    assert (error.value.code, error.value.details) == ("import_file_in_progress", {"import_job_id": first.id})
    service.cancel(db, module_admin, first.id)
    second = service.confirm(db, module_admin, settings, service.reprocess(db, module_admin, settings, original.id).id)
    assert (second.rows_inserted, second.rows_unchanged) == (0, 3)
    assert items(db) == 3


# --- the screen ---------------------------------------------------------------------------------------------------


def test_the_screen_offers_the_recovery_only_to_an_admin(client: TestClient, make_user, grant, db: Session) -> None:  # type: ignore[no-untyped-def]
    def sign_in(name: str) -> TestClient:
        client.post("/api/v1/auth/logout")
        response = client.post("/api/v1/auth/login", json={"email": f"{name}@districom.test", "password": PASSWORD})
        assert response.status_code == 200, response.text
        return client

    for name, role in (("operator", "operator"), ("boss", "admin")):
        make_user(email=f"{name}@districom.test", role="viewer")
        grant(name, "commercial", role)
    sign_in("operator")
    job = client.post("/api/v1/imports", files={"file": ("items.xls", REPORT, "application/vnd.ms-excel")}).json()
    interrupt(db, job["id"])
    assert client.get(f"/api/v1/imports/{job['id']}").json()["can_recover"] is False
    assert client.post(f"/api/v1/imports/{job['id']}/recover").status_code == 403
    sign_in("boss")
    assert client.get(f"/api/v1/imports/{job['id']}").json()["can_recover"] is True
    done = client.post(f"/api/v1/imports/{job['id']}/recover")
    assert done.status_code == 200, done.text
    assert (done.json()["status"], done.json()["failure_reason"], done.json()["can_recover"]) == (
        "failed",
        "interrupted",
        False,
    )
