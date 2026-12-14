"""Which days of a period a source has loaded (METRICS.md §2.3, decision D12 of F2.0).

STORE SYS documents declare no period, so a day is "loaded" when it has at least one document of any type. A business
day (setting `commercial.business_weekdays`) up to today without any is a missing day: it lowers the reliability of
every metric of the source and is never read as a sale of zero.
"""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from app.modules.commercial.analytics.periods import DateRange

RATIO = Decimal("0.0001")


@dataclass(frozen=True)
class Coverage:
    source: str
    period: DateRange
    first_day: date | None
    data_through: date | None
    expected_days: int
    loaded_days: int
    missing_days: tuple[date, ...]

    @property
    def ratio(self) -> Decimal | None:
        if self.expected_days == 0:
            return None
        return (Decimal(self.loaded_days) / Decimal(self.expected_days)).quantize(RATIO)


def coverage(
    source: str,
    period: DateRange,
    loaded: Collection[date],
    *,
    first_day: date | None,
    data_through: date | None,
    today: date,
    weekdays: frozenset[int],
) -> Coverage:
    expected = [d for d in period.each_day() if d <= today and d.isoweekday() in weekdays]
    missing = tuple(d for d in expected if d not in loaded)
    return Coverage(
        source=source,
        period=period,
        first_day=first_day,
        data_through=data_through,
        expected_days=len(expected),
        loaded_days=len(expected) - len(missing),
        missing_days=missing,
    )


def has_history(period: DateRange, first_day: date | None) -> bool:
    """A comparison needs the source to have started by then (decision D11 of F2.0: history is per source)."""
    return first_day is not None and period.start >= first_day
