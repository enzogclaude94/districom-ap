# METRICS — Fuente de verdad de métricas comerciales

> **Módulo:** Inteligencia Comercial (`commercial`). Las métricas de otros módulos, cuando existan, se documentan aparte.

> v0.2.1 · 2026-12-26 (F2.2-PREP): §1.2 descripción de `COMP. INTERNO X` (P14) y §1.6 genéricos (D17/P10), sin cambios de cálculo.
>
> v0.2 · 2026-12-12 (F2.1). Reconciliada con el modelo canónico real de Fase 1 y con las decisiones D1–D16 de F2.0 (informe F2.0, aprobado por Enzo el 2026-12-12). La v0.1 (2026-10-02) describía tablas que no se construyeron (`sales`, `sale_items`, estados `VALID/CANCELLED`, rutas, canal, marcas); sus definiciones de fases posteriores se conservan en §5 como especificación futura, sin implementar.
>
> **Regla:** ningún KPI aparece en la interfaz si no está definido aquí. Cada métrica tiene un `id` estable que coincide con el registro en `backend/app/modules/commercial/analytics/metrics/`. El frontend nunca calcula métricas: muestra el valor, el numerador, el denominador, la comparación, la confiabilidad y la definición que devuelve la API (`/api/v1/commercial/analytics/…`).

## 1. Conceptos base

### 1.1 Dos fuentes que no se mezclan
- **Dinero** sale únicamente de `commercial.documents` (comprobantes emitidos de STORE SYS): un neto por comprobante, **sin ítems, sin vendedor y sin zona**.
- **Volumen y producto** saldrán únicamente de `commercial.sale_lines` (F2.2): cantidades por cliente, producto y día, **sin importe y sin vínculo a un comprobante**.
- Ninguna métrica cruza las dos fila a fila: no se asume que una línea pertenece a un comprobante, no se valoriza una línea con precios actuales ni se calcula cantidad × precio de maestro.

### 1.2 Universo comercial y signo
- La clase, el signo y la pertenencia al universo de un comprobante se leen de su `document_types` **vigente** al consultar: reclasificar un tipo (admin, con motivo y auditoría) cambia cómo se leen sus comprobantes sin reescribirlos.
- Universo comercial = tipos con `commercial_universe = true`: `FACTURA A`, `FACTURA B` y `COMP. INTERNO X` (`INVOICE`, +1); `NOTA DE CREDITO A` (`CREDIT_NOTE`, −1); `DEVOLUCION X` (`RETURN`, −1); y cualquier otro tipo que un admin clasifique dentro.
- `COMP. INTERNO X` es un **comprobante X de venta, emitido a Consumidor Final o a clientes identificados** (Enzo, 2026-12-12, D1 de F2.0; descripción corregida el 2026-12-16, P14: antes decía «ticket de mostrador a Consumidor Final»). Aunque STORE SYS lo llame «comprobante interno», es una venta real; la corrección no cambia su clase, signo ni universo. La siembra lo clasifica así en instalaciones nuevas; en una base donde el tipo ya existía `UNCLASSIFIED`, lo reclasifica un admin en *Maestros › Comprobantes* (la siembra nunca pisa una fila existente).
- `FACTURA` sin letra (punto de venta 0000, neto 0) queda `UNCLASSIFIED`, fuera del universo, y se informa en calidad (D2).
- **Anulaciones:** semántica desconocida (D3). No hay estado `CANCELLED` ni se infieren anulaciones hasta tener un export real que muestre cómo las representa STORE SYS.

### 1.3 Venta neta
`signed_net = documents.net_amount × document_types.sign`. `net_amount` es `netosa` tal como lo exporta STORE SYS (sin signo; sin impuestos). Las notas de crédito y devoluciones restan **en su propia fecha** (una NC de junio sobre una factura de mayo resta en junio). Las notas de débito suman por su signo.

### 1.4 Comprobante de venta (ticket)
Comprobante del universo con `document_class = 'INVOICE'` y `net_amount > 0` (incluye `COMP. INTERNO X`). Las notas de crédito, notas de débito (D6) y devoluciones **no** cuentan como ticket ni lo restan.

### 1.5 Compra válida (para contar compradores, F2.3)
Un cliente **compró** en un período si tiene al menos un comprobante de venta (§1.4) con `customer_id` resuelto en ese período. Las NC no generan compra; un cliente con factura y NC que la anula totalmente **sí** cuenta como comprador en el período de la factura (decisión conservadora de v0.1, se mantiene).

### 1.6 Cliente genérico
`customers.is_generic = true` (Consumidor Final). Sus ventas cuentan en los totales de dinero; se excluye de todo conteo y promedio por cliente. **D17 decidido** (Enzo, 2026-12-16, P10 de F2.2-PREP): son genéricos los clientes STORE SYS 40, 42, 9999, 10025 y 4099. El 820 (cliente mayorista) **no** es genérico por ahora y queda pendiente. La decisión está **aprobada y sin ejecutar**: un admin marca `is_generic` en *Maestros › Clientes*, con motivo (`docs/RUNBOOK_MAESTROS_COMERCIAL.md` §6); nada lo marca solo. `money.avg_per_buyer` y las métricas de clientes siguen sin publicarse hasta F2.3.

### 1.7 Atribución
- El dinero **no se atribuye** a vendedor ni zona en Fase 2 (D5): los comprobantes no los traen y la historia de asignaciones empieza en la primera foto del maestro.
- El volumen (F2.2) usa la atribución propia de cada línea (`sale_lines.salesperson_id` / `zone_id`), con los grupos sin resolver visibles.
- Preventa/boca (canal) queda fuera de Fase 2 y no se infiere (D7).

## 2. Períodos, comparación y confiabilidad

El período gobierna todas las métricas de una respuesta. Las fechas las resuelve el backend (`GET /api/v1/commercial/analytics/periods/resolve`); el frontend envía un preset o un rango personalizado.

### 2.1 Presets
| Preset (`period`) | Rango | Período de comparación |
|---|---|---|
| `today` / `yesterday` | 1 día | día anterior |
| `week_current` | inicio de semana → hoy | mismo tramo de la semana anterior |
| `week_previous` | semana completa | semana previa completa |
| `month_current` | día 1 → hoy | mismo tramo del mes anterior (si el mes anterior es más corto, se recorta a su último día) |
| `month_previous` | mes completo | mes previo completo |
| `last_30_days` / `custom` de N días | N días (máximo 366) | N días inmediatamente anteriores |

Inicio de semana: `platform.week_start` (default lunes). `compare=false` omite la comparación.

### 2.2 Variación
- `variation_pct = (current − previous) / previous`; `variation_abs = current − previous`.
  - `previous = 0` y `current = 0` → `0`.
  - `previous = 0` y `current ≠ 0` → `null`, con etiqueta «sin base de comparación». Nunca infinito.
  - Las métricas que son proporciones leen `variation_abs` como variación en **puntos**.
- **Regla estricta de comparación** (Enzo, 2026-12-12): nunca se compara contra un período parcialmente cargado.

  | Período de comparación | `previous`, `variation_pct`, `variation_abs` | `variation_label` |
  |---|---|---|
  | Empieza antes del primer día con datos de la fuente (D11: historia automática por fuente) | `null` | «sin historia» |
  | Dentro de la historia, con uno o más días esperados sin carga (§2.3) | `null` | «comparación incompleta» |
  | Todos sus días esperados cargados | calculados | `null` (o «sin base de comparación») |

  La misma etiqueta va en `comparison_label` del período. La comparación no cambia la confiabilidad del valor actual. La serie del período anterior sigue mostrando sus puntos y sus `missing_days`, para trazabilidad.
- **Período actual incompleto:** el valor actual se muestra igual, con su estado `WARNING` o `UNRELIABLE` (§2.4).
- **Cero real:** un período con todos sus días esperados cargados y sin ventas vale 0, con estado `OK`, y se compara normalmente: no se confunde con falta de datos.
- `commercial.history_start_date` queda sin uso en F2.1.

### 2.3 Días cargados (D12, provisorio)
- Los comprobantes de STORE SYS no declaran período: un día está **cargado** si tiene al menos un comprobante de cualquier tipo.
- Días esperados = días del período hasta hoy cuyo día de semana está en `commercial.business_weekdays` (default lunes a sábado).
- Un día esperado sin carga es un **día faltante**: baja la confiabilidad de todas las métricas de la fuente, la serie lo muestra sin valor (`value = null`, `missing_days`) y **nunca se interpreta como venta cero**.
- La respuesta informa por fuente `first_day`, `data_through` (último día con datos), días esperados, cargados y faltantes.
- Limitación explícita: un feriado sin comprobantes aparece como día faltante y genera advertencia; nunca se interpreta como venta cero. Los días esperados son configurables (`commercial.business_weekdays`).

### 2.4 Confiabilidad (D10)
Cada métrica devuelve `quality.status` ∈ `OK` / `WARNING` / `UNRELIABLE` y las razones (`code`, `message`, `value`). Umbrales de cobertura en `commercial.quality_thresholds`:

| Cobertura | Estado |
|---|---|
| ≥ 98 % | `OK` |
| ≥ 90 % y < 98 % | `WARNING` |
| < 90 % | `UNRELIABLE` |

Señales de la fuente comprobantes, que afectan a todas las métricas de dinero:
| code | Regla |
|---|---|
| `no_data` | No hay ningún comprobante cargado → `UNRELIABLE`. |
| `missing_days` | Cobertura de días = cargados / esperados con los umbrales; **cualquier día faltante → al menos `WARNING`**. |
| `unclassified_documents` | Hay comprobantes `UNCLASSIFIED` en el período → al menos `WARNING`, **aunque su neto sea 0**. |
| `unclassified_net` | Neto sin clasificar > 0 → al menos `WARNING`; además su peso (`unclassified_net / (Σ neto de los tipos +1 del universo + unclassified_net)`) entra en los umbrales como cobertura `1 − peso`. |

El estado es el peor de sus razones. Un estado `UNRELIABLE` se muestra atenuado y sin ranking.

## 3. Filtros y aplicabilidad

Filtros del API: `zone_id`, `zone_type`, `salesperson_id`, `price_list_id`, `category_id`, `product_id`, `axum_salesperson_id`. En la pantalla viven **por bloque** (D13): arriba solo el período.

Un filtro que una métrica no soporta **nunca se ignora en silencio**: la métrica responde `applicability = NOT_APPLICABLE`, sin valor, con el motivo. Nunca se devuelve el valor sin filtrar.

| Métrica | Período | Zona / tipo de zona | Vendedor | Lista | Categoría / producto | Preventista AXUM |
|---|---|---|---|---|---|---|
| `money.*`, `quality.*` de comprobantes | ✔ | ✖ | ✖ | ✖ | ✖ | ✖ |

Motivo (✖): los comprobantes de STORE SYS no traen zona, vendedor, lista de precios ni ítems. Las filas de volumen (F2.2) y de no compras (F2.3) se agregan con sus métricas.

## 4. Catálogo implementado (F2.1)

Plantilla: **Definición · Fórmula · Numerador / Denominador · Universo · Exclusiones · Devoluciones · Genéricos · Sin resolver · Filtros · Drill‑down.** Fuente de todas: `documents` + `document_types` vigente, por `business_date` en el período.

### 4.1 Dinero

#### `money.net_sales` — Venta neta
- **Fórmula:** `Σ signed_net` de los comprobantes del universo (§1.3).
- **Universo:** todos los comprobantes del universo, con o sin cliente resuelto. **Genéricos:** incluidos. **Exclusiones:** tipos fuera del universo y `UNCLASSIFIED`. **Devoluciones / NC:** restan en su fecha.
- **Series:** aditiva (la suma de los puntos es el total). **Drill‑down:** comprobantes del universo; su `value` es `Σ signed_net` de todas sus filas.
- **Ejemplo verificable:** FACTURA A 1.000 + FACTURA B 500 + COMP. INTERNO X 300 y 200 − DEVOLUCION X 100 − NC 50 = **1.850,00** (fixture `backend/tests/fixtures/commercial_money.py`).

#### `money.invoice_count` — Comprobantes de venta
- **Fórmula:** `COUNT(*)` de comprobantes de venta (§1.4).
- **Exclusiones:** NC, ND, devoluciones, recibos y todo lo fuera del universo. **Series:** aditiva. **Drill‑down:** esos comprobantes.
- **Ejemplo:** el día del fixture tiene **4** (FA, FB y dos COMP. INTERNO X); una ND de 40 suma al neto (1.890) y no al conteo.

#### `money.avg_ticket` — Ticket promedio
- **Fórmula:** `money.net_sales / money.invoice_count`, redondeado a centavos. Numerador y denominador en la respuesta. Denominador 0 → `null`.
- El numerador incluye NC y devoluciones (venta neta real); el denominador solo comprobantes de venta. **Series:** cada punto con su numerador y denominador (el total es Σ numeradores / Σ denominadores). **Drill‑down:** los de sus dos componentes.
- **Ejemplo:** 1.850 / 4 = **462,50**; sin los tickets de mostrador sería 1.350 / 2 = 675,00.

#### `money.returns` — Devoluciones y notas de crédito
- **Fórmula:** `Σ net_amount` de los comprobantes del universo con signo −1, en positivo. **Series:** aditiva. **Drill‑down:** esos comprobantes.
- **Ejemplo:** 100 + 50 = **150,00**.

### 4.2 Calidad de comprobantes

#### `quality.unclassified_documents` — Comprobantes sin clasificar
- `COUNT(*)` de comprobantes `UNCLASSIFIED` del período, **aunque su neto sea 0**; `details` informa su `net_amount` y `total_amount`. Estado: > 0 → `WARNING`. Drill‑down: esos comprobantes.
- **Ejemplo:** la `FACTURA` sin letra del fixture → **1**, neto 0,00, total 777,00.

#### `quality.unclassified_net` — Neto sin clasificar
- `Σ net_amount` de los `UNCLASSIFIED`. Numerador: ese neto; denominador: `Σ neto de los tipos +1 del universo + ese neto`; `details.weight` = numerador / denominador. Estado según §2.4.
- **Ejemplo:** en una base con `COMP. INTERNO X` todavía sin clasificar, el día del fixture da **500,00**, peso 500 / 2.000 = 0,25 → cobertura 0,75 → `UNRELIABLE`.

#### `quality.documents_customer_resolved` — Comprobantes con cliente
- Comprobantes del universo con `customer_id` / comprobantes del universo. Estado por umbrales. Informativa: no afecta a las métricas de dinero (los tickets a Consumidor Final no tienen cliente).
- **Ejemplo:** 5 de 6 → **0,8333**.

#### `quality.documents_days_loaded` — Días con comprobantes cargados
- Días esperados con carga / días esperados (§2.3); `details` con `data_through` y los días faltantes. Estado por umbrales, y al menos `WARNING` con un día faltante.

## 5. Catálogo pendiente

Estado de cada métrica de la v0.1 frente al modelo real (A: disponible · B: con redefinición · C: sin fuente · D: fase posterior). Ninguna se implementa sin su definición v0.2 en §4.

| Métrica v0.1 | Clase | Destino |
|---|---|---|
| `sales.net_total`, `sales.invoice_count`, `sales.avg_ticket` | B | Reemplazadas por `money.net_sales`, `money.invoice_count`, `money.avg_ticket` (F2.1) |
| `sales.avg_per_buyer` | B | `money.avg_per_buyer` en F2.3, después de D17 (genéricos) |
| `sales.net_presale`, `sales.net_counter` | C | Sin canal; fuera de Fase 2 (D7) |
| `customers.buyers`, `active`, `active_without_purchase`, `new_buyers` | B | F2.3, desde comprobantes; ventana de activos 90 días, calentamiento de nuevos 60 días, historia automática por fuente (D11) |
| `customers.new_registered` | C | Sin fecha de alta en la fuente |
| `customers.recovered`, `at_risk` y estados | D | Fase 4 |
| `mix.avg_sku_per_buyer`, `mix.avg_categories_per_buyer` | B | F2.2, desde `sale_lines`, solo productos `analytics_eligible` (D8); unidades «según STORE SYS» (D9) |
| `mix.avg_brands_per_buyer`, `penetration.brand` | C | Sin marcas |
| `route.*`, `visit.*` | C | Sin visitas, programación ni pedidos: Fase 3 con fuente real. Las filas «Sí» de AXUM no son visitas |
| Productos con caída | D | Fase 5 (D14) |
| `penetration.*`, `opp.*`, `goal.progress` | D | Fases 5–7 |

Las definiciones de la v0.1 que siguen son especificación futura: **no están implementadas** y se revisarán contra la fuente real antes de su fase. Donde dicen `sales`, `sale_items`, ruta, canal, localidad, tipo de cliente o marca, se refieren a objetos que todavía no existen.

### 5.1 Universos de clientes (v0.1, a redefinir en F2.3)
| id | Definición | Uso |
|---|---|---|
| `U_REGISTERED` | Clientes no genéricos existentes al fin del período | conteos de cartera |
| `U_ACTIVE` | Registrados con ≥1 compra válida en los `active_window_days` (default **90**) previos al fin del período | denominador de penetración por defecto |
| `U_ASSIGNED` | Registrados con asignación de ruta vigente | cartera de ruta/preventista |
| `U_RECENT_BUYERS` | Compradores en el período | promedios por cliente |
| `U_ELIGIBLE_CATEGORY(c)` | `U_ACTIVE` menos tipos de cliente excluidos para la categoría `c` (`category_exclusions` configurable; vacío por defecto) | penetración de categoría |
| `U_ELIGIBLE_PRODUCT(p)` | `U_ELIGIBLE_CATEGORY(categoría de p)` | penetración de producto |

Toda métrica que use un universo devuelve el **tamaño del denominador** y permite listar sus miembros (auditable).

### 5.2 Definiciones v0.1 de fases posteriores
#### Clientes

##### `customers.buyers` — Clientes compradores
- `COUNT(DISTINCT customer_id)` con compra válida (§1.5) en el período. Excluye genéricos.
- **Dimensiones:** preventista, ruta, localidad, tipo, canal, categoría, marca, producto (comprador **de** esa categoría/marca/producto).

##### `customers.active` — Clientes activos
- `|U_ACTIVE|` al fin del período.

##### `customers.active_without_purchase` — Clientes sin compra
- `U_ACTIVE` (calculado al **inicio** del período) que no compraron en el período. Drill‑down: lista.

##### `customers.new_buyers` — Clientes nuevos (compradores)
- Clientes cuya **primera compra válida histórica** cae dentro del período **y** es posterior a `history_start_date + new_customer_warmup_days` (default 2026‑01‑01 + 60). Antes de esa fecha la métrica devuelve `null` con etiqueta "historia insuficiente".

##### `customers.new_registered` — Clientes nuevos (registrados)
- Clientes con `registered_at` en el período. Métrica secundaria; los indicadores comerciales priorizan `new_buyers`.

##### `customers.recovered` — Clientes recuperados
- `COUNT(DISTINCT customer_id)` en `customer_recovery_events` con `recovered_on` en el período. Ver §6.5.
- Métrica asociada `customers.recovered_revenue`: `Σ amount` de esos eventos + ventas posteriores del cliente en el período.

##### `customers.at_risk` — Clientes en riesgo
- Clientes con `health_status ∈ {AT_RISK}` al fin del período. Variantes: `customers.attention`, `customers.dormant`, `customers.lost`.

#### Mix

##### `mix.avg_sku_per_buyer` — SKU distintos promedio por cliente
- `Σ_c |SKU distintos comprados por c en el período| / customers.buyers`.
- **No** es `SKU distintos globales / compradores`.
- SKU con cantidad neta ≤ 0 para el cliente en el período (devuelto por completo) no cuenta.

##### `mix.avg_categories_per_buyer` — Categorías promedio por cliente
- Igual que el anterior con categorías de **nivel 1** (configurable `category_level_for_mix`).

##### `mix.avg_brands_per_buyer` — Marcas promedio por cliente
- Ídem con marcas.

#### Ejecución de rutas

Dos preguntas distintas, dos métricas que conviven y **no se mezclan**:

| Pregunta | Métrica | Unidad | Drill‑down |
|---|---|---|---|
| ¿El preventista cumplió el plan de visitas? | `route.schedule_compliance` | visitas **cliente × día** | lista de visitas cliente‑día (cumplidas / incumplidas) |
| ¿Qué porcentaje de los clientes previstos fue alcanzado? | `route.coverage` | **clientes únicos** | lista de clientes (visitados / no visitados) |

Base común: `scheduled_visits` del período (filtrable por ruta, preventista, localidad, tipo de cliente). Ambas métricas exponen `schedule_source` (`AXUM` / `DERIVED`, ver DATA_MODEL §6). Varias visitas del mismo cliente el mismo día cuentan una vez.

##### `route.scheduled_visits` — Visitas programadas
- Pares distintos `(customer_id, business_date)` en `scheduled_visits` del período.
- Un cliente programado lunes y jueves aporta **2**.

##### `route.completed_visits` — Visitas programadas cumplidas
- Pares programados `(customer_id, business_date)` con al menos una visita `visited = true` **ese mismo día**.
- Una visita en otro día no cumple el par programado (se reporta en `route.unscheduled_visits`).

##### `route.schedule_compliance` — Cumplimiento de visitas programadas
- **Fórmula:** `route.completed_visits / route.scheduled_visits`.
- **Responde:** ¿se cumplió el plan de visitas?
- **Nulos:** sin programación en el período → `null` con aviso "sin programación".
- **Drill‑down:** visitas cliente‑día cumplidas e incumplidas (`route.missed_visits = scheduled_visits − completed_visits`).
- **Dimensiones:** ruta, preventista, día de semana, localidad, tipo de cliente.

##### `route.scheduled_customers` — Clientes programados
- Clientes distintos con al menos una visita programada en el período.

##### `route.visited_customers` — Clientes visitados
- Clientes de `route.scheduled_customers` con al menos una visita `visited = true` en el período, **en cualquier día** (el cliente fue alcanzado aunque no haya sido el día planificado).

##### `route.coverage` — Cobertura de cartera
- **Fórmula:** `route.visited_customers / route.scheduled_customers`.
- **Responde:** ¿qué porcentaje de los clientes previstos fue alcanzado?
- **Exclusiones:** clientes visitados que no estaban programados no suman (van a `route.unscheduled_visits`).
- **Nulos:** sin programación → `null` con aviso.
- **Drill‑down:** clientes visitados / no visitados (`route.not_visited_customers = scheduled_customers − visited_customers`).
- **Ejemplo verificable:** 5 clientes programados, 4 visitados → **80 %**. 50 / 40 → **80 %**.

##### `route.unscheduled_visits` — Visitas fuera de programa
- Pares `(customer_id, business_date)` con visita `visited = true` sin programación ese día. Informativa; no entra en ninguna de las dos métricas anteriores.

##### Ejemplo que distingue ambas métricas
Semana con programación lunes (L) y jueves (J):

| Cliente | Programado | Visitado | Pares programados | Pares cumplidos |
|---|---|---|---|---|
| A | L, J | L | 2 | 1 |
| B | L | L | 1 | 1 |
| C | J | — | 1 | 0 |
| D | L, J | L, J | 2 | 2 |
| **Total** | | | **6** | **4** |

- `route.schedule_compliance` = 4 / 6 = **66,7 %** (se incumplieron A‑jueves y C‑jueves).
- `route.coverage` = 3 / 4 = **75 %** (A, B y D alcanzados; C no).
- Variante: si C se visita el **viernes** (sin programación), cobertura = 4 / 4 = **100 %**, cumplimiento sigue en **66,7 %** y `route.unscheduled_visits` = 1.

Fixture: `backend/tests/fixtures/route_execution.py`.

#### Conversión de visitas

Se mide sobre **clientes únicos visitados** (la misma unidad que cobertura), como en el ejemplo del prompt: 40 visitados, 31 compradores → 77,5 %.

##### `visit.conversion_order` — Conversión visita → pedido (principal)
- **Fórmula:** clientes visitados con al menos una visita con pedido (`had_order = true`, `outcome = PURCHASE` o fila en `orders` ese día) / `route.visited_customers`.
- **Ejemplo verificable:** 4 visitados, 3 con compra → **75 %**. 40 / 31 → **77,5 %**.

##### `visit.conversion_invoiced` — Conversión visita → factura
- Clientes visitados con compra válida (§1.5) en `[visit_date, visit_date + conversion_window_days]` (default **2**, PLAN R1) para alguna de sus visitas / `route.visited_customers`.
- Una factura se asocia a la visita más reciente previa del cliente (no se cuenta dos veces).

##### `route.visited_no_purchase` — Visitados sin compra
- `route.visited_customers − clientes visitados que compraron` (según la conversión principal). Drill‑down: clientes.

#### Penetración

##### `penetration.category(c)` — Penetración de categoría
- **Fórmula:** `|clientes de U_ELIGIBLE_CATEGORY(c) que compraron c en la ventana| / |U_ELIGIBLE_CATEGORY(c)|`.
- **Ventana:** `penetration_window_days` (default **90**) hasta el fin del período (configurable), no el período del filtro (que suele ser demasiado corto).
- **Segmentos chicos:** si el denominador < `min_segment_size` (default **10**) se muestra el valor con badge "muestra chica" y no participa de rankings.
- **Dimensiones:** ruta, preventista, tipo de cliente, localidad.
- **Drill‑down:** compradores / no compradores.

##### `penetration.product(p)`, `penetration.brand(b)`
- Ídem con producto (universo `U_ELIGIBLE_PRODUCT(p)`) o marca.

#### Oportunidades

| id | Definición |
|---|---|
| `opp.detected` | Oportunidades con `detected_at` en el período |
| `opp.open` | Oportunidades en `PENDING`/`COMMUNICATED`/`WORKED` al fin del período |
| `opp.worked` | Transiciones a `WORKED` en el período |
| `opp.converted` | Transiciones a `CONVERTED` en el período |
| `opp.conversion_rate` | `converted / (converted + expired + rejected + open vencidas)` de oportunidades cuya ventana de atribución terminó en el período (cohorte cerrada, evita sesgo de las recién creadas) |
| `opp.converted_revenue` | `Σ converted_amount` en el período |

#### Objetivos

##### `goal.progress`
- `actual` = la métrica referida por `metric_id` sobre `[period_start, min(hoy, period_end)]` con los filtros del objetivo.
- `pct = actual / target`; `remaining = max(target − actual, 0)`; `elapsed_pct = días transcurridos / días totales`.
- `projection = actual / días_transcurridos × días_totales` (**extrapolación lineal del ritmo actual, no predicción**). Solo para métricas acumulativas (ventas, conteos). Para ratios (cobertura, conversión, promedios) la proyección es `null` y se muestra el valor actual.

## 6. Estado del cliente (`customer_status_v1`, Fase 4)

### 6.1 Frecuencia esperada
1. Días distintos con compra válida (no facturas), desde `history_start_date`, dentro de `frequency_lookback_days` (default **180**).
2. Intervalos entre días consecutivos.
3. Se descartan intervalos fuera de `[Q1 − 1,5·IQR, Q3 + 1,5·IQR]` cuando hay ≥ 6 intervalos.
4. `expected_interval = mediana(intervalos)`.
5. Observaciones = cantidad de intervalos usados.
- Ejemplo: compras 2, 7, 12 y 17 de junio → intervalos 5,5,5 → **5 días**.

### 6.2 Confianza y fallback
| Observaciones | Confianza | Método |
|---|---|---|
| ≥ 6 | HIGH | INDIVIDUAL |
| 3–5 | MEDIUM | INDIVIDUAL |
| < 3 | LOW | fallback: mediana de `expected_interval` (con confianza ≥ MEDIUM) del grupo, en orden: tipo + ruta → tipo → ruta → cartera; un grupo se usa si tiene ≥ `min_peer_group_size` (default **8**) clientes; si ninguno, `default_expected_interval_days` (default **14**) |

Se registra `interval_method`. Con confianza LOW la UI muestra el estado con indicador "estimación débil" y sin decimales falsos.

### 6.3 Overdue ratio y estados
- `days_since_last_purchase = reference_date − last_purchase_date`.
- `overdue_ratio = days_since_last_purchase / expected_interval`.

| health_status | Condición (defaults configurables) |
|---|---|
| NORMAL | ratio < 1,25 |
| ATTENTION | 1,25 ≤ ratio < 1,75 |
| AT_RISK | 1,75 ≤ ratio < 2,50 |
| DORMANT | 2,50 ≤ ratio < 4,00 |
| LOST | ratio ≥ 4,00 |
| NO_PURCHASES | nunca compró |

- Verificación: intervalo 5, 15 días sin compra → ratio 3,0 → **DORMANT**. Intervalo 30, 15 días → ratio 0,5 → **NORMAL**.
- Además, piso absoluto `min_days_for_at_risk` (default **7**): un cliente con intervalo de 2 días no pasa a AT_RISK con 4 días sin comprar si eso cae en un fin de semana largo. Revisable con datos reales.

### 6.4 Segmento de frecuencia (independiente del estado)
| Segmento | expected_interval |
|---|---|
| FREQUENT | ≤ 7 días |
| REGULAR | 8–21 días |
| OCCASIONAL | > 21 días |
| INSUFFICIENT_DATA | < 3 observaciones y sin fallback de grupo |

### 6.5 Recuperación
Evento cuando un cliente cuyo estado vigente era `DORMANT` o `LOST` registra una compra válida no anulada. Se guarda fecha, estado previo, venta, monto y preventista atribuido. El historial de estados no se borra al volver a NORMAL.

## 7. Parámetros (defaults)

| key | default |
|---|---|
| `currency` | `ARS` |
| `business_timezone` | `America/Argentina/Buenos_Aires` |
| `week_start` | `MONDAY` |
| `history_start_date` | `2026-01-01` (sin uso en F2.1: la historia es automática por fuente, §2.2) |
| `new_customer_warmup_days` | 60 |
| `active_window_days` | 90 |
| `penetration_window_days` | 90 |
| `min_segment_size` | 10 |
| `conversion_window_days` | 2 |
| `frequency_lookback_days` | 180 |
| `min_peer_group_size` | 8 |
| `default_expected_interval_days` | 14 |
| `status_thresholds` | `{attention:1.25, at_risk:1.75, dormant:2.5, lost:4.0}` |
| `min_days_for_at_risk` | 7 |
| `opportunity_priority_thresholds` | `{high:70, medium:45}` |
| `opportunity_attribution_window_days` | 30 |
| `category_level_for_mix` | 1 |
| `quality_thresholds` | `{ok: 0.98, warning: 0.90}` (§2.4) |
| `business_weekdays` | `[1, 2, 3, 4, 5, 6]` (lunes a sábado, §2.3) |

## 8. Tests obligatorios de métricas

Cada métrica implementada tiene al menos un fixture verificable a mano. F2.1: `backend/tests/fixtures/commercial_money.py`, cargado por la importación real en `backend/tests/modules/commercial/test_analytics_money.py` (venta neta 1.850,00; 4 tickets; ticket 462,50; devoluciones 150,00; la `FACTURA` sin letra en calidad; la reclasificación auditada de `COMP. INTERNO X`; filtros `NOT_APPLICABLE`; privacidad; el mismo KPI por métricas, dashboard, serie y drill‑down), y `backend/tests/unit/test_analytics_periods.py` (presets, comparación, variación, días faltantes, umbrales).

Mínimos fijados para fases posteriores (v0.1): cobertura 80 % / conversión 75 %; cobertura 80 % / conversión 77,5 %; cumplimiento 66,7 % vs. cobertura 75 % con el mismo plan (y 100 % de cobertura con visita fuera de programa); ratio 3 vs 0,5; frecuencia 5 días; SKU promedio por cliente ≠ SKU globales / compradores.
