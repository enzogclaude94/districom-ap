"""F1.8: the demo goes through the real pipelines and the same seed gives the same result (docs/IMPORTS.md §7.6)."""

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

import app.api.v1.router  # noqa: F401  (installs the modules: import types, quality codes and resolvers)
from app.core.config import get_settings
from app.modules.commercial.demo.generator import DemoError, build_world, fingerprint, generate
from app.modules.commercial.sales.models import SaleLine
from app.platform.customers.models import Customer
from app.platform.imports.models import ImportJob, ImportRow
from app.platform.quality.models import DataQualityIssue
from tests.conftest import reset_database

SMALL = {"n_customers": 30, "n_products": 12}


def open_codes(db: Session) -> set[str]:
    return set(db.scalars(select(DataQualityIssue.code).where(DataQualityIssue.status == "open")))


def test_the_demo_goes_through_the_pipelines_and_the_same_seed_gives_the_same_result(db: Session, make_user) -> None:  # type: ignore[no-untyped-def]
    first = generate(db, make_user(), get_settings(), seed=7, **SMALL)

    assert set(first.jobs.values()) <= {"completed", "completed_with_warnings"}
    assert len(first.jobs) == 7
    # Every fact came from a staged row of a confirmed job: nothing was inserted by hand.
    assert db.scalar(select(func.count()).select_from(SaleLine).where(SaleLine.import_row_id.is_(None))) == 0
    assert db.scalar(select(func.count()).select_from(ImportRow)) > first.counts["sale_lines"]
    assert first.counts["sale_lines"] > 0
    assert first.counts["no_purchase_events"] > 0
    assert first.counts["documents"] > 0
    # What Calidad shows, open and closed.
    assert {
        "commercial.zone.unconfigured",
        "commercial.seller.unmapped",
        "commercial.axum_salesperson.unmapped",
        "commercial.document.unclassified_type",
        "commercial.no_purchase.reason_unmapped",
        "commercial.customer.missing_from_master",
    } <= open_codes(db)
    closed = set(db.scalars(select(DataQualityIssue.status).where(DataQualityIssue.status != "open")))
    assert closed == {"resolved", "ignored"}
    assert db.scalar(select(func.count()).select_from(Customer).where(Customer.is_generic.is_(True))) == 1

    with pytest.raises(DemoError):  # never over data that is already there
        generate(db, make_user(email="other@districom.test"), get_settings(), seed=7, **SMALL)

    db.rollback()  # the session holds no lock while the database is emptied
    with db.get_bind().begin() as conn:  # type: ignore[union-attr]
        reset_database(conn)
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(ImportJob)) == 0
    again = generate(db, make_user(), get_settings(), seed=7, **SMALL)
    assert again.fingerprint == first.fingerprint
    assert again.counts == first.counts
    assert fingerprint(db)[0] == first.fingerprint


def test_another_seed_is_another_world_and_the_same_seed_the_same_one() -> None:
    assert build_world(7, 30, 12).sales == build_world(7, 30, 12).sales
    assert build_world(7, 30, 12).sales != build_world(8, 30, 12).sales


def test_the_demo_never_runs_in_production(db: Session, make_user) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(DemoError):
        generate(db, make_user(), get_settings().model_copy(update={"app_env": "production"}), seed=1, **SMALL)
    assert db.scalar(select(func.count()).select_from(ImportJob)) == 0
