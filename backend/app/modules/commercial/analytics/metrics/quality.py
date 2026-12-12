"""Data quality metrics of the documents source (METRICS.md §4.2, D2 and D10 of F2.0): they explain why a money
metric is or is not reliable, and are metrics themselves so their numbers also have a definition."""

from decimal import Decimal

from app.modules.commercial.analytics import signals
from app.modules.commercial.analytics.coverage import Coverage
from app.modules.commercial.analytics.documents import SOURCE, DocumentTotals
from app.modules.commercial.analytics.filters import DOCUMENTS_NOT_APPLICABLE
from app.modules.commercial.analytics.metrics.registry import MetricSpec, Numbers, Signals, register
from app.modules.commercial.analytics.reliability import Reason

RATIO = Decimal("0.0001")


def _ratio(numerator: int, denominator: int) -> Decimal | None:
    return (Decimal(numerator) / Decimal(denominator)).quantize(RATIO) if denominator else None


def _unclassified_documents(t: DocumentTotals, _: Coverage) -> Numbers:
    details: dict[str, Decimal | int | str | None] = {
        "net_amount": t.unclassified_net,
        "total_amount": t.unclassified_total,
    }
    return Numbers(t.unclassified_documents, details=details)


def _unclassified_net(t: DocumentTotals, _: Coverage) -> Numbers:
    weight = signals.unclassified_weight(t)
    return Numbers(t.unclassified_net, t.unclassified_net, t.gross_sales + t.unclassified_net, {"weight": weight})


def _customer_resolved(t: DocumentTotals, _: Coverage) -> Numbers:
    return Numbers(
        _ratio(t.universe_with_customer, t.universe_documents), t.universe_with_customer, t.universe_documents
    )


def _days_loaded(_: DocumentTotals, c: Coverage) -> Numbers:
    details: dict[str, Decimal | int | str | None] = {
        "data_through": c.data_through.isoformat() if c.data_through else None,
        "missing_days": ",".join(d.isoformat() for d in c.missing_days[:62]) or None,
    }
    return Numbers(c.ratio, c.loaded_days, c.expected_days, details)


def _customer_resolved_assess(s: Signals) -> list[Reason]:
    ratio = _ratio(s.totals.universe_with_customer, s.totals.universe_documents)
    if ratio is None:
        return []
    status = s.thresholds.status(ratio)
    if status == "OK":
        return []
    message = "Hay comprobantes del universo sin cliente vinculado (Consumidor Final o código sin mapeo)."
    return [Reason("documents_without_customer", status, message, ratio)]


register(
    MetricSpec(
        id="quality.unclassified_documents",
        label="Comprobantes sin clasificar",
        unit="count",
        source=SOURCE,
        description=(
            "Cantidad de comprobantes de tipos sin clasificar en el período, aunque su neto sea cero. Quedan fuera del "
            "universo comercial; se informan su neto y su total."
        ),
        compute=_unclassified_documents,
        assess=lambda s: signals.unclassified_documents(s.totals),
        additive=True,
        not_applicable_reason=DOCUMENTS_NOT_APPLICABLE,
    )
)
register(
    MetricSpec(
        id="quality.unclassified_net",
        label="Neto sin clasificar",
        unit="ARS",
        source=SOURCE,
        description=(
            "Σ neto de los comprobantes sin clasificar del período. Su peso es ese neto sobre el neto de ventas del "
            "universo más ese neto."
        ),
        compute=_unclassified_net,
        assess=lambda s: signals.unclassified_net(s.totals, s.thresholds),
        additive=True,
        not_applicable_reason=DOCUMENTS_NOT_APPLICABLE,
    )
)
register(
    MetricSpec(
        id="quality.documents_customer_resolved",
        label="Comprobantes con cliente",
        unit="ratio",
        source=SOURCE,
        description="Comprobantes del universo con cliente vinculado / comprobantes del universo.",
        compute=_customer_resolved,
        assess=_customer_resolved_assess,
        not_applicable_reason=DOCUMENTS_NOT_APPLICABLE,
    )
)
register(
    MetricSpec(
        id="quality.documents_days_loaded",
        label="Días con comprobantes cargados",
        unit="ratio",
        source=SOURCE,
        description=(
            "Días hábiles del período (hasta hoy) con al menos un comprobante cargado / días hábiles del período. "
            "Un día sin carga es un día faltante, nunca una venta cero."
        ),
        compute=_days_loaded,
        assess=lambda s: signals.days(s.coverage, s.thresholds),
        not_applicable_reason=DOCUMENTS_NOT_APPLICABLE,
    )
)
