"""`commercial seed-config`: the configuration Enzo confirmed (2026-11-01 and 2026-11-03), loaded once.

Idempotent and conservative: it inserts the rows that are missing and never changes one that exists, so running it
again after an admin edited a list, a rule, a category or a type leaves the admin's decision. Product categories are
the seven Enzo confirmed (2026-11-04); no rubro is mapped to them here: a rubro is mapped by an admin when the real
articles master shows it (F1.3). MISA has no rule on purpose: it stays UNCLASSIFIED.
The articles master's `precio` feeds Lista 1 (Enzo, 2026-11-05), set once as an audited setting.
"""

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.commercial.config.models import (
    DocumentType,
    NoPurchaseReasonCategory,
    NoPurchaseReasonMapping,
    PriceList,
    ProductCategory,
    ZoneClassificationRule,
)
from app.modules.commercial.config.service import ARTICLES_PRICE_LIST_SETTING, AXUM_CUSTOMER_CODE_SETTING, source_key
from app.platform.audit.service import record_change, record_event
from app.platform.mappings.service import source_system_id
from app.platform.settings.models import AppSetting

CONFIRMED = "Confirmado por Enzo (F1.2, 2026-11-03)"
UNCLASSIFIED_NOTE = "Sin clasificar hasta confirmación de Enzo"

# The list the STORE SYS articles master's `precio` feeds (docs/IMPORTS.md §3.5). STORE SYS does not declare it; Enzo
# confirmed it (2026-11-05) from the real October sales export with amounts. Kept as an audited setting, never code.
ARTICLES_PRICE_LIST = 1
ARTICLES_PRICE_LIST_REASON = (
    "Confirmado por Enzo (2026-11-05) por análisis de exports reales de STORE SYS: el precio del maestro corresponde "
    "operativamente a Lista 1 (mediana precio cobrado/precio maestro = 1,000; 135/155 últimos precios con Lista 1 "
    "coinciden dentro de ±$0,05; las diferencias son bonificaciones, descuentos y redondeos). STORE SYS no declara "
    "la relación."
)

# (priority, pattern, zone_type, requires_visit, weekdays, description). Patterns match whole words of the zone's
# name: MAJU does not match MAJUSA, so both aliases get a rule, like LUVI and LUMIVI.
ZONE_RULES = (
    (10, "BOCA DE EXPENDIO", "OUTLET", False, (), "Boca de Expendio: sin visita"),
    (20, "BANDERA", "BANDERA", True, (4,), "Bandera: jueves"),
    (30, "LUVI", "PRESALE", True, (1, 3, 5), "LUVI = Lumivi: lunes, miércoles y viernes"),
    (31, "LUMIVI", "PRESALE", True, (1, 3, 5), "Lumivi: lunes, miércoles y viernes"),
    (40, "MAJU", "PRESALE", True, (2, 4, 5), "MAJU = Majusa: martes, jueves y viernes"),
    (41, "MAJUSA", "PRESALE", True, (2, 4, 5), "Majusa: martes, jueves y viernes"),
)

# (list_number, name, kind, description)
PRICE_LISTS = (
    (1, "Preventa oficial", "PRESALE_OFFICIAL", "Precio oficial de preventa"),
    (2, "Boca de Expendio", "OUTLET", "Precio de la boca de expendio"),
    (3, "Promo 3+ bultos", "PROMO_VOLUME", "Promocional por 3 bultos o más"),
    (4, "Especiales", "SPECIAL", "Precios especiales"),
    (5, "Bandera", "BANDERA", "Precio de Bandera"),
)

# (source name, class, sign, commercial_universe)
DOCUMENT_TYPES = (
    ("FACTURA A", "INVOICE", 1, True),
    ("FACTURA B", "INVOICE", 1, True),
    ("NOTA DE CREDITO A", "CREDIT_NOTE", -1, True),
    ("DEVOLUCION X", "RETURN", -1, True),
    ("RETIRO PR.", "INTERNAL_MOVEMENT", 0, False),
    ("RECIBOS X", "RECEIPT", 0, False),
    ("VALE PERSONAL V", "EMPLOYEE_VOUCHER", 0, False),
    # A counter ticket to Consumidor Final (Enzo, 2026-12-12, D1 of F2.0): a real sale despite its name.
    ("COMP. INTERNO X", "INVOICE", 1, True),
    # Outside the universe until Enzo says otherwise (FACTURA without letter: punto de venta 0000; D2 of F2.0).
    ("FACTURA", "UNCLASSIFIED", 0, False),
)

# Why each classified type is what it is, kept in its `notes` (the seed never changes an existing row: a database where
# a type already exists is reclassified by an admin in Maestros > Comprobantes, with a reason and an audit event).
DOCUMENT_TYPE_NOTES = {
    # P14 (Enzo, 2026-12-16): the class does not change (INVOICE, +1, in the universe); the description does.
    "COMP. INTERNO X": (
        "Confirmado por Enzo (F2.0 D1, 2026-12-12; nota corregida P14, 2026-12-16): comprobante X de venta, "
        "emitido a Consumidor Final o a clientes identificados"
    ),
}
# The exact note earlier seeds wrote; seed-config replaces it once, audited, and never a note someone else wrote.
SUPERSEDED_DOCUMENT_TYPE_NOTES = {
    "COMP. INTERNO X": "Confirmado por Enzo (F2.0, 2026-12-12): ticket de mostrador a Consumidor Final",
}
P14_REASON = "P14 (Enzo, 2026-12-16): nota corregida; la clasificación del comprobante no cambia"

# (code, name, default_product_kind, default_analytics_eligible, sort_order). A product of an eligible category can
# still be marked not eligible by hand (logistic or non-commercial articles) without excluding its whole rubro.
PRODUCT_CATEGORIES = (
    ("GASEOSAS", "Gaseosas", "PRODUCT", True, 10),
    ("VINOS", "Vinos", "PRODUCT", True, 20),
    ("CERVEZAS", "Cervezas", "PRODUCT", True, 30),
    ("JUGOS", "Jugos", "PRODUCT", True, 40),
    ("AGUAS", "Aguas", "PRODUCT", True, 50),
    ("BEBIDAS_BLANCAS", "Bebidas blancas", "PRODUCT", True, 60),
    ("MERCADERIA", "Mercadería", "PRODUCT", True, 70),
)

REASON_CATEGORIES = (
    ("STOCK", "Tiene stock"),
    ("NO_DISPONIBLE", "No disponible"),
    ("OTRO_CANAL", "Compra por otro canal"),
    ("RESTRICCION_FINANCIERA", "Restricción financiera"),
    ("OTRO", "Otro"),
)

AXUM_CUSTOMER_CODE_REASON = (
    "Confirmado por Enzo (2026-11-11) con el reporte real de AXUM «Compro no compro - Octubre.xlsx»: 401 de 402 "
    "«Cliente Id» existen como código del maestro de clientes de STORE SYS con el mismo nombre, y 1484 de 1490 filas "
    "«Si» tienen venta en STORE SYS del mismo cliente y día (ADR 018). Cada vínculo exige además que el nombre "
    "coincida."
)

# Checked against the real AXUM report (F1.4, 2026-11-11): the six reasons it brings, with these categories.
AXUM_REASONS = (
    ("TIENE STOCK", "STOCK"),
    ("CERRADO", "NO_DISPONIBLE"),
    ("NO ESTA EL ENCARGADO", "NO_DISPONIBLE"),
    ("VACACIONES", "NO_DISPONIBLE"),
    ("COMPRA POR BEES", "OTRO_CANAL"),
    ("SIN DINERO", "RESTRICCION_FINANCIERA"),
)


@dataclass
class SeedResult:
    zone_rules: int = 0
    price_lists: int = 0
    document_types: int = 0
    product_categories: int = 0
    reason_categories: int = 0
    reason_mappings: int = 0
    settings: int = 0
    document_type_notes: int = 0  # corrected, not inserted (P14)

    def total(self) -> int:
        return (
            self.zone_rules
            + self.price_lists
            + self.document_types
            + self.product_categories
            + self.reason_categories
            + self.reason_mappings
            + self.settings
            + self.document_type_notes
        )


def seed_config(db: Session) -> SeedResult:
    result = SeedResult()
    for priority, pattern, zone_type, visit, weekdays, description in ZONE_RULES:
        key = source_key(pattern)
        if db.scalar(select(ZoneClassificationRule.id).where(ZoneClassificationRule.pattern == key)) is None:
            db.add(
                ZoneClassificationRule(
                    priority=priority,
                    match_type="CONTAINS",
                    pattern=key,
                    zone_type=zone_type,
                    requires_visit=visit,
                    weekdays=list(weekdays),
                    description=description,
                )
            )
            result.zone_rules += 1
    for number, name, kind, description in PRICE_LISTS:
        if db.scalar(select(PriceList.id).where(PriceList.list_number == number)) is None:
            db.add(
                PriceList(
                    list_number=number,
                    code=f"LISTA_{number}",
                    name=name,
                    description=description,
                    kind=kind,
                    commercially_relevant=True,
                )
            )
            result.price_lists += 1
    for name, document_class, sign, universe in DOCUMENT_TYPES:
        key = source_key(name)
        if db.scalar(select(DocumentType.id).where(DocumentType.source_name_key == key)) is None:
            classified = document_class != "UNCLASSIFIED"
            db.add(
                DocumentType(
                    source_name=name,
                    source_name_key=key,
                    document_class=document_class,
                    sign=sign,
                    commercial_universe=universe,
                    decided_at=func.now() if classified else None,
                    notes=DOCUMENT_TYPE_NOTES.get(name, CONFIRMED) if classified else UNCLASSIFIED_NOTE,
                )
            )
            result.document_types += 1
    for name, old in SUPERSEDED_DOCUMENT_TYPE_NOTES.items():
        typed = db.scalars(
            select(DocumentType).where(DocumentType.source_name_key == source_key(name)).with_for_update()
        ).first()
        if typed is not None and typed.notes == old:
            typed.notes = DOCUMENT_TYPE_NOTES[name]
            record_change(
                db,
                "commercial.config.document_type_note_corrected",
                action="update",
                user_id=None,
                entity_type="commercial.document_type",
                entity_id=typed.id,
                before={"notes": old},
                after={"notes": typed.notes, "reason": P14_REASON},
            )
            result.document_type_notes += 1
    for code, name, kind, eligible, order in PRODUCT_CATEGORIES:
        if db.scalar(select(ProductCategory.id).where(ProductCategory.code == code)) is None:
            db.add(
                ProductCategory(
                    code=code,
                    name=name,
                    default_product_kind=kind,
                    default_analytics_eligible=eligible,
                    sort_order=order,
                )
            )
            result.product_categories += 1
    categories: dict[str, int] = {}
    for code, name in REASON_CATEGORIES:
        found = db.scalar(select(NoPurchaseReasonCategory.id).where(NoPurchaseReasonCategory.code == code))
        if found is None:
            row = NoPurchaseReasonCategory(code=code, name=name)
            db.add(row)
            db.flush()
            found = row.id
            result.reason_categories += 1
        categories[code] = found
    axum = source_system_id(db, "AXUM")
    for reason, category in AXUM_REASONS:
        key = source_key(reason)
        exists = db.scalar(
            select(NoPurchaseReasonMapping.id).where(
                NoPurchaseReasonMapping.source_system_id == axum, NoPurchaseReasonMapping.reason_key == key
            )
        )
        if exists is None:
            db.add(
                NoPurchaseReasonMapping(
                    source_system_id=axum,
                    reason_source=reason,
                    reason_key=key,
                    category_id=categories[category],
                    decided_at=func.now(),
                )
            )
            result.reason_mappings += 1
    if db.get(AppSetting, ARTICLES_PRICE_LIST_SETTING) is None:
        # Only while nobody set it: an admin's later decision (another list, or none) is never undone here.
        db.add(
            AppSetting(
                key=ARTICLES_PRICE_LIST_SETTING, value=ARTICLES_PRICE_LIST, description=ARTICLES_PRICE_LIST_REASON
            )
        )
        record_change(
            db,
            "commercial.config.articles_price_list_set",
            action="create",
            user_id=None,
            entity_type="app_setting",
            entity_id=ARTICLES_PRICE_LIST_SETTING,
            before={"list_number": None},
            after={"list_number": ARTICLES_PRICE_LIST, "reason": ARTICLES_PRICE_LIST_REASON},
        )
        result.settings += 1
    if db.get(AppSetting, AXUM_CUSTOMER_CODE_SETTING) is None:
        # Only while nobody set it: an admin's later decision (turning it off) is never undone here.
        db.add(AppSetting(key=AXUM_CUSTOMER_CODE_SETTING, value=True, description=AXUM_CUSTOMER_CODE_REASON))
        record_change(
            db,
            "commercial.config.axum_customer_code_rule_set",
            action="create",
            user_id=None,
            entity_type="app_setting",
            entity_id=AXUM_CUSTOMER_CODE_SETTING,
            before={"enabled": False},
            after={"enabled": True, "reason": AXUM_CUSTOMER_CODE_REASON},
        )
        result.settings += 1
    if result.total():
        record_event(db, "commercial.config.seeded", payload=vars(result))
    db.commit()
    return result
