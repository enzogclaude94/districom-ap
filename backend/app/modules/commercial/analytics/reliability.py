"""How much a metric can be trusted (METRICS.md §2.4, decision D10 of F2.0): OK, WARNING or UNRELIABLE, always with
the reasons. Thresholds are a setting (`commercial.quality_thresholds`), never code in a component."""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from sqlalchemy.orm import Session

from app.platform.settings.service import get_setting

Status = Literal["OK", "WARNING", "UNRELIABLE"]
_ORDER: dict[Status, int] = {"OK": 0, "WARNING": 1, "UNRELIABLE": 2}
THRESHOLDS_SETTING = "commercial.quality_thresholds"
WEEKDAYS_SETTING = "commercial.business_weekdays"


@dataclass(frozen=True)
class Thresholds:
    ok: Decimal
    warning: Decimal

    def status(self, coverage: Decimal) -> Status:
        if coverage >= self.ok:
            return "OK"
        if coverage >= self.warning:
            return "WARNING"
        return "UNRELIABLE"


@dataclass(frozen=True)
class Reason:
    code: str
    status: Status
    message: str
    value: Decimal | int | None = None


@dataclass
class Assessment:
    reasons: list[Reason] = field(default_factory=list)

    def add(self, reason: Reason) -> None:
        self.reasons.append(reason)

    @property
    def status(self) -> Status:
        worst: Status = "OK"
        for reason in self.reasons:
            if _ORDER[reason.status] > _ORDER[worst]:
                worst = reason.status
        return worst

    def problems(self) -> list[Reason]:
        """The reasons that lower the status (an OK reason is not a problem to show)."""
        return [r for r in self.reasons if r.status != "OK"]


def at_least_warning(status: Status) -> Status:
    return "WARNING" if status == "OK" else status


def thresholds(db: Session) -> Thresholds:
    raw = get_setting(db, THRESHOLDS_SETTING)
    ok, warning = Decimal(str(raw["ok"])), Decimal(str(raw["warning"]))
    if not (Decimal(0) <= warning <= ok <= Decimal(1)):
        raise ValueError(f"{THRESHOLDS_SETTING} must satisfy 0 <= warning <= ok <= 1")
    return Thresholds(ok, warning)


def business_weekdays(db: Session) -> frozenset[int]:
    days = frozenset(int(d) for d in get_setting(db, WEEKDAYS_SETTING))
    if not days or not days <= set(range(1, 8)):
        raise ValueError(f"{WEEKDAYS_SETTING} must be ISO weekdays 1..7")
    return days
