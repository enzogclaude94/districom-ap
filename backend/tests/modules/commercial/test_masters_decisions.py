"""F2.2-PREP, E1-a: `commercial apply-masters-decisions` (catalog/decisions.py). Synthetic products only.

The dry-run writes nothing; the apply needs the dry-run's token, runs in one transaction through the audited services
and verifies the result; a second run changes and records nothing. Products by exact code and description; a hand
decision is replaced only when the file names its exact state; P3 only on products without category; P7 ends not
eligible with its kind. Never creates products. P14 (seed-config): the old note of COMP. INTERNO X is corrected once."""

import json
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

import app.api.v1.router  # noqa: F401  (installs the modules: quality codes)
from app.cli import main as cli
from app.core.errors import AppError
from app.modules.commercial.catalog import decisions
from app.modules.commercial.catalog import service as catalog
from app.modules.commercial.catalog.models import Product
from app.modules.commercial.catalog.service import SourceProduct, upsert_from_source
from app.modules.commercial.config import seed
from app.modules.commercial.config import service as config
from app.modules.commercial.config.models import DocumentType, ProductCategory, SourceCategoryMapping
from app.modules.commercial.config.seed import seed_config
from app.platform.audit.models import AuditEvent
from app.platform.auth.models import User
from app.platform.quality.models import DataQualityIssue
from tests.imports.jobs import make_job

PRODUCTS = {
    "10": ("GASEOSA PRUEBA COLA 1.5 X6", "GASEOSAS"),
    "11": ("JUGO PRUEBA DURAZNO 1L X6", "GASEOSAS"),  # the source says GASEOSAS; the decision says JUGOS
    "20": ("VINO PRUEBA MALBEC 750", None),
    "21": ("LICOR PRUEBA 700", None),
    "30": ("ENVASE PRUEBA", None),
    "31": ("COMBO PRUEBA A/B", None),
    "40": ("BOT CERVEZA PRUEBA 1L", None),
}


@pytest.fixture
def admin(db: Session, make_user) -> User:  # type: ignore[no-untyped-def]
    user = make_user(email="admin@districom.test", role="admin")
    seed_config(db)
    job_id = make_job(db, user.id)
    for code, (description, rubro) in PRODUCTS.items():
        upsert_from_source(db, SourceProduct(code=code, description=description, category=rubro), job_id=job_id)
    db.commit()
    return user  # type: ignore[no-any-return]


def product(code: str, category: str, decision: str = "P4", **extra: Any) -> dict[str, Any]:
    return {"decision": decision, "code": code, "description": PRODUCTS[code][0], "category": category, **extra}


def decisions_file(
    products: list[dict[str, Any]] | None = None,
    *,
    categories: list[dict[str, Any]] | None = None,
    mappings: list[dict[str, Any]] | None = None,
    **top: Any,
) -> bytes:
    body: dict[str, Any] = {
        "format": "districom.commercial.masters-decisions",
        "version": 1,
        "categories": categories
        if categories is not None
        else [{"decision": "P7", "code": "NO_ANALITICO", "name": "No analítico", "default_analytics_eligible": False}],
        "source_category_mappings": mappings
        if mappings is not None
        else [{"decision": "P1", "source_category": "GASEOSAS", "category": "GASEOSAS"}],
        "products": products
        if products is not None
        else [
            product("11", "JUGOS", "P4"),
            product("20", "VINOS", "P3"),
            product("21", "BEBIDAS_BLANCAS", "P6"),
            product("30", "NO_ANALITICO", "P7", product_kind="CONTAINER"),
            product("31", "NO_ANALITICO", "P7", product_kind="COMBO"),
            product("40", "CERVEZAS", "P4"),
        ],
        **top,
    }
    return json.dumps(body, ensure_ascii=False).encode()


def state(db: Session, code: str) -> tuple[str | None, str, bool, str, str]:
    p = db.scalars(select(Product).where(Product.source_code == code)).one()
    db.refresh(p)
    category = db.get(ProductCategory, p.canonical_category_id) if p.canonical_category_id else None
    return (
        category.code if category else None,
        p.category_origin,
        p.analytics_eligible,
        p.eligibility_origin,
        p.product_kind,
    )


def events(db: Session) -> int:
    return int(db.scalar(select(func.count()).select_from(AuditEvent)) or 0)


def statuses(result: decisions.Plan) -> dict[str, str]:
    return {o.key: o.status for o in result.outcomes}


def dry_run(db: Session, raw: bytes) -> decisions.Plan:
    result = decisions.plan(db, decisions.load_file(raw))
    db.rollback()
    return result


def run(db: Session, admin: User, raw: bytes) -> decisions.Plan:
    token = dry_run(db, raw).plan_token
    return decisions.apply(db, admin, decisions.load_file(raw), plan_token=token, reason="Decisiones aprobadas")


# --- the file ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "problem"),
    [
        (b"not json", "JSON"),
        (decisions_file(format="otro"), "format"),
        (decisions_file(version=2), "version"),
        (decisions_file(extra=True), "extra"),
        (decisions_file([product("20", "VINOS"), product("20", "VINOS")]), "repetido"),
        (decisions_file([product("30", "NO_ANALITICO", "P7")]), "exige product_kind"),
        (decisions_file([product("30", "NO_ANALITICO", "P7", product_kind="PRODUCT")]), "no permitido"),
        (decisions_file([product("20", "VINOS", product_kind="CONTAINER")]), "solo P7"),
        (decisions_file([product("20", "VINOS", "P8")]), "decision"),
        (
            decisions_file(
                [
                    product(
                        "20",
                        "VINOS",
                        "P3",
                        replaces_manual={"category": None, "product_kind": "PRODUCT", "analytics_eligible": False},
                    )
                ]
            ),
            "P3 nunca",
        ),
        (
            decisions_file(
                categories=[{"decision": "P7", "code": "NO_ANALITICO", "name": "X", "default_analytics_eligible": True}]
            ),
            "default_analytics_eligible",
        ),
        (
            decisions_file(
                categories=[
                    {
                        "decision": "P7",
                        "code": "NO_ANALITICO",
                        "name": "X",
                        "default_product_kind": "CONTAINER",
                        "default_analytics_eligible": False,
                    }
                ]
            ),
            "default_product_kind",
        ),
        (decisions_file(mappings=[{"decision": "P1", "source_category": "  ", "category": "GASEOSAS"}]), "rubro vacío"),
        (
            decisions_file(
                mappings=[
                    {"decision": "P1", "source_category": "Gaseosas", "category": "GASEOSAS"},
                    {"decision": "P1", "source_category": "GASEOSAS", "category": "GASEOSAS"},
                ]
            ),
            "repetido",
        ),
        (decisions_file([{**product("20", "VINOS"), "code": 20}]), "code"),  # strict: no number for a text
    ],
)
def test_an_invalid_file_is_refused_before_reading_the_data(raw: bytes, problem: str) -> None:
    with pytest.raises(decisions.DecisionsFileError) as exc:
        decisions.load_file(raw)
    assert problem in "; ".join(exc.value.problems)


@pytest.mark.parametrize(
    ("raw", "problem"),
    [
        (decisions_file([product("20", "INEXISTENTE")]), "no existe"),
        (decisions_file([product("30", "VINOS", "P7", product_kind="CONTAINER")]), "P7 necesita"),
        (decisions_file([product("20", "NO_ANALITICO")]), "solo P7"),
        (
            decisions_file(mappings=[{"decision": "P1", "source_category": "X", "category": "NO_ANALITICO"}]),
            "no analítica",
        ),
    ],
)
def test_references_to_categories_are_checked(db: Session, admin: User, raw: bytes, problem: str) -> None:
    with pytest.raises(decisions.DecisionsFileError) as exc:
        dry_run(db, raw)
    assert problem in "; ".join(exc.value.problems)


# --- dry-run and apply ------------------------------------------------------------------------------------------


def test_the_dry_run_writes_nothing_and_its_token_is_stable(db: Session, admin: User) -> None:
    before_events, before = events(db), [state(db, c) for c in PRODUCTS]
    first = dry_run(db, decisions_file())
    assert first.counts() == {"applied": 8, "via_p1": 0, "unchanged": 0, "missing": 0, "mismatch": 0, "conflict": 0}
    assert dry_run(db, decisions_file()).plan_token == first.plan_token
    assert events(db) == before_events
    assert [state(db, c) for c in PRODUCTS] == before
    assert db.scalar(select(ProductCategory).where(ProductCategory.code == "NO_ANALITICO")) is None
    assert db.scalar(select(func.count()).select_from(SourceCategoryMapping)) == 0


def test_apply_runs_every_decision_through_the_audited_services(db: Session, admin: User) -> None:
    result = run(db, admin, decisions_file())
    assert result.changes() == 8
    category = db.scalars(select(ProductCategory).where(ProductCategory.code == "NO_ANALITICO")).one()
    assert (category.default_product_kind, category.default_analytics_eligible) == (None, False)
    assert state(db, "10") == ("GASEOSAS", "SOURCE_MAPPING", True, "CATEGORY_DEFAULT", "PRODUCT")  # by P1
    assert state(db, "11") == ("JUGOS", "MANUAL", True, "CATEGORY_DEFAULT", "PRODUCT")  # P4 over the source
    assert state(db, "20") == ("VINOS", "MANUAL", True, "CATEGORY_DEFAULT", "PRODUCT")
    assert state(db, "30") == ("NO_ANALITICO", "MANUAL", False, "CATEGORY_DEFAULT", "CONTAINER")
    assert state(db, "31") == ("NO_ANALITICO", "MANUAL", False, "CATEGORY_DEFAULT", "COMBO")
    # Each product decision is audited by set_canonical with the admin and the reason; one summary event.
    updates = db.scalars(select(AuditEvent).where(AuditEvent.event_type == "commercial.catalog.product_updated")).all()
    assert len(updates) == 6
    assert {u.user_id for u in updates} == {admin.id}
    assert all(u.payload["after"]["reason"].endswith("Decisiones aprobadas") for u in updates)
    [summary] = db.scalars(
        select(AuditEvent).where(AuditEvent.event_type == "commercial.masters.decisions_applied")
    ).all()
    assert summary.payload["counts"]["applied"] == 8
    assert summary.payload["file_sha256"] == result.file_sha256
    open_without_category = db.scalar(
        select(func.count())
        .select_from(DataQualityIssue)
        .where(DataQualityIssue.code == "commercial.product.without_category", DataQualityIssue.status == "open")
    )
    assert open_without_category == 0


def test_a_second_run_on_the_same_state_changes_and_records_nothing(db: Session, admin: User) -> None:
    run(db, admin, decisions_file())
    after = events(db)
    again = run(db, admin, decisions_file())
    assert again.changes() == 0
    assert set(statuses(again).values()) == {"unchanged"}
    assert events(db) == after


def test_a_change_after_the_dry_run_requires_a_new_one(db: Session, admin: User) -> None:
    raw = decisions_file()
    token = dry_run(db, raw).plan_token
    target = db.scalars(select(Product).where(Product.source_code == "21")).one()
    vinos = next(c.id for c in config.list_categories(db) if c.code == "VINOS")
    catalog.set_canonical(db, admin, target.id, {"category_id": vinos}, reason="Otro admin, en paralelo")
    before = events(db)
    with pytest.raises(decisions.PlanChangedError):
        decisions.apply(db, admin, decisions.load_file(raw), plan_token=token, reason="x")
    assert events(db) == before
    assert db.scalar(select(ProductCategory).where(ProductCategory.code == "NO_ANALITICO")) is None
    # Another file with the same token is refused too: the token binds the file's bytes.
    with pytest.raises(decisions.PlanChangedError):
        decisions.apply(db, admin, decisions.load_file(raw + b" "), plan_token=dry_run(db, raw).plan_token, reason="x")


def test_a_concurrent_apply_with_the_same_token_is_refused(db: Session, admin: User) -> None:
    raw = decisions_file()
    token = dry_run(db, raw).plan_token
    decisions.apply(db, admin, decisions.load_file(raw), plan_token=token, reason="Primero")
    before = events(db)
    with pytest.raises(decisions.PlanChangedError):
        decisions.apply(db, admin, decisions.load_file(raw), plan_token=token, reason="Segundo")
    assert events(db) == before


def test_missing_and_mismatched_products_are_reported_and_never_created(db: Session, admin: User) -> None:
    raw = decisions_file(
        [
            {"decision": "P3", "code": "999", "description": "NO EXISTE", "category": "VINOS"},
            {**product("20", "VINOS", "P3"), "description": "OTRA DESCRIPCION"},
            product("40", "CERVEZAS"),
        ],
        categories=[],
        mappings=[],
    )
    result = run(db, admin, raw)
    assert statuses(result) == {"999": "missing", "20": "mismatch", "40": "applied"}
    assert db.scalar(select(func.count()).select_from(Product)) == len(PRODUCTS)
    assert state(db, "20")[0] is None


def test_a_manual_decision_is_replaced_only_when_its_exact_state_is_named(db: Session, admin: User) -> None:
    vinos = next(c.id for c in config.list_categories(db) if c.code == "VINOS")
    target = db.scalars(select(Product).where(Product.source_code == "40")).one()
    catalog.set_canonical(db, admin, target.id, {"category_id": vinos}, reason="Antes")
    plain = decisions_file([product("40", "CERVEZAS")], categories=[], mappings=[])
    assert statuses(run(db, admin, plain)) == {"40": "conflict"}
    wrong = {"category": "VINOS", "product_kind": "PRODUCT", "analytics_eligible": False}
    assert statuses(
        run(db, admin, decisions_file([product("40", "CERVEZAS", replaces_manual=wrong)], categories=[], mappings=[]))
    ) == {"40": "conflict"}
    assert state(db, "40")[0] == "VINOS"
    named = {"category": "VINOS", "product_kind": "PRODUCT", "analytics_eligible": True}
    assert statuses(
        run(db, admin, decisions_file([product("40", "CERVEZAS", replaces_manual=named)], categories=[], mappings=[]))
    ) == {"40": "applied"}
    assert state(db, "40")[0] == "CERVEZAS"
    # Naming a manual state a product does not have is a conflict too: the file was written on another state.
    stale = decisions_file([product("21", "BEBIDAS_BLANCAS", replaces_manual=named)], categories=[], mappings=[])
    assert statuses(run(db, admin, stale)) == {"21": "conflict"}


def test_p3_acts_only_on_products_without_category(db: Session, admin: User) -> None:
    vinos = next(c.id for c in config.list_categories(db) if c.code == "VINOS")
    manual = db.scalars(select(Product).where(Product.source_code == "21")).one()
    catalog.set_canonical(db, admin, manual.id, {"category_id": vinos}, reason="Antes")
    raw = decisions_file(
        [product("10", "JUGOS", "P3"), product("21", "BEBIDAS_BLANCAS", "P3"), product("20", "VINOS", "P3")],
        categories=[],
    )
    result = run(db, admin, raw)
    # 10 got GASEOSAS from the file's own rubro mapping first: P3 does not apply, and the report says P1 changed it.
    assert statuses(result) == {"GASEOSAS": "applied", "10": "via_p1", "21": "conflict", "20": "applied"}
    assert state(db, "10")[:2] == ("GASEOSAS", "SOURCE_MAPPING")
    assert state(db, "21")[:2] == ("VINOS", "MANUAL")


def test_manual_eligibility_is_kept_and_p7_must_end_not_eligible(db: Session, admin: User) -> None:
    excluded = db.scalars(select(Product).where(Product.source_code == "40")).one()
    catalog.set_canonical(db, admin, excluded.id, {"analytics_eligible": False}, reason="Excluido a mano")
    run(db, admin, decisions_file([product("40", "CERVEZAS")], categories=None, mappings=[]))
    assert state(db, "40") == ("CERVEZAS", "MANUAL", False, "MANUAL", "PRODUCT")  # kept not eligible

    no_analitico = db.scalars(select(ProductCategory).where(ProductCategory.code == "NO_ANALITICO")).one()
    beer = next(c.id for c in config.list_categories(db) if c.code == "CERVEZAS")
    envase = db.scalars(select(Product).where(Product.source_code == "30")).one()
    catalog.set_canonical(db, admin, envase.id, {"category_id": beer, "analytics_eligible": True}, reason="Error")
    p7 = product("30", "NO_ANALITICO", "P7", product_kind="CONTAINER")
    assert statuses(run(db, admin, decisions_file([p7], categories=[], mappings=[]))) == {"30": "conflict"}
    named = {"category": "CERVEZAS", "product_kind": "PRODUCT", "analytics_eligible": True}
    run(db, admin, decisions_file([{**p7, "replaces_manual": named}], categories=[], mappings=[]))
    assert state(db, "30") == ("NO_ANALITICO", "MANUAL", False, "MANUAL", "CONTAINER")
    assert no_analitico.default_analytics_eligible is False


def test_a_failure_in_the_middle_leaves_nothing(db: Session, admin: User, monkeypatch: pytest.MonkeyPatch) -> None:
    raw = decisions_file()
    token = dry_run(db, raw).plan_token
    before, real, calls = events(db), catalog.set_canonical, []

    def failing(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == 3:
            raise RuntimeError("falla simulada")
        return real(*args, **kwargs)

    monkeypatch.setattr(catalog, "set_canonical", failing)
    with pytest.raises(RuntimeError):
        decisions.apply(db, admin, decisions.load_file(raw), plan_token=token, reason="x")
    assert events(db) == before
    assert db.scalar(select(ProductCategory).where(ProductCategory.code == "NO_ANALITICO")) is None
    assert db.scalar(select(func.count()).select_from(SourceCategoryMapping)) == 0
    assert {state(db, c)[0] for c in PRODUCTS} == {None}
    monkeypatch.setattr(catalog, "set_canonical", real)
    assert run(db, admin, raw).changes() == 8  # resumes from scratch: same plan, applied whole


def test_a_result_that_differs_from_the_plan_is_rolled_back(
    db: Session, admin: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = decisions_file()
    token = dry_run(db, raw).plan_token
    monkeypatch.setattr(decisions, "_differences", lambda expected, actual: ["producto 20"])
    before = events(db)
    with pytest.raises(decisions.PlanVerificationError):
        decisions.apply(db, admin, decisions.load_file(raw), plan_token=token, reason="x")
    assert events(db) == before
    assert state(db, "20")[0] is None


def test_only_a_commercial_admin_applies(db: Session, admin: User, make_user, grant) -> None:  # type: ignore[no-untyped-def]
    operator = make_user(email="operator@districom.test", role="viewer")
    grant("operator", "commercial", "operator")
    db.refresh(operator)
    raw = decisions_file()
    with pytest.raises(AppError) as exc:
        decisions.apply(db, operator, decisions.load_file(raw), plan_token=dry_run(db, raw).plan_token, reason="x")
    assert exc.value.code == "commercial_admin_required"
    with pytest.raises(AppError) as exc:
        decisions.apply(db, admin, decisions.load_file(raw), plan_token=dry_run(db, raw).plan_token, reason="  ")
    assert exc.value.code == "reason_required"


def test_later_imports_keep_the_applied_decisions(db: Session, admin: User) -> None:
    run(db, admin, decisions_file())
    job_id = make_job(db, admin.id)
    upsert_from_source(db, SourceProduct(code="11", description="JUGO PRUEBA DURAZNO 1L X6 NUEVO"), job_id=job_id)
    catalog.adopt_source_categories(
        db, {_id(db, "20"): {"CERVEZAS"}, _id(db, "30"): {"GASEOSAS"}}, job_id=job_id, origin="test"
    )
    db.commit()
    assert state(db, "11")[:2] == ("JUGOS", "MANUAL")
    assert state(db, "20")[:2] == ("VINOS", "MANUAL")
    assert state(db, "30") == ("NO_ANALITICO", "MANUAL", False, "CATEGORY_DEFAULT", "CONTAINER")


def _id(db: Session, code: str) -> int:
    return int(db.scalars(select(Product.id).where(Product.source_code == code)).one())


def test_the_cli_dry_run_then_apply_with_its_token(  # type: ignore[no-untyped-def]
    db: Session, admin: User, tmp_path, capsys
) -> None:
    path = tmp_path / "decisiones.json"
    path.write_bytes(decisions_file())
    base = ["commercial", "apply-masters-decisions", "--file", str(path), "--email", admin.email]
    assert cli([*base, "--dry-run"]) == 0
    report = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert (report["mode"], report["counts"]["applied"]) == ("dry-run", 8)
    assert db.scalar(select(ProductCategory).where(ProductCategory.code == "NO_ANALITICO")) is None
    assert cli([*base, "--plan-token", "otro", "--reason", "x"]) == 3  # a token from another plan
    capsys.readouterr()
    assert cli([*base, "--plan-token", report["plan_token"], "--reason", "Decisiones aprobadas"]) == 0
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["mode"] == "applied"
    assert cli([*base, "--dry-run"]) == 0
    again = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert cli([*base, "--plan-token", again["plan_token"], "--reason", "Otra vez"]) == 0
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["mode"] == "no-changes"
    path.write_bytes(b"{}")
    assert cli([*base, "--dry-run"]) == 1
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["mode"] == "invalid"


# --- R01: a kind that may have been set by hand -------------------------------------------------------------------


def _p7(code: str, kind: str = "CONTAINER", **extra: Any) -> bytes:
    return decisions_file([product(code, "NO_ANALITICO", "P7", product_kind=kind, **extra)], mappings=[])


def test_p7_does_not_replace_a_hand_kind_on_a_product_without_category(db: Session, admin: User) -> None:
    catalog.set_canonical(db, admin, _id(db, "30"), {"product_kind": "MERCH"}, reason="Tipo a mano")
    assert state(db, "30") == (None, "NONE", False, "NONE", "MERCH")
    result = run(db, admin, _p7("30"))
    assert statuses(result)["30"] == "conflict"
    assert "posiblemente fijado a mano" in next(o.detail for o in result.outcomes if o.key == "30")
    assert state(db, "30")[4] == "MERCH"
    named = {"category": None, "product_kind": "MERCH", "analytics_eligible": False}
    assert statuses(run(db, admin, _p7("30", replaces_manual=named)))["30"] == "applied"
    assert state(db, "30") == ("NO_ANALITICO", "MANUAL", False, "CATEGORY_DEFAULT", "CONTAINER")


def test_p7_does_not_replace_a_hand_kind_on_a_product_classified_by_its_rubro(db: Session, admin: User) -> None:
    run(db, admin, decisions_file([], categories=[]))  # P1: 10 and 11 get GASEOSAS from their rubro
    catalog.set_canonical(db, admin, _id(db, "10"), {"product_kind": "MERCH"}, reason="Tipo a mano")
    catalog.set_canonical(db, admin, _id(db, "11"), {"product_kind": "MERCH"}, reason="Tipo a mano")
    catalog.set_canonical(db, admin, _id(db, "11"), {"product_kind": "PRODUCT"}, reason="Vuelve al default, a mano")
    assert state(db, "10") == ("GASEOSAS", "SOURCE_MAPPING", True, "CATEGORY_DEFAULT", "MERCH")
    assert state(db, "11")[1:] == ("SOURCE_MAPPING", True, "CATEGORY_DEFAULT", "PRODUCT")
    raw = decisions_file(
        [
            product("10", "NO_ANALITICO", "P7", product_kind="COMBO"),
            product("11", "NO_ANALITICO", "P7", product_kind="COMBO"),
        ],
        mappings=[],
    )
    # 11's kind equals its category's default, but an audited edit set it by hand: protected all the same.
    assert statuses(run(db, admin, raw)) == {"NO_ANALITICO": "applied", "10": "conflict", "11": "conflict"}
    assert (state(db, "10")[4], state(db, "11")[4]) == ("MERCH", "PRODUCT")
    named = {"category": "GASEOSAS", "product_kind": "MERCH", "analytics_eligible": True}
    stale = {"category": "GASEOSAS", "product_kind": "PRODUCT", "analytics_eligible": True}
    raw = decisions_file(
        [
            product("10", "NO_ANALITICO", "P7", product_kind="COMBO", replaces_manual=named),
            product("11", "NO_ANALITICO", "P7", product_kind="COMBO", replaces_manual=named),  # not its state
        ],
        mappings=[],
    )
    assert statuses(run(db, admin, raw)) == {"NO_ANALITICO": "unchanged", "10": "applied", "11": "conflict"}
    assert state(db, "10") == ("NO_ANALITICO", "MANUAL", False, "CATEGORY_DEFAULT", "COMBO")
    raw = decisions_file(
        [product("11", "NO_ANALITICO", "P7", product_kind="COMBO", replaces_manual=stale)], mappings=[]
    )
    assert statuses(run(db, admin, raw))["11"] == "applied"


def test_p7_still_sets_an_automatic_kind(db: Session, admin: User) -> None:
    run(db, admin, decisions_file([], categories=[]))  # 10: GASEOSAS by its rubro, kind PRODUCT from the category
    assert state(db, "10")[4] == "PRODUCT"
    raw = decisions_file(
        [
            product("10", "NO_ANALITICO", "P7", product_kind="COMBO"),
            product("31", "NO_ANALITICO", "P7", product_kind="COMBO"),
        ],
        mappings=[],
    )
    assert statuses(run(db, admin, raw)) == {"NO_ANALITICO": "applied", "10": "applied", "31": "applied"}
    assert state(db, "10") == ("NO_ANALITICO", "MANUAL", False, "CATEGORY_DEFAULT", "COMBO")
    assert state(db, "31") == ("NO_ANALITICO", "MANUAL", False, "CATEGORY_DEFAULT", "COMBO")  # was UNCLASSIFIED
    assert run(db, admin, raw).changes() == 0


def _category_id(db: Session, code: str) -> int:
    return next(c.id for c in config.list_categories(db) if c.code == code)


@pytest.mark.parametrize("hand_kind", ["MERCH", "PRODUCT"])  # PRODUCT: the very default of the later category
def test_a_kind_chosen_with_a_category_survives_its_removal_and_a_p1_classification(
    db: Session, admin: User, hand_kind: str
) -> None:
    """R01.1: an edit that sets a category and a kind at once; then the category is removed; then P1 classifies the
    product by its rubro. The kind a person chose stays protected, even when it equals the new category's default."""
    catalog.set_canonical(
        db, admin, _id(db, "10"), {"category_id": _category_id(db, "VINOS"), "product_kind": hand_kind}, reason="A mano"
    )
    catalog.set_canonical(db, admin, _id(db, "10"), {"category_id": None}, reason="Sin categoría")
    run(db, admin, decisions_file([], categories=[]))  # P1: GASEOSAS
    assert state(db, "10") == ("GASEOSAS", "SOURCE_MAPPING", True, "CATEGORY_DEFAULT", hand_kind)
    p7 = product("10", "NO_ANALITICO", "P7", product_kind="COMBO")
    result = run(db, admin, decisions_file([p7], mappings=[]))
    assert statuses(result)["10"] == "conflict"
    assert state(db, "10")[4] == hand_kind
    named = {"category": "GASEOSAS", "product_kind": hand_kind, "analytics_eligible": True}
    assert statuses(run(db, admin, decisions_file([{**p7, "replaces_manual": named}], mappings=[])))["10"] == "applied"
    assert state(db, "10") == ("NO_ANALITICO", "MANUAL", False, "CATEGORY_DEFAULT", "COMBO")
    assert run(db, admin, decisions_file([p7], mappings=[])).changes() == 0  # and P7's own kind is protected now


def test_a_kind_a_category_gave_by_default_stays_automatic(db: Session, admin: User) -> None:
    """The same path, but the kind came from the category's default (no kind in the edit): provably automatic."""
    catalog.set_canonical(db, admin, _id(db, "10"), {"category_id": _category_id(db, "VINOS")}, reason="A mano")
    catalog.set_canonical(db, admin, _id(db, "10"), {"category_id": None}, reason="Sin categoría")
    run(db, admin, decisions_file([], categories=[]))
    assert state(db, "10")[:2] == ("GASEOSAS", "SOURCE_MAPPING")
    assert state(db, "10")[4] == "PRODUCT"
    p7 = product("10", "NO_ANALITICO", "P7", product_kind="COMBO")
    assert statuses(run(db, admin, decisions_file([p7], mappings=[])))["10"] == "applied"


def test_an_audited_kind_change_that_does_not_prove_it_was_automatic_is_protected(db: Session, admin: User) -> None:
    """An event written before R01.1 has no `product_kind_given`: a kind changed with a category is not provably the
    category's default, so it is protected."""
    catalog.set_canonical(db, admin, _id(db, "10"), {"category_id": _category_id(db, "VINOS")}, reason="A mano")
    event = db.scalars(select(AuditEvent).where(AuditEvent.event_type == "commercial.catalog.product_updated")).one()
    event.payload = {
        **event.payload,
        "after": {k: v for k, v in event.payload["after"].items() if k != "product_kind_given"},
    }
    db.commit()
    catalog.set_canonical(db, admin, _id(db, "10"), {"category_id": None}, reason="Sin categoría")
    run(db, admin, decisions_file([], categories=[]))
    p7 = product("10", "NO_ANALITICO", "P7", product_kind="COMBO")
    assert statuses(run(db, admin, decisions_file([p7], mappings=[])))["10"] == "conflict"


# --- R02: P1's indirect effects -----------------------------------------------------------------------------------


def test_the_dry_run_lists_every_product_p1_classifies(db: Session, admin: User) -> None:
    raw = decisions_file([product("10", "GASEOSAS", "P5"), product("20", "VINOS", "P3")], categories=[])
    result = dry_run(db, raw)
    assert [(e.code, e.source_category, e.category) for e in result.effects] == [
        ("10", "GASEOSAS", "GASEOSAS"),
        ("11", "GASEOSAS", "GASEOSAS"),  # in no product decision: listed all the same
    ]
    effect = result.effects[0]
    assert effect.before == {
        "category": None,
        "category_origin": "NONE",
        "analytics_eligible": False,
        "product_kind": "UNCLASSIFIED",
    }
    assert effect.expected == {
        "category": "GASEOSAS",
        "category_origin": "SOURCE_MAPPING",
        "analytics_eligible": True,
        "product_kind": "PRODUCT",
    }
    ten = next(o for o in result.outcomes if o.key == "10")
    assert (ten.status, ten.before, ten.expected) == ("via_p1", effect.before, effect.expected)
    assert "P1 lo clasifica" in ten.detail
    assert result.as_json()["p1_effects_count"] == 2
    assert result.blocked == []
    run(db, admin, raw)
    again = dry_run(db, raw)
    assert again.effects == []
    assert statuses(again)["10"] == "unchanged"


def test_a_mismatch_on_a_product_p1_changes_blocks_the_plan(db: Session, admin: User) -> None:
    wrong = {**product("11", "JUGOS"), "description": "OTRA DESCRIPCION"}
    raw = decisions_file([wrong], categories=[])
    result = dry_run(db, raw)
    assert statuses(result)["11"] == "mismatch"
    eleven = next(o for o in result.outcomes if o.key == "11")
    assert "P1 lo clasifica" in eleven.detail
    assert eleven.expected is not None
    assert eleven.expected["category"] == "GASEOSAS"  # never reported as untouched
    assert len(result.blocked) == 1
    assert "11" in result.blocked[0]
    before = events(db)
    with pytest.raises(decisions.PlanBlockedError):
        decisions.apply(db, admin, decisions.load_file(raw), plan_token=result.plan_token, reason="x")
    assert events(db) == before
    assert db.scalar(select(func.count()).select_from(SourceCategoryMapping)) == 0
    assert state(db, "11")[0] is None


def test_an_explicit_and_exact_authorization_lets_p1_change_that_product(db: Session, admin: User) -> None:
    wrong = {**product("11", "JUGOS"), "description": "OTRA DESCRIPCION"}

    def with_accepted(description: str) -> bytes:
        mapping = {
            "decision": "P1",
            "source_category": "GASEOSAS",
            "category": "GASEOSAS",
            "accepts_effects": [{"code": "11", "description": description}],
        }
        return decisions_file([wrong], categories=[], mappings=[mapping])

    assert dry_run(db, with_accepted("JUGO PRUEBA DURAZNO")).blocked  # not its description in the master: blocked
    raw = with_accepted(PRODUCTS["11"][0])
    result = run(db, admin, raw)
    assert result.blocked == []
    assert statuses(result) == {"GASEOSAS": "applied", "11": "mismatch"}
    assert state(db, "11")[:2] == ("GASEOSAS", "SOURCE_MAPPING")  # P1's effect, authorized; its own P4 not applied


def _authorized_file() -> bytes:
    mapping = {
        "decision": "P1",
        "source_category": "GASEOSAS",
        "category": "GASEOSAS",
        "accepts_effects": [{"code": "11", "description": PRODUCTS["11"][0]}],
    }
    return decisions_file(
        [{**product("11", "JUGOS"), "description": "OTRA DESCRIPCION"}], categories=[], mappings=[mapping]
    )


def test_the_same_file_with_an_applied_authorization_ends_with_no_changes(db: Session, admin: User) -> None:
    """R02.1: once applied, the authorization is verifiable in the data (the mapping exists and the product is what
    it gave), so repeating the file is not blocked and changes and records nothing."""
    assert statuses(run(db, admin, _authorized_file())) == {"GASEOSAS": "applied", "11": "mismatch"}
    after = events(db)
    again = dry_run(db, _authorized_file())
    assert again.blocked == []
    assert again.effects == []
    assert statuses(again) == {"GASEOSAS": "unchanged", "11": "mismatch"}  # the identity check still reports it
    assert run(db, admin, _authorized_file()).changes() == 0
    assert events(db) == after


def test_an_obsolete_authorization_blocks_the_repeated_file(db: Session, admin: User) -> None:
    run(db, admin, _authorized_file())
    catalog.set_canonical(db, admin, _id(db, "11"), {"category_id": _category_id(db, "JUGOS")}, reason="Ahora a mano")
    again = dry_run(db, _authorized_file())
    assert len(again.blocked) == 1
    assert "obsoleta" in again.blocked[0]
    with pytest.raises(decisions.PlanBlockedError):
        decisions.apply(db, admin, decisions.load_file(_authorized_file()), plan_token=again.plan_token, reason="x")
    # Never matched: a product the existing mapping did not classify (no rubro) is refused too.
    mapping = {
        "decision": "P1",
        "source_category": "GASEOSAS",
        "category": "GASEOSAS",
        "accepts_effects": [{"code": "20", "description": PRODUCTS["20"][0]}],
    }
    assert dry_run(db, decisions_file([], categories=[], mappings=[mapping])).blocked


def test_a_conflict_on_a_product_p1_changes_blocks_the_plan(db: Session, admin: User) -> None:
    named = {"category": None, "product_kind": "UNCLASSIFIED", "analytics_eligible": False}
    raw = decisions_file([product("10", "JUGOS", replaces_manual=named)], categories=[])
    result = dry_run(db, raw)
    assert statuses(result)["10"] == "conflict"
    assert result.blocked
    with pytest.raises(decisions.PlanBlockedError):
        decisions.apply(db, admin, decisions.load_file(raw), plan_token=result.plan_token, reason="x")


def test_an_authorization_for_a_product_p1_does_not_classify_is_refused(db: Session, admin: User) -> None:
    mapping = {
        "decision": "P1",
        "source_category": "GASEOSAS",
        "category": "GASEOSAS",
        "accepts_effects": [{"code": "20", "description": PRODUCTS["20"][0]}],
    }
    result = dry_run(db, decisions_file([], categories=[], mappings=[mapping]))
    assert result.blocked
    assert "20" in result.blocked[0]


# --- P14 --------------------------------------------------------------------------------------------------------


def _comp(db: Session) -> DocumentType:
    row = db.scalars(select(DocumentType).where(DocumentType.source_name == "COMP. INTERNO X")).one()
    db.refresh(row)
    return row


def test_p14_new_installations_get_the_corrected_note(db: Session) -> None:
    seed_config(db)
    row = _comp(db)
    assert row.notes == seed.DOCUMENT_TYPE_NOTES["COMP. INTERNO X"]
    assert (row.document_class, row.sign, row.commercial_universe) == ("INVOICE", 1, True)


def test_p14_corrects_only_the_old_exact_note_once(db: Session) -> None:
    seed_config(db)
    row = _comp(db)
    row.notes = seed.SUPERSEDED_DOCUMENT_TYPE_NOTES["COMP. INTERNO X"]
    db.commit()
    functional = (row.document_class, row.sign, row.commercial_universe, row.active)
    assert seed_config(db).document_type_notes == 1
    row = _comp(db)
    assert row.notes == seed.DOCUMENT_TYPE_NOTES["COMP. INTERNO X"]
    assert (row.document_class, row.sign, row.commercial_universe, row.active) == functional
    [event] = db.scalars(
        select(AuditEvent).where(AuditEvent.event_type == "commercial.config.document_type_note_corrected")
    ).all()
    assert event.payload["before"] == {"notes": seed.SUPERSEDED_DOCUMENT_TYPE_NOTES["COMP. INTERNO X"]}
    assert seed_config(db).document_type_notes == 0  # once
    row.notes = "Nota escrita por un admin"
    db.commit()
    assert seed_config(db).document_type_notes == 0  # someone else's note is never touched
    assert _comp(db).notes == "Nota escrita por un admin"


def test_the_cli_refuses_a_blocked_plan(db: Session, admin: User, tmp_path, capsys) -> None:  # type: ignore[no-untyped-def]
    path = tmp_path / "decisiones.json"
    path.write_bytes(decisions_file([{**product("11", "JUGOS"), "description": "OTRA"}], categories=[]))
    base = ["commercial", "apply-masters-decisions", "--file", str(path), "--email", admin.email]
    assert cli([*base, "--dry-run"]) == 0
    report = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert len(report["blocked"]) == 1
    assert [e["code"] for e in report["p1_effects"]] == ["10", "11"]
    assert cli([*base, "--plan-token", report["plan_token"], "--reason", "x"]) == 4
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["code"] == "masters_plan_blocked"
    assert db.scalar(select(func.count()).select_from(SourceCategoryMapping)) == 0
