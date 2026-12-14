"""Drill-down of a documents metric: the documents behind the number, paginated in the database (F2.0 §13).

Each drill-down recomputes its metric from all its rows with its own query, so a test can compare it with the metric
the dashboard shows. Only the canonical customer's name is returned: never a CUIT, address, phone nor the raw code or
name the file brought.
"""

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import Integer, Numeric, func, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement, UnaryExpression

from app.core.errors import AppError
from app.modules.commercial.analytics import documents
from app.modules.commercial.analytics.filters import Filters, not_applicable, reason
from app.modules.commercial.analytics.metrics import registry
from app.modules.commercial.analytics.periods import DateRange
from app.modules.commercial.analytics.schemas import DocumentRowOut, DrilldownOut, RangeOut
from app.modules.commercial.config.models import DocumentType
from app.modules.commercial.documents.models import Document
from app.platform.customers.models import Customer

Sort = Literal["business_date", "-business_date", "signed_net", "-signed_net"]
SORTS: tuple[Sort, ...] = ("-business_date", "business_date", "-signed_net", "signed_net")


@dataclass(frozen=True)
class DocumentList:
    where: Callable[[], ColumnElement[bool]]
    value: Callable[[], ColumnElement[Decimal] | ColumnElement[int]]


def _sum_signed() -> ColumnElement[Decimal]:
    return func.coalesce(func.sum(documents.signed_net()), 0).cast(Numeric(16, 2))


def _sum_net() -> ColumnElement[Decimal]:
    return func.coalesce(func.sum(Document.net_amount), 0).cast(Numeric(16, 2))


def _count() -> ColumnElement[int]:
    return func.count().cast(Integer)


LISTS: dict[str, DocumentList] = {
    "money.net_sales": DocumentList(documents.in_universe, _sum_signed),
    "money.invoice_count": DocumentList(documents.is_sale_ticket, _count),
    "money.returns": DocumentList(documents.is_return, _sum_net),
    "quality.unclassified_documents": DocumentList(documents.is_unclassified, _count),
}


def _order(sort: Sort) -> list[UnaryExpression[Any]]:
    column = Document.business_date if sort.endswith("business_date") else documents.signed_net()
    first = column.desc() if sort.startswith("-") else column.asc()
    return [first, Document.id.desc()]


def page(
    db: Session, metric_id: str, period: DateRange, filters: Filters, *, sort: Sort, limit: int, offset: int
) -> DrilldownOut:
    spec = registry.get(metric_id)
    if spec is None:
        raise AppError(422, "unknown_metric", "Esa métrica no existe.", {"metric_ids": [metric_id]})
    listing = LISTS.get(metric_id)
    if listing is None:
        raise AppError(422, "drilldown_not_available", "Esa métrica no tiene detalle de comprobantes.")
    base = {
        "metric_id": spec.id,
        "label": spec.label,
        "unit": spec.unit,
        "period": RangeOut(start=period.start, end=period.end, days=period.days),
        "limit": limit,
        "offset": offset,
    }
    unsupported = not_applicable(filters, spec.supported_filters)
    if unsupported:
        return DrilldownOut(
            **base,
            applicability="NOT_APPLICABLE",
            reason=reason(unsupported, spec.not_applicable_reason),
            value=None,
            total=0,
            items=[],
        )
    where = (Document.business_date.between(period.start, period.end), listing.where())
    joined = select(Document).join(DocumentType, DocumentType.id == Document.document_type_id)
    total, value = db.execute(joined.with_only_columns(_count(), listing.value()).where(*where)).one()
    rows = db.execute(
        select(
            Document,
            DocumentType.source_name,
            DocumentType.document_class,
            documents.signed_net().label("signed_net"),
            Customer.display_name,
        )
        .join(DocumentType, DocumentType.id == Document.document_type_id)
        .outerjoin(Customer, Customer.id == Document.customer_id)
        .where(*where)
        .order_by(*_order(sort))
        .limit(limit)
        .offset(offset)
    ).all()
    items = [
        DocumentRowOut(
            id=d.id,
            business_date=d.business_date,
            issued_at=d.issued_at,
            document_type=type_name,
            document_class=document_class,
            letter=d.letter,
            point_of_sale=d.point_of_sale,
            number=d.number,
            customer_id=d.customer_id,
            customer_name=customer_name,
            net_amount=d.net_amount,
            signed_net=signed,
            total_amount=d.total_amount,
        )
        for d, type_name, document_class, signed, customer_name in rows
    ]
    return DrilldownOut(**base, applicability="APPLICABLE", reason=None, value=value, total=total, items=items)
