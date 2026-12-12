"""Read-only analytics under /api/v1/commercial/analytics (F2.1, METRICS.md v0.2). `viewer` reads; nothing writes.

The period governs every metric of a response; a filter a metric does not support makes it NOT_APPLICABLE, never a
value computed without the filter."""

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query

from app.core.clock import business_today
from app.core.errors import AppError
from app.modules.commercial.analytics import drilldown, periods, service
from app.modules.commercial.analytics.filters import Filters
from app.modules.commercial.analytics.schemas import DashboardBlockOut, DrilldownOut, MetricsOut, PeriodOut, SeriesOut
from app.modules.commercial.config.models import ZONE_TYPES
from app.platform.auth.access import require_module_access
from app.platform.auth.deps import DbSession
from app.platform.auth.models import User
from app.platform.settings.service import get_setting

router = APIRouter(prefix="/analytics")

Viewer = Annotated[User, Depends(require_module_access("commercial", "viewer"))]
Id = Annotated[int | None, Query(gt=0)]

BLOCKS: dict[str, tuple[str, ...]] = {
    "money": ("money.net_sales", "money.avg_ticket", "money.invoice_count", "money.returns"),
}


def period_query(
    period: Annotated[periods.Preset, Query(description="Preset del período")] = "month_current",
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
    compare: bool = True,
) -> tuple[periods.Preset, date | None, date | None, bool]:
    return period, start, end, compare


def filters_query(
    zone_id: Id = None,
    zone_type: str | None = None,
    salesperson_id: Id = None,
    price_list_id: Id = None,
    category_id: Id = None,
    product_id: Id = None,
    axum_salesperson_id: Id = None,
) -> Filters:
    if zone_type is not None and zone_type not in ZONE_TYPES:
        raise AppError(422, "invalid_filter", "Ese tipo de zona no existe.", {"zone_type": zone_type})
    given: dict[str, int | str | None] = {
        "zone_id": zone_id,
        "zone_type": zone_type,
        "salesperson_id": salesperson_id,
        "price_list_id": price_list_id,
        "category_id": category_id,
        "product_id": product_id,
        "axum_salesperson_id": axum_salesperson_id,
    }
    return {k: v for k, v in given.items() if v is not None}


PeriodQuery = Annotated[tuple[periods.Preset, date | None, date | None, bool], Depends(period_query)]
FiltersQuery = Annotated[Filters, Depends(filters_query)]


def _context(db: DbSession, query: PeriodQuery, filters: Filters) -> service.Context:
    preset, start, end, compare = query
    today = business_today()
    week_start = str(get_setting(db, "platform.week_start"))
    resolved = periods.resolve(preset, today=today, week_start=week_start, start=start, end=end, compare=compare)
    return service.context(db, resolved, today=today, week_start=week_start, filters=filters)


@router.get("/periods/resolve", response_model=PeriodOut, summary="Resolver período y comparación")
def resolve_period(db: DbSession, _: Viewer, query: PeriodQuery) -> PeriodOut:
    return service.period_out(_context(db, query, {}))


@router.get("/metrics", response_model=MetricsOut, summary="Métricas por id")
def metrics(
    db: DbSession,
    _: Viewer,
    query: PeriodQuery,
    filters: FiltersQuery,
    ids: Annotated[str, Query(description="Ids separados por coma, como en METRICS.md")],
) -> MetricsOut:
    specs = service.specs(ids.split(","))
    ctx = _context(db, query, filters)
    return MetricsOut(
        period=service.period_out(ctx), filters=filters, metrics=[service.evaluate(ctx, s) for s in specs]
    )


@router.get("/dashboard", response_model=DashboardBlockOut, summary="Bloque del Dashboard general")
def dashboard(
    db: DbSession, _: Viewer, query: PeriodQuery, filters: FiltersQuery, block: Literal["money"] = "money"
) -> DashboardBlockOut:
    specs = service.specs(list(BLOCKS[block]))
    ctx = _context(db, query, filters)
    return DashboardBlockOut(
        block=block,
        period=service.period_out(ctx),
        filters=filters,
        metrics=[service.evaluate(ctx, s) for s in specs],
    )


@router.get("/series", response_model=SeriesOut, summary="Serie de una métrica")
def series(
    db: DbSession,
    _: Viewer,
    query: PeriodQuery,
    filters: FiltersQuery,
    metric_id: str,
    grain: Literal["day", "week", "month"] = "day",
) -> SeriesOut:
    [spec] = service.specs([metric_id])
    return service.series(_context(db, query, filters), spec, grain)


@router.get("/drilldown", response_model=DrilldownOut, summary="Comprobantes detrás de una métrica")
def drill(
    db: DbSession,
    _: Viewer,
    query: PeriodQuery,
    filters: FiltersQuery,
    metric_id: str,
    sort: drilldown.Sort = "-business_date",
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DrilldownOut:
    preset, start, end, _compare = query
    today = business_today()
    week_start = str(get_setting(db, "platform.week_start"))
    resolved = periods.resolve(preset, today=today, week_start=week_start, start=start, end=end, compare=False)
    return drilldown.page(db, metric_id, resolved.period, filters, sort=sort, limit=limit, offset=offset)
