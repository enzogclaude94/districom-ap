"""F1.8: two people acting on the same thing at the same moment (docs/IMPORTS.md §7.5). Exactly one wins, the other
gets a 409 that says why, and the effect happens once: no silent overwrite, no double write.

Each race starts both sides together on their own connection; whichever gets the row lock first wins, so the tests
check the outcome as a set, not who won. The confirmations of one import type and the mapping decisions have their
own race tests (`test_imports_pipeline.py`, `test_mapping_review.py`)."""

import threading
from collections.abc import Callable
from datetime import date
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

import app.api.v1.router  # noqa: F401  (installs the modules: import types, quality codes and resolvers)
from app.core.config import get_settings
from app.core.errors import AppError
from app.db.session import get_db
from app.modules.commercial.config import service as config
from app.modules.commercial.config.models import ZoneClassificationRule
from app.modules.commercial.config.seed import seed_config
from app.modules.commercial.no_purchase.models import NoPurchaseEvent
from app.platform.audit.models import AuditEvent
from app.platform.auth.models import User
from app.platform.customers import service as customers
from app.platform.customers.models import Customer
from app.platform.imports import service
from app.platform.imports.models import ImportJob
from app.platform.imports.registry import Decision
from app.platform.quality import review
from app.platform.quality.models import DataQualityIssue
from tests.modules.commercial.axum import NO_PURCHASE, axum_file, visit
from tests.modules.commercial.store_sys import CUSTOMERS, analyze, customer, customers_file, run

D1 = date(2026, 10, 20)


@pytest.fixture
def operator(db: Session, make_user, grant) -> User:  # type: ignore[no-untyped-def]
    user = make_user(email="operator@districom.test", role="viewer")
    grant("operator", "commercial", "operator")
    seed_config(db)
    db.refresh(user)
    run(db, user, customers_file([customer(1, "ALMACEN UNO"), customer(2, "KIOSCO DOS")]), CUSTOMERS, snapshot_date=D1)
    return user  # type: ignore[no-any-return]


@pytest.fixture
def admins(make_user) -> tuple[User, User]:  # type: ignore[no-untyped-def]
    return (
        make_user(email="admin1@districom.test", role="admin"),
        make_user(email="admin2@districom.test", role="admin"),
    )


def race(user_ids: tuple[int, int], act: Callable[[Session, User, int], Any]) -> list[str]:
    """Both sides start together, each on its own session; returns "ok" or the error code of each."""
    start = threading.Barrier(2)
    results: list[str] = []

    def side(index: int) -> None:
        session = next(get_db())
        try:
            user = session.get_one(User, user_ids[index])
            start.wait(10)
            act(session, user, index)
            session.commit()
            results.append("ok")
        except AppError as exc:
            session.rollback()
            results.append(exc.code)
        finally:
            session.close()

    threads = [threading.Thread(target=side, args=(i,)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    return sorted(results)


def audited(db: Session, event_type: str, entity_id: int) -> int:
    db.expire_all()
    return (
        db.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(AuditEvent.event_type == event_type, AuditEvent.entity_id == str(entity_id))
        )
        or 0
    )


def axum(day: date = D1) -> bytes:
    return axum_file(
        [("01", [visit(1, "ALMACEN UNO", "CERRADO", day=day), visit(2, "KIOSCO DOS", "CERRADO", day=day)])]
    )


def test_two_admins_deciding_the_same_axum_overlap_apply_it_once(
    db: Session, operator: User, admins: tuple[User, User]
) -> None:
    run(db, operator, axum(), NO_PURCHASE)
    pending = analyze(db, operator, axum_file([("01", [visit(1, "ALMACEN UNO", "SIN DINERO", day=D1)])]), NO_PURCHASE)
    decisions = (Decision("replace", "Corrige el día"), Decision("additional", "Es otro relevamiento"))

    outcome = race(
        (admins[0].id, admins[1].id),
        lambda s, user, i: service.confirm(s, user, get_settings(), pending.id, decisions[i]),
    )

    assert outcome == ["import_job_not_pending", "ok"]
    db.expire_all()
    job = db.get_one(ImportJob, pending.id)
    assert job.status in ("completed", "completed_with_warnings")
    count = lambda status: db.scalar(  # noqa: E731
        select(func.count()).select_from(NoPurchaseEvent).where(NoPurchaseEvent.status == status)
    )
    # One decision applied, never both: replace leaves 1 active (2 superseded), additional leaves 3 active.
    assert (count("ACTIVE"), count("SUPERSEDED")) in ((1, 2), (3, 0))


def test_two_people_closing_the_same_quality_issue_close_it_once(
    db: Session, operator: User, admins: tuple[User, User]
) -> None:
    run(db, operator, axum(), NO_PURCHASE)  # salesperson 01 has no mapping yet: an open issue
    issue = db.scalars(select(DataQualityIssue).where(DataQualityIssue.status == "open")).first()
    assert issue is not None
    statuses = ("ignored", "resolved")

    outcome = race(
        (operator.id, admins[0].id),
        lambda s, user, i: review.decide(s, user, issue.id, statuses[i], note=f"Decisión {i}"),
    )

    assert outcome == ["issue_not_open", "ok"]
    db.expire_all()
    closed = db.get_one(DataQualityIssue, issue.id)
    assert closed.status in statuses
    assert audited(db, "platform.quality.ignored", issue.id) + audited(db, "platform.quality.resolved", issue.id) == 1


def test_two_admins_saving_the_same_master_version_never_overwrite_each_other(
    db: Session, operator: User, admins: tuple[User, User]
) -> None:
    rule = db.scalars(select(ZoneClassificationRule).order_by(ZoneClassificationRule.id)).first()
    assert rule is not None
    seen = rule.updated_at
    priorities = (rule.priority + 10, rule.priority + 20)

    outcome = race(
        (admins[0].id, admins[1].id),
        lambda s, user, i: config.update_rule(
            s, user, rule.id, {"priority": priorities[i], "reason": f"Ajuste {i}", "expected_updated_at": seen}
        ),
    )

    assert outcome == ["changed_meanwhile", "ok"]
    db.expire_all()
    assert db.get_one(ZoneClassificationRule, rule.id).priority in priorities
    assert audited(db, "commercial.config.zone_rule_updated", rule.id) == 1


def test_two_admins_flagging_the_same_customer_never_overwrite_each_other(
    db: Session, operator: User, admins: tuple[User, User]
) -> None:
    target = db.scalars(select(Customer).order_by(Customer.id)).first()
    assert target is not None
    seen = target.updated_at

    outcome = race(
        (admins[0].id, admins[1].id),
        lambda s, user, i: customers.set_flags(
            s,
            user,
            target.id,
            is_generic=True if i == 0 else None,
            active=False if i == 1 else None,
            reason=f"Decisión {i}",
            expected_updated_at=seen,
        ),
    )

    assert outcome == ["changed_meanwhile", "ok"]
