# PLAN — DistriCom · Plataforma de Inteligencia Comercial

> Estado del documento: **v0.6 — Fase 0 DONE; plataforma modular DONE; Fase 1 de Comercial DONE (F1.0–F1.8 aprobados y mergeados, 2026-12-09); Fase 2 IN_PROGRESS (F2.0 y F2.1 DONE; F2.2-PREP IN_PROGRESS; F2.2 sin autorizar)**
> Última actualización: 2026-12-26 (secciones de Comercial; las de Rendiciones las mantiene su hilo)
> Fuente de requisitos: prompt maestro adjunto por Enzo (`message.md`, 165 secciones).

---

## 1. Estado actual

### 1.1 Resultado de la exploración

| Ítem revisado | Hallazgo |
|---|---|
| Repositorio del proyecto | `enzogclaude94/districom-ap`, creado vacío por Enzo el 2026-10-02 (sin commits). |
| Código existente | Ninguno. |
| `CLAUDE.md` | No existía. Se crea en este paso (borrador). |
| README / Docker / `.env` / CI | No existen. |
| Tests | No existen. |
| Datos reales (exports AXUM / STORE SYS) | **No se recibieron todavía.** Ningún archivo de datos en el proyecto. |
| Deuda técnica / decisiones previas | Ninguna: proyecto **greenfield**. |

**Conclusión:** se trata como proyecto greenfield. Las recomendaciones del prompt maestro (Next.js + FastAPI + PostgreSQL, monolito modular, monorepo) se adoptan, con los ajustes justificados en §4.

### 1.2 Fase activa

**Fase 0 — DONE.** Aprobada por Enzo el 2026-10-02; PR #1 mergeado a `main`. Los 16 criterios en PASS (§10).

**Plataforma modular — DONE** (PR #3, 2026-10-04; ADR 006, §12).

**Fase 1 — DONE** (2026-12-09, PR #99). Diseño F1.0 aprobado por Enzo el 2026-10-30 (ADR 014, `docs/IMPORTS.md`); implementada por subfases F1.1–F1.8, cada una con su PR y aprobación (§11, `ROADMAP.md`).

**Fase 2 — IN_PROGRESS** (autorizada por Enzo el 2026-12-11). F2.0 (contrato del Dashboard: auditoría de `METRICS.md` contra el modelo real y decisiones D1–D17) DONE y aprobada el 2026-12-12; F2.1 (núcleo analítico y métricas de dinero, `METRICS.md` v0.2) DONE: PR #102 aprobado y mergeado el 2026-12-14. F2.2 espera autorización; antes se preparan los productos, categorías y vendedores reales para no medir volumen sobre datos sin clasificar. Subfases F2.1–F2.5 en `ROADMAP.md`. Pendiente D17: códigos reales de Consumidor Final, antes de F2.3.

**F2.2-PREP — IN_PROGRESS.** Enzo decidió P1–P14 el 2026-12-16 y aprobó el plan de preinicio el 2026-12-26 (herramienta E1-a). Se separa lo aprobado de lo ejecutado:

| Decisión | Aprobado | Ejecutado |
|---|---|---|
| P2: el producto adopta el rubro de sus ventas | 2026-12-16 | Código en main (PR #104, 2026-12-21) |
| P1 (7 mappings), P3 (67 por descripción, solo sin categoría), P4, P5, P6 (10 una por una), P7 (`NO_ANALITICO`) | 2026-12-16 | Herramienta implementada (`commercial apply-masters-decisions`); **sin ejecutar en producción** |
| P14: nota de `COMP. INTERNO X` | 2026-12-16 | Siembra corregida (nuevas y existentes con el texto viejo exacto); **sin ejecutar en producción** |
| P8, P9: vendedores y AXUM 01/02/40, solo si el empleado existe | 2026-12-16 | Sin ejecutar (manual en *Maestros › Mapeos*) |
| P10 / D17: genéricos 40, 42, 9999, 10025, 4099; 820 pendiente | 2026-12-16 | Sin ejecutar (manual en *Maestros › Clientes*) |
| P11: reexportar el maestro de artículos | 2026-12-16 | Pendiente (Enzo en STORE SYS) |
| P12 (zona en WARNING), P13 (lista `NOT_APPLICABLE`), D9 (unidades según STORE SYS) | 2026-12-16 | Sin acción; P13 ya en código |

Las cuatro clases de línea de venta para la calidad de F2.2 (elegible, excluida a propósito, sin clasificar, código desconocido; las excluidas a propósito fuera del denominador de cobertura) quedaron aprobadas el 2026-12-26, sujetas al tratamiento explícito de denominadores en cero; se escriben en `METRICS.md` en el PR de F2.2. Orden de ejecución y controles en `docs/RUNBOOK_MAESTROS_COMERCIAL.md`; las muestras históricas solo validan formatos y nunca se cargan solas como historia productiva.

---

## 2. Objetivos de esta etapa

1. Dejar documentada la arquitectura, el modelo de datos y las métricas **antes** de programar.
2. Detectar riesgos y contradicciones del prompt que cambien diseño.
3. Definir criterios de aceptación verificables para Fase 0.
4. Identificar qué información real hace falta para que Fase 1 (importación) no se construya sobre supuestos.

---

## 3. Riesgos y contradicciones detectadas

Ordenados por impacto. Cada uno tiene un **supuesto por defecto** para no bloquear el avance.

### R1 — Conversión visita → compra "mismo día" vs. modelo de preventa (ALTO)
En preventa, el pedido se toma el día de la visita y la **factura suele emitirse el día de entrega (D+1 o D+2)**. Si la conversión se mide con ventas de STORE SYS del mismo día, la conversión real aparecería cercana a 0 %.
**Supuesto:** se definen dos métricas (ver `METRICS.md`):
- `visit.conversion_order` — visita con pedido registrado en AXUM (métrica principal si AXUM exporta pedidos/resultado).
- `visit.conversion_invoiced` — visita con factura válida en ventana `[visit_date, visit_date + conversion_window_days]`, default **2 días**, configurable.
**A confirmar:** desfase real pedido → factura.
**Actualización 2026-10-30 (ADR 014):** no hay fuente de visitas ni de pedidos AXUM; `visits` y `orders` no se crean en Fase 1 y `visit.conversion_order` queda sin fuente. Antes de la fase de métricas se redefine el denominador de `visit.conversion_invoiced` (deuda declarada; `METRICS.md` no cambia en Fase 1).

### R2 — Identidad de clientes entre AXUM y STORE SYS (ALTO)
Es el mayor riesgo de integración. No sabemos si ambos sistemas comparten un código de cliente.
**Supuesto:** cliente canónico propio con IDs externos separados; matching automático solo por clave exacta (código compartido o CUIT normalizado); todo lo demás queda **pendiente de revisión manual**. Nunca fuzzy matching irreversible.
**Actualización 2026-10-30 (D‑B, ADR 014):** AXUM y STORE SYS son espacios de IDs independientes (`commercial.axum_customer_code_matches_store_sys = false`; ver ADR 018 abajo). Además, *Ventas artículos/clientes* de STORE SYS trae el cliente por **nombre** (no código) y el maestro tiene nombres repetidos: esos vínculos se proponen y se confirman a mano. *(Superado el 2026-11-06 por ADR 017: el export productivo de varios días trae `cod_cliente` y el cliente se resuelve por código exacto; el nombre ya no resuelve. Y el 2026-11-11 por ADR 018: `Cliente Id` de AXUM es el código de STORE SYS, comprobado en el export real; la regla pasa a `true`, auditada, y exige que el nombre coincida.)* No hay matching automático por CUIT: en el maestro no es único ni confiable (739/820 vacíos).

### R3 — Semántica de notas de crédito y devoluciones (ALTO, requiere confirmación)
El prompt pide confirmación antes de decisiones contables. **Supuesto provisional:** documentos separados con `document_type` (INVOICE, CREDIT_NOTE, DEBIT_NOTE) e importes **con signo** (NC negativa); `net_sales` = suma de importes con signo, sin impuestos. Se valida con el primer export real antes de cerrar Fase 1.
**Actualización 2026-10-30:** *Comprobantes emitidos* trae NC y devoluciones como comprobantes separados, `netosa` sin signo y `total` con signo. La clasificación de cada tipo (incluidos COMP. INTERNO X, RECIBOS X, VALE PERSONAL V) va en `document_types` y la confirma Enzo (ADR 014 S3).

### R4 — "Cliente nuevo" con historia que empieza en 2026 (MEDIO)
Con datos desde enero 2026, todo cliente parecería "nuevo" en sus primeras semanas.
**Supuesto:** parámetro `history_start_date` (2026-01-01) + `new_customer_warmup_days` (default 60). Un comprador solo cuenta como nuevo si su primera compra es posterior a `history_start_date + warmup`. Lo mismo aplica a estados de cliente: sin suficientes observaciones → `INSUFFICIENT_DATA`, nunca `LOST` por falta de historia.

### R5 — Listas de estados inconsistentes en el prompt (BAJO)
§37 define 5 niveles (NORMAL, ATTENTION, AT_RISK, DORMANT, LOST); el ejemplo de §39 omite ATTENTION.
**Decisión:** `health_status ∈ {NORMAL, ATTENTION, AT_RISK, DORMANT, LOST, NO_PURCHASES}` + `frequency_segment` separado.

### R6 — Cliente recuperado requiere estados históricos (MEDIO)
Para saber que un cliente "estaba DORMANT" hay que tener el estado calculado en fechas pasadas.
**Decisión:** el motor de estados se puede **re-ejecutar día a día desde `history_start_date`** (backfill determinístico) y guarda solo cambios (SCD‑2) en `customer_status_history`.

### R7 — "Oportunidad trabajada" sin app de preventistas (MEDIO)
Los preventistas no usan esta app, así que nadie marca "trabajada" en campo.
**Supuesto:** WORKED se registra (a) manualmente por admin, o (b) inferido si hay una visita AXUM al cliente después de `first_communicated_at`. Se guarda el origen (`MANUAL` / `INFERRED_VISIT`).

### R8 — Canal preventa vs. boca de expendio (MEDIO)
No sabemos si STORE SYS trae un campo de canal. Puede deducirse por punto de venta, serie de comprobante o vendedor.
**Supuesto:** el mapping de importación permite derivar el canal por regla configurable; si no se puede determinar → `OTRO` y aparece en Calidad de datos.
**Actualización 2026-10-30:** las muestras muestran señales candidatas (zona `RUTA 08 - BOCA DE EXPENDIO`, vendedor «BOCA DE EXPENDIO», lista 2, Consumidor Final). Se decide en la fase que lo use (candidatos en DATA_MODEL §6.4).

### R9 — Cliente genérico "Consumidor Final" en boca de expendio (MEDIO)
Las ventas de mostrador suelen ir a un cliente genérico. Contarlo como "comprador" distorsiona penetración, ticket y estados.
**Decisión:** flag `customers.is_generic`; se excluye de universos de clientes, estados y oportunidades, pero sus ventas cuentan en ventas totales y en el módulo Boca.

### R10 — Atribución de ventas a preventista / ruta (MEDIO)
La factura puede traer un vendedor distinto del preventista asignado (rotaciones, reemplazos).
**Decisión:** `sales.salesperson_id` y `sales.route_id` guardan la atribución **resuelta**, con `attribution_source ∈ {DOCUMENT, ASSIGNMENT_AT_DATE, UNKNOWN}`. Regla: si el documento trae vendedor mapeable se usa; si no, la asignación vigente en la fecha de negocio.
**Actualización 2026-10-30:** ningún export de STORE SYS trae vendedor por documento; el vendedor y la zona de *Ventas* son la asignación del maestro. La atribución será por asignación vigente en la fecha (`customer_*_assignments`, ADR 014).
**Actualización 2026-12-12 (F2.0, D5):** en Fase 2 el dinero **no se atribuye** a vendedor ni zona: los comprobantes no los traen y la historia de asignaciones empieza en la primera foto del maestro (con los datos reales, posterior a las ventas). El volumen usa la atribución propia de cada línea de *Ventas*. Una regla de atribución de dinero, o importes por línea (D4), se decide en una etapa propia.

### R11 — Período de comparación para presets de calendario (BAJO)
"N días inmediatamente anteriores" es claro para rangos; para "mes actual" (incompleto) compararlo con 30 días previos mezcla calendarios.
**Decisión:** rangos personalizados / "últimos N días" → N días previos. Presets de calendario (semana/mes actual) → mismo tramo transcurrido del período calendario anterior (MTD vs. MTD). Documentado en `METRICS.md §2`.

### R12 — Disponibilidad de horario en ventas de boca (BAJO)
El heatmap día × hora solo existe si STORE SYS exporta hora. Se detecta en el import; si no hay hora, el módulo lo dice explícitamente.
**Actualización 2026-10-30:** *Comprobantes emitidos* trae fecha y hora (`fechor`).

---

## 4. Modificaciones justificadas respecto del prompt

| # | Recomendación del prompt | Propuesta | Por qué |
|---|---|---|---|
| M1 | Pandas o Polars para imports | **Sin librería de dataframes en V1**: `xlrd` (XLS BIFF de STORE SYS) + `openpyxl` (read‑only) + `csv` estándar + validación por fila con Pydantic. | Volumen chico (decenas de miles de filas/mes). La validación es por fila y necesita errores con número de fila; un dataframe no aporta y agrega una dependencia pesada. Se reevalúa si un import supera ~1 M filas. |
| M2 | JWT implícito | **Sesiones server‑side** en PostgreSQL con cookie `HttpOnly; Secure; SameSite=Lax`. | Pocos usuarios, revocación inmediata, sin manejo de refresh tokens. |
| M3 | CORS restrictivo | Next.js hace **rewrite** de `/api/*` al backend → mismo origen en producción; CORS solo para desarrollo. | Elimina toda una clase de problemas de cookies cross‑site. |
| M4 | `customer.salesperson_id` evitado | Además de las tablas de asignación con historia, se mantiene una **vista** `customer_current_assignment`. | Simplifica queries frecuentes sin duplicar datos. |
| M5 | Métricas "centralizadas" | **Registro de métricas en backend** (`app/analytics/metrics/`), cada métrica con ID estable igual al de `METRICS.md`. El frontend nunca calcula KPIs, solo formatea. | Garantiza una sola definición; testeable con fixtures. |
| M6 | `health_status` | Agrega `NO_PURCHASES` (registrado sin compras) y separa `INSUFFICIENT_DATA` como segmento de frecuencia. | Evita clasificar como perdido a quien nunca compró o tiene poca historia. |
| M7 | Conversión mismo día | Dos métricas (pedido AXUM / factura en ventana). | R1. |
| M8 | Herramientas | `uv` para Python, `pnpm` para frontend, `ruff` + `mypy`, `eslint` + `prettier` + `tsc`, Playwright para E2E. | Rápidas, estándar, sin duplicados. |

Ninguna modificación cambia el alcance funcional.

---

## 5. Decisiones pendientes (necesitan a Enzo)

| ID | Pregunta | Default mientras tanto | Bloquea |
|---|---|---|---|
| D1 | ~~¿Repo nuevo o existente?~~ **Resuelto:** `districom-ap`. | — | — |
| D2 | Exports reales de AXUM y STORE SYS. | **Recibidos (2026-11-11):** clientes, ventas (1 día y octubre), comprobantes y maestro de artículos de STORE SYS; AXUM «Compró / No compró» de octubre (XLSX, ADR 018). | F1.3 (artículos) y F1.4 (AXUM). |
| D3 | ¿AXUM y STORE SYS comparten código de cliente / producto? | **Decidido (D‑B, 2026-10-30):** espacios independientes hasta comprobarlo con muestras. | — |
| D4 | ¿Cómo se registran NC y devoluciones en STORE SYS? ¿Importes con o sin IVA? | Comprobantes separados; `netosa` sin signo y `total` con signo; signo canónico por `document_types`. Clasificación confirmada por Enzo (2026-11-03) y sembrada en F1.2. **2026-12-12 (F2.0, D1):** `COMP. INTERNO X` → `INVOICE` +1, dentro del universo; es un comprobante X de venta, a Consumidor Final o a clientes identificados (descripción corregida por P14, 2026-12-16) (siembra de F2.1; en bases existentes lo reclasifica un admin con motivo). `FACTURA` sin letra queda `UNCLASSIFIED` y se informa en calidad (D2). Anulaciones: semántica desconocida, sin estado `CANCELLED` (D3). | Siembra de `document_types` (F1.2). |
| D5 | Desfase típico pedido → factura en preventa. | 2 días. | Conversión facturada. |
| D6 | ¿Cómo se distingue boca de expendio en STORE SYS? | Regla configurable de mapping. **2026-12-12 (F2.0, D7):** fuera de Fase 2; no se infiere canal. | Se decide en la fase que lo use (DATA_MODEL §6.4). |
| D7 | Hosting objetivo (VPS propio, cloud, on‑premise). | Docker Compose en un VPS. | Fase 0 (deploy), no bloquea desarrollo local. |

---

## 6. Fase 0 — Tareas

Orden de ejecución, cada una con commit propio.

1. `chore: initialize monorepo` — estructura de carpetas, `.gitignore`, `.editorconfig`, `README` mínimo, documentos de este plan.
2. `chore(infra): add docker compose with postgres` — PostgreSQL 17, volumen persistente, healthcheck.
3. `chore(backend): scaffold fastapi app` — `uv`, FastAPI, configuración con `pydantic-settings`, logging estructurado JSON con `request_id`, manejador de errores normalizado, `/api/v1/health` (app + DB).
4. `chore(db): add sqlalchemy + alembic` — base declarativa, convención de nombres de constraints, migración inicial: `users`, `user_sessions`, `app_settings`, `audit_events`, `source_systems`.
5. `feat(auth): local auth with server-side sessions` — hash Argon2id, login/logout/me, roles `admin`/`viewer`, dependencia `require_role`, comando CLI para crear el primer admin.
6. `chore(frontend): scaffold next.js app` — Next.js (App Router) + TS estricto, Tailwind, shadcn/ui, TanStack Query, tokens de diseño (light; dark preparado), layout con sidebar jerárquica, página de login, página "Inicio" vacía con empty state, rewrite `/api → backend`.
7. `test: baseline tests` — pytest (unit + integración contra PostgreSQL real en Docker), Vitest + Testing Library, un E2E Playwright de login.
8. `ci: github actions` — lint, format check, typecheck, tests backend (servicio postgres), tests frontend, build.
9. `docs: demo data strategy + ADRs` — `docs/ADR/001..005`, `docs/TESTING.md`, `docs/SECURITY.md`, estrategia del generador de demo (implementación en Fase 1).
10. `docs: finalize phase 0` — `CHANGELOG.md`, actualización de `PLAN.md` y `ROADMAP.md` con PASS/FAIL.

### Dependencias
- 1 → todo. 3 → 4 → 5. 6 depende de 5 para el login real. 8 depende de 7.

---

## 7. Criterios de aceptación — Fase 0

Cada criterio es verificable con un comando o prueba concreta.

| # | Criterio | Verificación |
|---|---|---|
| F0‑1 | PostgreSQL disponible localmente | `docker compose up -d db` → healthcheck `healthy`. |
| F0‑2 | Migraciones funcionan desde cero y son reversibles | `alembic upgrade head` sobre DB vacía; `alembic downgrade base` y `upgrade head` de nuevo sin error (test automatizado). |
| F0‑3 | Backend arranca localmente | `uv run fastapi dev` responde. |
| F0‑4 | Health check | `GET /api/v1/health` → `200 {"status":"ok","db":"ok"}`; con DB caída → `503` con `db: "error"`. |
| F0‑5 | Autenticación base | Tests: login correcto crea sesión; password incorrecto → 401 sin revelar si el usuario existe; endpoint protegido sin sesión → 401; `viewer` en endpoint `admin` → 403; logout invalida sesión. |
| F0‑6 | Passwords hasheadas | Test: el valor guardado es Argon2id, nunca texto plano. |
| F0‑7 | Errores normalizados | Test: validación inválida → `422` con `{code, message, details, request_id}`. |
| F0‑8 | Logs estructurados | Cada request loguea JSON con `request_id`; test verifica que el password no aparece en logs. |
| F0‑9 | Frontend arranca localmente | `pnpm dev`; login → Inicio con sidebar. |
| F0‑10 | Sistema de diseño inicial | Tokens de color/tipografía/espaciado definidos; componentes base (Button, Card, Badge, Table, Skeleton, EmptyState, ErrorState) en uso. |
| F0‑11 | Calidad | `ruff check`, `ruff format --check`, `mypy --strict app`, `eslint`, `prettier --check`, `tsc --noEmit`, `next build`: todos en verde. |
| F0‑12 | Tests básicos pasan | `pytest` y `vitest` en verde; E2E de login en verde. |
| F0‑13 | CI | GitHub Actions ejecuta F0‑11 y F0‑12 en cada push/PR y queda verde. |
| F0‑14 | Configuración | `.env.example` lista todas las variables sin secretos; la app falla al arrancar con mensaje claro si falta una obligatoria. |
| F0‑15 | Documentación | `README` explica setup completo desde clon limpio; un tercero puede levantar todo siguiendo solo el README. |
| F0‑16 | Arquitectura y modelo revisados | `ARCHITECTURE.md`, `DATA_MODEL.md`, `METRICS.md` revisados contra el prompt maestro (checklist en §9). |

**No se avanza a Fase 1 con algún criterio en FAIL.**

---

## 8. Pruebas necesarias en Fase 0

- `tests/integration/test_migrations.py` — upgrade/downgrade/upgrade desde base vacía.
- `tests/integration/test_health.py` — DB ok / DB caída.
- `tests/integration/test_auth.py` — casos de F0‑5 y F0‑6.
- `tests/unit/test_errors.py` — formato de error.
- `tests/unit/test_settings.py` — variables faltantes.
- `frontend/tests/login.test.tsx` — formulario y estado de error.
- `e2e/login.spec.ts` — login → Inicio.

---

## 9. Checklist de cobertura del prompt maestro

| Sección del prompt | Dónde queda cubierta |
|---|---|
| §1 documentos | Este paquete + Fase 0 tarea 9 |
| §2–8 negocio y supuestos | `ARCHITECTURE.md §1`, `METRICS.md`, `docs/BUSINESS_RULES.md` (Fase 1) |
| §9–12 arquitectura, API, integraciones | `ARCHITECTURE.md` |
| §13–33 modelo de datos | `DATA_MODEL.md` |
| §34–41 estados de cliente | `DATA_MODEL.md §8`, `METRICS.md §6` |
| §42–45 métricas | `METRICS.md` |
| §46–89 módulos | `ROADMAP.md` (fases 2–10) |
| §90–103 imports y demo | `ARCHITECTURE.md §6`, `ROADMAP.md` Fase 1 |
| §104–115 UX y performance | `ARCHITECTURE.md §5`, `docs/UX_GUIDELINES.md` (Fase 0) |
| §121–126 seguridad, logs, backups | `ARCHITECTURE.md §8–10` |
| §127–134 testing | `CLAUDE.md §5`, `docs/TESTING.md` |
| §141 roadmap | `ROADMAP.md` |
| §159–162 definición de terminado | `CLAUDE.md §7` |

---

## 10. Verificación de Fase 0 (2026-10-02) — DONE

Verificado en el entorno de desarrollo (PostgreSQL 16 local; Docker no disponible en ese entorno). CI de GitHub Actions repite todo con PostgreSQL 17 y agrega el smoke test de Docker Compose.

| # | Criterio | Resultado | Evidencia |
|---|---|---|---|
| F0‑1 | PostgreSQL disponible | PASS | Local con PostgreSQL 16; en CI, `docker compose up --wait` levanta db + backend + frontend y `/api/v1/health` responde `db: ok` a través del frontend. |
| F0‑2 | Migraciones desde cero y reversibles | PASS | `test_migrations.py`: upgrade → downgrade → upgrade; `alembic check` sin diferencias. |
| F0‑3 | Backend arranca | PASS | `uvicorn app.main:app` (también lo levanta Playwright). |
| F0‑4 | Health check | PASS | `test_health.py`: 200 `{status: ok, db: ok}` / 503 con DB caída. |
| F0‑5 | Autenticación base | PASS | `test_auth.py` (12 casos): login, 401, 403, logout revoca, inactivo, rate limit, CSRF. |
| F0‑6 | Passwords hasheadas | PASS | Test verifica prefijo `$argon2id$`. |
| F0‑7 | Errores normalizados | PASS | `test_errors.py`. |
| F0‑8 | Logs estructurados sin secretos | PASS | JSON con `request_id`; test verifica que la contraseña no aparece. |
| F0‑9 | Frontend arranca | PASS | `pnpm build && pnpm start`; login → Inicio verificado en E2E. |
| F0‑10 | Sistema de diseño inicial | PASS | Marca oficial DistriCom como tokens (paleta, Manrope + Inter, `docs/BRAND.md`); wordmark e ícono DC; Button, Card, Badge, Input, Table, Skeleton, EmptyState, ErrorState en uso. Revisión visual desktop y móvil. |
| F0‑11 | Calidad | PASS | ruff, ruff format, mypy strict, eslint (0 warnings), prettier, tsc, next build. |
| F0‑12 | Tests | PASS | Backend 29, frontend 13, E2E 8 (4 flujos × desktop/móvil). |
| F0‑13 | CI | PASS | `ci.yml` en verde en el PR #1: backend, frontend, E2E y Docker Compose. |
| F0‑14 | Configuración | PASS | `.env.example` completo; `test_settings.py` verifica fallo claro sin variables obligatorias. |
| F0‑15 | Documentación de setup | PASS | `README.md` (desarrollo, Docker, migraciones, tests, E2E, backups, troubleshooting). |
| F0‑16 | Arquitectura y modelo revisados | PASS | Enzo aprobó arquitectura y modelo el 2026-10-02 con tres ajustes, ya incorporados (ver abajo). El merge del PR #1 queda a cargo de Enzo. |

### Ajustes pedidos por Enzo en la revisión (2026-10-02)
1. **Marca DistriCom** adoptada como sistema de diseño: tokens con la paleta oficial, Manrope SemiBold (marca) + Inter (producto), wordmark en login y sidebar, ícono DC en favicon y header móvil. `docs/BRAND.md`.
2. **Cumplimiento vs. cobertura**: `route.schedule_compliance` (visitas cliente × día) y `route.coverage` (clientes únicos) separadas en `METRICS.md`, con drill‑downs distintos y fixtures para la Fase 3.
3. **Excepción analítica**: `analytics/` puede cruzar el modelo canónico con SQL de solo lectura (`ARCHITECTURE.md §4.1`).
4. **Importadores**: `TabularReader` (formato) separado de `SourceAdapter` (sistema), así `.xls` o una API se agregan sin tocar adaptadores.

### Desvíos respecto del plan
- **TanStack Table y ECharts** no se instalaron todavía: entran en Fase 2, cuando haya tablas y gráficos reales (evita dependencias sin uso).
- El email del login se valida como texto, no como formato de email: solo busca una cuenta existente.
- `API_INTERNAL_URL` del frontend se resuelve **al compilar** (rewrites de Next.js). Documentado en README y Dockerfile.

### Deuda técnica conocida
- Rate limit de login en memoria: válido con una sola instancia del backend (ADR 002).
- Detrás de proxy, la IP del rate limit es la del frontend; la clave incluye el email, así que sigue limitando por cuenta.
- No hay alta/edición de usuarios desde la UI (solo CLI). Se agrega cuando haya más de un par de usuarios.
- Sidebar colapsada todavía no existe; cuando se implemente usa el ícono DC.
- El ícono DC es un PNG recortado del arte entregado; reemplazar cuando haya versión vectorial oficial.
- Auditoría de dependencias (`pip-audit`, `pnpm audit`) pendiente de sumar a CI.

---

## 11. Fase 1 — Importación y maestros

Estado: **DONE** (2026-12-09; F1.8 aprobada por Enzo con los 16 puntos de su Definition of Done en PASS). Diseño F1.0 aprobado por Enzo el 2026-10-30 con las decisiones D‑A…D‑K y los ajustes 1–3 (ADR 014). Implementación por subfases (`ROADMAP.md`); cada una es un PR propio y se detiene a esperar aprobación.

| Paso | Estado |
|---|---|
| Pedido de exportaciones (`docs/DATA_INTAKE.md`) | Hecho (2026-10-02) |
| Muestras de formato STORE SYS: clientes, ventas, comprobantes | Recibidas y perfiladas (2026-10-30, `docs/IMPORTS.md §3`) |
| Muestras: AXUM No Compra | **Recibida (2026-11-11):** es el reporte «Compró / No compró» en XLSX (ADR 018) |
| F1.0 diseño técnico | Aprobado (2026-10-30) |
| F1.1a documentación | Aprobada y mergeada (PR #56, 2026-11-02) |
| F1.1b infraestructura de importación | Aprobada y mergeada (PR #69, 2026-11-03) |
| F1.2 maestros, configuración y mappings | Aprobada y mergeada (PR #71, 2026-11-05) |
| F1.3a importadores STORE SYS (backend) | DONE (PR #73, 2026-11-06): clientes, artículos, comprobantes y ventas (por `codigo` y `cod_cliente` exactos) cerrados contra exports reales; identidad semántica de imports |
| F1.3b pantalla mínima de Importaciones | DONE (PR #78, 2026-11-10): subir, revisar, confirmar, descartar, decisión de admin e historial; confirm de 7414 líneas en 4,7 s |
| F1.4 importador AXUM «Compró / No compró» | DONE (PR #85, 2026-11-16): 1271 no compras del export real (las 1490 `Si` quedan solo en el staging), cliente por código y nombre con regla auditada (ADR 018), preventistas pendientes, reimport con decisión de admin |
| F1.5 revisión manual de mappings | DONE (PR #88, 2026-11-19): pantalla Datos › Mapeos, re‑resolución de hechos por registro del módulo, confirmación en lote atómica, impacto contado por el backend, adopción de huérfanos por código exacto (`docs/IMPORTS.md §6.4`) |
| F1.6 calidad de datos + pantalla Calidad | DONE (PR #91, 2026-11-26): ciclo de vida auditado por código, dos cierres automáticos corregidos, ignorar (operator) y resolver (admin) con nota, 409 ante una decisión vieja, sin migración (`docs/IMPORTS.md §7.1`) |
| F1.7 maestros | DONE (PR #96, mergeado 2026-11-30): pantalla Datos › Maestros sobre los servicios existentes; clientes con zona, vendedor e historia (solo lectura); vendedores desde empleados y mappings; edición de admin con motivo y 409 por versión; Calidad enlaza al registro exacto; sin migración (`docs/IMPORTS.md §7.2`) |
| F1.8 hardening y cierre de Fase 1 | DONE (PR #99, mergeado 2026-12-09): reproceso y recuperación con salida para cada estado del job, deep‑link de Calidad a la fila, invariantes, privacidad, concurrencia, performance medida, demo reproducible por pipeline (`commercial demo`), sin migración |

**Confirmaciones de ADR 014 §3:** Enzo respondió S1–S8 el 2026-11-01; ninguna afecta F1.1b y se vuelcan en los documentos de F1.2/F1.3, que las aplican. Lista original:
- S1 días de visita de las zonas `RUTA 03` y `RUTA 05` (MISA) · S2 `LUVI` = Lumivi y `MAJU` = Majusa → antes de sembrar reglas (F1.2).
- S3 clasificación de los tipos de comprobante observados → antes de sembrar `document_types` (F1.2).
- S4 si *Ventas artículos/clientes* puede exportarse con código de cliente · S7 muestra de ventas de varios días · S8 si los `.xls` pasaron por Excel → antes de F1.3.
- Confirmar que `clientes_por_zona.xlsx` y `clientes_por_vendedor.xlsx` son informes derivados y no un export de STORE SYS.

**Dependencias de otros hilos:** `UPLOAD_DIR` como volumen persistente con backup (hilo Servidor, ADR 013, ya en `main`); numeración de migraciones desde el `main` vigente (Rendiciones y Servidor también migran); `employees.external_store_id` es de Rendiciones; Comercial no lo escribe ni lo usa para resolver.

## 12. Preparación de la plataforma modular (P0)

Origen: revisión arquitectónica del 2026-10-03 (`/mnt/project-files/districom/REVISION_ARQUITECTURA_MODULAR.md`), aprobada por Enzo con el ajuste de `employees` + `employee_functions`. Decisión registrada en ADR 006.

**Límites aprobados:** solo preparar la plataforma; no desarrollar otros módulos ni crear sus tablas, modelos, funciones o pantallas; los comprobantes de STORE SYS siguen como estaban; Inteligencia Comercial es el único módulo funcional; una sola aplicación. No avanzar a Fase 1 al terminar.

| Bloque | Cambio | Tipo | Estado |
|---|---|---|---|
| 1 | P0‑1 ADR 006 + ARCHITECTURE, CLAUDE, ROADMAP, README | Documentación | Hecho |
| 1 | P0‑2 DATA_MODEL v0.2: ownership/schemas, `employees` + `employee_functions`, identidad de clientes, imports y mappings extensibles, `suppliers` diferido | Documentación | Hecho |
| 2 | P0‑3 Backend: `auth`, `audit`, `settings_store`, `sources` → `app/platform/`; convención `app/modules/<m>/` | Reorganización | Hecho |
| 2 | P0‑4 Regla de dependencias en CI (import-linter + ESLint) | Preparación | Hecho |
| 3 | P0‑5 Configuración por scope (`platform.*` / `commercial.*`), zona horaria solo env | Cambio visible menor | Hecho |
| 3 | P0‑6 Acceso por módulo, Etapa 0 (`require_module_access`, `modules` en `/auth/me`) | Preparación | Hecho |
| 3 | P0‑7 Frontend: Inteligencia Comercial bajo `/comercial`, shell de plataforma | Cambio visible menor | Hecho |


---

## 13. Rendiciones — R0 (habilitación del módulo)

Origen: *Informe Inicial — DistriCom Rendiciones* (2026-10-04), aprobado por Enzo con las resoluciones C1–C6; decisión registrada en ADR 007. Alcance, criterios y fases siguientes en `ROADMAP.md` (carril Rendiciones).

| PR | Contenido | Estado |
|---|---|---|
| 1 | Documentación: ADR 007, `CLAUDE.md`, `ARCHITECTURE.md`, `ROADMAP.md`, `DATA_MODEL.md`, `docs/BRAND.md`, PL‑1 en DONE | Hecho (#4) |
| 2 | Plataforma: `employees` + `employee_functions`, servicio, API, pantalla de administración, registro de funciones por módulo | Hecho (#5) |
| 3 | Plataforma + módulo: `user_module_roles`, CLI, `require_module_access`; esqueleto `settlements`; `/rendiciones` con logo; selector de módulos | Hecho (#6) |

R0 aprobada por Enzo el 2026-10-04; `main` en verde tras el merge (7bf9f75).

## 14. Rendiciones — R1 (ledger y cajas) · DONE

Aprobada por Enzo el 2026-10-04 con sus respuestas P1–P3, D4, D5 y dos ajustes técnicos (ADR 008). Alcance y criterios en `ROADMAP.md`.

| PR | Contenido | Estado |
|---|---|---|
| R1‑1 | Núcleo del ledger: migración `0005` (`accounts`, `financial_operations`, `ledger_entries`, triggers, cuentas base), servicio de operaciones (reglas por tipo, idempotencia con huella, reversos, bloqueo contra saldos negativos), lectura de saldos y movimientos, guardia de única puerta, tests | Aprobado (saldo histórico agregado) |
| R1‑2 | API de cajas: casos de uso, endpoints, alta de cuentas de socios sin duplicados (migración `0006`) | Aprobado |
| R1‑3 | Pantalla Cajas (`/rendiciones/cajas`, detalle de operación, acciones por rol), tests frontend, E2E; operaciones inciertas guardadas para reintentar con el mismo id, `Dialog` con foco atrapado, rol efectivo del módulo | Aprobado |

Límites: sin rendiciones, cheques, pendientes ni denominaciones en cajas.

**Cierre:** Enzo aprobó R1 el 2026-10-04. PRs #7, #8 y #9 mergeados en orden; CI de `main` en verde en `f427a9b`. R1 está **DONE**.

## 15. Rendiciones — R2 (rendición de reparto)

Propuesta aprobada por Enzo el 2026-10-04 con sus decisiones R2‑D1 a R2‑D7 y los ajustes R2‑P1 a R2‑P5 (reapertura sin tocar el ledger hasta el nuevo cierre, sobrante o faltante a la empresa solo admin con motivo, transferencias `DECLARED` que no justifican y bloquean el cierre, denominaciones de $100 o más sin monedas, verificación por operator y corrección por admin con motivo). Alcance y criterios en `ROADMAP.md`.

| PR | Contenido | Estado |
|---|---|---|
| R2‑1 | Rendición y carga, sin ledger: migración `0007` (`settlements`, `cash_count_lines`, `cash_additions`, `settlement_transfers`, `transfer_status_events`, `expense_categories`, `expenses`, triggers), secuencia por repartidor y día, alta idempotente, denominaciones configurables, transferencias con verificación, gastos, tablero calculado, API, tests | Aprobado (PR #10) |
| R2‑2 | Cierre y reapertura hacia el ledger: migración `0008` (cuentas técnicas y `EMPLOYEE`, `settlement_closings`, `settlement_differences`, `difference_allocations`, `settlement_reopenings`, triggers), cierre atómico con asignación de la diferencia y vista previa vinculante (`preview_token`), reapertura sin tocar el ledger, `replace_operation` con efecto neto, estado financiero, historial de dominio, tests | Aprobado (PR #11, `main` `af2d6bc`) |
| R2‑3 | Pantallas `/rendiciones/repartos` (lista con filtros, alta, tablero, conteo, agregados, transferencias, gastos, cierre con vista previa y asignación, reapertura, historial), `GET /employees` y filtro por estado financiero, tests de frontend y E2E; administración de categorías de gasto en `/rendiciones/configuracion` (ajuste final de Enzo) | Aprobado (PR #12) |

Cada PR espera la aprobación de Enzo antes del siguiente.

**R2 DONE** (aprobada por Enzo el 2026-10-05). Informe: `INFORME_FINAL_R2_RENDICION_DE_REPARTO.md`.

## 16. Rendiciones — R3 (pendientes de cobro)

Propuesta `PROPUESTA_R3_PENDIENTES_DE_COBRO.md` aprobada por Enzo el 2026-10-05, con sus ocho decisiones y dos precisiones: el importe financiero vigente es el del cierre vigente aunque la rendición esté en corrección, y `pending_collection_events` es obligatoria. R3‑1 aprobado el 2026-10-06 (`0009` congelada); R3‑2 aprobado el 2026-10-07 (`0010` congelada) y R3‑3 aprobado el 2026-10-07 (decisiones D1–D4 de pantallas). Alcance en `ROADMAP.md`.

| PR | Contenido | Estado |
|---|---|---|
| R3‑1 | Pendientes en la rendición y en el cierre: migración `0009` (`pending_collections`, `settlement_closing_pendings`, `pending_collection_events`, cuenta «Pendientes de cobro»), alta idempotente, corrección y anulación, pata del cierre, snapshot por cierre, vista previa y token, reemplazo con efecto neto, estado financiero vigente durante una corrección, tests | Mergeado (PR #13) |
| R3‑2 | Acreditaciones, resoluciones, «Incobrables», reversos, tope por pendiente, lista global con estado y alertas, concurrencia | Mergeado (PR #14) |
| R3‑3 | Pendientes en la rendición, lista global, detalle, cobro (también rápido), resolución, reversos, responsable, alertas en Inicio y menú, horas de alerta editables, enlaces Cajas ↔ pendiente, tests y E2E | Mergeado (PR #16) |

**R3 DONE** (2026-10-07).

## 17. Rendiciones — R4 (cartera de cheques) · DONE

Propuesta `PROPUESTA_R4_CARTERA_DE_CHEQUES.md` aprobada con ajustes por Enzo el 2026-10-07 (decisiones D‑A…D‑K, en `ROADMAP.md`); autorizó R4‑1, R4‑2 y, al aprobar R4‑2 (2026-10-08), R4‑3. Cada PR espera su aprobación antes del siguiente.

| PR | Contenido | Estado |
|---|---|---|
| R4‑1 | Modelo, cartera y cheques en rendición: catálogo de bancos (`0011`, plataforma) y cheques (`0012`, settlements) | **DONE** (PR #17; `0011`/`0012` congeladas) |
| R4‑2 | Depósito, acreditación, rechazo, devolución, pendientes por rechazo o devolución y cobro con cheque (`0013`) | **DONE** (PR #18; `0013` congelada) |
| R4‑3 | Pantallas de cartera de cheques y E2E (sin migraciones) | **DONE** (PR #19) |

R4 aprobada por Enzo el 2026-10-09; las deudas conocidas del informe final no bloquean el cierre. R5 (combustible, vehículos y gastos directos): propuesta aprobada por Enzo el 2026-10-09 con sus decisiones 1–4 (`ROADMAP.md`); autorizó R5‑1 y, al aprobarla (2026-10-09), R5‑2; al aprobar R5‑2 (2026-10-09), R5‑3; al aprobar R5‑3 (2026-10-09), R5‑4.

## 18. Rendiciones — R5 (combustible, vehículos y gastos directos) · DONE

| PR | Contenido | Estado |
|---|---|---|
| R5‑1 | Vehículos de plataforma: `public.vehicles` (`0014`), API, pantalla «Vehículos», auditoría | **DONE** (PR #21; `0014` congelada) |
| R5‑2 | Categoría `FUEL` y `fuel_loads` en la rendición (`0015`) | **DONE** (PR #23; `0015` congelada) |
| R5‑3 | Gasto directo desde Caja/Banco (`0016`) | **DONE** (PR #25; `0016` congelada) |
| R5‑4 | Historial consolidado de combustible y E2E (`0017`) | **DONE** (PR #27; `0017` congelada) |

R5 aprobada por Enzo el 2026-10-09 (R5‑4 con la barrera fail safe de `0017`). R6 (pagos y terceros): propuesta aprobada con precisiones el 2026-10-09 (`ROADMAP.md`); R6‑1 (terceros + pagos con efectivo y transferencia) **DONE**: aprobada por Enzo el 2026-10-10, PR #29 mergeado, `0018` y `0019` congeladas. R6‑2 (entrega de cheques en pagos, `0020`) **DONE**: aprobada por Enzo el 2026-10-10 con dos ajustes (cheque vencido bloqueado, `CREDITED` confirmado), PR #31 mergeado, `0020` congelada. R6‑3 (consolidación y cierre de pagos y terceros, sin migración) **DONE**: PR #32 mergeado. **R6 DONE** el 2026-10-11 (aprobada por Enzo; `0018`–`0020` congeladas; deudas conocidas documentadas, no bloquean). R7 (boca de expendio): arquitectura aprobada por Enzo el 2026-10-11 (ADR 009); R7‑1 (maestro de bocas `0021` y responsables `0022`) **DONE**: aprobada por Enzo el 2026-10-11, PR #34 mergeado (`2ce4ebd`), `0021` y `0022` congeladas. R7‑2 (rendición de boca sin entregas parciales, `0023`, con el cierre administrativo cero de R7‑2‑Q1) **DONE**: aprobada por Enzo el 2026-10-13 con sus desvíos, PR #35 mergeado (`352a512`), `0023` congelada. R7‑3 (entregas parciales de boca, `0024`) **DONE**: aprobada por Enzo el 2026-10-14 con sus seis desvíos, PR #36 mergeado (`e8b83d4`), `0024` congelada. R7‑4 (consolidación, experiencia operativa y cierre de boca, sin migración) **DONE**: aprobada por Enzo el 2026-10-14, PR #37 mergeado (`cab4909`). **R7 DONE** el 2026-10-14 (`0021`–`0024` congeladas; deudas conocidas documentadas, fuera de R7). R8 (cuenta interna y liquidación de empleados): arquitectura aprobada por Enzo el 2026-10-15 con precisiones (ADR 010). R8‑1 (área protegida con permiso explícito, privacidad de Cajas, condición salarial `0025`, cuenta interna en solo lectura) **DONE**: aprobada por Enzo el 2026-10-16 con sus desvíos, PR #39 mergeado (`c88377e`), `0025` congelada. R8‑2 (consumos, adelantos y ajustes, `0026`) **DONE**: aprobada por Enzo el 2026-10-17 con sus desvíos, PR #40 mergeado (`a6be05c`), `0026` congelada. R8‑3 (préstamos, cuotas y postergación, `0027`) **DONE**: aprobada por Enzo el 2026-10-18 con un ajuste previo al merge (reemplazos estrictamente después de la cuota postergada), PR #41 mergeado (`1fffb7b`), `0027` congelada. R8‑4 (liquidación interna y aplicaciones, `0028`) **DONE**: aprobada por Enzo el 2026-10-19 con sus 10 desvíos, PR #42 mergeado (`adf8a4e`), `0028` congelada. R8‑5 (pago de la liquidación, `EMPLOYEE_PAYOUT`, `0029`) **DONE**: aprobada por Enzo el 2026-10-19 con sus 11 desvíos, PR #43 mergeado (`144b2bb`) el 2026-10-26, CI de `main` 4/4, `0029` congelada. **R8 DONE** el 2026-10-26 (`0025`–`0029` congeladas; deudas conocidas en el informe final, fuera de R8). R9 (endurecimiento) aprobada como etapa el 2026-10-26 con el orden R9‑1 contrato Store Sys, R9‑2 reporte diario de cierre, R9‑3 E2E completo, R9‑4 performance, R9‑5 hardening; R9‑1 (`0030`, ADR 011) **DONE**: aprobada por Enzo el 2026-10-27 con dos ajustes previos al merge (downgrade nunca lossy, mensaje neutral), PR #45 mergeado (`61b9f77`), `0030` congelada. R9‑2 (reporte diario de cierre de cajas y bancos, sin migración, ADR 012) **DONE**: aprobada por Enzo el 2026-10-28 con un ajuste previo al merge (visibilidad de cuentas por existencia en el calendario de negocio), PR #47 mergeado (`a8c79b9`). R9‑3 (E2E completo de punta a punta, sin funcionalidad nueva ni migración) **DONE**: aprobada por Enzo el 2026-10-28 con sus 8 desvíos, PR #49 mergeado (`e680ff7`). R9‑4 (performance con evidencia) **DONE**: aprobada por Enzo el 2026-10-29 (PR #51 `efc5d06`, `0031` en PR #52 `68297c7` y congelada, CI‑1/2/3 en PR #53 `66c1b3e`). R9‑5 (hardening de la aplicación; la infraestructura es de S1) **DONE** desde la aplicación el 2026-11-02: propuesta v2 aprobada el 2026-10-29; R9‑5‑1 (sesiones y limiter) **DONE** (PR #55, 2026-10-30); R9‑5‑2 (límites, timeouts y no‑store) **DONE** (PR #57, 2026-10-30); R9‑5‑3 (logs sin PII y access log) **DONE** (PR #58, 2026-10-31); R9‑5‑4 (health live/ready y validación de producción) **DONE** (PR #61, 2026-11-01); R9‑5‑5 (CSP Report‑Only y receptor de reportes) **DONE** (PR #63, 2026-11-01); R9‑5‑6 (aceptación sobre PostgreSQL 17, CSP en enforce y checklist de go‑live) **DONE** (PR #66, 2026-11-02). **R9 DONE** desde la aplicación: aplicación READY para piloto/S3; producción completa GO‑LIVE BLOCKED hasta S3, el PR #65 de S1, el checklist O10 verificado en el equipo real y la lista de Enzo para las áreas Empleados y Store Sys. No se inician fases nuevas de Rendiciones sin una autorización nueva.
