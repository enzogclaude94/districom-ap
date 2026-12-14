"""Money metrics (METRICS.md §4.1). Source: `documents` of the commercial universe, by their own business date."""

from decimal import ROUND_HALF_UP, Decimal

from app.modules.commercial.analytics import signals
from app.modules.commercial.analytics.coverage import Coverage
from app.modules.commercial.analytics.documents import SOURCE, DocumentTotals
from app.modules.commercial.analytics.filters import DOCUMENTS_NOT_APPLICABLE
from app.modules.commercial.analytics.metrics.registry import MetricSpec, Numbers, Signals, register
from app.modules.commercial.analytics.reliability import Reason

CENTS = Decimal("0.01")


def _assess(s: Signals) -> list[Reason]:
    return signals.money(s.totals, s.coverage, s.comparison_coverage, s.thresholds)


def _net_sales(t: DocumentTotals, _: Coverage) -> Numbers:
    return Numbers(t.net_sales)


def _sale_tickets(t: DocumentTotals, _: Coverage) -> Numbers:
    return Numbers(t.sale_tickets)


def _avg_ticket(t: DocumentTotals, _: Coverage) -> Numbers:
    value = (t.net_sales / t.sale_tickets).quantize(CENTS, ROUND_HALF_UP) if t.sale_tickets else None
    return Numbers(value, t.net_sales, t.sale_tickets)


def _returns(t: DocumentTotals, _: Coverage) -> Numbers:
    return Numbers(t.returns)


NET_SALES = register(
    MetricSpec(
        id="money.net_sales",
        label="Venta neta",
        unit="ARS",
        source=SOURCE,
        description=(
            "Σ neto por signo de los comprobantes del universo comercial, por su propia fecha. Las devoluciones y "
            "notas de crédito restan; los tipos sin clasificar no suman."
        ),
        compute=_net_sales,
        assess=_assess,
        additive=True,
        not_applicable_reason=DOCUMENTS_NOT_APPLICABLE,
    )
)
INVOICE_COUNT = register(
    MetricSpec(
        id="money.invoice_count",
        label="Comprobantes de venta",
        unit="count",
        source=SOURCE,
        description=(
            "Comprobantes de clase factura del universo con neto mayor a cero (incluye tickets de mostrador). Notas "
            "de crédito, notas de débito y devoluciones no cuentan."
        ),
        compute=_sale_tickets,
        assess=_assess,
        additive=True,
        not_applicable_reason=DOCUMENTS_NOT_APPLICABLE,
    )
)
AVG_TICKET = register(
    MetricSpec(
        id="money.avg_ticket",
        label="Ticket promedio",
        unit="ARS",
        source=SOURCE,
        description="Venta neta / comprobantes de venta. Sin comprobantes de venta no hay valor.",
        compute=_avg_ticket,
        assess=_assess,
        not_applicable_reason=DOCUMENTS_NOT_APPLICABLE,
    )
)
RETURNS = register(
    MetricSpec(
        id="money.returns",
        label="Devoluciones y notas de crédito",
        unit="ARS",
        source=SOURCE,
        description="Σ neto de los comprobantes del universo con signo negativo, expresado en positivo.",
        compute=_returns,
        assess=_assess,
        additive=True,
        not_applicable_reason=DOCUMENTS_NOT_APPLICABLE,
    )
)
