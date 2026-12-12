"""The reliability signals of the documents source (METRICS.md §2.4, D10 of F2.0). Each one says why, in Spanish."""

from decimal import Decimal

from app.modules.commercial.analytics.coverage import Coverage
from app.modules.commercial.analytics.documents import DocumentTotals
from app.modules.commercial.analytics.reliability import Reason, Thresholds, at_least_warning

RATIO = Decimal("0.0001")


def _day(value: object) -> str:
    return value.strftime("%d/%m/%Y") if hasattr(value, "strftime") else "-"


def days(coverage: Coverage, thresholds: Thresholds) -> list[Reason]:
    if coverage.data_through is None:
        return [Reason("no_data", "UNRELIABLE", "Todavía no hay comprobantes cargados.")]
    ratio = coverage.ratio
    if ratio is None or not coverage.missing_days:
        return []
    count = len(coverage.missing_days)
    status = at_least_warning(thresholds.status(ratio))  # any missing day: at least WARNING (D10)
    message = (
        f"Faltan {count} de {coverage.expected_days} días hábiles con comprobantes cargados "
        f"(último día con datos: {_day(coverage.data_through)}). Un día sin carga no es venta cero."
    )
    return [Reason("missing_days", status, message, count)]


def comparison_days(comparison: Coverage | None) -> list[Reason]:
    if comparison is None or not comparison.missing_days:
        return []
    count = len(comparison.missing_days)
    message = f"El período de comparación tiene {count} días hábiles sin comprobantes cargados."
    return [Reason("comparison_missing_days", "WARNING", message, count)]


def unclassified_documents(totals: DocumentTotals) -> list[Reason]:
    if totals.unclassified_documents == 0:
        return []
    message = (
        f"Hay {totals.unclassified_documents} comprobantes de tipos sin clasificar en el período: "
        "no suman a ninguna métrica de dinero."
    )
    return [Reason("unclassified_documents", "WARNING", message, totals.unclassified_documents)]


def unclassified_weight(totals: DocumentTotals) -> Decimal | None:
    """The unclassified net over the net of the universe's sales plus it: its weight in what the period sold."""
    base = totals.gross_sales + totals.unclassified_net
    if base <= 0:
        return None
    return (totals.unclassified_net / base).quantize(RATIO)


def unclassified_net(totals: DocumentTotals, thresholds: Thresholds) -> list[Reason]:
    if totals.unclassified_net <= 0:
        return []
    found = unclassified_weight(totals)
    weight = Decimal(1) if found is None else found
    status = at_least_warning(thresholds.status(Decimal(1) - weight))
    message = (
        "Comprobantes sin clasificar con neto en el período: no suman a la venta neta "
        f"({(weight * 100).quantize(Decimal('0.1'))} % de lo vendido)."
    )
    return [Reason("unclassified_net", status, message, weight)]


def money(totals: DocumentTotals, coverage: Coverage, comparison: Coverage | None, th: Thresholds) -> list[Reason]:
    """Every signal of the documents source: what any money metric is judged on."""
    return [
        *days(coverage, th),
        *unclassified_documents(totals),
        *unclassified_net(totals, th),
        *comparison_days(comparison),
    ]
