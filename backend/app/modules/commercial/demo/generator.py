"""`commercial demo` (F1.8): a reproducible demo of Fase 1, built through the real pipelines.

Everything comes in as files (STORE SYS customers, articles, sales and documents; AXUM Compró / No compró) that go
through upload → analysis → confirmation like any import, and every decision afterwards is taken through the same
services as the screens (mappings, rubros, flags, Calidad). No final fact is inserted by hand.

The same seed and scale give the same data: the world is drawn from one `random.Random(seed)` over a fixed month
(October 2026), and `fingerprint` hashes the canonical result without ids or instants. It refuses a database that
already has imports, and production.

What it leaves, on purpose: two masters snapshots (zones, sellers and prices that change in between, a customer that
appears in sales before the master brings it, one that leaves the master), a month of sales and documents, a month of
AXUM no-purchases, confirmed salespeople, an excluded pseudo-seller, and open problems in Calidad (a zone no rule
classifies, a seller and a salesperson nobody linked, an unknown price list, a rubro without category, a reason
without category, a customer code that never got a master), plus some closed ones."""

import hashlib
import io
import json
import random
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.modules.commercial.catalog import service as catalog
from app.modules.commercial.catalog.models import Product
from app.modules.commercial.config.models import ProductCategory
from app.modules.commercial.config.seed import seed_config
from app.modules.commercial.demo import files
from app.platform.auth.models import User
from app.platform.customers import service as customers
from app.platform.imports import service as imports
from app.platform.imports.models import ImportJob
from app.platform.imports.registry import Declared
from app.platform.mappings import service as mappings
from app.platform.parties import service as parties
from app.platform.parties.schemas import EmployeeIn
from app.platform.quality import review

CUSTOMERS = "commercial.store_sys.customers"
PRODUCTS = "commercial.store_sys.products"
SALES = "commercial.store_sys.sales_lines"
DOCUMENTS = "commercial.store_sys.documents"
NO_PURCHASE = "commercial.axum.no_purchase"

MONTH_START, MONTH_END = date(2026, 10, 1), date(2026, 10, 31)
FIRST_SNAPSHOT, SECOND_SNAPSHOT = date(2026, 9, 30), date(2026, 10, 15)
REASON = "Demo F1.8"


@dataclass(frozen=True)
class Route:
    zone: str
    seller: str  # STORE SYS «vend»
    salesperson: str | None  # AXUM «Vendedor: NN»; None: nobody visits (the boca)
    weekdays: tuple[int, ...]  # Monday = 0
    employee: str | None  # who it is; None: left for Calidad


# Zone names the confirmed rules classify (LUVI, MAJU, LUMIVI, MAJUSA, BANDERA, BOCA DE EXPENDIO) and one they do
# not (MISA, unclassified on purpose, F1.2).
ROUTES = (
    Route("RUTA 01 - LUVI", "VENDEDOR 01", "01", (0, 2, 4), "Ana Demo"),
    Route("RUTA 02 - MAJU", "VENDEDOR 02", "02", (1, 3, 4), "Bruno Demo"),
    Route("RUTA 03 - LUMIVI", "VENDEDOR 03", "03", (0, 2, 4), "Carla Demo"),
    Route("RUTA 04 - MAJUSA", "VENDEDOR 04", "04", (1, 3, 4), "Diego Demo"),
    Route("BANDERA CENTRO", "VENDEDOR 05", "05", (3,), "Eva Demo"),
    Route("RUTA 06 - MISA", "VENDEDOR 06", "06", (0, 1, 2, 3, 4, 5), None),
    Route("BOCA DE EXPENDIO", "BOCA DE EXPENDIO", None, (0, 1, 2, 3, 4, 5), None),
)
ROUTE_WEIGHTS = (22, 22, 14, 14, 8, 10, 10)
KINDS = ("ALMACEN", "KIOSCO", "DESPENSA", "AUTOSERVICIO", "MAXIKIOSCO", "BAR", "MINIMERCADO", "PROVEEDURIA")
WORDS = ("DEL SOL", "LA ESQUINA", "EL PUENTE", "LOS ALAMOS", "SAN JOSE", "LA AMISTAD", "EL TREBOL", "DON PEPE")
RUBROS = {  # sales «rubro» → category code (seed_config); VARIOS stays without category, on purpose
    "GASEOSAS": "GASEOSAS",
    "CERVEZAS": "CERVEZAS",
    "VINOS": "VINOS",
    "AGUAS": "AGUAS",
    "JUGOS": "JUGOS",
    "BEBIDAS BLANCAS": "BEBIDAS_BLANCAS",
    "VARIOS": None,
}
RUBRO_WEIGHTS = (35, 25, 12, 10, 8, 6, 4)
FLAVORS = ("COLA", "LIMA", "NARANJA", "POMELO", "RUBIA", "NEGRA", "TINTO", "BLANCO", "MANZANA", "SIN GAS")
SIZES = ("500ML X12", "1.5L X6", "2.25L X6", "1L X12", "473ML X24", "750ML X6", "3L X4")
AXUM_REASONS = ("TIENE STOCK", "CERRADO", "NO ESTA EL ENCARGADO", "SIN DINERO", "COMPRA POR BEES", "VACACIONES")
AXUM_REASON_WEIGHTS = (45, 20, 12, 12, 8, 3)
NEW_REASON = "LOCAL EN OBRA"  # not in the confirmed mappings: arrives without category, with an issue
UNKNOWN_CUSTOMER = 9999  # sold to, never in the master: an orphan that stays
UNKNOWN_AXUM_CUSTOMER = "8888"


class DemoError(Exception):
    """The demo cannot run here; the message says why, in words for the terminal."""


@dataclass
class Customer:
    code: int
    name: str
    route: Route | None
    route_after: Route | None  # in the second snapshot
    in_second: bool = True
    first_sale: date = MONTH_START


@dataclass
class Article:
    code: int
    description: str
    rubro: str
    price: Decimal
    price_after: Decimal
    in_first: bool = True


@dataclass
class World:
    customers: list[Customer]
    articles: list[Article]
    sales: list[list[Any]] = field(default_factory=list)
    documents: list[list[Any]] = field(default_factory=list)
    visits: dict[str, list[list[str]]] = field(default_factory=dict)


def _days() -> list[date]:
    days, day = [], MONTH_START
    while day <= MONTH_END:
        if day.weekday() != 6:
            days.append(day)
        day += timedelta(days=1)
    return days


def build_world(seed: int, n_customers: int, n_products: int) -> World:
    """The whole month, drawn from the seed alone."""
    if n_customers < 20 or n_products < 10:
        raise DemoError("La demo necesita al menos 20 clientes y 10 artículos.")
    rng = random.Random(seed)  # noqa: S311  (a reproducible demo, not a secret)
    ruta = [r for r in ROUTES if r.salesperson]
    people: list[Customer] = [Customer(1001, "CONSUMIDOR FINAL", ROUTES[-1], ROUTES[-1])]
    for code in range(1002, 1000 + n_customers + 1):
        route = rng.choices(ROUTES, ROUTE_WEIGHTS)[0]
        name = f"{rng.choice(KINDS)} {rng.choice(WORDS)} {code}"
        moved = route.salesperson is not None and rng.random() < 0.04
        people.append(Customer(code, name, route, rng.choice(ruta) if moved else route))
    people[1].route = people[1].route_after = None  # a customer without zone nor seller: an issue
    people[2].in_second = False  # leaves the master: kept, flagged
    for offset in (1, 2):  # sold to before the master brings them: adopted by the second snapshot
        code = 1000 + n_customers + offset
        people.append(
            Customer(code, f"ALMACEN NUEVO {code}", None, ruta[offset], in_second=True, first_sale=date(2026, 10, 6))
        )

    articles: list[Article] = []
    rubros = list(RUBROS)
    for code in range(101, 101 + n_products + 1):
        rubro = rng.choices(rubros, RUBRO_WEIGHTS)[0]
        price = Decimal(rng.randrange(800, 40000, 50)) / 10
        after = (price * Decimal("1.08")).quantize(Decimal("0.01")) if rng.random() < 0.1 else price
        description = f"{rubro} {rng.choice(FLAVORS)} {rng.choice(SIZES)}"
        articles.append(Article(code, description, rubro, price, after))
    articles[-1].in_first = False  # sold before the master brings it: the second snapshot does

    world = World(people, articles)
    _month(rng, world)
    return world


def _month(rng: random.Random, world: World) -> None:
    invoice = 0
    for day in _days():
        minute: dict[str, int] = {}
        for person in world.customers:
            if person.first_sale > day:
                continue
            # Before the master brings a new customer, it is already sold to on the route it will have.
            route = (person.route_after if day >= SECOND_SNAPSHOT else person.route) or person.route_after
            if route is None:
                continue  # no zone: nobody visits nor sells to it in the demo
            visited = day.weekday() in route.weekdays
            buys = visited and rng.random() < (0.3 if route.salesperson is None else 0.55)
            lines: list[tuple[Article, int]] = []
            if buys:
                for article in rng.sample(world.articles, rng.randint(1, 4)):
                    lines.append((article, rng.randint(1, 10)))
            for article, quantity in lines:
                price_list = (
                    "LISTA 2"
                    if route.salesperson is None
                    else ("LISTA 3" if quantity >= 3 and rng.random() < 0.3 else "LISTA 1")
                )
                world.sales.append(
                    [
                        article.code,
                        article.description,
                        quantity,
                        article.rubro,
                        person.code,
                        person.name,
                        route.seller,
                        route.zone,
                        day,
                        price_list,
                    ]
                )
            if lines:
                invoice += 1
                net = sum(((a.price_after if day >= SECOND_SNAPSHOT else a.price) * q for a, q in lines), Decimal(0))
                letter = "A" if person.code % 5 == 0 else "B"
                world.documents.append(
                    [
                        datetime(day.year, day.month, day.day, 10, invoice % 60),
                        f"FACTURA {letter} 0003-{invoice:08d}",
                        person.name,
                        person.code,
                        net,
                        (net * Decimal("1.21")).quantize(Decimal("0.01")),
                        0,
                        day,
                    ]
                )
            if visited and route.salesperson is not None:
                at = minute.get(route.salesperson, 0)
                minute[route.salesperson] = at + 7
                result = "Si" if lines else rng.choices(AXUM_REASONS, AXUM_REASON_WEIGHTS)[0]
                if not lines and rng.random() < 0.02:
                    result = NEW_REASON
                world.visits.setdefault(route.salesperson, []).append(
                    files.axum_visit(str(person.code), person.name, result, day, at)
                )
    # What Calidad has to show: a customer without master, an unknown price list, an unknown document type, an
    # AXUM customer code nobody knows.
    article = world.articles[0]
    world.sales.append(
        [
            article.code,
            article.description,
            1,
            article.rubro,
            UNKNOWN_CUSTOMER,
            "CLIENTE SIN ALTA",
            "VENDEDOR 01",
            "RUTA 01 - LUVI",
            date(2026, 10, 7),
            "LISTA 9",
        ]
    )
    world.documents.append(
        [
            datetime(2026, 10, 9, 11, 0),
            "REMITO X 0001-00000001",
            "CLIENTE SIN ALTA",
            UNKNOWN_CUSTOMER,
            Decimal(0),
            Decimal(0),
            0,
            date(2026, 10, 9),
        ]
    )
    world.visits.setdefault("01", []).append(
        files.axum_visit(UNKNOWN_AXUM_CUSTOMER, "CLIENTE AXUM NUEVO", "CERRADO", date(2026, 10, 8), 600)
    )


def _customer_rows(world: World, second: bool) -> list[list[Any]]:
    """The first snapshot has everyone known on the 1st; the second drops one and brings the two new ones."""
    rows = []
    for person in world.customers:
        if (second and not person.in_second) or (not second and person.first_sale > MONTH_START):
            continue
        route = person.route_after if second else person.route
        rows.append(
            [
                person.code,
                person.name,
                None,
                f"CALLE DEMO {person.code}",
                None,
                files.NO_CUIT,
                route.zone if route else None,
                route.seller if route else None,
            ]
        )
    return rows


def _article_rows(world: World, second: bool) -> list[list[Any]]:
    return [
        [a.code, a.description, a.price_after if second else a.price] for a in world.articles if second or a.in_first
    ]


# --- running it ---------------------------------------------------------------------------------------------------


@dataclass
class Result:
    seed: int
    jobs: dict[str, str]
    fingerprint: str
    counts: dict[str, int]


def _import(
    db: Session, user: User, settings: Settings, data: bytes, name: str, import_type: str, declared: Declared
) -> ImportJob:
    job = imports.upload(db, user, settings, imports.Upload(io.BytesIO(data), name, None), import_type, declared)
    if job.status != "pending":
        raise DemoError(f"El archivo {name} no quedó listo para confirmar ({job.status}: {job.failure_reason}).")
    job = imports.confirm(db, user, settings, job.id)
    if job.status not in ("completed", "completed_with_warnings"):
        raise DemoError(f"El archivo {name} no se pudo confirmar ({job.status}: {job.failure_reason}).")
    return job


def _mapping(db: Session, entity_type: str, system: str, namespace: str, code: str) -> int | None:
    return mappings.resolve(db, mappings.MappingKey(entity_type, system, namespace, code)).mapping_id


def generate(
    db: Session, user: User, settings: Settings, *, seed: int = 1, n_customers: int = 300, n_products: int = 80
) -> Result:
    if settings.app_env == "production":
        raise DemoError("La demo no corre en producción.")
    if db.scalar(select(func.count()).select_from(ImportJob)):
        raise DemoError("La base ya tiene importaciones: la demo solo corre sobre una base sin datos comerciales.")
    world = build_world(seed, n_customers, n_products)
    seed_config(db)
    jobs: dict[str, str] = {}

    def load(key: str, data: bytes, name: str, import_type: str, declared: Declared | None = None) -> None:
        job = _import(db, user, settings, data, name, import_type, declared or Declared())
        jobs[key] = job.status

    load(
        "customers_1",
        files.customers_file(_customer_rows(world, False)),
        "clientes.xlsx",
        CUSTOMERS,
        Declared(snapshot_date=FIRST_SNAPSHOT),
    )
    load(
        "articles_1",
        files.articles_file(_article_rows(world, False)),
        "articulos.xlsx",
        PRODUCTS,
        Declared(snapshot_date=FIRST_SNAPSHOT),
    )
    load("sales", files.sales_file(world.sales), "ventas.xlsx", SALES, Declared(scope="FULL"))
    load("documents", files.documents_file(world.documents), "comprobantes.xlsx", DOCUMENTS)
    load("no_purchase", files.axum_file(sorted(world.visits.items())), "compro_no_compro.xlsx", NO_PURCHASE)

    _decide(db, user, world)

    load(
        "customers_2",
        files.customers_file(_customer_rows(world, True)),
        "clientes_15.xlsx",
        CUSTOMERS,
        Declared(snapshot_date=SECOND_SNAPSHOT),
    )
    load(
        "articles_2",
        files.articles_file(_article_rows(world, True)),
        "articulos_15.xlsx",
        PRODUCTS,
        Declared(snapshot_date=SECOND_SNAPSHOT),
    )
    digest, counts = fingerprint(db)
    return Result(seed, jobs, digest, counts)


def _decide(db: Session, user: User, world: World) -> None:
    """What people decide after the first imports, through the services the screens use."""
    for route in ROUTES:
        if route.employee is None:
            continue
        employee = parties.create_employee(db, EmployeeIn(full_name=route.employee), user_id=user.id)
        parties.assign_function(db, employee.id, "commercial.salesperson", date(2026, 9, 1), user_id=user.id)
        db.commit()
        for kind, system, namespace, code in (
            ("employee", "STORE_SYS", "seller", route.seller),
            ("employee", "AXUM", "salesperson", route.salesperson or ""),
        ):
            mapping_id = _mapping(db, kind, system, namespace, code)
            if mapping_id is not None:
                mappings.confirm(db, user, mapping_id, employee.id, reason=None, is_admin=True)
                db.commit()
    boca = _mapping(db, "employee", "STORE_SYS", "seller", "BOCA DE EXPENDIO")
    if boca is not None:
        mappings.exclude(db, user, boca, reason=f"{REASON}: pseudo-vendedor de la boca", is_admin=True)
        db.commit()
    # The articles master brings no rubro (like the real one): an admin classifies each product in Maestros. The
    # VARIOS ones stay without category, for Calidad.
    categories = {c.code: c.id for c in db.scalars(select(ProductCategory))}
    products = {p.source_code: p.id for p in db.scalars(select(Product))}
    for article in world.articles:
        category_code = RUBROS[article.rubro]
        if category_code is not None and str(article.code) in products:
            catalog.set_canonical(
                db, user, products[str(article.code)], {"category_id": categories[category_code]}, reason=REASON
            )
            db.commit()
    generic = _mapping(db, "customer", "STORE_SYS", "customer", "1001")
    if generic is not None:
        mapping = mappings.get(db, generic)
        if mapping.entity_id is not None:
            customers.set_flags(
                db, user, mapping.entity_id, is_generic=True, active=None, reason=f"{REASON}: consumidor final"
            )
            db.commit()
    orphan = db.execute(
        text(
            "SELECT id FROM data_quality_issues WHERE status = 'open' AND code LIKE '%customer%' "
            "AND dedupe_key LIKE :key ORDER BY id LIMIT 1"
        ),
        {"key": f"%{UNKNOWN_CUSTOMER}%"},
    ).scalar()
    if orphan is not None:
        review.decide(db, user, orphan, "ignored", note=f"{REASON}: cliente de prueba sin alta")
        db.commit()


# --- the fingerprint --------------------------------------------------------------------------------------------

FINGERPRINT_QUERIES: dict[str, str] = {
    "customers": "SELECT display_name, is_generic, active FROM customers",
    "zone_assignments": (
        "SELECT c.display_name, z.display_name, a.valid_from, a.valid_to, a.voided_at IS NOT NULL "
        "FROM commercial.customer_zone_assignments a "
        "JOIN customers c ON c.id = a.customer_id JOIN commercial.zones z ON z.id = a.zone_id"
    ),
    "seller_assignments": (
        "SELECT c.display_name, a.source_seller_label, a.valid_from, a.valid_to, a.voided_at IS NOT NULL, e.full_name "
        "FROM commercial.customer_salesperson_assignments a "
        "JOIN customers c ON c.id = a.customer_id LEFT JOIN employees e ON e.id = a.salesperson_id"
    ),
    "products": "SELECT source_code, source_description, canonical_category_id IS NOT NULL FROM commercial.products",
    "prices": (
        "SELECT p.source_code, l.list_number, pp.price, pp.valid_from, pp.valid_to FROM commercial.product_prices pp "
        "JOIN commercial.products p ON p.id = pp.product_id JOIN commercial.price_lists l ON l.id = pp.price_list_id"
    ),
    "sale_lines": (
        "SELECT business_date, source_customer_code, source_product_code, quantity, status, customer_id IS NOT NULL, "
        "product_id IS NOT NULL, salesperson_id IS NOT NULL, zone_id IS NOT NULL FROM commercial.sale_lines"
    ),
    "documents": "SELECT business_date, document_key, net_amount, customer_id IS NOT NULL FROM commercial.documents",
    "no_purchase_events": (
        "SELECT business_date, source_customer_code, source_salesperson, reason_source, status, "
        "customer_id IS NOT NULL, salesperson_id IS NOT NULL FROM commercial.no_purchase_events"
    ),
    "mappings": (
        "SELECT m.entity_type, s.code, m.namespace, m.external_id, m.status FROM external_entity_mappings m "
        "JOIN source_systems s ON s.id = m.source_system_id"
    ),
    "quality_issues": "SELECT code, dedupe_key, status, occurrences FROM data_quality_issues",
}


def fingerprint(db: Session) -> tuple[str, dict[str, int]]:
    """A hash of the canonical result, without ids or instants: the same seed gives the same one."""
    digest = hashlib.sha256()
    counts: dict[str, int] = {}
    for name, query in FINGERPRINT_QUERIES.items():
        rows = sorted(tuple(str(v) for v in row) for row in db.execute(text(query)).all())
        counts[name] = len(rows)
        digest.update(json.dumps([name, rows]).encode())
    return digest.hexdigest(), counts


def summary(result: Result) -> dict[str, Any]:
    return {"seed": result.seed, "jobs": result.jobs, "fingerprint": result.fingerprint, "counts": result.counts}
