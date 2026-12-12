"""`MetricSpec` and the registry of metric ids (METRICS.md §4). A metric is computed only here; the dashboard, the
series and the metrics endpoint all call the same `compute`, and each drill-down recomputes its value from its rows."""

from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from app.modules.commercial.analytics.coverage import Coverage
from app.modules.commercial.analytics.documents import DocumentTotals
from app.modules.commercial.analytics.reliability import Reason, Thresholds

Unit = Literal["ARS", "count", "ratio"]
Number = Decimal | int


@dataclass(frozen=True)
class Numbers:
    value: Number | None
    numerator: Number | None = None
    denominator: Number | None = None
    details: dict[str, Number | str | None] | None = None


@dataclass(frozen=True)
class Signals:
    """What a metric's reliability is judged on: the totals and day coverage of its period and comparison."""

    totals: DocumentTotals
    coverage: Coverage
    comparison_coverage: Coverage | None
    thresholds: Thresholds


@dataclass(frozen=True)
class MetricSpec:
    id: str
    label: str
    unit: Unit
    source: str
    description: str
    compute: Callable[[DocumentTotals, Coverage], Numbers]
    assess: Callable[[Signals], list[Reason]]
    additive: bool = False  # the points of its series add up to the period's value
    supported_filters: frozenset[str] = field(default_factory=frozenset)
    not_applicable_reason: str = ""

    @property
    def definition_ref(self) -> str:
        return f"METRICS.md#{self.id}"


_REGISTRY: dict[str, MetricSpec] = {}


def register(spec: MetricSpec) -> MetricSpec:
    if spec.id in _REGISTRY:
        raise ValueError(f"Metric already registered: {spec.id}")
    _REGISTRY[spec.id] = spec
    return spec


def get(metric_id: str) -> MetricSpec | None:
    _load()
    return _REGISTRY.get(metric_id)


def all_specs() -> list[MetricSpec]:
    _load()
    return list(_REGISTRY.values())


def _load() -> None:
    # The metric modules register themselves on import; imported here so the registry is complete when read.
    from app.modules.commercial.analytics.metrics import money, quality  # noqa: F401
