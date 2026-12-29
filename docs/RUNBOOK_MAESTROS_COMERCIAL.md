# Runbook — Aplicar las decisiones de maestros de Comercial (F2.2-PREP)

> v1.2 · 2026-12-29: cambios simultáneos de categoría y tipo (R01.1) y repetición de un archivo con `accepts_effects` (R02.1).
> v1.1 · 2026-12-28: protección del tipo posiblemente manual (R01) y efectos indirectos de P1 en el dry-run (R02).
> v1 · 2026-12-26. Decisiones P1–P14 de Enzo (2026-12-16); herramienta E1-a aprobada el 2026-12-26.
> Lo ejecuta un **admin de Comercial** en producción, **solo con autorización expresa de Enzo** para esa ejecución. Este documento no autoriza nada por sí mismo.

## 1. Qué hace y qué no

`commercial apply-masters-decisions` aplica, desde un archivo de decisiones, las decisiones de catálogo aprobadas:

| Decisión | Qué hace la herramienta |
|---|---|
| **P1** | Crea los mappings rubro → categoría (`set_source_category`). Los productos sin categoría con ese rubro se clasifican en el acto (`SOURCE_MAPPING`). |
| **P4, P5, P6** | Asigna la categoría a cada producto, como decisión manual (`set_canonical`). |
| **P7** | Crea `NO_ANALITICO` (sin `default_product_kind`, `default_analytics_eligible = false`) y le asigna cada producto no analítico con su `product_kind` (CONTAINER, CRATE, SERVICE, BONUS, COMBO…). Verifica que el producto quede **no elegible** con ese kind. |
| **P3** | Asigna la categoría sugerida por descripción **solo** a productos que siguen sin categoría (`category_origin = NONE`) al momento de aplicar. Se evalúa al final, después de P1. |

Además, `commercial seed-config` aplica **P14**: corrige la nota de `COMP. INTERNO X` si todavía tiene el texto viejo exacto, con auditoría; una nota que alguien cambió no se toca. La clase, el signo y el universo del comprobante no cambian.

**No hace:**
- No crea productos, clientes ni empleados. Un código que no existe se informa como `missing`.
- No aplica **P8, P9 ni P10** (vendedores, AXUM 01/02/40, genéricos): se confirman a mano en *Maestros › Mapeos* y *Maestros › Clientes* (§6).
- No pisa una decisión manual existente, salvo que el archivo nombre para ese producto el estado manual exacto que tiene (`replaces_manual`).
- No pisa un `product_kind` que pueda haber fijado una persona. Como el tipo no tiene columna de origen, la regla es conservadora: un tipo es automático solo si es `UNCLASSIFIED`, o si es el default de la categoría actual del producto y ninguna edición auditada pudo haberlo fijado a mano. Desde R01.1, cada edición de producto registra `product_kind_given` en su auditoría: un cambio de tipo es automático solo si la edición no traía tipo (lo puso el default de la categoría). Una edición que cambia categoría y tipo a la vez cuenta como manual, aunque el tipo coincida con un default, y sigue protegida si después se quita la categoría y P1 lo vuelve a clasificar. Un evento anterior a R01.1, sin ese dato, no prueba nada y también protege el tipo. Cualquier otro tipo, por ejemplo uno en un producto sin categoría o distinto del default, solo lo cambia P7 con `replaces_manual` igual al estado actual.
- No carga ventas ni historia. **Los exports históricos (las muestras de octubre y el CSV de clasificación) se usan solo para validar y entender formatos; nunca como historia productiva inicial automática.** Qué ventas se cargan en producción lo decide Enzo.

## 2. El archivo de decisiones

- JSON en UTF-8. **Nunca se commitea** ni se adjunta en un issue, PR o log público: contiene códigos y descripciones reales. Se guarda junto al respaldo de la ejecución.
- Estructura (versión 1; cualquier clave extra, tipo distinto o valor fuera de lo permitido rechaza el archivo entero):

```json
{
  "format": "districom.commercial.masters-decisions",
  "version": 1,
  "categories": [
    {"decision": "P7", "code": "NO_ANALITICO", "name": "No analítico", "default_analytics_eligible": false}
  ],
  "source_category_mappings": [
    {"decision": "P1", "source_category": "<rubro tal como viene>", "category": "<código de categoría>",
     "accepts_effects": [{"code": "<código>", "description": "<descripción actual en el maestro>"}]}
  ],
  "products": [
    {"decision": "P4", "code": "<código exacto>", "description": "<descripción esperada>", "category": "<código>"},
    {"decision": "P7", "code": "<código>", "description": "<descripción>", "category": "NO_ANALITICO", "product_kind": "CONTAINER"},
    {"decision": "P6", "code": "<código>", "description": "<descripción>", "category": "<código>",
     "replaces_manual": {"category": "<categoría manual actual o null>", "product_kind": "<kind actual>", "analytics_eligible": true}}
  ]
}
```

- Validaciones del archivo: formato y versión; códigos de producto, rubros (normalizados) y categorías sin repetir; decisión permitida por sección (`P7` en categorías, `P1` en mappings, `P3`–`P7` en productos); `product_kind` obligatorio en P7 y prohibido en las demás; kinds permitidos; P3 nunca lleva `replaces_manual`.
- Validaciones contra los datos: la categoría existe (o la crea el mismo archivo); P7 va a una categoría no analítica y las demás a una analítica; ningún rubro se mapea a una categoría no analítica.
- La descripción se compara con la del maestro (espacios normalizados). Si difiere, la decisión del producto queda `mismatch` y no se aplica.
- `accepts_effects` es opcional y solo hace falta en el caso de §3.1: autoriza que ese mapping clasifique ese producto, nombrado por código y por su descripción **actual en el maestro**.

## 3. Resultado por decisión

| Estado | Significado |
|---|---|
| `applied` | Se aplicará (dry-run) o se aplicó. |
| `via_p1` | La decisión no hace nada por sí misma, pero un mapping P1 de este mismo plan **sí cambia el producto** (por ejemplo, P5 sobre una isotónica con rubro GASEOSAS, o P3 sobre un producto que su rubro clasifica). Nunca se informa como `unchanged`. |
| `unchanged` | Ya estaba así, sin cambios en este plan. |
| `missing` | El código no existe en el catálogo. No se crea. |
| `mismatch` | Existe, pero la descripción no coincide con la esperada. |
| `conflict` | Choca con una decisión existente: mapping a otra categoría, decisión manual distinta sin `replaces_manual` que la nombre, tipo posiblemente manual que P7 cambiaría, `replaces_manual` que no coincide con el estado actual, P3 sobre un manual distinto, categoría existente con otra configuración. |

Cada decisión de producto trae `before` (estado en la base) y `expected` (estado al terminar todo el plan): categoría, origen, elegibilidad y tipo.

### 3.1 Efectos indirectos de P1 y bloqueos
- `p1_effects` lista **cada producto** que un mapping nuevo va a clasificar, tenga o no decisión propia, con su rubro, la categoría, el estado anterior y el esperado. `p1_effects_count` da el total.
- Si P1 cambia un producto cuya decisión propia es `mismatch` o `conflict`, el plan queda **bloqueado**: `blocked` explica cada caso y la aplicación se niega con `masters_plan_blocked` (código de salida 4), sin escribir nada.
- Se resuelve de dos maneras: corrigiendo el archivo (la descripción o la decisión), o autorizando ese efecto en `accepts_effects` del mapping, con el código y la descripción actual del maestro. Una autorización que no coincide con el maestro, o que nombra un producto que ese mapping no clasifica, también bloquea.
- **Repetir el mismo archivo** después de aplicarlo no se bloquea: el mapping ya existe y no hay efecto nuevo, y la autorización se verifica contra los datos (el mapping de ese rubro existe con esa categoría y el producto la tiene por su rubro, `SOURCE_MAPPING`). Termina en `no-changes`. Si el producto cambió después (por ejemplo, alguien lo clasificó a mano), la autorización queda obsoleta y el plan se bloquea hasta corregir el archivo.
- El mapping no se modifica para excluir productos: clasifica todos los productos sin categoría con ese rubro, como siempre (`set_source_category`).

El reporte sale por la salida estándar en JSON (`mode`, `file_sha256`, `plan_token`, `counts`, `decisions`). Los logs solo registran códigos de error, nunca códigos ni descripciones de productos.

## 4. Procedimiento en producción

### 4.1 Antes
1. **Autorización** de Enzo para esta ejecución, con el archivo de decisiones revisado.
2. **Respaldo** de la base con el procedimiento vigente del servidor (`docs/OPERATIONS.md`; en Windows, el respaldo de W2-C6). Anotar su identificador. Sin respaldo verificado no se sigue.
3. **Maestros al día:** importar el maestro de clientes y el **maestro de artículos reexportado** (P11) con exports nuevos de STORE SYS, y las ventas que Enzo haya decidido cargar. Revisar que esos jobs terminaron (`completed` o `completed_with_warnings`).
4. `uv run python -m app.cli commercial seed-config` → aplica P14. Esperado en una base existente: `"corrected": {"document_type_notes": 1}` la primera vez, `0` después.

### 4.2 Dry-run (obligatorio)
```bash
uv run python -m app.cli commercial apply-masters-decisions --file decisiones.json --email <admin> --dry-run > plan.json
```
- No escribe nada ni registra eventos.
- Si sale `"mode": "invalid"`, corregir el archivo y repetir.
- **Revisar `plan.json` con Enzo:** `blocked` tiene que estar vacío; `p1_effects` muestra qué productos cambia cada rubro; todo `missing`, `mismatch` y `conflict` tiene que tener una explicación. Los `missing` esperables son códigos que todavía no están en el maestro (por ejemplo 901018 hasta que entre). Un `conflict` sobre una decisión manual solo se resuelve agregando `replaces_manual` con autorización específica para ese producto.
- Enzo autoriza el plan **por su `plan_token`**.

### 4.3 Aplicación
```bash
uv run python -m app.cli commercial apply-masters-decisions --file decisiones.json --email <admin> \
  --plan-token <plan_token del dry-run> --reason "Decisiones P1, P3-P7 de Enzo (2026-12-16), plan autorizado <fecha>" > aplicado.json
```
- El token ata el plan al archivo (sus bytes) y al estado de categorías, mappings y productos. Si algo cambió desde el dry-run (otro import, otra edición, otro archivo), la aplicación se niega con `masters_plan_changed` (código de salida 3) y no escribe nada: **volver al dry-run**.
- Orden interno fijo: categorías (P7) → mappings (P1) → productos P4/P5/P6/P7 → P3 al final.
- **Atomicidad:** todo corre en una sola transacción, con las tres tablas bloqueadas contra escrituras concurrentes. Después de aplicar, la herramienta relee el estado y lo compara con el plan; si cualquier paso falla o el resultado difiere (`masters_plan_not_verified`), se revierte todo y no queda ningún cambio ni evento.
- Auditoría: cada paso registra el evento del servicio que lo hizo (`commercial.config.category_created`, `commercial.config.source_category_mapped`, `commercial.catalog.product_updated`), con el admin y el motivo (`P#: <motivo>`), y la corrida registra `commercial.masters.decisions_applied` con la huella del archivo, el token y los conteos.

### 4.4 Controles posteriores
1. Repetir el dry-run con el mismo archivo: **todas las decisiones `unchanged` y `p1_effects` vacío** (los `missing`/`mismatch`/`conflict` que se aceptaron siguen igual). Una segunda aplicación con su token informa `no-changes` y no registra eventos.
2. *Calidad:* `commercial.product.without_category` en 0 o con causa conocida; `commercial.product.source_category_conflict` en 0; `product.unknown` solo con códigos explicados.
3. *Maestros › Productos:* los no analíticos con categoría `NO_ANALITICO`, no elegibles y con su kind.
4. *Maestros › Comprobantes:* `COMP. INTERNO X` con la nota corregida, `INVOICE` +1 en el universo.
5. Guardar `plan.json`, `aplicado.json` y el archivo de decisiones junto al respaldo, fuera del repositorio.

## 5. Recuperación ante fallos

| Situación | Qué hacer |
|---|---|
| `invalid` | Nada se leyó de la base. Corregir el archivo y repetir el dry-run. |
| `masters_plan_changed` (salida 3) | Nada se escribió. Repetir el dry-run, revisar las diferencias y pedir autorización del nuevo token. |
| `masters_plan_blocked` (salida 4) | Nada se escribió. Resolver cada caso de `blocked` (§3.1), repetir el dry-run y pedir autorización del nuevo token. |
| `masters_plan_not_verified`, error de base o corte durante la aplicación | La transacción se revierte entera: no hay estado parcial. Verificar con un dry-run (debe dar el mismo plan que antes) y volver a aplicar con el token nuevo. |
| Un resultado aplicado es incorrecto | No se edita la base a mano. Se corrige producto por producto en *Maestros › Productos* (con motivo y auditoría) o con un archivo de decisiones nuevo que nombre el estado actual en `replaces_manual`. El respaldo se restaura solo con autorización de Enzo y si no hubo otras escrituras desde entonces. |

## 6. Decisiones que no aplica esta herramienta

| Decisión | Estado | Cómo y cuándo |
|---|---|---|
| **P8** vendedores STORE SYS | Aprobada, sin ejecutar | Verificar que existen los empleados CELESTE DIAZ, JAVIER TORRES y CORIA GABRIEL; confirmar el vínculo en *Maestros › Mapeos*. Comercial no crea empleados. BOCA sigue `excluded`; ZACARIAS ALANIZ y CASTILLO GABRIEL quedan pendientes; CASTILLO nunca se vincula con CORIA. |
| **P9** AXUM 01/02/40 | Aprobada, sin ejecutar | Después de P8: 01 → Javier Torres, 02 → Celeste Díaz, 40 → Coria Gabriel, si existe. |
| **P10 / D17** Consumidor Final | Aprobada, sin ejecutar | Marcar genéricos 40, 42, 9999, 10025 y 4099 en *Maestros › Clientes*, con motivo. **820 queda pendiente.** |
| **P11** maestro reexportado | Pendiente (Enzo en STORE SYS) | Antes del dry-run (§4.1). |
| 901018 | Pendiente | Entra por P7 cuando aparezca en el maestro; hasta entonces es `missing`. |

Ninguna de estas se confirma automáticamente ni a partir del archivo de decisiones.
