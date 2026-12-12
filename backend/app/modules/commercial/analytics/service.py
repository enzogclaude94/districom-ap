"""Evaluates metrics for a period: value, comparison, variation and reliability (METRICS.md §2, F2.0 §11 and §14)."""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Literal

from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.modules.commercial.analytics import documents
from app.modules.commercial.analytics.coverage import Coverage, coverage, has_history
from app.modules.commercial.analytics.documents import DocumentTotals
from app.modules.commercial.analytics.filters import Filters, not_applicable, reason
from app.modules.commercial.analytics.metrics import registry
from app.modules.commercial.analytics.metrics.registry import MetricSpec, Number, Signals
from app.modules.commercial.analytics.periods import DateRange, ResolvedPeriod, week_start_of
from app.modules.commercial.analytics.reliability import Assessment, Thresholds, business_weekdays, thresholds
from app.modules.commercial.analytics.schemas import (
    MetricValueOut,
    PeriodOut,
    QualityOut,
    RangeOut,
    ReasonOut,
    SeriesOut,
    SeriesPointOut,
    SourceOut,
)

NO_HISTORY = "sin historia"
INCOMPLETE = "comparación incompleta"
NO_BASE = "sin base de comparación"
PCT = Decimal("0.0001")
MAX_METRICS = 20
Grain = Literal["day", "week", "month"]


@dataclass(frozen=True)
class SourceData:
    """A source's days for the period and its comparison, read once per request."""

    days: dict[date, DocumentTotals]
    coverage: Coverage
    comparison_days: dict[date, DocumentTotals] | None
    comparison_coverage: Coverage | None
    history: bool  # the comparison period is within the source's history

    @property
    def comparison_complete(self) -> bool:
        """Every expected day of the comparison period has data (strict rule, Enzo 2026-12-12): a partially loaded
        period is never compared against."""
        return self.history and self.comparison_coverage is not None and not self.comparison_coverage.missing_days

    def comparison_label(self) -> str | None:
        if not self.history:
            return NO_HISTORY
        return None if self.comparison_complete else INCOMPLETE

    def totals(self) -> DocumentTotals:
        return documents.total(self.days.values())

    def comparison_totals(self) -> DocumentTotals | None:
        if self.comparison_days is None or not self.comparison_complete:
            return None
        return documents.total(self.comparison_days.values())


@dataclass(frozen=True)
class Context:
    resolved: ResolvedPeriod
    today: date
    week_start: str
    filters: Filters
    thresholds: Thresholds
    weekdays: frozenset[int]
    documents: SourceData


def specs(ids: list[str]) -> list[MetricSpec]:
    unique = list(dict.fromkeys(i.strip() for i in ids if i.strip()))
    if not unique:
        raise AppError(422, "metrics_required", "Indicá al menos una métrica.")
    if len(unique) > MAX_METRICS:
        raise AppError(422, "too_many_metrics", f"Se pueden pedir como máximo {MAX_METRICS} métricas por vez.")
    unknown = [i for i in unique if registry.get(i) is None]
    if unknown:
        raise AppError(422, "unknown_metric", "Hay métricas que no existen.", {"metric_ids": unknown})
    return [s for i in unique if (s := registry.get(i)) is not None]


def context(db: Session, resolved: ResolvedPeriod, *, today: date, week_start: str, filters: Filters) -> Context:
    weekdays = business_weekdays(db)
    first, last = documents.bounds(db)

    def source_coverage(period: DateRange, days: dict[date, DocumentTotals]) -> Coverage:
        loaded = {d for d, t in days.items() if t.documents > 0}
        return coverage(
            documents.SOURCE, period, loaded, first_day=first, data_through=last, today=today, weekdays=weekdays
        )

    current = documents.daily(db, resolved.period)
    comparison_days = comparison_coverage = None
    history = False
    if resolved.comparison is not None:
        comparison_days = documents.daily(db, resolved.comparison)
        comparison_coverage = source_coverage(resolved.comparison, comparison_days)
        history = has_history(resolved.comparison, first)
    data = SourceData(
        days=current,
        coverage=source_coverage(resolved.period, current),
        comparison_days=comparison_days,
        comparison_coverage=comparison_coverage if history else None,
        history=history,
    )
    return Context(resolved, today, week_start, filters, thresholds(db), weekdays, data)


def _range(period: DateRange) -> RangeOut:
    return RangeOut(start=period.start, end=period.end, days=period.days)


def period_out(ctx: Context) -> PeriodOut:
    c = ctx.documents.coverage
    comparison = ctx.resolved.comparison
    return PeriodOut(
        preset=ctx.resolved.preset,
        today=ctx.today,
        week_start=ctx.week_start,
        period=_range(ctx.resolved.period),
        comparison=_range(comparison) if comparison else None,
        comparison_label=ctx.documents.comparison_label() if comparison is not None else None,
        sources=[
            SourceOut(
                source=c.source,
                first_day=c.first_day,
                data_through=c.data_through,
                expected_days=c.expected_days,
                loaded_days=c.loaded_days,
                missing_days=list(c.missing_days),
                coverage=c.ratio,
            )
        ],
    )


def _variation(
    spec: MetricSpec, current: Number | None, previous: Number | None, unavailable: str | None, compared: bool
) -> tuple[Decimal | None, Number | None, str | None]:
    """METRICS.md §2.2: pct = (current - previous) / previous; 0/0 → 0; x/0 → null "sin base de comparación"; a
    ratio also reports its change in points (variation_abs)."""
    if not compared:
        return None, None, None
    if unavailable is not None:  # "sin historia" or "comparación incompleta": no previous, no variation
        return None, None, unavailable
    if current is None or previous is None:
        return None, None, None
    absolute: Number = current - previous
    if previous == 0:
        return (Decimal(0), absolute, None) if current == 0 else (None, absolute, NO_BASE)
    return (Decimal(absolute) / Decimal(previous)).quantize(PCT), absolute, None


def evaluate(ctx: Context, spec: MetricSpec) -> MetricValueOut:
    base = {
        "metric_id": spec.id,
        "label": spec.label,
        "unit": spec.unit,
        "source": spec.source,
        "definition": spec.description,
        "definition_ref": spec.definition_ref,
    }
    unsupported = not_applicable(ctx.filters, spec.supported_filters)
    if unsupported:
        return MetricValueOut(
            **base,
            applicability="NOT_APPLICABLE",
            reason=reason(unsupported, spec.not_applicable_reason),
            value=None,
            numerator=None,
            denominator=None,
            details=None,
            previous=None,
            variation_pct=None,
            variation_abs=None,
            variation_label=None,
            quality=None,
        )
    data = ctx.documents
    totals = data.totals()
    numbers = spec.compute(totals, data.coverage)
    previous: Number | None = None
    comparison_totals = data.comparison_totals()
    if comparison_totals is not None and data.comparison_coverage is not None:
        previous = spec.compute(comparison_totals, data.comparison_coverage).value
    compared = ctx.resolved.comparison is not None
    pct, absolute, label = _variation(
        spec, numbers.value, previous, data.comparison_label() if compared else None, compared
    )
    assessment = Assessment()
    for found in spec.assess(Signals(totals, data.coverage, data.comparison_coverage, ctx.thresholds)):
        assessment.add(found)
    return MetricValueOut(
        **base,
        applicability="APPLICABLE",
        reason=None,
        value=numbers.value,
        numerator=numbers.numerator,
        denominator=numbers.denominator,
        details=numbers.details,
        previous=previous,
        variation_pct=pct,
        variation_abs=absolute,
        variation_label=label,
        quality=QualityOut(
            status=assessment.status,
            reasons=[
                ReasonOut(code=r.code, status=r.status, message=r.message, value=r.value) for r in assessment.problems()
            ],
        ),
    )


def buckets(period: DateRange, grain: Grain, week_start: str) -> list[DateRange]:
    """The period cut by day, week (from `platform.week_start`) or month, each bucket clipped to the period."""
    result: list[DateRange] = []
    cursor = period.start
    while cursor <= period.end:
        if grain == "day":
            end = cursor
        elif grain == "week":
            end = week_start_of(cursor, week_start) + timedelta(days=6)
        else:
            following = (cursor.replace(day=28) + timedelta(days=4)).replace(day=1)
            end = following - timedelta(days=1)
        end = min(end, period.end)
        result.append(DateRange(cursor, end))
        cursor = end + timedelta(days=1)
    return result


def _points(
    ctx: Context, spec: MetricSpec, period: DateRange, days: dict[date, DocumentTotals], grain: Grain
) -> list[SeriesPointOut]:
    first, last = documents_bounds(ctx)
    points: list[SeriesPointOut] = []
    for bucket in buckets(period, grain, ctx.week_start):
        in_bucket = [t for d, t in days.items() if bucket.start <= d <= bucket.end]
        loaded = {d for d, t in days.items() if bucket.start <= d <= bucket.end and t.documents > 0}
        bucket_coverage = coverage(
            spec.source, bucket, loaded, first_day=first, data_through=last, today=ctx.today, weekdays=ctx.weekdays
        )
        totals = documents.total(in_bucket)
        if totals.documents == 0:  # nothing loaded: no value, never a zero (D12)
            points.append(
                SeriesPointOut(
                    start=bucket.start,
                    end=bucket.end,
                    value=None,
                    numerator=None,
                    denominator=None,
                    missing_days=len(bucket_coverage.missing_days),
                )
            )
            continue
        numbers = spec.compute(totals, bucket_coverage)
        points.append(
            SeriesPointOut(
                start=bucket.start,
                end=bucket.end,
                value=numbers.value,
                numerator=numbers.numerator,
                denominator=numbers.denominator,
                missing_days=len(bucket_coverage.missing_days),
            )
        )
    return points


def documents_bounds(ctx: Context) -> tuple[date | None, date | None]:
    c = ctx.documents.coverage
    return c.first_day, c.data_through


def series(ctx: Context, spec: MetricSpec, grain: Grain) -> SeriesOut:
    unsupported = not_applicable(ctx.filters, spec.supported_filters)
    base = {
        "metric_id": spec.id,
        "label": spec.label,
        "unit": spec.unit,
        "grain": grain,
        "period": period_out(ctx),
    }
    if unsupported:
        return SeriesOut(
            **base,
            applicability="NOT_APPLICABLE",
            reason=reason(unsupported, spec.not_applicable_reason),
            points=[],
            comparison_points=None,
        )
    data = ctx.documents
    comparison_points = None
    if ctx.resolved.comparison is not None and data.history and data.comparison_days is not None:
        comparison_points = _points(ctx, spec, ctx.resolved.comparison, data.comparison_days, grain)
    return SeriesOut(
        **base,
        applicability="APPLICABLE",
        reason=None,
        points=_points(ctx, spec, ctx.resolved.period, data.days, grain),
        comparison_points=comparison_points,
    )
