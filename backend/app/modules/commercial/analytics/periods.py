"""Periods and their comparison (METRICS.md §2). The only place that computes the dates of a period: the frontend
sends a preset (or a custom range) and shows what comes back."""

from calendar import monthrange
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

from app.core.errors import AppError

Preset = Literal[
    "today",
    "yesterday",
    "week_current",
    "week_previous",
    "month_current",
    "month_previous",
    "last_30_days",
    "custom",
]
PRESETS: tuple[Preset, ...] = (
    "today",
    "yesterday",
    "week_current",
    "week_previous",
    "month_current",
    "month_previous",
    "last_30_days",
    "custom",
)
WEEK_STARTS = ("MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY")
MAX_DAYS = 366


@dataclass(frozen=True)
class DateRange:
    start: date
    end: date

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def each_day(self) -> Iterator[date]:
        for offset in range(self.days):
            yield self.start + timedelta(days=offset)


@dataclass(frozen=True)
class ResolvedPeriod:
    preset: Preset
    period: DateRange
    comparison: DateRange | None


def _previous_days(current: DateRange) -> DateRange:
    """The N days right before an N-day range."""
    return DateRange(current.start - timedelta(days=current.days), current.start - timedelta(days=1))


def week_start_of(day: date, week_start: str) -> date:
    first = WEEK_STARTS.index(week_start) if week_start in WEEK_STARTS else 0
    return day - timedelta(days=(day.weekday() - first) % 7)


def _first_of_previous_month(day: date) -> date:
    return (day.replace(day=1) - timedelta(days=1)).replace(day=1)


def resolve(
    preset: Preset,
    *,
    today: date,
    week_start: str = "MONDAY",
    start: date | None = None,
    end: date | None = None,
    compare: bool = True,
) -> ResolvedPeriod:
    if preset != "custom" and (start is not None or end is not None):
        raise AppError(422, "invalid_period", "Las fechas desde/hasta solo se envían con el período personalizado.")
    comparison: DateRange
    if preset == "today":
        current = DateRange(today, today)
        comparison = _previous_days(current)
    elif preset == "yesterday":
        yesterday = today - timedelta(days=1)
        current = DateRange(yesterday, yesterday)
        comparison = _previous_days(current)
    elif preset == "week_current":
        first = week_start_of(today, week_start)
        current = DateRange(first, today)
        comparison = DateRange(first - timedelta(days=7), today - timedelta(days=7))  # the same stretch
    elif preset == "week_previous":
        first = week_start_of(today, week_start) - timedelta(days=7)
        current = DateRange(first, first + timedelta(days=6))
        comparison = DateRange(first - timedelta(days=7), first - timedelta(days=1))
    elif preset == "month_current":
        current = DateRange(today.replace(day=1), today)
        previous_first = _first_of_previous_month(today)
        last = monthrange(previous_first.year, previous_first.month)[1]
        comparison = DateRange(previous_first, previous_first.replace(day=min(today.day, last)))  # clipped
    elif preset == "month_previous":
        first = _first_of_previous_month(today)
        current = DateRange(first, today.replace(day=1) - timedelta(days=1))
        before = _first_of_previous_month(first)
        comparison = DateRange(before, first - timedelta(days=1))
    elif preset == "last_30_days":
        current = DateRange(today - timedelta(days=29), today)
        comparison = _previous_days(current)
    else:
        if start is None or end is None:
            raise AppError(422, "invalid_period", "El período personalizado necesita fecha desde y hasta.")
        if start > end:
            raise AppError(422, "invalid_period", "La fecha desde no puede ser posterior a la fecha hasta.")
        current = DateRange(start, end)
        if current.days > MAX_DAYS:
            raise AppError(422, "invalid_period", f"El período puede tener como máximo {MAX_DAYS} días.")
        comparison = _previous_days(current)
    return ResolvedPeriod(preset, current, comparison if compare else None)
