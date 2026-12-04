"""F1.8: imports never overwrite what a person decided (docs/IMPORTS.md §7.4, the invariants matrix).

The rest of the invariants matrix already has its own tests (listed in §7.4); this file covers the one that had none
end to end: a later import of the same codes keeps every manual mapping decision (confirmed, reassigned, excluded,
rejected) as it was, its new facts follow that decision, and the import records no decision of its own.
"""

from datetime import date, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

import app.api.v1.router  # noqa: F401  (installs the modules: import types, quality codes and resolvers)
from app.modules.commercial.config.seed import seed_config
from app.modules.commercial.no_purchase.models import NoPurchaseEvent
from app.modules.commercial.sales.models import SaleLine
from app.platform.audit.models import AuditEvent
from app.platform.auth.models import User
from app.platform.mappings import service as mappings
from app.platform.mappings.models import ExternalEntityMapping
from app.platform.parties.models import Employee
from tests.modules.commercial.axum import NO_PURCHASE, axum_file, visit
from tests.modules.commercial.store_sys import CUSTOMERS, SALES, customer, customers_file, run, sale, sales_file

D1 = date(2026, 10, 20)
D2 = D1 + timedelta(days=1)  # a later report that does not overlap the first: no admin decision involved


@pytest.fixture
def operator(db: Session, make_user, grant) -> User:  # type: ignore[no-untyped-def]
    user = make_user(email="operator@districom.test", role="viewer")
    grant("operator", "commercial", "operator")
    seed_config(db)
    db.refresh(user)
    run(db, user, customers_file([customer(1, "ALMACEN UNO"), customer(2, "KIOSCO DOS")]), CUSTOMERS, snapshot_date=D1)
    return user  # type: ignore[no-any-return]


@pytest.fixture
def admin(make_user) -> User:  # type: ignore[no-untyped-def]
    return make_user(email="admin@districom.test", role="admin")  # type: ignore[no-any-return]


def person(db: Session, name: str) -> Employee:
    employee = Employee(full_name=name, active=True)
    db.add(employee)
    db.commit()
    return employee


def mapping(db: Session, entity_type: str, system: str, namespace: str, code: str) -> ExternalEntityMapping:
    found = mappings.resolve(db, mappings.MappingKey(entity_type, system, namespace, code)).mapping_id
    assert found is not None
    return db.get_one(ExternalEntityMapping, found)


def report(day: date) -> bytes:
    return axum_file(
        [
            ("01", [visit(1, "ALMACEN UNO", "CERRADO", day=day), visit(77, "ALMACEN NUEVO", "TIENE STOCK", day=day)]),
            ("02", [visit(2, "KIOSCO DOS", "SIN DINERO", day=day)]),
            ("03", [visit(2, "KIOSCO DOS", "CERRADO", day=day)]),
        ]
    )


def state(db: Session, ids: list[int]) -> list[tuple[str, int | None, str | None]]:
    db.expire_all()
    return [(m.status, m.entity_id, m.method) for m in (db.get_one(ExternalEntityMapping, i) for i in ids)]


def test_a_later_import_keeps_every_manual_decision_and_its_facts_follow_it(
    db: Session, operator: User, admin: User
) -> None:
    run(db, operator, report(D1), NO_PURCHASE)
    run(db, operator, sales_file([sale(100, 1, "ALMACEN UNO", seller="BOCA", day=D1)]), SALES, scope="FULL")
    one, two, three = (mapping(db, "employee", "AXUM", "salesperson", c) for c in ("01", "02", "03"))
    unknown = mapping(db, "customer", "AXUM", "customer", "77")
    boca = mapping(db, "employee", "STORE_SYS", "seller", "BOCA")
    ana, bruno = person(db, "Ana"), person(db, "Bruno")

    mappings.confirm(db, operator, one.id, ana.id, reason=None, is_admin=False)
    mappings.reassign(db, admin, one.id, bruno.id, reason="Era Bruno")  # confirmed, then corrected
    mappings.confirm(db, operator, two.id, ana.id, reason=None, is_admin=False)
    mappings.exclude(db, operator, three.id, reason="Usuario de prueba", is_admin=False)
    mappings.reject(db, operator, unknown.id, reason="No sabemos quién es")
    mappings.exclude(db, operator, boca.id, reason="Pseudo-vendedor", is_admin=False)
    db.commit()
    ids = [one.id, two.id, three.id, unknown.id, boca.id]
    decided = state(db, ids)
    decisions = db.scalars(select(AuditEvent.id).where(AuditEvent.event_type.like("platform.mapping.%"))).all()

    later = run(db, operator, report(D2), NO_PURCHASE)
    run(db, operator, sales_file([sale(100, 1, "ALMACEN UNO", seller="BOCA", day=D2)]), SALES, scope="FULL")

    assert state(db, ids) == decided  # nothing an import sees changes a person's decision
    assert db.get_one(ExternalEntityMapping, one.id).last_seen_job_id == later.id  # only what it saw is refreshed
    new = {
        (e.source_salesperson, e.source_customer_code): (e.salesperson_id, e.customer_id, e.customer_mapping_id)
        for e in db.scalars(select(NoPurchaseEvent).where(NoPurchaseEvent.import_job_id == later.id))
    }
    assert new[("01", "1")][0] == bruno.id  # the reassignment, not the first confirmation
    assert new[("01", "77")][1:] == (None, unknown.id)  # rejected: still unlinked, never guessed by name
    assert new[("02", "2")][0] == ana.id
    assert new[("03", "2")][0] is None  # excluded: deliberately nobody
    line = db.scalars(select(SaleLine).where(SaleLine.business_date == D2)).one()
    assert (line.salesperson_id, line.seller_mapping_id) == (None, boca.id)
    # The import decided nothing: every mapping decision on record is a person's.
    after = db.scalars(
        select(AuditEvent).where(AuditEvent.event_type.like("platform.mapping.%"), AuditEvent.id.not_in(decisions))
    ).all()
    assert [e.event_type for e in after if e.event_type != "platform.mapping.facts_resolved"] == []
