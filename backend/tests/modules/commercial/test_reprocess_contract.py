"""F1.8: the reprocess contract, per import type (docs/IMPORTS.md §7.2). A reprocess is a new job over the same stored
file, read with the current reader and adapter, that goes through every rule of its type like any import: it never
reinterprets history silently.

- masters: a snapshot applied again is `unchanged` and keeps what people decided (flags, categories); one older than
  the last applied snapshot fails without writing;
- documents: a document already loaded is a `duplicate` row, never written twice;
- sales: the same days are replaced (old lines `SUPERSEDED`, never deleted) and what changed since is recalculated
  (a product the master now knows);
- AXUM: overlaps itself, so an admin decides;
- twice in a row it gives the same canonical result; the original job stays as it was.
"""

from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

import app.api.v1.router  # noqa: F401  (installs the modules: import types and quality codes)
from app.core.config import get_settings
from app.core.errors import AppError
from app.modules.commercial.assignments.models import CustomerSalespersonAssignment, CustomerZoneAssignment
from app.modules.commercial.catalog import service as catalog
from app.modules.commercial.catalog.models import Product, ProductPrice
from app.modules.commercial.config.models import ProductCategory
from app.modules.commercial.config.seed import seed_config
from app.modules.commercial.documents.models import Document
from app.modules.commercial.no_purchase.models import NoPurchaseEvent
from app.modules.commercial.sales.models import SaleLine
from app.platform.audit.models import AuditEvent
from app.platform.auth.models import User
from app.platform.customers import service as customers
from app.platform.customers.models import Customer
from app.platform.imports import service
from app.platform.imports.models import ImportJob
from app.platform.imports.registry import Decision
from tests.modules.commercial.axum import NO_PURCHASE, axum_file, visit
from tests.modules.commercial.store_sys import (
    CUSTOMERS,
    DOCUMENTS,
    PRODUCTS,
    SALES,
    article,
    articles_file,
    confirm,
    customer,
    customers_file,
    document,
    documents_file,
    run,
    sale,
    sales_file,
)

D1, D2 = date(2026, 10, 20), date(2026, 10, 23)
MASTER = customers_file(
    [customer(101, "ALMACEN UNO"), customer(102, "KIOSCO DOS", zone="RUTA 02 - MAJU"), customer(103, "DESPENSA")]
)


@pytest.fixture
def operator(db: Session, make_user, grant) -> User:  # type: ignore[no-untyped-def]
    user = make_user(email="operator@districom.test", role="viewer")
    grant("operator", "commercial", "operator")
    seed_config(db)
    db.refresh(user)
    return user  # type: ignore[no-any-return]


@pytest.fixture
def admin(make_user) -> User:  # type: ignore[no-untyped-def]
    return make_user(email="admin@districom.test", role="admin")  # type: ignore[no-any-return]


def reprocess(db: Session, admin: User, job: ImportJob, decision: Decision | None = None) -> ImportJob:
    again = service.reprocess(db, admin, get_settings(), job.id)
    assert again.status == "pending", (again.status, again.failure_reason, again.failure_detail)
    return confirm(db, admin, again, decision)


def count(db: Session, model: Any, *where: Any) -> int:
    return db.scalar(select(func.count()).select_from(model).where(*where)) or 0


def unchanged_original(db: Session, job: ImportJob) -> None:
    """The original job is never touched by its reprocess, and the reprocess is on the record."""
    db.expire_all()
    before = db.get_one(ImportJob, job.id)
    assert before.status in ("completed", "completed_with_warnings")
    reprocessed = db.scalars(select(ImportJob).where(ImportJob.reprocess_of_job_id == job.id)).all()
    assert reprocessed
    assert all(r.file_id == job.file_id for r in reprocessed)
    audited = db.scalars(
        select(AuditEvent.entity_id).where(AuditEvent.event_type == "platform.import.reprocessed")
    ).all()
    assert {str(r.id) for r in reprocessed} <= set(audited)


def deterministic(db: Session, admin: User, job: ImportJob, state: Callable[[], Any], **kwargs: Any) -> None:
    """Reprocessing again gives the same canonical result as the first reprocess."""
    first = state()
    reprocess(db, admin, job, **kwargs)
    assert state() == first


# --- masters ------------------------------------------------------------------------------------------------------


def test_a_customer_master_reprocessed_is_unchanged_and_keeps_manual_flags(
    db: Session, operator: User, admin: User
) -> None:
    job = run(db, operator, MASTER, CUSTOMERS, snapshot_date=D1)
    generic = db.scalars(select(Customer).order_by(Customer.id)).first()
    assert generic is not None
    customers.set_flags(db, admin, generic.id, is_generic=True, active=None, reason="Consumidor final")
    history = (count(db, CustomerZoneAssignment), count(db, CustomerSalespersonAssignment))

    again = reprocess(db, admin, job)
    assert (again.rows_inserted, again.rows_updated, again.rows_unchanged) == (0, 0, 3)
    db.expire_all()
    assert db.get_one(Customer, generic.id).is_generic is True  # the source never rewrites a person's decision
    assert (count(db, CustomerZoneAssignment), count(db, CustomerSalespersonAssignment)) == history
    unchanged_original(db, job)


def test_an_older_snapshot_reprocessed_after_a_newer_one_fails_without_writing(
    db: Session, operator: User, admin: User
) -> None:
    old = run(db, operator, MASTER, CUSTOMERS, snapshot_date=D1)
    run(
        db, operator, customers_file([customer(101, "ALMACEN UNO", zone="RUTA 02 - MAJU")]), CUSTOMERS, snapshot_date=D2
    )
    history = (count(db, CustomerZoneAssignment), count(db, CustomerSalespersonAssignment))
    again = service.reprocess(db, admin, get_settings(), old.id)
    assert (again.status, again.failure_reason) == ("failed", "snapshot_out_of_order")
    assert (count(db, CustomerZoneAssignment), count(db, CustomerSalespersonAssignment)) == history


def test_an_articles_master_reprocessed_keeps_categories_and_price_history(
    db: Session, operator: User, admin: User
) -> None:
    job = run(db, operator, articles_file([article(5001), article(5002, price=200)]), PRODUCTS, snapshot_date=D1)
    product = db.scalars(select(Product).where(Product.source_code == "5001")).one()
    category = db.scalars(select(ProductCategory).order_by(ProductCategory.id)).first()
    assert category is not None
    catalog.set_canonical(db, admin, product.id, {"category_id": category.id}, reason="Clasificado")
    prices = count(db, ProductPrice)

    again = reprocess(db, admin, job)
    assert (again.rows_inserted, again.rows_updated, again.rows_unchanged) == (0, 0, 2)
    db.expire_all()
    assert db.get_one(Product, product.id).canonical_category_id == category.id
    assert count(db, ProductPrice) == prices
    deterministic(db, admin, job, lambda: (count(db, Product), count(db, ProductPrice)))
    unchanged_original(db, job)


# --- documents ----------------------------------------------------------------------------------------------------


def test_documents_reprocessed_are_duplicates_and_never_written_twice(db: Session, operator: User, admin: User) -> None:
    run(db, operator, MASTER, CUSTOMERS, snapshot_date=D1)
    job = run(db, operator, documents_file([document("FACTURA A 0001-00000001", code=101)]), DOCUMENTS)
    assert count(db, Document) == 1
    again = reprocess(db, admin, job)
    assert (again.rows_inserted, again.rows_duplicate) == (0, 1)
    assert count(db, Document) == 1
    unchanged_original(db, job)


# --- sales --------------------------------------------------------------------------------------------------------


def test_sales_reprocessed_replace_the_same_days_and_recalculate_products(
    db: Session, operator: User, admin: User
) -> None:
    run(db, operator, MASTER, CUSTOMERS, snapshot_date=D1)
    lines = [sale(7001, 101, "ALMACEN UNO", day=D1), sale(7002, 102, "KIOSCO DOS", day=D1 + timedelta(days=1))]
    job = run(db, operator, sales_file(lines), SALES, scope="FULL")
    assert count(db, SaleLine, SaleLine.status == "ACTIVE", SaleLine.product_id.is_(None)) == 2  # no master yet

    run(db, operator, articles_file([article(7001), article(7002)]), PRODUCTS, snapshot_date=D2)
    again = reprocess(db, admin, job)
    assert again.rows_inserted == 2
    assert count(db, SaleLine, SaleLine.status == "ACTIVE") == 2
    assert count(db, SaleLine, SaleLine.status == "SUPERSEDED", SaleLine.superseded_by_job_id == again.id) == 2
    assert count(db, SaleLine, SaleLine.status == "ACTIVE", SaleLine.product_id.is_(None)) == 0  # recalculated

    active = lambda: sorted(  # noqa: E731
        db.execute(
            select(SaleLine.business_date, SaleLine.product_id, SaleLine.customer_id, SaleLine.quantity).where(
                SaleLine.status == "ACTIVE"
            )
        ).all()
    )
    deterministic(db, admin, job, active)
    assert count(db, SaleLine) == 6  # nothing deleted: every reprocess superseded the previous lines
    unchanged_original(db, job)


# --- AXUM ---------------------------------------------------------------------------------------------------------


def test_axum_reprocessed_overlaps_itself_and_waits_for_an_admin(db: Session, operator: User, admin: User) -> None:
    run(db, operator, MASTER, CUSTOMERS, snapshot_date=D1)
    report = axum_file(
        [("01", [visit(101, "ALMACEN UNO", "TIENE STOCK", day=D1), visit(102, "KIOSCO DOS", "CERRADO", day=D1)])]
    )
    job = run(db, operator, report, NO_PURCHASE)
    active = count(db, NoPurchaseEvent, NoPurchaseEvent.status == "ACTIVE")
    assert active == 2

    pending = service.reprocess(db, admin, get_settings(), job.id)
    with pytest.raises(AppError) as error:
        confirm(db, admin, pending)
    assert error.value.code == "import_decision_required"
    assert db.get_one(ImportJob, pending.id).status == "pending"  # nothing written, still decidable
    assert count(db, NoPurchaseEvent, NoPurchaseEvent.status == "ACTIVE") == active

    done = confirm(db, admin, pending, Decision("replace", "Reproceso del mismo archivo"))
    assert done.status in ("completed", "completed_with_warnings")
    assert count(db, NoPurchaseEvent, NoPurchaseEvent.status == "ACTIVE") == active
    assert count(db, NoPurchaseEvent, NoPurchaseEvent.status == "SUPERSEDED") == active
    unchanged_original(db, job)
