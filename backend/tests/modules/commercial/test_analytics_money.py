"""F2.1: money metrics from STORE SYS documents (METRICS.md v0.2 §4.1-§4.2), with the documents of
`tests/fixtures/commercial_money.py` loaded through the real import. Covers the validations Enzo asked for: counter
tickets (COMP. INTERNO X, F2.0 D1) add to the net, count as sale tickets and move the average ticket; the seed and the
audited reclassification of an existing database; FACTURA without letter outside the universe and visible in quality;
NOT_APPLICABLE filters; the viewer's privacy; and the same KPI through every endpoint."""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

import app.api.v1.router  # noqa: F401  (installs the modules: import types and quality codes)
from app.core.clock import business_today
from app.modules.commercial.analytics import periods, service
from app.modules.commercial.config import service as config
from app.modules.commercial.config.models import DocumentType
from app.modules.commercial.config.seed import seed_config
from app.modules.commercial.documents.models import Document
from app.platform.audit.models import AuditEvent
from app.platform.auth.models import User
from app.platform.quality.models import DataQualityIssue
from tests.conftest import PASSWORD
from tests.fixtures.commercial_money import (
    CUSTOMERS,
    DAY,
    DAY_DOCUMENTS,
    EXPECTED_DAY,
    EXPECTED_DAY_BEFORE_RECLASSIFICATION,
    EXPECTED_VARIATION,
    PREVIOUS_DAY,
    PREVIOUS_DAY_DOCUMENTS,
)
from tests.modules.commercial.store_sys import CUSTOMERS as CUSTOMERS_IMPORT
from tests.modules.commercial.store_sys import DOCUMENTS, customer, customers_file, document, documents_file, run

API = "/api/v1/commercial/analytics"
CUIT = "20-12345678-9"
PHONE = "11-5555-0101"
ADDRESS = "CALLE PRIVADA 742"
RAW_NAME = "NOMBRE CRUDO DEL ARCHIVO"  # what the documents file says; never shown
MONEY = ("money.net_sales", "money.invoice_count", "money.avg_ticket", "money.returns")
QUALITY = (
    "quality.unclassified_documents",
    "quality.unclassified_net",
    "quality.documents_customer_resolved",
    "quality.documents_days_loaded",
)
Rows = tuple[tuple[str, int, Decimal, Decimal, date], ...]


@pytest.fixture
def sign_in(client: TestClient, make_user, grant):  # type: ignore[no-untyped-def]
    def _sign_in(name: str, module_role: str | None = "viewer") -> TestClient:
        client.post("/api/v1/auth/logout")
        email = f"{name}@districom.test"
        make_user(email=email, role="viewer")
        if module_role:
            grant(name, "commercial", module_role)
        response = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
        assert response.status_code == 200, response.text
        return client

    return _sign_in


@pytest.fixture
def operator(db: Session, make_user, grant) -> User:  # type: ignore[no-untyped-def]
    user = make_user(email="operator@districom.test", role="viewer")
    grant("operator", "commercial", "operator")
    db.refresh(user)
    return user  # type: ignore[no-any-return]


def load_customers(db: Session, user: User) -> None:
    rows = [customer(code, name, cuit=CUIT, phone=PHONE, address=ADDRESS) for code, name in CUSTOMERS]
    run(db, user, customers_file(rows), CUSTOMERS_IMPORT, snapshot_date=PREVIOUS_DAY - timedelta(days=10))


def load(db: Session, user: User, rows: Rows) -> None:
    run(
        db,
        user,
        documents_file(
            [document(n, code=c, name=RAW_NAME if c else None, net=net, total=t, day=d) for n, c, net, t, d in rows]
        ),
        DOCUMENTS,
    )


@pytest.fixture
def world(db: Session, operator: User) -> User:
    seed_config(db)
    load_customers(db, operator)
    load(db, operator, PREVIOUS_DAY_DOCUMENTS + DAY_DOCUMENTS)
    return operator


def metrics(
    db: Session,
    ids: tuple[str, ...],
    start: date,
    end: date,
    *,
    compare: bool = True,
    filters: dict[str, int | str] | None = None,
) -> dict[str, Any]:
    today = business_today()
    resolved = periods.resolve("custom", today=today, start=start, end=end, compare=compare)
    ctx = service.context(db, resolved, today=today, week_start="MONDAY", filters=filters or {})
    return {s.id: service.evaluate(ctx, s) for s in service.specs(list(ids))}


def query(start: date, end: date, **extra: Any) -> dict[str, Any]:
    return {"period": "custom", "from": start.isoformat(), "to": end.isoformat(), **extra}


def number(value: Any) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def comp_interno(db: Session) -> DocumentType:
    return db.scalars(select(DocumentType).where(DocumentType.source_name == "COMP. INTERNO X")).one()


# --- 4 and 6: the seed -----------------------------------------------------------------------------------------------


def test_seed_classifies_comp_interno_as_a_sale_on_a_new_installation(db: Session) -> None:
    seed_config(db)
    found = comp_interno(db)
    assert (found.document_class, found.sign, found.commercial_universe) == ("INVOICE", 1, True)
    assert found.notes is not None
    # P14 (Enzo, 2026-12-16): a sale X voucher, to Consumidor Final or to identified customers.
    assert "comprobante X de venta, emitido a Consumidor Final o a clientes identificados" in found.notes
    assert found.decided_at is not None
    without_letter = db.scalars(select(DocumentType).where(DocumentType.source_name == "FACTURA")).one()
    assert (without_letter.document_class, without_letter.sign, without_letter.commercial_universe) == (
        "UNCLASSIFIED",
        0,
        False,
    )


# --- 1, 2 and 3: counter tickets in the money metrics -------------------------------------------------------------


def test_the_fixture_day_by_hand(db: Session, world: User) -> None:
    found = metrics(db, MONEY + QUALITY, DAY, DAY, compare=False)
    assert {k: v.value for k, v in found.items()} == EXPECTED_DAY


def test_counter_tickets_add_to_the_net_sales(sign_in, db: Session, world: User) -> None:  # type: ignore[no-untyped-def]
    found = metrics(db, ("money.net_sales",), DAY, DAY, compare=False)["money.net_sales"]
    assert found.value == Decimal("1850.00")  # 1.000 + 500 + 300 + 200 - 100 - 50
    viewer = sign_in("viewer")
    page = viewer.get(f"{API}/drilldown", params=query(DAY, DAY, metric_id="money.net_sales")).json()
    tickets = [i for i in page["items"] if i["document_type"] == "COMP. INTERNO X"]
    assert sorted(number(i["signed_net"]) for i in tickets) == [Decimal("200.00"), Decimal("300.00")]
    assert sum(number(i["signed_net"]) or 0 for i in tickets) == Decimal("500.00")
    assert (number(page["value"]), page["total"]) == (Decimal("1850.00"), 6)


def test_counter_tickets_count_as_sale_tickets_and_a_debit_note_does_not(  # type: ignore[no-untyped-def]
    sign_in, db: Session, world: User, make_user, grant
) -> None:
    assert metrics(db, ("money.invoice_count",), DAY, DAY, compare=False)["money.invoice_count"].value == 4
    viewer = sign_in("viewer")
    page = viewer.get(f"{API}/drilldown", params=query(DAY, DAY, metric_id="money.invoice_count")).json()
    assert sorted(i["document_type"] for i in page["items"]) == [
        "COMP. INTERNO X",
        "COMP. INTERNO X",
        "FACTURA A",
        "FACTURA B",
    ]
    # A debit note (D6 of F2.0): adds to the net by its sign, never counts as a sale ticket.
    load(db, world, (("NOTA DE DEBITO A 0003-00000010", 1, Decimal("40.00"), Decimal("48.40"), DAY),))
    debit = db.scalars(select(DocumentType).where(DocumentType.source_name == "NOTA DE DEBITO A")).one()
    admin = make_user(email="boss@districom.test", role="viewer")
    grant("boss", "commercial", "admin")
    config.classify_document_type(
        db, admin, debit.id, document_class="DEBIT_NOTE", sign=1, commercial_universe=True, reason="Nota de débito"
    )
    found = metrics(db, MONEY, DAY, DAY, compare=False)
    assert found["money.net_sales"].value == Decimal("1890.00")
    assert found["money.invoice_count"].value == 4
    assert found["money.avg_ticket"].value == Decimal("472.50")


def test_counter_tickets_move_the_average_ticket(db: Session, world: User) -> None:
    found = metrics(db, ("money.avg_ticket",), DAY, DAY, compare=False)["money.avg_ticket"]
    assert (found.value, found.numerator, found.denominator) == (Decimal("462.50"), Decimal("1850.00"), 4)
    saturday = DAY + timedelta(days=1)  # a business day without documents: no ticket, never an error nor a zero
    empty = metrics(db, ("money.avg_ticket",), saturday, saturday, compare=False)["money.avg_ticket"]
    assert (empty.value, empty.numerator, empty.denominator) == (None, Decimal("0.00"), 0)
    assert empty.quality is not None
    assert empty.quality.status == "UNRELIABLE"
    assert [r.code for r in empty.quality.reasons] == ["missing_days"]


# --- 5: reclassifying an existing database is administrative, audited, and rewrites no document -----------------------


def test_reclassifying_an_existing_type_is_audited_and_needs_no_reprocessing(  # type: ignore[no-untyped-def]
    sign_in, db: Session, operator: User
) -> None:
    # A database seeded before F2.1: COMP. INTERNO X already exists UNCLASSIFIED, and the seed never changes it.
    db.add(
        DocumentType(
            source_name="COMP. INTERNO X",
            source_name_key="COMP. INTERNO X",
            document_class="UNCLASSIFIED",
            sign=0,
            commercial_universe=False,
        )
    )
    db.commit()
    seed_config(db)
    old = comp_interno(db)
    assert (old.document_class, old.sign, old.commercial_universe) == ("UNCLASSIFIED", 0, False)
    load_customers(db, operator)
    load(db, operator, DAY_DOCUMENTS)
    snapshot = {
        d.id: (d.net_amount, d.updated_at, d.source_row_hash, d.document_type_id) for d in db.scalars(select(Document))
    }

    before = metrics(db, MONEY + QUALITY, DAY, DAY, compare=False)
    assert {k: before[k].value for k in EXPECTED_DAY_BEFORE_RECLASSIFICATION} == EXPECTED_DAY_BEFORE_RECLASSIFICATION
    net = before["money.net_sales"]
    assert net.quality is not None
    assert net.quality.status == "UNRELIABLE"  # 25 % of what was sold is not counted
    assert {r.code for r in net.quality.reasons} == {"unclassified_documents", "unclassified_net"}
    issue_key = f"document_type:{old.id}"
    issue = db.scalars(
        select(DataQualityIssue).where(
            DataQualityIssue.code == "commercial.document.unclassified_type", DataQualityIssue.dedupe_key == issue_key
        )
    ).one()
    assert issue.status == "open"

    url = f"/api/v1/commercial/document-types/{old.id}/classification"
    body = {"document_class": "INVOICE", "sign": 1, "commercial_universe": True}
    viewer = sign_in("viewer")
    assert viewer.put(url, json={**body, "reason": "x"}).status_code == 403
    admin = sign_in("boss", "admin")
    assert admin.put(url, json={**body, "reason": "  "}).status_code == 422
    reason = "Ticket de mostrador a Consumidor Final (Enzo, F2.0 D1)"
    done = admin.put(url, json={**body, "reason": reason})
    assert done.status_code == 200, done.text

    [event] = db.scalars(
        select(AuditEvent).where(
            AuditEvent.event_type == "commercial.config.document_type_classified", AuditEvent.entity_id == str(old.id)
        )
    ).all()
    assert event.payload["before"] == {
        "document_class": "UNCLASSIFIED",
        "sign": 0,
        "commercial_universe": False,
        "active": True,
    }
    assert event.payload["after"] == {
        "document_class": "INVOICE",
        "sign": 1,
        "commercial_universe": True,
        "active": True,
        "reason": reason,
    }
    boss = db.scalars(select(User).where(User.email == "boss@districom.test")).one()
    assert event.user_id == boss.id
    db.expire_all()
    assert comp_interno(db).decided_by == boss.id
    assert db.get(DataQualityIssue, issue.id).status == "resolved"  # type: ignore[union-attr]

    after = metrics(db, MONEY + QUALITY, DAY, DAY, compare=False)
    assert {k: v.value for k, v in after.items()} == EXPECTED_DAY
    # No document was rewritten: the class is read from the type when the metric is computed.
    assert {
        d.id: (d.net_amount, d.updated_at, d.source_row_hash, d.document_type_id) for d in db.scalars(select(Document))
    } == snapshot


# --- 6, 7 and 8: FACTURA without letter -------------------------------------------------------------------------------


def test_factura_without_letter_stays_outside_and_is_a_warning_even_with_net_zero(  # type: ignore[no-untyped-def]
    sign_in, db: Session, world: User
) -> None:
    found = metrics(db, MONEY + QUALITY, DAY, DAY, compare=False)
    unclassified = found["quality.unclassified_documents"]
    assert unclassified.value == 1
    assert unclassified.details == {"net_amount": Decimal("0.00"), "total_amount": Decimal("777.00")}
    assert unclassified.quality is not None
    assert unclassified.quality.status == "WARNING"
    assert found["quality.unclassified_net"].value == Decimal("0.00")
    assert found["quality.unclassified_net"].quality.status == "OK"  # type: ignore[union-attr]
    for metric_id in MONEY:
        quality = found[metric_id].quality
        assert quality is not None
        assert quality.status == "WARNING", metric_id
        assert [r.code for r in quality.reasons] == ["unclassified_documents"]
    # Its 777,00 is in no money metric (the universe's own totals are the fixture's).
    assert found["money.net_sales"].value == Decimal("1850.00")
    viewer = sign_in("viewer")
    page = viewer.get(f"{API}/drilldown", params=query(DAY, DAY, metric_id="quality.unclassified_documents")).json()
    assert [(i["document_type"], i["document_class"], i["total_amount"]) for i in page["items"]] == [
        ("FACTURA", "UNCLASSIFIED", "777.00")
    ]
    assert not [
        i
        for i in viewer.get(f"{API}/drilldown", params=query(DAY, DAY, metric_id="money.net_sales")).json()["items"]
        if i["document_type"] == "FACTURA"
    ]
    # A day without unclassified documents is reliable.
    clean = metrics(db, MONEY, PREVIOUS_DAY, PREVIOUS_DAY, compare=False)
    assert {k: v.quality.status for k, v in clean.items() if v.quality} == dict.fromkeys(MONEY, "OK")


# --- comparison, history and missing days -----------------------------------------------------------------------------


def test_a_complete_comparison_has_previous_and_variation(sign_in, db: Session, world: User) -> None:  # type: ignore[no-untyped-def]
    found = metrics(db, tuple(EXPECTED_VARIATION), DAY, DAY)
    for metric_id, (previous, pct) in EXPECTED_VARIATION.items():
        assert (found[metric_id].previous, found[metric_id].variation_pct) == (previous, pct), metric_id
        assert found[metric_id].variation_label is None
    assert found["money.net_sales"].variation_abs == Decimal("850.00")
    period = sign_in("viewer").get(f"{API}/periods/resolve", params=query(DAY, DAY)).json()
    assert period["comparison_label"] is None


def test_a_comparison_before_the_first_loaded_day_has_no_history(db: Session, world: User) -> None:
    # PREVIOUS_DAY is the first day loaded: the day before it is outside the history (D11), never a zero.
    first = metrics(db, ("money.net_sales",), PREVIOUS_DAY, PREVIOUS_DAY)["money.net_sales"]
    assert (first.value, first.previous, first.variation_pct, first.variation_abs, first.variation_label) == (
        Decimal("1000.00"),
        None,
        None,
        None,
        "sin historia",
    )


def test_a_comparison_with_a_missing_day_is_incomplete_never_compared(  # type: ignore[no-untyped-def]
    sign_in, db: Session, world: User
) -> None:
    # Tuesday has a sale, Wednesday nothing: [Tue, Wed] is inside the history but missing a day.
    tuesday = PREVIOUS_DAY - timedelta(days=2)
    load(db, world, (("FACTURA A 0003-00000011", 1, Decimal("700.00"), Decimal("847.00"), tuesday),))
    found = metrics(db, MONEY, PREVIOUS_DAY, DAY)
    for metric_id in MONEY:
        m = found[metric_id]
        assert (m.previous, m.variation_pct, m.variation_abs, m.variation_label) == (
            None,
            None,
            None,
            "comparación incompleta",
        ), metric_id
    assert found["money.net_sales"].value == Decimal("2850.00")  # the current period is complete: its value stands
    viewer = sign_in("viewer")
    params = query(PREVIOUS_DAY, DAY)
    assert viewer.get(f"{API}/periods/resolve", params=params).json()["comparison_label"] == "comparación incompleta"
    [api] = viewer.get(f"{API}/metrics", params={**params, "ids": "money.net_sales"}).json()["metrics"]
    assert (api["previous"], api["variation_pct"], api["variation_abs"], api["variation_label"]) == (
        None,
        None,
        None,
        "comparación incompleta",
    )
    # The comparison series still shows its points and the missing day, for traceability.
    series = viewer.get(f"{API}/series", params={**params, "metric_id": "money.net_sales"}).json()
    assert [(p["value"], p["missing_days"]) for p in series["comparison_points"]] == [("700.00", 0), (None, 1)]


def test_a_real_zero_in_a_loaded_period_is_zero_not_missing_data(db: Session, world: User) -> None:
    # Saturday has a receipt and nothing sold: loaded, so its net is a real 0, reliable, and comparable.
    saturday = DAY + timedelta(days=1)
    load(db, world, (("RECIBOS X 0002-00000012", 1, Decimal("0"), Decimal("500.00"), saturday),))
    found = metrics(db, (*MONEY, "quality.documents_days_loaded"), saturday, saturday)
    net = found["money.net_sales"]
    assert (net.value, net.previous, net.variation_pct, net.variation_label) == (
        Decimal("0.00"),
        Decimal("1850.00"),
        Decimal("-1.0000"),
        None,
    )
    assert net.quality is not None
    assert (net.quality.status, net.quality.reasons) == ("OK", [])
    assert found["money.invoice_count"].value == 0
    assert found["money.avg_ticket"].value is None  # no ticket to average: undefined, not a missing day
    assert found["quality.documents_days_loaded"].value == Decimal("1.0000")


def test_a_day_without_documents_is_missing_never_zero(sign_in, db: Session, world: User) -> None:  # type: ignore[no-untyped-def]
    wednesday = PREVIOUS_DAY - timedelta(days=1)
    found = metrics(db, ("money.net_sales", "quality.documents_days_loaded"), wednesday, DAY, compare=False)
    days = found["quality.documents_days_loaded"]
    assert (days.value, days.numerator, days.denominator) == (Decimal("0.6667"), 2, 3)
    net = found["money.net_sales"]
    assert net.value == Decimal("2850.00")  # the current value is kept, with its reliability
    assert net.quality is not None
    assert net.quality.status == "UNRELIABLE"
    assert "missing_days" in {r.code for r in net.quality.reasons}
    viewer = sign_in("viewer")
    series = viewer.get(
        f"{API}/series", params=query(wednesday, DAY, metric_id="money.net_sales", compare="false")
    ).json()
    assert [(p["start"], p["value"], p["missing_days"]) for p in series["points"]] == [
        (wednesday.isoformat(), None, 1),
        (PREVIOUS_DAY.isoformat(), "1000.00", 0),
        (DAY.isoformat(), "1850.00", 0),
    ]
    period = viewer.get(f"{API}/periods/resolve", params=query(wednesday, DAY)).json()
    [source] = period["sources"]
    assert (source["source"], source["missing_days"], source["data_through"]) == (
        "documents",
        [wednesday.isoformat()],
        DAY.isoformat(),
    )


# --- 9: a filter a metric does not support ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "value", "label"),
    [
        ("zone_id", 1, "zona"),
        ("salesperson_id", 3, "vendedor"),
        ("price_list_id", 1, "lista de precios"),
        ("category_id", 2, "categoría"),
        ("product_id", 5, "producto"),
        ("zone_type", "OUTLET", "tipo de zona"),
        ("axum_salesperson_id", 4, "preventista de AXUM"),
    ],
)
def test_an_unsupported_filter_is_not_applicable_never_an_unfiltered_value(  # type: ignore[no-untyped-def]
    sign_in, world: User, name: str, value: int | str, label: str
) -> None:
    viewer = sign_in("viewer")
    params = query(DAY, DAY, **{name: value})
    ids = ",".join(MONEY + QUALITY)
    for response in (
        viewer.get(f"{API}/metrics", params={**params, "ids": ids}),
        viewer.get(f"{API}/dashboard", params={**params, "block": "money"}),
    ):
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["filters"] == {name: value}
        for metric in body["metrics"]:
            assert metric["applicability"] == "NOT_APPLICABLE", metric["metric_id"]
            assert (metric["value"], metric["previous"], metric["quality"]) == (None, None, None)
            assert label in metric["reason"]
            assert "no traen" in metric["reason"]
    series = viewer.get(f"{API}/series", params={**params, "metric_id": "money.net_sales"}).json()
    assert (series["applicability"], series["points"], series["comparison_points"]) == ("NOT_APPLICABLE", [], None)
    drill = viewer.get(f"{API}/drilldown", params={**params, "metric_id": "money.net_sales"}).json()
    assert (drill["applicability"], drill["items"], drill["total"], drill["value"]) == ("NOT_APPLICABLE", [], 0, None)


def test_invalid_requests(sign_in, world: User) -> None:  # type: ignore[no-untyped-def]
    viewer = sign_in("viewer")
    cases = [
        ("/metrics", query(DAY, DAY, ids="money.nope"), "unknown_metric"),
        ("/metrics", query(DAY, DAY, ids=" , "), "metrics_required"),
        ("/metrics", query(DAY, DAY, ids="money.net_sales", zone_type="NOPE"), "invalid_filter"),
        ("/metrics", {"period": "custom", "from": DAY.isoformat(), "ids": "money.net_sales"}, "invalid_period"),
        ("/metrics", {"period": "today", "from": DAY.isoformat(), "ids": "money.net_sales"}, "invalid_period"),
        ("/drilldown", query(DAY, DAY, metric_id="money.avg_ticket"), "drilldown_not_available"),
        ("/series", query(DAY, DAY, metric_id="money.nope"), "unknown_metric"),
    ]
    for path, params, code in cases:
        response = viewer.get(f"{API}{path}", params=params)
        assert (response.status_code, response.json()["code"]) == (422, code), (path, params)
    assert (
        viewer.get(f"{API}/drilldown", params=query(DAY, DAY, metric_id="money.net_sales", limit=101)).status_code
        == 422
    )
    assert viewer.get(f"{API}/dashboard", params=query(DAY, DAY, block="volume")).status_code == 422


# --- 10: privacy ------------------------------------------------------------------------------------------------------


def test_no_endpoint_gives_prohibited_personal_data(sign_in, world: User) -> None:  # type: ignore[no-untyped-def]
    for role in ("viewer", "operator", "admin"):
        client = sign_in(f"reader-{role}", role)
        params = query(PREVIOUS_DAY, DAY)
        responses = [
            client.get(f"{API}/periods/resolve", params=params),
            client.get(f"{API}/metrics", params={**params, "ids": ",".join(MONEY + QUALITY)}),
            client.get(f"{API}/dashboard", params=params),
            client.get(f"{API}/series", params={**params, "metric_id": "money.net_sales", "grain": "week"}),
            *[
                client.get(f"{API}/drilldown", params={**params, "metric_id": m, "limit": 100})
                for m in ("money.net_sales", "money.invoice_count", "money.returns", "quality.unclassified_documents")
            ],
        ]
        for response in responses:
            assert response.status_code == 200, response.text
            for secret in (CUIT, PHONE, ADDRESS, RAW_NAME, "tax_id", "phone", "address", "source_customer"):
                assert secret not in response.text, (role, secret)
        items = responses[4].json()["items"]
        assert {i["customer_name"] for i in items} == {"CLIENTE SINTETICO UNO", "CLIENTE SINTETICO DOS", None}
    outsider = sign_in("outsider", None)
    assert outsider.get(f"{API}/metrics", params=query(DAY, DAY, ids="money.net_sales")).status_code == 403


# --- 11: the same KPI through every endpoint --------------------------------------------------------------------------


def test_the_same_kpi_through_metrics_dashboard_series_and_drilldown(sign_in, world: User) -> None:  # type: ignore[no-untyped-def]
    viewer = sign_in("viewer")
    params = query(PREVIOUS_DAY, DAY)
    by_metrics = {
        m["metric_id"]: m
        for m in viewer.get(f"{API}/metrics", params={**params, "ids": ",".join(MONEY + QUALITY)}).json()["metrics"]
    }
    by_dashboard = {
        m["metric_id"]: m for m in viewer.get(f"{API}/dashboard", params={**params, "block": "money"}).json()["metrics"]
    }
    assert set(by_dashboard) == set(MONEY)
    expected = {
        "money.net_sales": Decimal("2850.00"),
        "money.invoice_count": Decimal(5),
        "money.avg_ticket": Decimal("570.00"),
        "money.returns": Decimal("150.00"),
    }
    for metric_id, value in expected.items():
        assert number(by_metrics[metric_id]["value"]) == value, metric_id
        assert by_dashboard[metric_id] == by_metrics[metric_id], metric_id
        for grain in ("day", "week", "month"):
            points = viewer.get(f"{API}/series", params={**params, "metric_id": metric_id, "grain": grain}).json()[
                "points"
            ]
            if metric_id == "money.avg_ticket":
                numerator = sum(number(p["numerator"]) or 0 for p in points)
                denominator = sum(number(p["denominator"]) or 0 for p in points)
                assert (numerator / denominator).quantize(Decimal("0.01")) == value, grain
            else:
                assert sum(number(p["value"]) or 0 for p in points) == value, (metric_id, grain)
    for metric_id in ("money.net_sales", "money.invoice_count", "money.returns", "quality.unclassified_documents"):
        drill = viewer.get(f"{API}/drilldown", params={**params, "metric_id": metric_id, "limit": 2}).json()
        assert number(drill["value"]) == number(by_metrics[metric_id]["value"]), metric_id
        assert len(drill["items"]) <= 2
    count = viewer.get(
        f"{API}/drilldown", params={**params, "metric_id": "money.invoice_count", "limit": 2, "offset": 4}
    ).json()
    assert (count["total"], len(count["items"])) == (5, 1)
    ordered = viewer.get(
        f"{API}/drilldown", params={**params, "metric_id": "money.net_sales", "sort": "-signed_net"}
    ).json()
    assert [number(i["signed_net"]) for i in ordered["items"]][:2] == [Decimal("1000.00"), Decimal("1000.00")]
    assert number(ordered["items"][-1]["signed_net"]) == Decimal("-100.00")
