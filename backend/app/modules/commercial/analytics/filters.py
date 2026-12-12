"""The filters the analytics API accepts and the metrics each one applies to (METRICS.md §3, F2.0 §8, D13).

A filter a metric does not support is never ignored in silence: the metric answers NOT_APPLICABLE with the reason,
and no value (decision of F2.0 §8). Money comes from STORE SYS documents, which bring no zone, seller, price list nor
items, so no dimensional filter applies to it.
"""

from typing import Final

FILTER_LABELS: Final[dict[str, str]] = {
    "zone_id": "zona",
    "zone_type": "tipo de zona",
    "salesperson_id": "vendedor",
    "price_list_id": "lista de precios",
    "category_id": "categoría",
    "product_id": "producto",
    "axum_salesperson_id": "preventista de AXUM",
}

Filters = dict[str, int | str]

DOCUMENTS_NOT_APPLICABLE: Final = (
    "Los comprobantes de STORE SYS no traen zona, vendedor, lista de precios ni ítems: "
    "este filtro no aplica a las métricas de dinero."
)


def not_applicable(filters: Filters, supported: frozenset[str]) -> list[str]:
    """The filters given that a metric does not support, in a stable order."""
    return [name for name in FILTER_LABELS if name in filters and name not in supported]


def reason(unsupported: list[str], why: str) -> str:
    names = ", ".join(FILTER_LABELS[n] for n in unsupported)
    return f"No aplica el filtro de {names}. {why}"
