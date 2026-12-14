"""F2.1: period presets and their comparison (METRICS.md §2.1), and the variation rules (§2.2). Pure functions: `today`
is given, never read from the clock."""

from datetime import date
from decimal import Decimal

import pytest

from app.core.errors import AppError
from app.modules.commercial.analytics.coverage import coverage, has_history
from app.modules.commercial.analytics.metrics import registry
from app.modules.commercial.analytics.periods import DateRange, resolve
from app.modules.commercial.analytics.reliability import Thresholds
from app.modules.commercial.analytics.service import _variation, buckets

WEDNESDAY = date(2026, 3, 11)


def r(start: date, end: date) -> DateRange:
    return DateRange(start, end)


@pytest.mark.parametrize(
    ("preset", "period", "comparison"),
    [
        ("today", r(WEDNESDAY, WEDNESDAY), r(date(2026, 3, 10), date(2026, 3, 10))),
        ("yesterday", r(date(2026, 3, 10), date(2026, 3, 10)), r(date(2026, 3, 9), date(2026, 3, 9))),
        ("week_current", r(date(2026, 3, 9), WEDNESDAY), r(date(2026, 3, 2), date(2026, 3, 4))),
        ("week_previous", r(date(2026, 3, 2), date(2026, 3, 8)), r(date(2026, 2, 23), date(2026, 3, 1))),
        ("month_current", r(date(2026, 3, 1), WEDNESDAY), r(date(2026, 2, 1), date(2026, 2, 11))),
        ("month_previous", r(date(2026, 2, 1), date(2026, 2, 28)), r(date(2026, 1, 1), date(2026, 1, 31))),
        ("last_30_days", r(date(2026, 2, 10), WEDNESDAY), r(date(2026, 1, 11), date(2026, 2, 9))),
    ],
)
def test_presets_and_their_comparison(preset: str, period: DateRange, comparison: DateRange) -> None:
    resolved = resolve(preset, today=WEDNESDAY)  # type: ignore[arg-type]
    assert (resolved.period, resolved.comparison) == (period, comparison)


def test_month_current_is_clipped_to_a_shorter_previous_month() -> None:
    resolved = resolve("month_current", today=date(2026, 3, 31))
    assert resolved.comparison == r(date(2026, 2, 1), date(2026, 2, 28))


def test_week_start_comes_from_the_setting() -> None:
    resolved = resolve("week_current", today=WEDNESDAY, week_start="SUNDAY")
    assert resolved.period == r(date(2026, 3, 8), WEDNESDAY)


def test_custom_range_compares_with_the_n_days_before() -> None:
    resolved = resolve("custom", today=WEDNESDAY, start=date(2026, 3, 1), end=date(2026, 3, 10))
    assert resolved.comparison == r(date(2026, 2, 19), date(2026, 2, 28))
    assert resolve("custom", today=WEDNESDAY, start=WEDNESDAY, end=WEDNESDAY, compare=False).comparison is None


@pytest.mark.parametrize(
    ("preset", "start", "end"),
    [
        ("custom", None, WEDNESDAY),
        ("custom", WEDNESDAY, date(2026, 3, 1)),
        ("custom", date(2024, 1, 1), WEDNESDAY),  # more than 366 days
        ("today", WEDNESDAY, WEDNESDAY),  # dates only with a custom period
    ],
)
def test_invalid_periods(preset: str, start: date | None, end: date | None) -> None:
    with pytest.raises(AppError) as exc:
        resolve(preset, today=WEDNESDAY, start=start, end=end)  # type: ignore[arg-type]
    assert exc.value.code == "invalid_period"


def test_variation_rules() -> None:
    spec = registry.get("money.net_sales")
    assert spec is not None
    assert _variation(spec, Decimal(150), Decimal(100), None, True) == (Decimal("0.5000"), Decimal(50), None)
    assert _variation(spec, Decimal(0), Decimal(0), None, True) == (Decimal(0), Decimal(0), None)
    assert _variation(spec, Decimal(10), Decimal(0), None, True) == (None, Decimal(10), "sin base de comparación")
    assert _variation(spec, Decimal(10), None, "sin historia", True) == (None, None, "sin historia")
    assert _variation(spec, Decimal(10), None, "comparación incompleta", True) == (None, None, "comparación incompleta")
    assert _variation(spec, Decimal(10), None, None, False) == (None, None, None)


def test_buckets_are_clipped_to_the_period() -> None:
    period = r(date(2026, 2, 25), date(2026, 3, 4))
    assert buckets(period, "month", "MONDAY") == [
        r(date(2026, 2, 25), date(2026, 2, 28)),
        r(date(2026, 3, 1), date(2026, 3, 4)),
    ]
    assert buckets(period, "week", "MONDAY") == [
        r(date(2026, 2, 25), date(2026, 3, 1)),
        r(date(2026, 3, 2), date(2026, 3, 4)),
    ]
    assert len(buckets(period, "day", "MONDAY")) == 8


def test_missing_days_are_business_days_up_to_today_without_data() -> None:
    week = r(date(2026, 3, 9), date(2026, 3, 15))  # Monday to Sunday
    found = coverage(
        "documents",
        week,
        {date(2026, 3, 9), date(2026, 3, 10)},
        first_day=date(2026, 3, 1),
        data_through=date(2026, 3, 10),
        today=WEDNESDAY,
        weekdays=frozenset(range(1, 7)),
    )
    # Thursday on is the future: not expected. Wednesday (today) has nothing yet: missing.
    assert (found.expected_days, found.loaded_days, found.missing_days) == (3, 2, (WEDNESDAY,))
    assert found.ratio == Decimal("0.6667")
    assert has_history(week, date(2026, 3, 1))
    assert not has_history(week, date(2026, 3, 10))
    assert not has_history(week, None)


def test_thresholds() -> None:
    th = Thresholds(Decimal("0.98"), Decimal("0.90"))
    assert [th.status(Decimal(v)) for v in ("1", "0.98", "0.9799", "0.90", "0.8999")] == [
        "OK",
        "OK",
        "WARNING",
        "WARNING",
        "UNRELIABLE",
    ]
