"""The money source: `commercial.documents` read through `document_types` (METRICS.md §1).

One read-only query per range returns, for each business day, every component the money and documents-quality metrics
need. Metrics, series and the dashboard are sums of these days, so a KPI is the same whichever endpoint reads it. The
class, sign and universe are those of the type **now** (a reclassification is read at once, no document is rewritten).
"""

from collections.abc import Iterable
from dataclasses import dataclass, fields
from datetime import date
from decimal import Decimal

from sqlalchemy import Integer, Numeric, and_, case, func, select
from sqlalchemy.orm import InstrumentedAttribute, Session
from sqlalchemy.sql.elements import ColumnElement

from app.modules.commercial.analytics.periods import DateRange
from app.modules.commercial.config.models import DocumentType
from app.modules.commercial.documents.models import Document

SOURCE = "documents"
ZERO = Decimal("0.00")


def in_universe() -> ColumnElement[bool]:
    return DocumentType.commercial_universe.is_(True)


def is_sale_ticket() -> ColumnElement[bool]:
    """A sale ticket (METRICS.md §1.3): an INVOICE of the universe with a positive net. Credit and debit notes,
    returns and anything outside the universe never count (D6 of F2.0)."""
    return and_(in_universe(), DocumentType.document_class == "INVOICE", Document.net_amount > 0)


def is_return() -> ColumnElement[bool]:
    return and_(in_universe(), DocumentType.sign == -1)


def is_unclassified() -> ColumnElement[bool]:
    return DocumentType.document_class == "UNCLASSIFIED"


def signed_net() -> ColumnElement[Decimal]:
    return Document.net_amount * DocumentType.sign


@dataclass(frozen=True)
class DocumentTotals:
    """Additive components of a set of days."""

    documents: int = 0  # any type: a day with any document is a loaded day
    net_sales: Decimal = ZERO  # Σ signed net of the universe
    sale_tickets: int = 0
    returns: Decimal = ZERO  # Σ net (unsigned) of the universe's sign -1 types
    gross_sales: Decimal = ZERO  # Σ net of the universe's sign +1 types
    universe_documents: int = 0
    universe_with_customer: int = 0
    unclassified_documents: int = 0
    unclassified_net: Decimal = ZERO
    unclassified_total: Decimal = ZERO

    def __add__(self, other: "DocumentTotals") -> "DocumentTotals":
        return DocumentTotals(**{f.name: getattr(self, f.name) + getattr(other, f.name) for f in fields(self)})


def total(days: Iterable[DocumentTotals]) -> DocumentTotals:
    result = DocumentTotals()
    for day in days:
        result = result + day
    return result


def _sum(
    value: ColumnElement[Decimal] | InstrumentedAttribute[Decimal], where: ColumnElement[bool]
) -> ColumnElement[Decimal]:
    return func.coalesce(func.sum(case((where, value), else_=None)), 0).cast(Numeric(16, 2))


def _count(where: ColumnElement[bool]) -> ColumnElement[int]:
    return func.count().filter(where).cast(Integer)


def daily(db: Session, period: DateRange) -> dict[date, DocumentTotals]:
    statement = (
        select(
            Document.business_date,
            func.count().cast(Integer),
            _sum(signed_net(), in_universe()),
            _count(is_sale_ticket()),
            _sum(Document.net_amount, is_return()),
            _sum(Document.net_amount, and_(in_universe(), DocumentType.sign == 1)),
            _count(in_universe()),
            _count(and_(in_universe(), Document.customer_id.is_not(None))),
            _count(is_unclassified()),
            _sum(Document.net_amount, is_unclassified()),
            _sum(Document.total_amount, is_unclassified()),
        )
        .join(DocumentType, DocumentType.id == Document.document_type_id)
        .where(Document.business_date.between(period.start, period.end))
        .group_by(Document.business_date)
    )
    return {row[0]: DocumentTotals(*row[1:]) for row in db.execute(statement)}


def bounds(db: Session) -> tuple[date | None, date | None]:
    """The first and last business day with any document loaded."""
    first, last = db.execute(select(func.min(Document.business_date), func.max(Document.business_date))).one()
    return first, last
