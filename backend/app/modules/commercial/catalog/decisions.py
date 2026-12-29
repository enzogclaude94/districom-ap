"""`commercial apply-masters-decisions` (F2.2-PREP, E1-a): apply an approved, versioned file of masters decisions.

The file carries the decisions Enzo approved for the catalog (P1 rubro → category mappings, P3-P6 product categories,
P7 non-analytic products and their category). It is handed to the command when it runs and is never committed: it
names real products. The command never creates products, customers or employees, and never decides P8-P10
(people and generic customers are confirmed in Mapeos and Maestros).

Two steps, always:
1. **Dry-run** (`plan`): reads only. It validates the file, simulates every decision on the current data and returns
   one outcome per decision plus a `plan_token`: a digest of the file's bytes and of the data the decisions read or
   change (categories, STORE SYS rubro mappings and every product's source and canonical fields). Nothing is written
   and no event is recorded.
2. **Apply** (`apply`) with that token. In one transaction: lock the catalog tables, simulate again, refuse if the
   token differs (the file or the data changed: a new dry-run is required), run the decisions through the audited
   services (`create_category`, `set_source_category`, `set_canonical`, each with the admin and the reason), check
   that the result is exactly the simulation, and commit once. Any error rolls everything back: the services take
   `commit=False`, so a failure never leaves a partial result. With nothing to change, nothing is written, not even
   the summary event, so a second run on the same state changes nothing and records nothing.

Per product, by exact code and expected description:
- P3 acts only on products with `category_origin = NONE` (after the file's own rubro mappings).
- P4-P7 classify a product without category or with one from a rubro mapping. A product classified by hand keeps its
  decision unless the file names its exact current state in `replaces_manual`.
- Eligibility decided by hand is kept; a kind is only set by P7, which also requires the product to end not eligible.
- A kind that may have been set by hand is kept too (R01): there is no origin column for the kind, so a kind counts
  as automatic only while it is UNCLASSIFIED or the default of the product's category, and no audited edit changed
  it by hand. P7 replaces any other kind only when the file names the product's exact state in `replaces_manual`.

P1's indirect effects (R02): every product a new rubro mapping classifies is listed in the dry-run with its state
before and the state expected. A product decision fulfilled by that mapping is reported `via_p1`, never `unchanged`.
When P1 changes a product whose own decision is a mismatch or a conflict, the plan is blocked (`blocked`): the apply
refuses until the file is fixed, or until the mapping names that product (code and current description) in
`accepts_effects`, which authorizes exactly that effect.
"""

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.modules.commercial.catalog import service as catalog
from app.modules.commercial.catalog.models import Product
from app.modules.commercial.config import service as config
from app.modules.commercial.config.models import PRODUCT_KINDS, ProductCategory, SourceCategoryMapping
from app.modules.commercial.config.service import source_key
from app.platform.audit.models import AuditEvent
from app.platform.audit.service import record_event
from app.platform.auth.access import module_role
from app.platform.auth.models import User
from app.platform.mappings.service import source_system_id

FORMAT = "districom.commercial.masters-decisions"
VERSION = 1
PRODUCT_DECISIONS = ("P3", "P4", "P5", "P6", "P7")
P7_KINDS = tuple(k for k in PRODUCT_KINDS if k not in ("PRODUCT", "UNCLASSIFIED"))
CATEGORY_CODE = re.compile(r"^[A-Z0-9_]{1,40}$")

# Outcomes, in Enzo's words: applied, no change, does not exist, description mismatch, conflict; plus via_p1: the
# decision changes nothing by itself, but a new rubro mapping of this plan does change the product (R02).
APPLIED, UNCHANGED, MISSING, MISMATCH, CONFLICT = "applied", "unchanged", "missing", "mismatch", "conflict"
VIA_P1 = "via_p1"
STATUSES = (APPLIED, VIA_P1, UNCHANGED, MISSING, MISMATCH, CONFLICT)


# --- the file ---------------------------------------------------------------------------------------------------


def _clean(value: str) -> str:
    return " ".join(value.split())


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class CategoryDecision(_Strict):
    """Only P7's non-analytic category: never eligible by default and with no default kind, so it never sets one."""

    decision: Literal["P7"]
    code: str
    name: str = Field(min_length=1, max_length=120)
    default_product_kind: None = None
    default_analytics_eligible: Literal[False]

    @field_validator("code")
    @classmethod
    def _code(cls, value: str) -> str:
        if not CATEGORY_CODE.match(value):
            raise ValueError("código de categoría inválido (A-Z, 0-9, _)")
        return value


class AcceptedEffect(_Strict):
    """A product this mapping may classify although its own decision is a mismatch or a conflict, named by its code
    and its current description in the master: the authorization holds only for that exact product."""

    code: str = Field(min_length=1, max_length=40)
    description: str = Field(min_length=1, max_length=300)

    @field_validator("code", "description")
    @classmethod
    def _text(cls, value: str) -> str:
        cleaned = _clean(value)
        if not cleaned:
            raise ValueError("vacío")
        return cleaned


class MappingDecision(_Strict):
    decision: Literal["P1"]
    source_category: str = Field(min_length=1, max_length=120)
    category: str
    accepts_effects: list[AcceptedEffect] = Field(default_factory=list)

    @field_validator("source_category")
    @classmethod
    def _rubro(cls, value: str) -> str:
        if not source_key(value):
            raise ValueError("rubro vacío")
        return _clean(value)


class ManualState(_Strict):
    """A product's current hand-made decision, exactly: what a decision may replace, and nothing else."""

    category: str | None
    product_kind: str
    analytics_eligible: bool


class ProductDecision(_Strict):
    decision: Literal["P3", "P4", "P5", "P6", "P7"]
    code: str = Field(min_length=1, max_length=40)
    description: str = Field(min_length=1, max_length=300)
    category: str
    product_kind: str | None = None
    replaces_manual: ManualState | None = None

    @field_validator("code", "description")
    @classmethod
    def _text(cls, value: str) -> str:
        cleaned = _clean(value)
        if not cleaned:
            raise ValueError("vacío")
        return cleaned


class DecisionsFile(_Strict):
    format: Literal["districom.commercial.masters-decisions"]
    version: Literal[1]
    categories: list[CategoryDecision] = Field(default_factory=list)
    source_category_mappings: list[MappingDecision] = Field(default_factory=list)
    products: list[ProductDecision] = Field(default_factory=list)


class DecisionsFileError(Exception):
    """The file cannot be used at all: nothing is planned or applied."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class LoadedFile:
    content: DecisionsFile
    sha256: str
    raw: bytes


def load_file(raw: bytes) -> LoadedFile:
    """Parse and validate the structure; references to the data are checked against the database by `plan`."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DecisionsFileError([f"no es JSON UTF-8 válido: {type(exc).__name__}"]) from exc
    try:
        content = DecisionsFile.model_validate(data)
    except ValidationError as exc:
        raise DecisionsFileError(
            [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors(include_url=False)]
        ) from exc
    problems: list[str] = []
    _duplicates(problems, "categoría", [c.code for c in content.categories])
    _duplicates(problems, "rubro", [source_key(m.source_category) for m in content.source_category_mappings])
    _duplicates(problems, "producto", [p.code for p in content.products])
    _duplicates(
        problems, "efecto aceptado", [a.code for m in content.source_category_mappings for a in m.accepts_effects]
    )
    for p in content.products:
        where = f"producto {p.code}"
        if p.decision == "P7":
            if p.product_kind is None:
                problems.append(f"{where}: P7 exige product_kind")
            elif p.product_kind not in P7_KINDS:
                problems.append(f"{where}: product_kind no permitido para P7 ({', '.join(P7_KINDS)})")
        elif p.product_kind is not None:
            problems.append(f"{where}: solo P7 fija product_kind")
        if p.decision == "P3" and p.replaces_manual is not None:
            problems.append(f"{where}: P3 nunca reemplaza una decisión manual")
        if p.replaces_manual is not None and p.replaces_manual.product_kind not in PRODUCT_KINDS:
            problems.append(f"{where}: replaces_manual.product_kind no permitido")
    if problems:
        raise DecisionsFileError(problems)
    return LoadedFile(content, hashlib.sha256(raw).hexdigest(), raw)


def _duplicates(problems: list[str], label: str, values: list[str]) -> None:
    seen: set[str] = set()
    for value in values:
        if value in seen:
            problems.append(f"{label} repetido en el archivo: {value}")
        seen.add(value)


# --- the state the decisions read and change ----------------------------------------------------------------------


@dataclass(frozen=True)
class CategoryState:
    code: str
    id: int | None  # None: created by this file
    default_product_kind: str | None
    default_analytics_eligible: bool


@dataclass(frozen=True)
class ProductState:
    id: int
    code: str
    description: str
    source_category: str | None
    category: str | None
    category_origin: str
    analytics_eligible: bool
    eligibility_origin: str
    product_kind: str
    kind_by_hand: bool = False  # an audited edit may have changed the kind by hand (R01, R01.1)


@dataclass
class State:
    categories: dict[str, CategoryState]
    mappings: dict[str, str]  # rubro key → category code
    products: dict[str, ProductState]  # by code

    def snapshot(self) -> dict[str, Any]:
        return {
            "categories": sorted(
                (c.code, c.default_product_kind, c.default_analytics_eligible) for c in self.categories.values()
            ),
            "mappings": sorted(self.mappings.items()),
            "products": sorted(
                (
                    p.code,
                    p.description,
                    p.source_category,
                    p.category,
                    p.category_origin,
                    p.analytics_eligible,
                    p.eligibility_origin,
                    p.product_kind,
                    p.kind_by_hand,
                )
                for p in self.products.values()
            ),
        }


def read_state(db: Session) -> State:
    rows = db.scalars(select(ProductCategory)).all()
    categories = {
        c.code: CategoryState(c.code, c.id, c.default_product_kind, c.default_analytics_eligible) for c in rows
    }
    by_id = {c.id: c.code for c in rows}
    store_sys = source_system_id(db, catalog.STORE_SYS)
    mappings = {
        m.source_category_key: by_id[m.category_id]
        for m in db.scalars(select(SourceCategoryMapping).where(SourceCategoryMapping.source_system_id == store_sys))
    }
    by_hand = _kinds_set_by_hand(db)
    products = {
        p.source_code: ProductState(
            p.id,
            p.source_code,
            _clean(p.source_description or ""),
            p.source_category,
            by_id.get(p.canonical_category_id) if p.canonical_category_id is not None else None,
            p.category_origin,
            p.analytics_eligible,
            p.eligibility_origin,
            p.product_kind,
            p.id in by_hand,
        )
        for p in db.scalars(select(Product))
    }
    return State(categories, mappings, products)


def _kinds_set_by_hand(db: Session) -> set[int]:
    """Products whose kind an audited edit may have changed by hand (R01.1). A kind change counts as automatic only
    when the event proves it: `set_canonical` records `product_kind_given = false`, so the only thing that changed
    the kind is a category's default on an UNCLASSIFIED product. An event without that field (before R01.1) proves
    nothing, even when the kind changed together with the category: it is protected."""
    found: set[int] = set()
    for entity_id, payload in db.execute(
        select(AuditEvent.entity_id, AuditEvent.payload).where(
            AuditEvent.event_type == "commercial.catalog.product_updated",
            AuditEvent.entity_type == "commercial.product",
        )
    ):
        before, after = (payload or {}).get("before") or {}, (payload or {}).get("after") or {}
        if before.get("product_kind") == after.get("product_kind"):
            continue
        if after.get("product_kind_given") is not False:
            found.add(int(entity_id))
    return found


def _kind_may_be_manual(state: State, product: ProductState) -> bool:
    """Conservative (R01): automatic only while UNCLASSIFIED, or the default of its category and never edited by
    hand. A kind on a product without category, or different from its category's default, may be a person's."""
    if product.product_kind == "UNCLASSIFIED":
        return False
    if product.kind_by_hand or product.category is None:
        return True
    category = state.categories.get(product.category)
    return category is None or category.default_product_kind != product.product_kind


# --- the plan -----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Outcome:
    section: str  # categories, source_category_mappings, products
    decision: str
    key: str  # category code, rubro or product code
    status: str
    detail: str = ""
    before: dict[str, Any] | None = None  # products: the state in the database
    expected: dict[str, Any] | None = None  # products: the state after the whole plan


@dataclass(frozen=True)
class Effect:
    """A product a new rubro mapping (P1) classifies in this plan."""

    code: str
    description: str
    source_category: str
    category: str
    before: dict[str, Any]
    expected: dict[str, Any]


@dataclass
class Plan:
    file_sha256: str
    plan_token: str
    outcomes: list[Outcome]
    expected: State  # the state after applying the plan
    steps: list[tuple[str, Any]] = field(default_factory=list)  # what apply runs, in order
    effects: list[Effect] = field(default_factory=list)  # P1's indirect effects
    blocked: list[str] = field(default_factory=list)  # why this plan cannot be applied as it is

    def counts(self) -> dict[str, int]:
        return {s: sum(1 for o in self.outcomes if o.status == s) for s in STATUSES}

    def changes(self) -> int:
        return self.counts()[APPLIED]

    def as_json(self) -> dict[str, Any]:
        return {
            "file_sha256": self.file_sha256,
            "plan_token": self.plan_token,
            "counts": self.counts(),
            "p1_effects_count": len(self.effects),
            "blocked": self.blocked,
            "decisions": [asdict(o) for o in self.outcomes],
            "p1_effects": [asdict(e) for e in self.effects],
        }


def _view(product: ProductState) -> dict[str, Any]:
    return {
        "category": product.category,
        "category_origin": product.category_origin,
        "analytics_eligible": product.analytics_eligible,
        "product_kind": product.product_kind,
    }


def plan(db: Session, loaded: LoadedFile) -> Plan:
    """Validate the file against the data and simulate it. Reads only."""
    before = read_state(db)
    token = hashlib.sha256(
        loaded.raw + b"\0" + json.dumps(before.snapshot(), sort_keys=True, default=str).encode()
    ).hexdigest()
    content = loaded.content
    _check_references(content, before)
    state = State(dict(before.categories), dict(before.mappings), dict(before.products))
    outcomes: list[Outcome] = []
    steps: list[tuple[str, Any]] = []
    blocked: set[str] = set()  # categories in conflict: nothing is classified into them
    effects: dict[str, tuple[MappingDecision, ProductState]] = {}  # product code → (mapping, state before)

    for c in content.categories:
        current = state.categories.get(c.code)
        if current is None:
            state.categories[c.code] = CategoryState(c.code, None, None, False)
            outcomes.append(Outcome("categories", c.decision, c.code, APPLIED, "se crea"))
            steps.append(("category", c))
        elif current.default_product_kind is None and current.default_analytics_eligible is False:
            outcomes.append(Outcome("categories", c.decision, c.code, UNCHANGED, "ya existe con esos valores"))
        else:
            blocked.add(c.code)
            outcomes.append(
                Outcome(
                    "categories",
                    c.decision,
                    c.code,
                    CONFLICT,
                    "ya existe con otros valores: "
                    f"kind={current.default_product_kind}, elegible={current.default_analytics_eligible}",
                )
            )

    for m in content.source_category_mappings:
        key = source_key(m.source_category)
        current_code = state.mappings.get(key)
        if m.category in blocked:
            outcomes.append(
                Outcome("source_category_mappings", m.decision, m.source_category, CONFLICT, "categoría en conflicto")
            )
        elif current_code == m.category:
            outcomes.append(Outcome("source_category_mappings", m.decision, m.source_category, UNCHANGED, "ya mapeado"))
        elif current_code is not None:
            outcomes.append(
                Outcome(
                    "source_category_mappings",
                    m.decision,
                    m.source_category,
                    CONFLICT,
                    f"ya mapeado a {current_code}",
                )
            )
        else:
            state.mappings[key] = m.category
            classified = _simulate_mapping(state, key, m.category)
            for product in classified:
                effects[product.code] = (m, product)
            outcomes.append(
                Outcome(
                    "source_category_mappings",
                    m.decision,
                    m.source_category,
                    APPLIED,
                    f"clasifica {len(classified)} producto(s) sin categoría (ver p1_effects)",
                )
            )
            steps.append(("mapping", m))

    ordered = [p for p in content.products if p.decision != "P3"] + [p for p in content.products if p.decision == "P3"]
    for p in ordered:
        outcome, step = _plan_product(state, p, blocked, p.code in effects)
        outcomes.append(outcome)
        if step is not None:
            steps.append(step)

    outcomes = [_with_states(o, before, state) for o in outcomes]
    reasons = _blocking(content, outcomes, effects, before)
    listed = [
        Effect(
            code,
            before.products[code].description,
            m.source_category,
            m.category,
            _view(product),
            _view(state.products[code]),
        )
        for code, (m, product) in sorted(effects.items())
    ]
    return Plan(loaded.sha256, token, outcomes, state, steps, listed, reasons)


def _with_states(outcome: Outcome, before: State, after: State) -> Outcome:
    if outcome.section != "products" or outcome.key not in before.products:
        return outcome
    return replace(outcome, before=_view(before.products[outcome.key]), expected=_view(after.products[outcome.key]))


def _blocking(
    content: DecisionsFile,
    outcomes: list[Outcome],
    effects: dict[str, tuple[MappingDecision, ProductState]],
    before: State,
) -> list[str]:
    """R02: P1 must not change a product whose own decision failed, unless the file authorizes that exact effect."""
    accepted = {a.code: (m, a) for m in content.source_category_mappings for a in m.accepts_effects}
    reasons: list[str] = []
    for code, (m, a) in sorted(accepted.items()):
        product = before.products.get(code)
        effect = effects.get(code)
        if product is None or product.description != a.description:
            reasons.append(f"producto {code}: accepts_effects no coincide con el maestro (código o descripción)")
        elif effect is not None and effect[0] is m:
            continue  # authorizes an effect of this plan
        elif not _effect_already_applied(m, product, before):
            reasons.append(
                f"producto {code}: accepts_effects en el rubro {m.source_category} no corresponde: el mapping no lo "
                "clasifica en este plan ni lo clasificó antes (autorización incorrecta u obsoleta)"
            )
    for o in outcomes:
        if o.section != "products" or o.status not in (MISMATCH, CONFLICT) or o.key not in effects:
            continue
        mapping = effects[o.key][0]
        authorized = accepted.get(o.key)
        if authorized is None or authorized[0] is not mapping:
            reasons.append(
                f"producto {o.key}: P1 (rubro {mapping.source_category}) lo clasifica en {mapping.category} "
                f"pero su decisión {o.decision} es {o.status}: corregí el archivo o autorizá el efecto en "
                "accepts_effects"
            )
    return reasons


def _effect_already_applied(m: MappingDecision, product: ProductState, before: State) -> bool:
    """R02.1: the same file again, after it was applied. The authorization still holds, and changes nothing, when
    that mapping already exists and the product is exactly what it gave: its category, by its rubro."""
    key = source_key(m.source_category)
    return (
        before.mappings.get(key) == m.category
        and product.category == m.category
        and product.category_origin == "SOURCE_MAPPING"
        and product.source_category is not None
        and source_key(product.source_category) == key
    )


def _check_references(content: DecisionsFile, state: State) -> None:
    declared = {c.code for c in content.categories}
    problems: list[str] = []

    def category(code: str) -> CategoryState | None:
        if code in declared:
            return CategoryState(code, None, None, False)
        return state.categories.get(code)

    for m in content.source_category_mappings:
        found = category(m.category)
        if found is None:
            problems.append(f"rubro {m.source_category}: la categoría {m.category} no existe")
        elif not found.default_analytics_eligible:
            problems.append(f"rubro {m.source_category}: un rubro no se mapea a una categoría no analítica")
    for p in content.products:
        found = category(p.category)
        where = f"producto {p.code}"
        if found is None:
            problems.append(f"{where}: la categoría {p.category} no existe")
            continue
        if p.decision == "P7" and found.default_analytics_eligible:
            problems.append(f"{where}: P7 necesita una categoría no analítica")
        if p.decision != "P7" and not found.default_analytics_eligible:
            problems.append(f"{where}: solo P7 usa una categoría no analítica")
        named = p.replaces_manual
        if named is not None and named.category is not None and category(named.category) is None:
            problems.append(f"{where}: replaces_manual.category no existe")
    if problems:
        raise DecisionsFileError(problems)


def _given(state: State, product: ProductState, code: str, origin: str) -> ProductState:
    """What `_give_category` does to a product: category defaults for eligibility unless decided by hand, and for
    the kind only while it is UNCLASSIFIED."""
    category = state.categories[code]
    eligible, eligibility_origin = product.analytics_eligible, product.eligibility_origin
    if eligibility_origin != "MANUAL":
        eligible, eligibility_origin = category.default_analytics_eligible, "CATEGORY_DEFAULT"
    kind = product.product_kind
    if kind == "UNCLASSIFIED" and category.default_product_kind:
        kind = category.default_product_kind
    return replace(
        product,
        category=code,
        category_origin=origin,
        analytics_eligible=eligible,
        eligibility_origin=eligibility_origin,
        product_kind=kind,
    )


def _simulate_mapping(state: State, key: str, code: str) -> list[ProductState]:
    """What `set_source_category` does: products without category and with this rubro get the category. Returns
    them as they were before."""
    classified: list[ProductState] = []
    for product in list(state.products.values()):
        if product.category_origin == "NONE" and product.source_category and source_key(product.source_category) == key:
            state.products[product.code] = _given(state, product, code, "SOURCE_MAPPING")
            classified.append(product)
    return classified


def _plan_product(
    state: State, p: ProductDecision, blocked: set[str], by_p1: bool
) -> tuple[Outcome, tuple[str, Any] | None]:
    """`by_p1`: a new rubro mapping of this plan classifies the product; the state read here already includes it."""
    p1 = " P1 lo clasifica en este plan (ver p1_effects)." if by_p1 else ""

    def out(status: str, detail: str = "") -> Outcome:
        return Outcome("products", p.decision, p.code, status, detail + p1)

    product = state.products.get(p.code)
    if product is None:
        return out(MISSING, "no existe en el maestro: no se crea"), None
    if product.description != p.description:
        return out(MISMATCH, f"descripción esperada «{p.description}», actual «{product.description}»"), None
    if p.category in blocked:
        return out(CONFLICT, f"la categoría {p.category} está en conflicto"), None

    if p.decision == "P3" and product.category_origin != "NONE":
        if product.category == p.category:
            return out(VIA_P1 if by_p1 else UNCHANGED, f"en {p.category} ({product.category_origin})"), None
        if product.category_origin == "MANUAL":
            return out(CONFLICT, f"clasificado a mano en {product.category}"), None
        if by_p1:
            return out(VIA_P1, f"P1 lo deja en {product.category}, no en {p.category}: P3 no aplica"), None
        return out(UNCHANGED, f"clasificado por la fuente en {product.category}: P3 no aplica"), None

    target = _given(state, product, p.category, "MANUAL")
    changes_kind = p.product_kind is not None and p.product_kind != product.product_kind
    if p.product_kind is not None:
        target = replace(target, product_kind=p.product_kind)
    if changes_kind:
        target = replace(target, kind_by_hand=True)  # P7 gives the kind: set_canonical records product_kind_given
    set_not_eligible = False
    if p.decision == "P7" and target.analytics_eligible:
        set_not_eligible = True  # only allowed below, when the manual eligibility is named in replaces_manual
        target = replace(target, analytics_eligible=False, eligibility_origin="MANUAL")

    done = product.category == p.category and (
        p.decision != "P7" or (product.product_kind == p.product_kind and not product.analytics_eligible)
    )
    if done:
        return out(VIA_P1 if by_p1 else UNCHANGED, f"en {p.category}"), None

    manual_kind = changes_kind and _kind_may_be_manual(state, product)
    manual = product.category_origin == "MANUAL" or set_not_eligible or manual_kind
    if not manual and p.replaces_manual is not None:
        return out(CONFLICT, "replaces_manual describe una decisión manual que el producto no tiene"), None
    if manual:
        named = p.replaces_manual
        current = ManualState(
            category=product.category, product_kind=product.product_kind, analytics_eligible=product.analytics_eligible
        )
        if named is None:
            if product.category_origin == "MANUAL":
                reason = f"clasificado a mano en {product.category}"
            elif set_not_eligible:
                reason = "elegibilidad decidida a mano"
            else:
                reason = f"tipo {product.product_kind} posiblemente fijado a mano"
            return out(CONFLICT, f"{reason}: hace falta replaces_manual con su estado actual"), None
        if named != current:
            return out(CONFLICT, f"replaces_manual no coincide con el estado actual ({current.model_dump()})"), None

    changes: dict[str, Any] = {"category": p.category}
    if p.product_kind is not None:
        changes["product_kind"] = p.product_kind
    if set_not_eligible:
        changes["analytics_eligible"] = False
    state.products[p.code] = target
    return out(APPLIED, f"{product.category or 'sin categoría'} → {p.category}"), ("product", (p, product.id, changes))


# --- apply --------------------------------------------------------------------------------------------------------


class PlanChangedError(AppError):
    def __init__(self) -> None:
        super().__init__(
            409,
            "masters_plan_changed",
            "El archivo o los datos cambiaron desde el dry-run: corré un dry-run nuevo y revisalo.",
        )


class PlanBlockedError(AppError):
    def __init__(self, reasons: list[str]) -> None:
        super().__init__(
            409,
            "masters_plan_blocked",
            "El plan tiene efectos de P1 sin resolver: corregí el archivo o autorizá el efecto (accepts_effects).",
            {"blocked": len(reasons)},
        )


class PlanVerificationError(AppError):
    def __init__(self, differences: list[str]) -> None:
        super().__init__(
            500,
            "masters_plan_not_verified",
            "El resultado no coincide con el plan: no se aplicó nada.",
            {"differences": differences},
        )


def require_admin(user: User) -> None:
    if not user.active or module_role(user, "commercial") != "admin":
        raise AppError(403, "commercial_admin_required", "Hace falta un administrador de Comercial.")


def apply(db: Session, actor: User, loaded: LoadedFile, *, plan_token: str, reason: str) -> Plan:
    """Apply the plan the dry-run showed, all or nothing. The caller's session must have no pending work."""
    require_admin(actor)
    clean_reason = _clean(reason)
    if not clean_reason:
        raise AppError(422, "reason_required", "Indicá el motivo.")
    try:
        # Writers of the catalog wait (imports, Maestros): the plan is checked and applied on a frozen state.
        db.execute(
            text(
                "LOCK TABLE commercial.product_categories, commercial.source_category_mappings, commercial.products "
                "IN SHARE ROW EXCLUSIVE MODE"
            )
        )
        current = plan(db, loaded)
        if current.plan_token != plan_token:
            raise PlanChangedError()
        if current.blocked:
            raise PlanBlockedError(current.blocked)
        if current.changes() == 0:
            db.rollback()
            return current
        ids: dict[str, int] = {code: c.id for code, c in current.expected.categories.items() if c.id is not None}
        for kind, item in current.steps:
            if kind == "category":
                row = config.create_category(
                    db,
                    actor,
                    code=item.code,
                    name=item.name,
                    default_product_kind=None,
                    default_analytics_eligible=False,
                    parent_id=None,
                    sort_order=900,
                    commit=False,
                )
                ids[item.code] = row.id
            elif kind == "mapping":
                catalog.set_source_category(
                    db, actor, source_category=item.source_category, category_id=ids[item.category], commit=False
                )
            else:
                decision, product_id, changes = item
                payload = {"category_id": ids[changes["category"]]}
                payload.update({k: v for k, v in changes.items() if k != "category"})
                catalog.set_canonical(
                    db, actor, product_id, payload, reason=f"{decision.decision}: {clean_reason}", commit=False
                )
        db.flush()
        db.expire_all()
        differences = _differences(current.expected, read_state(db))
        if differences:
            raise PlanVerificationError(differences)
        record_event(
            db,
            "commercial.masters.decisions_applied",
            user_id=actor.id,
            entity_type="commercial.masters_decisions",
            entity_id=loaded.sha256[:40],
            payload={
                "file_sha256": loaded.sha256,
                "plan_token": plan_token,
                "counts": current.counts(),
                "p1_effects": len(current.effects),
                "reason": clean_reason[:500],
            },
        )
        db.commit()
        return current
    except Exception:
        db.rollback()
        raise


def _differences(expected: State, actual: State) -> list[str]:
    found: list[str] = []
    for code in sorted(set(expected.categories) | set(actual.categories)):
        e, a = expected.categories.get(code), actual.categories.get(code)
        if (
            e is None
            or a is None
            or (e.default_product_kind, e.default_analytics_eligible)
            != (
                a.default_product_kind,
                a.default_analytics_eligible,
            )
        ):
            found.append(f"categoría {code}")
    if expected.mappings != actual.mappings:
        found.append("rubros")
    for code in sorted(set(expected.products) | set(actual.products)):
        e2, a2 = expected.products.get(code), actual.products.get(code)
        if e2 is None or a2 is None or replace(e2, id=0) != replace(a2, id=0):
            found.append(f"producto {code}")
    return found


def summary(result: Plan, *, mode: str) -> Mapping[str, Any]:
    return {"mode": mode, **result.as_json()}
