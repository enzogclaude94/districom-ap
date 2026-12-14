"""Response contract of the analytics API (F2.0 §14). Values come computed: the frontend never calculates a KPI."""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

from app.modules.commercial.analytics.periods import Preset
from app.modules.commercial.analytics.reliability import Status

Number = Decimal | int
Applicability = Literal["APPLICABLE", "NOT_APPLICABLE", "INSUFFICIENT_HISTORY"]


class RangeOut(BaseModel):
    start: date
    end: date
    days: int


class SourceOut(BaseModel):
    """What a source has loaded for the period: the dashboard says how far the data goes."""

    source: str
    first_day: date | None
    data_through: date | None
    expected_days: int
    loaded_days: int
    missing_days: list[date]
    coverage: Decimal | None


class PeriodOut(BaseModel):
    preset: Preset
    today: date
    week_start: str
    period: RangeOut
    comparison: RangeOut | None
    comparison_label: str | None  # "sin historia" when the source had not started by the comparison period
    sources: list[SourceOut]


class ReasonOut(BaseModel):
    code: str
    status: Status
    message: str
    value: Number | None


class QualityOut(BaseModel):
    status: Status
    reasons: list[ReasonOut]


class MetricValueOut(BaseModel):
    metric_id: str
    label: str
    unit: Literal["ARS", "count", "ratio"]
    source: str
    definition: str
    definition_ref: str
    applicability: Applicability
    reason: str | None
    value: Number | None
    numerator: Number | None
    denominator: Number | None
    details: dict[str, Number | str | None] | None
    previous: Number | None
    variation_pct: Decimal | None
    variation_abs: Number | None
    variation_label: str | None
    quality: QualityOut | None  # absent when the metric does not apply


class MetricsOut(BaseModel):
    period: PeriodOut
    filters: dict[str, int | str]
    metrics: list[MetricValueOut]


class DashboardBlockOut(MetricsOut):
    block: Literal["money"]


class SeriesPointOut(BaseModel):
    start: date
    end: date
    value: Number | None  # no value when the bucket has no document loaded: never a zero
    numerator: Number | None
    denominator: Number | None
    missing_days: int


class SeriesOut(BaseModel):
    metric_id: str
    label: str
    unit: Literal["ARS", "count", "ratio"]
    grain: Literal["day", "week", "month"]
    applicability: Applicability
    reason: str | None
    period: PeriodOut
    points: list[SeriesPointOut]
    comparison_points: list[SeriesPointOut] | None


class DocumentRowOut(BaseModel):
    """A document as a drill-down shows it: the canonical customer's name only, never a CUIT, address, phone nor the
    file's raw code or name."""

    id: int
    business_date: date
    issued_at: datetime | None
    document_type: str
    document_class: str
    letter: str | None
    point_of_sale: str
    number: str
    customer_id: int | None
    customer_name: str | None
    net_amount: Decimal
    signed_net: Decimal
    total_amount: Decimal


class DrilldownOut(BaseModel):
    metric_id: str
    label: str
    unit: Literal["ARS", "count", "ratio"]
    applicability: Applicability
    reason: str | None
    period: RangeOut
    value: Number | None  # the metric recomputed from every row of the list (not only this page)
    total: int
    limit: int
    offset: int
    items: list[DocumentRowOut]
