"""F2.2-PREP (P2): a product without rubro adopts the one its sales bring (docs/IMPORTS.md §3.3).

The articles export brings no rubro; the sales export brings it on every line. A product takes it only while it has
none and only when the lines of the import bring exactly one. Two rubros, or one other than the product already has,
pick nothing and open `commercial.product.source_category_conflict`. The value is kept as written; the normalized key
is only for the mapping. Category and eligibility move only through the existing mapping rule; a person's decision
is never undone, and the sale lines are never rewritten."""

from datetime import date

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

import app.api.v1.router  # noqa: F401  (installs the modules: import types and quality codes)
from app.modules.commercial.catalog import service as catalog
from app.modules.commercial.catalog.models import Product
from app.modules.commercial.catalog.service import SourceProduct, upsert_from_source
from app.modules.commercial.config import service as config
from app.modules.commercial.config.seed import seed_config
from app.modules.commercial.sales.models import SaleLine
from app.platform.audit.models import AuditEvent
from app.platform.auth.models import User
from app.platform.quality.models import DataQualityIssue
from tests.imports.jobs import make_job
from tests.modules.commercial.store_sys import (
    CUSTOMERS,
    PRODUCTS,
    SALES,
    article,
    articles_file,
    customer,
    customers_file,
    run,
    sale,
    sales_file,
)

D22, D23, D24 = (date(2026, 10, d) for d in (22, 23, 24))
CONFLICT = "commercial.product.source_category_conflict"
WITHOUT_CATEGORY = "commercial.product.without_category"
ADOPTED = "commercial.catalog.source_categories_adopted"


@pytest.fixture
def operator(db: Session, make_user, grant) -> User:  # type: ignore[no-untyped-def]
    user = make_user(email="operator@districom.test", role="viewer")
    grant("operator", "commercial", "operator")
    seed_config(db)
    db.refresh(user)
    run(db, user, customers_file([customer(1, "ALMACEN UNO")]), CUSTOMERS, snapshot_date=D22)
    job_id = make_job(db, user.id)
    for code in ("100", "200"):
        upsert_from_source(db, SourceProduct(code=code, description=f"ARTICULO {code}"), job_id=job_id)
    db.commit()
    return user  # type: ignore[no-any-return]


@pytest.fixture
def admin(make_user) -> User:  # type: ignore[no-untyped-def]
    return make_user(email="admin@districom.test", role="admin")  # type: ignore[no-any-return]


def product(db: Session, code: str) -> Product:
    found = db.scalars(select(Product).where(Product.source_code == code)).one()
    db.refresh(found)
    return found


def category_id(db: Session, code: str) -> int:
    return next(c.id for c in config.list_categories(db) if c.code == code)


def open_issues(db: Session, code: str, product_id: int) -> list[DataQualityIssue]:
    return list(
        db.scalars(
            select(DataQualityIssue).where(
                DataQualityIssue.code == code,
                DataQualityIssue.dedupe_key == f"product:{product_id}",
                DataQualityIssue.status == "open",
            )
        )
    )


def adoption_events(db: Session) -> list[AuditEvent]:
    return list(db.scalars(select(AuditEvent).where(AuditEvent.event_type == ADOPTED).order_by(AuditEvent.id)))


def sales(*rows: list[object]) -> bytes:
    return sales_file(list(rows))


def test_a_product_with_one_rubro_adopts_it_as_written(db: Session, operator: User) -> None:
    run(db, operator, sales(sale(100, 1, category="Bebidas  Blancas"), sale(100, 1, category="Bebidas Blancas")), SALES)
    found = product(db, "100")
    assert found.source_category == "Bebidas Blancas"  # as the reader leaves it: never upper-cased or keyed
    # Without a mapping nothing else changes: no category, out of the analytics, still flagged.
    assert (found.canonical_category_id, found.category_origin, found.analytics_eligible) == (None, "NONE", False)
    assert len(open_issues(db, WITHOUT_CATEGORY, found.id)) == 1
    assert product(db, "200").source_category is None  # no line: nothing to adopt
    [event] = adoption_events(db)
    assert event.payload == {"products_adopted": 1, "products_classified": 0, "products_in_conflict": 0}


def test_a_mapped_rubro_gives_the_category_by_the_existing_rule(db: Session, operator: User, admin: User) -> None:
    mapping = catalog.set_source_category(
        db, admin, source_category="GASEOSAS", category_id=category_id(db, "GASEOSAS")
    )
    assert mapping.source_category == "GASEOSAS"
    run(db, operator, sales(sale(100, 1, category="Gaseosas")), SALES)  # same key, other spelling
    found = product(db, "100")
    assert found.source_category == "Gaseosas"
    assert (found.canonical_category_id, found.category_origin) == (category_id(db, "GASEOSAS"), "SOURCE_MAPPING")
    # Eligibility and kind come from the category's defaults, as in any mapping.
    assert (found.analytics_eligible, found.eligibility_origin, found.product_kind) == (
        True,
        "CATEGORY_DEFAULT",
        "PRODUCT",
    )
    assert open_issues(db, WITHOUT_CATEGORY, found.id) == []
    assert adoption_events(db)[-1].payload["products_classified"] == 1


def test_two_rubros_for_one_product_pick_none_and_open_an_issue(db: Session, operator: User, admin: User) -> None:
    catalog.set_source_category(db, admin, source_category="GASEOSAS", category_id=category_id(db, "GASEOSAS"))
    run(db, operator, sales(sale(100, 1, category="GASEOSAS"), sale(100, 1, category="JUGOS", day=D22)), SALES)
    found = product(db, "100")
    assert (found.source_category, found.canonical_category_id, found.analytics_eligible) == (None, None, False)
    [issue] = open_issues(db, CONFLICT, found.id)
    assert issue.severity == "warning"
    assert (issue.entity_type, issue.entity_id) == ("commercial.product", found.id)
    assert issue.details == {
        "product_id": found.id,
        "current": None,
        "observed": ["GASEOSAS", "JUGOS"],
        "origin": SALES,
    }
    assert issue.job_id is not None
    assert adoption_events(db)[-1].payload["products_in_conflict"] == 1


def test_a_manual_classification_is_never_undone(db: Session, operator: User, admin: User) -> None:
    catalog.set_source_category(db, admin, source_category="GASEOSAS", category_id=category_id(db, "GASEOSAS"))
    wine = category_id(db, "VINOS")
    catalog.set_canonical(db, admin, product(db, "100").id, {"category_id": wine}, reason="Es vino")
    # Out of the analytics by hand, before it has any category: the mapping must not turn it on.
    catalog.set_canonical(db, admin, product(db, "200").id, {"analytics_eligible": False}, reason="Revisar")
    run(db, operator, sales(sale(100, 1, category="GASEOSAS"), sale(200, 1, category="GASEOSAS")), SALES)

    manual = product(db, "100")
    assert manual.source_category == "GASEOSAS"  # the source fact is recorded …
    assert (manual.canonical_category_id, manual.category_origin) == (wine, "MANUAL")  # … the decision stays
    excluded = product(db, "200")
    assert (excluded.canonical_category_id, excluded.category_origin) == (category_id(db, "GASEOSAS"), "SOURCE_MAPPING")
    assert (excluded.analytics_eligible, excluded.eligibility_origin) == (False, "MANUAL")


def test_an_established_rubro_never_changes_silently(db: Session, operator: User, admin: User) -> None:
    """A later import that contradicts the rubro already observed changes nothing and says so."""
    catalog.set_source_category(db, admin, source_category="GASEOSAS", category_id=category_id(db, "GASEOSAS"))
    catalog.set_source_category(db, admin, source_category="VINOS", category_id=category_id(db, "VINOS"))
    run(db, operator, sales(sale(100, 1, category="GASEOSAS", day=D22)), SALES, scope="FULL")
    first = {line.id: (line.source_category, line.product_id) for line in db.scalars(select(SaleLine))}

    run(db, operator, sales(sale(100, 1, category="VINOS", day=D24)), SALES, scope="FULL")
    found = product(db, "100")
    assert (found.source_category, found.canonical_category_id) == ("GASEOSAS", category_id(db, "GASEOSAS"))
    [issue] = open_issues(db, CONFLICT, found.id)
    assert (issue.details["current"], issue.details["observed"]) == ("GASEOSAS", ["VINOS"])
    # The facts keep what each file said: the earlier lines are not rewritten, the new one keeps its own rubro.
    assert {
        line.id: (line.source_category, line.product_id) for line in db.scalars(select(SaleLine)) if line.id in first
    } == first
    assert db.scalars(select(SaleLine.source_category).where(SaleLine.business_date == D24)).one() == "VINOS"


def test_the_articles_import_never_erases_an_adopted_rubro(db: Session, operator: User) -> None:
    run(db, operator, sales(sale(100, 1, category="CERVEZAS")), SALES)
    # The articles export brings no rubro: a changed row refreshes the description and price, not the rubro.
    run(db, operator, articles_file([article(100, "ARTICULO 100 NUEVO")]), PRODUCTS, snapshot_date=D24)
    found = product(db, "100")
    assert (found.source_description, found.source_category) == ("ARTICULO 100 NUEVO", "CERVEZAS")
    assert open_issues(db, CONFLICT, found.id) == []


def test_reimporting_the_same_sales_is_idempotent(db: Session, operator: User, admin: User) -> None:
    catalog.set_source_category(db, admin, source_category="GASEOSAS", category_id=category_id(db, "GASEOSAS"))
    first = sales(sale(100, 1, category="GASEOSAS"), sale(200, 1, category="GASEOSAS"))
    run(db, operator, first, SALES, scope="FULL")
    before = {p.source_code: (p.source_category, p.canonical_category_id, p.analytics_eligible) for p in _all(db)}
    events = len(adoption_events(db))

    # The same period again (one more line, so it is not a duplicate file): it replaces the day, adopts nothing new.
    again = sales(
        sale(100, 1, category="GASEOSAS"), sale(200, 1, category="GASEOSAS"), sale(100, 1, category="GASEOSAS")
    )
    run(db, operator, again, SALES, scope="FULL")
    after = {p.source_code: (p.source_category, p.canonical_category_id, p.analytics_eligible) for p in _all(db)}
    assert after == before
    assert len(adoption_events(db)) == events  # nothing adopted, nothing in conflict: no new event
    assert db.scalar(select(func.count()).select_from(DataQualityIssue).where(DataQualityIssue.code == CONFLICT)) == 0


def test_an_unknown_product_is_never_created(db: Session, operator: User) -> None:
    run(db, operator, sales(sale(999, 1, category="AGUAS")), SALES)
    assert db.scalar(select(func.count()).select_from(Product)) == 2
    assert db.scalars(select(SaleLine.product_id)).one() is None
    assert adoption_events(db) == []


def test_a_line_without_rubro_adopts_nothing(db: Session, operator: User) -> None:
    run(db, operator, sales(sale(100, 1, category=None), sale(100, 1, category="AGUAS", day=D22)), SALES)
    assert product(db, "100").source_category == "AGUAS"  # a blank rubro is not a second rubro


def _all(db: Session) -> list[Product]:
    found = list(db.scalars(select(Product).order_by(Product.source_code)))
    for p in found:
        db.refresh(p)
    return found


def test_an_articles_source_with_another_rubro_does_not_change_it(db: Session, operator: User) -> None:
    run(db, operator, sales(sale(100, 1, category="CERVEZAS")), SALES)
    job_id = make_job(db, operator.id)
    upsert_from_source(db, SourceProduct(code="100", description="ARTICULO 100", category="VINOS"), job_id=job_id)
    db.commit()
    found = product(db, "100")
    assert found.source_category == "CERVEZAS"
    [issue] = open_issues(db, CONFLICT, found.id)
    assert (issue.details["current"], issue.details["observed"]) == ("CERVEZAS", ["VINOS"])
    assert issue.details["origin"] == PRODUCTS


@pytest.mark.parametrize("blank", ["", "   "])
def test_a_blank_current_rubro_counts_as_none(db: Session, operator: User, admin: User, blank: str) -> None:
    """An older articles import could store an empty string: it is no rubro, so the sales' one is adopted."""
    catalog.set_source_category(db, admin, source_category="AGUAS", category_id=category_id(db, "AGUAS"))
    db.execute(update(Product).where(Product.source_code == "100").values(source_category=blank))
    db.commit()
    run(db, operator, sales(sale(100, 1, category="AGUAS")), SALES)
    found = product(db, "100")
    assert found.source_category == "AGUAS"
    assert (found.canonical_category_id, found.category_origin) == (category_id(db, "AGUAS"), "SOURCE_MAPPING")
    assert open_issues(db, CONFLICT, found.id) == []


def test_two_rubros_over_a_blank_current_one_report_it_as_none(db: Session, operator: User) -> None:
    db.execute(update(Product).where(Product.source_code == "100").values(source_category=" "))
    db.commit()
    run(db, operator, sales(sale(100, 1, category="AGUAS"), sale(100, 1, category="JUGOS", day=D22)), SALES)
    found = product(db, "100")
    assert found.source_category == " "  # nothing is picked, and nothing is written
    [issue] = open_issues(db, CONFLICT, found.id)
    assert (issue.details["current"], issue.details["observed"]) == (None, ["AGUAS", "JUGOS"])


def test_a_repeated_conflict_is_recorded_again_without_changing_the_catalog(db: Session, operator: User) -> None:
    """Idempotency is about the catalog's state: a reprocess with the same conflict leaves another trace."""
    run(db, operator, sales(sale(100, 1, category="AGUAS", day=D22)), SALES, scope="FULL")
    conflicting = sales(sale(100, 1, category="JUGOS"), sale(100, 1, category="JUGOS"))
    run(db, operator, conflicting, SALES, scope="FULL")
    run(db, operator, sales(*[sale(100, 1, category="JUGOS")] * 3), SALES, scope="FULL")  # same day, replaced
    found = product(db, "100")
    assert found.source_category == "AGUAS"
    [issue] = open_issues(db, CONFLICT, found.id)
    assert issue.occurrences == 2
    assert [e.payload["products_in_conflict"] for e in adoption_events(db)] == [0, 1, 1]
