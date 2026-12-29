# Changelog

Formato basado en [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/). Cada entrada explica qué cambió realmente.

## [Unreleased]

### Added — F2.2-PREP (Etapa A): herramienta para aplicar las decisiones de maestros
- **`commercial apply-masters-decisions`** aplica P1 (mappings rubro → categoría), P3–P6 (categoría por producto) y P7 (`NO_ANALITICO` y el kind de cada no analítico) desde un archivo de decisiones JSON versionado (`districom.commercial.masters-decisions` v1) que **no se commitea**.
  - Validación estricta antes de leer datos: estructura, claves extra, tipos, duplicados, decisiones y kinds permitidos. Después, contra los datos: categorías existentes y analíticas o no según la decisión.
  - **Dry-run obligatorio**, sin escrituras ni eventos. Devuelve un `plan_token` que ata el plan a los bytes del archivo y al estado de categorías, mappings y productos; la aplicación exige ese token y se niega (`masters_plan_changed`) si algo cambió.
  - Productos por código exacto y descripción esperada; nunca crea productos, clientes ni empleados. Resultado por decisión: `applied`, `unchanged`, `missing`, `mismatch`, `conflict`.
  - Una decisión manual existente solo se reemplaza si el archivo nombra su estado exacto (`replaces_manual`). P3 actúa solo sobre productos sin categoría, al final. P7 verifica que el producto quede no elegible y con su kind.
  - **Atómica:** una transacción con las tablas bloqueadas, a través de los servicios auditados (`create_category`, `set_source_category`, `set_canonical`) con el admin y el motivo; relee el resultado y lo compara con el plan antes de confirmar (`masters_plan_not_verified` revierte todo). Evento `commercial.masters.decisions_applied`. Una segunda corrida sobre el mismo estado no cambia ni registra nada.
  - No aplica P8, P9 ni P10.
  - **R01 (revisión del PR):** P7 no cambia un `product_kind` que pueda haber fijado una persona sin `replaces_manual`. Es automático solo si es `UNCLASSIFIED` o el default de la categoría actual, sin una edición auditada que lo haya cambiado a mano.
  - **R01.1:** `set_canonical` registra `product_kind_given` en su auditoría. Un cambio de tipo solo es automático si la edición no traía tipo; uno junto con un cambio de categoría, o de un evento anterior sin ese dato, queda protegido.
  - **R02.1:** repetir un archivo con `accepts_effects` ya aplicado termina en `no-changes`; una autorización obsoleta o que nunca correspondió bloquea.
  - **R02 (revisión del PR):** el dry-run lista en `p1_effects` cada producto que clasifica un mapping nuevo, con el estado anterior y el esperado, y cada decisión de producto trae `before` y `expected`. Una decisión que cumple P1 se informa `via_p1`, nunca `unchanged`. Si P1 cambia un producto cuya decisión es `mismatch` o `conflict`, el plan queda bloqueado (`masters_plan_blocked`) hasta corregir el archivo o autorizar ese efecto con `accepts_effects` (código y descripción actual).
- **Runbook** `docs/RUNBOOK_MAESTROS_COMERCIAL.md`: respaldo, dry-run, autorización del plan, orden, controles, recuperación y decisiones pendientes.

### Changed — F2.2-PREP (Etapa A)
- **P14:** la nota de `COMP. INTERNO X` dice «comprobante X de venta, emitido a Consumidor Final o a clientes identificados». `commercial seed-config` la siembra así y, en una base existente, corrige solo el texto viejo exacto, con el evento `commercial.config.document_type_note_corrected`; no toca clase, signo ni universo, ni una nota escrita por un admin. La salida del comando agrega `"corrected": {"document_type_notes": n}`.
- `create_category`, `set_source_category` y `set_canonical` aceptan `commit=False` para componerse en una transacción; el comportamiento por defecto no cambia.
- `METRICS.md` v0.2.1: §1.2 (P14) y §1.6 (D17 decidido: 5 genéricos aprobados sin ejecutar; 820 pendiente). Sin cambios de cálculo.

### Added — F2.2-PREP (P2): el producto adopta el rubro de sus ventas
- **Rubro desde las ventas.** El maestro de artículos de STORE SYS no trae rubro, y las ventas sí. Al confirmar ventas, un producto resuelto sin `source_category` toma el rubro de sus líneas, si el archivo trae uno solo.
  - Se guarda tal como viene; la normalización solo sirve para el mapping.
  - Si el rubro tiene mapping y el producto no tiene categoría, la recibe por la regla existente (`SOURCE_MAPPING`).
- **Conflictos.** Dos rubros para un mismo producto, o uno distinto del ya establecido, no cambian nada y abren el aviso nuevo `commercial.product.source_category_conflict`, que cierra una persona.
- **Auditoría.** Evento `commercial.catalog.source_categories_adopted` por job, con los conteos.
- **Sin migración ni cambio de contrato.** No cambia el archivo de ventas ni el de artículos. Las ventas no crean productos y no se reescriben líneas.
- Todavía no se aplican los mappings ni las clasificaciones administrativas aprobadas (P1, P3–P10).

### Fixed — F2.2-PREP
- **Un reimport del maestro de artículos ya no borra el rubro.** Antes, una fila cambiada copiaba su `rubro` vacío sobre `products.source_category`. Ahora un rubro vacío no pisa el establecido, y uno distinto abre el mismo aviso de conflicto.

### Added — F2.1: Núcleo analítico y métricas de dinero (DONE, PR #102)
- **`METRICS.md` v0.2**, reconciliada con el modelo real de Fase 1 y con las decisiones D1–D16 de F2.0. El dinero sale solo de comprobantes y el volumen solo de líneas de venta, sin cruzarlos fila a fila. Cubre:
  - días cargados por fuente: un día sin carga nunca es venta cero;
  - historia automática por fuente («sin historia») y regla estricta de comparación: con un día faltante en el período anterior no hay `previous` ni variación («comparación incompleta»);
  - confiabilidad `OK` / `WARNING` / `UNRELIABLE` con umbrales 98 % / 90 %;
  - filtros `NOT_APPLICABLE`.
  - Las definiciones v0.1 sin fuente o de fases posteriores quedan como especificación futura, con su clase A/B/C/D.
- **API de solo lectura** `/api/v1/commercial/analytics/` para `viewer`: `periods/resolve`, `metrics`, `dashboard?block=money`, `series` (día, semana o mes, con comparación) y `drilldown` de comprobantes (paginado, ordenable, sin CUIT, dirección, teléfono ni códigos o nombres crudos).
  - Cada métrica devuelve:
    - valor, numerador y denominador;
    - comparación, variación y etiqueta;
    - definición;
    - estado de confiabilidad con sus razones.
- **Métricas implementadas:**
  - dinero: `money.net_sales`, `money.invoice_count`, `money.avg_ticket` y `money.returns`;
  - calidad: `quality.unclassified_documents`, `quality.unclassified_net`, `quality.documents_customer_resolved` y `quality.documents_days_loaded`.
  - Están en un registro único (`backend/app/modules/commercial/analytics/metrics/`), con un test que compara el mismo KPI por métricas, bloque, serie y drill‑down.
- **Settings nuevos**, con default en el código: `commercial.quality_thresholds` y `commercial.business_weekdays` (lunes a sábado).
- **Fixture verificable a mano** en `backend/tests/fixtures/commercial_money.py`: venta neta 1.850,00, 4 tickets, ticket 462,50, devoluciones 150,00.

### Changed — F2.1
- **`COMP. INTERNO X` se siembra como ticket de mostrador a Consumidor Final** (`INVOICE`, +1, dentro del universo; Enzo, D1 de F2.0): suma a la venta neta, cuenta como comprobante de venta y entra en el ticket promedio.
  - La siembra solo cubre instalaciones nuevas: nunca pisa un tipo existente.
  - En una base donde ya estaba `UNCLASSIFIED`, lo reclasifica un admin en *Maestros › Comprobantes* con motivo. La reclasificación queda auditada (`commercial.config.document_type_classified`) y cierra el aviso de calidad.
  - Ningún comprobante se reescribe.
  - `FACTURA` sin letra sigue fuera del universo y genera una advertencia de calidad aunque su neto sea 0.
- **Documentación de Fase 2 actualizada:**
  - ROADMAP: alcance de Fase 2 corregido y subfases F2.0–F2.5.
  - PLAN: D4, D6 y R10 actualizados con D1, D5 y D7.
  - DATA_MODEL §6.1: tipos sembrados; §6.2: el cliente de una línea se vincula por `source_customer_code`.
  - IMPORTS §3.4.
- Sin migraciones.

### Fase 1 de Inteligencia Comercial — DONE (2026-12-09)
- F1.8 aprobada y mergeada (PR #99); con ella la Fase 1 (Importación y maestros) queda cerrada: los 16 puntos de su Definition of Done en PASS, CI 13/13. La Fase 2 espera autorización.

### Fixed — Rendiciones: tests de préstamos sin fecha calendario (PR #100)
- Los tests de préstamos de R8 fijaban la primera cuota en 30/11/2026 y daban el préstamo «hoy»; desde el 1/12 `due_before_loan` los rechazaba (19 tests rojos en `main`). Las fechas salen ahora de hoy, del préstamo o de la cuota que se posterga. Solo tests: sin cambios de código, reglas ni migraciones.

### Added — F1.8: Hardening y cierre de Fase 1 (DONE, PR #99)
- **Ningún job queda sin salida.** Un lector o un adaptador que falla al analizar, o un staging que falla a la mitad, deja el job `failed` (`unexpected_error`) sin filas, en vez de `processing` para siempre. Un job que quedó `processing` porque murió el proceso se da por interrumpido desde la pantalla («Dar por interrumpida», admin del módulo, `POST /imports/{id}/recover`) o con `imports recover`, solo después de 30 minutos y con el lock del tipo libre.
- **Reproceso en la pantalla** («Reprocesar el archivo», admin) y **un solo job abierto por archivo y tipo** (409 `import_file_in_progress`): dos reprocesos pendientes no pueden aplicarse dos veces.
- **Contrato de reproceso por tipo** documentado y probado (`docs/IMPORTS.md §7.3`): qué se recalcula (lectura, validación, resolución por mappings confirmados de hoy, issues) y qué no (decisiones de personas, historia, otros tipos); una foto de maestro anterior a la última falla sin escribir.
- **Calidad abre la fila exacta de la importación** (`?fila={row_id}`): la importación muestra «Hoja «X», fila N» resaltada y «Ver toda la importación»; funciona desde una URL directa y al recargar. `GET /imports/{id}/rows?row_id=`.
- **Matriz de invariantes de Fase 1** con sus tests (`§7.4`), y un test nuevo: una importación posterior respeta cada decisión manual de mappings (confirmada, reasignada, excluida, rechazada).
- **Concurrencia** (`§7.5`): lock, chequeo de versión, 409 e idempotencia por operación; cuatro tests de carrera nuevos (decisión de superposición AXUM, cierre de un issue, edición de Maestros, flags de un cliente).
- **Privacidad** (`§9`): auditoría por pantalla y rol; una falla nunca lleva el contenido de una fila al job, a la auditoría ni al log (test nuevo).
- **Demo reproducible por pipeline:** `commercial demo --email ... [--seed --customers --products]` (`§7.6`, `DATA_MODEL §12`).

### Changed — F1.8
- **Maestro de clientes más rápido** (medido con el export real de 820 clientes): la primera importación pasa de 11,7 s y 21.179 sentencias a 7,9 s y 12.467; la siguiente foto, de 8,3 s y 15.895 a 5,7 s y 8.823. Los sistemas fuente se leen una vez por sesión, el upsert de un mapping devuelve la fila completa, un mapping recién creado no re‑resuelve hechos que no adoptó, y los issues de cliente abiertos se leen una vez por importación. Los comprobantes leen cada tipo una vez por importación (−25 % de sentencias). Sin migración.
- F1.7 (Maestros) aprobada y mergeada (PR #96, 2026-11-30).

### Added — F1.7: Maestros (DONE, PR #96)
- **Pantalla Comercial › Datos › Maestros** (`/comercial/datos/maestros`), un solo módulo con pestañas: Clientes, Productos, Categorías y familias, Zonas (con sus reglas), Vendedores, Listas de precios, Tipos de comprobante y Motivos de no compra. Datos queda con Importaciones, Mapeos, Calidad y Maestros.
  - Viewer y operator leen; un admin edita con los servicios existentes, siempre con motivo. Los errores 409 y 422 quedan en el diálogo.
  - Clientes: búsqueda por nombre o código STORE SYS, filtros por estado, genérico, zona y vendedor vigentes, paginados en el backend; el detalle muestra códigos vinculados (con enlace a Mapeos) e historia de zona y vendedor, sin edición. Un admin solo cambia genérico y activo.
  - Productos: filtros por categoría, familia, con o sin categoría, elegibilidad y estado; precio de hoy en la lista del maestro; historia de precios por lista. Un admin clasifica.
  - Vendedores: empleados con la función Preventista o con un código vinculado, sus códigos y sus clientes vigentes, y los códigos sin vincular con enlace a Mapeos. Las personas se editan en Empleados.
- **Calidad enlaza al registro exacto en Maestros** (`fix=masters`, `fix_href`) para producto sin categoría, zona sin configurar, tipo de comprobante sin clasificar, motivo sin categoría y precios sin lista. Al corregir, el issue se cierra por su ciclo de vida existente (`docs/IMPORTS.md §7.2`).
- **API aditiva:** `GET /commercial/customers` con filtros y código, zona y vendedor vigentes; `GET /commercial/customers/{id}/history`; `GET /commercial/salespeople`; `GET /commercial/products` con `has_category`, `active` y `master_price`; `parent_id` en `PATCH /commercial/product-categories/{id}`.
- **Control de versión en las ediciones de admin:** aceptan `expected_updated_at`; si otro guardó en el medio, 409 `changed_meanwhile` en vez de pisar.
- Sin migración. Medido con 20.820 clientes sintéticos: todas las lecturas por debajo de 20 ms, sin índices nuevos.
- **Motivo obligatorio también en la API al modificar algo existente** (D1, Enzo 2026-11-27). Aplica a regla de zona, lista de precios, categoría de producto, familia, categoría de motivo y la categoría de un motivo.
  - Sin motivo, vacío o solo con espacios: 422, sin cambios.
  - El motivo queda en la auditoría del evento existente.
  - Crear sigue sin pedir motivo (D3).
  - Cambio de contrato: un consumidor de la API que editaba sin `reason` ahora recibe 422. La pantalla ya lo enviaba siempre.
- **Auditoría completa de lo editable:** cambiar solo la descripción de una lista o de una regla, o solo el orden de una categoría, se guardaba sin evento. Ahora esos campos forman parte del estado auditado y generan su evento `updated` con el motivo.
- **Datos reales:** el maestro de clientes tiene 820 (los ~408 son los clientes con ventas en octubre). Los 281 productos están sin categoría porque el export no trae rubro; se clasifican en Maestros.

### Changed — F1.6 cerrada
- F1.6 (calidad de datos y pantalla Calidad) aprobada y mergeada (PR #91, 2026-11-26).

### Added — Servidor: W2‑C6, integración de los backups (PR #94, merge `7632a2c`, 2026-11-26; DONE a nivel de implementación y CI, validación física PENDIENTE)
- **Archivado de WAL** del servicio de PostgreSQL 17 a `repo1`, con los `archive_command` y `restore_command` de W2‑A (`districom-archive.conf`, que escribe `tasks install`; `archive_timeout = 300`). Un clúster sin las tareas instaladas no archiva.
- **Rol `districom_backup`** en `database init`: `REPLICATION` y `pg_read_all_data`, sin superusuario ni propiedad. Su contraseña queda en `config\backup-db.secret`.
- **Cinco tareas del Programador de tareas**, cada una como `LocalService` con su propio SID de tarea y sin contraseña: backup base verificado (15:00, dentro de la ventana de 15 a 17), dump cifrado con `rclone crypt` y restaurado en una instancia descartable (13:00), copia externa asíncrona con el atraso registrado (cada hora), retención (03:00) y revisión de huecos (cada hora). Su registro es idempotente (`tasks install`).
- **Coordinación AB con C9:**
  - `operations.lock` solo para la verificación y el registro breves;
  - `backup.lock` durante el trabajo pesado;
  - pedido de cancelación persistente, con dueño: un archivo por pedido y un bloqueo del sistema operativo que retiene el solicitante; nadie borra el pedido de otro y un solicitante muerto deja un huérfano que se reconcilia;
  - espera acotada fuera del bloqueo;
  - confirmación por el sistema operativo y fallo seguro.

  `maintenance open` y `services stop` piden la cancelación antes de seguir, y `services stop` se detiene igual. El paso 2 del bloqueo de escrituras ahora verifica que no haya ninguna tarea pesada. Ninguna tarea empieza con ventana, operación incompleta, diario de C9‑B o bloqueo ocupado.
- **Registro de cada corrida para C8** (`state\tasks\`). Distingue una copia **creada** de una **verificada**, reconoce las corridas interrumpidas y no afirma recuperabilidad completa (C7, C13).
- **rclone 1.68.2** se suma a los runtimes fijados por checksum.
- **Pruebas:**
  - C6‑AB, C6‑R, C6‑RQ y C6‑U en cualquier plataforma;
  - C6‑1 a C6‑7, C6‑AB y C6‑I en el nuevo job «Windows backups (W2-C6)».

### Added — F1.6: calidad de datos completa y pantalla Calidad
- **Pantalla Comercial › Datos › Calidad** (`/comercial/datos/calidad`). Datos queda con Importaciones, Mapeos y Calidad.
  - **Cola:** tarjetas que cuentan problemas y ocurrencias por separado (errores, advertencias e informativos abiertos, resueltos, ignorados). Filtros del lado del servidor por estado, severidad, grupo de negocio, tipo, fechas, importación y palabras del tipo. Primero los errores y, dentro de cada severidad, el más antiguo.
  - **Detalle:** qué pasó, a qué afecta, ocurrencias, primera y última vez, origen con enlace a la importación y cómo se corrige. Enlaza al mapping exacto o a la importación; no hay mini pantallas de edición, y zonas y categorías llegan con Maestros. Si está cerrado, quién, cuándo y con qué nota, o «se resolvió solo».
  - El detalle de una importación enlaza a sus problemas en Calidad.
- **API de plataforma** `/api/v1/quality` (aditiva): `codes`, `issues` (lista paginada), `issues/summary`, `issues/{id}`, `issues/{id}/ignore` (operator) y `issues/{id}/resolve` (admin).
  - Nota obligatoria. La decisión bloquea la fila; una decisión vieja responde 409 `issue_not_open` con el estado actual.
  - Auditoría `platform.quality.ignored` / `resolved`, sin nota, `dedupe_key` ni valores.
  - `details` y `external_ref` nunca salen crudos: solo hechos permitidos y lo afectado en palabras de negocio.
  - Sin borrado, sin lote y sin editar la severidad.
- **Presentación por código:** `QualityCodeSpec` suma grupo, descripción, acción, cuándo se cierra y dónde se corrige. Los módulos registran `QualitySubjectSpec` para nombrar sus entidades. Comercial declara sus 18 códigos en `app/modules/commercial/quality.py`.
- Ciclo de vida documentado código por código en `docs/IMPORTS.md §7.1`. Medido con 10.794 issues (página 14 ms, resumen 3 ms): sin índices nuevos ni migración.

### Fixed — F1.6: issues que no se cerraban aunque su causa desapareciera
- `commercial.no_purchase.reason_unmapped` se cierra cuando un admin le asigna una categoría al motivo.
- `commercial.product.duplicate_code` se cierra cuando un maestro de artículos posterior trae el código una sola vez.
- `commercial.product.unknown` se cierra cuando un maestro de artículos posterior trae el código (D2). Las ventas ya cargadas no se re‑resuelven: siguen con `product_id` NULL y su `commercial.sale_line.product_pending` queda abierto.

### Removed — F1.6
- `commercial.product.unmapped_category` sale del registro (D1). Ninguna fuente actual trae rubro, así que nada podía emitirlo, y nunca hubo issues con ese código. Vuelve en la fase que incorpore rubro.

### Fixed — Tests con fechas que vencían (PR #90, 2026-11-19)
- `test_employee_loans_db_invariants.py` usaba fechas fijas que el calendario alcanzó y el CI de `main` falló sin cambios de código. Ahora deriva las fechas de las relaciones que el test verifica. Regla: una fecha fija solo cuando la fecha concreta es el requisito; si lo que importa es antes o después, una relación temporal.

### Fixed — Servidor: liberación del bloqueo de operaciones en Windows (mantenimiento de C9‑A, PR #93, mergeado el 2026-11-25)
- `OperationLock.release` ya no falla con `WinError 32` cuando otro hilo o proceso está leyendo `operations.lock.json` en ese momento. El borrado de ese registro, que es solo informativo, se reintenta brevemente y, si no se puede, se deja (lo reemplaza el siguiente dueño). El bloqueo del sistema operativo se libera siempre. Pruebas C9A‑1 nuevas, con un lector real del registro y con fallas de borrado transitorias y permanentes. No cambia el estado de validación física de C9‑A.

### Added — Servidor: W2‑C9‑B, bloqueo reversible de escrituras (PR #89, mergeado el 2026-11-24)
- **Riesgo residual documentado (Enzo 2026-11-24):** con una falla de almacenamiento que impide registrar la reversión y volver a `ALLOW_CONNECTIONS false`, PostgreSQL puede seguir aceptando conexiones con la app detenida; queda pendiente de laboratorio y producción (red, credenciales y procedimiento de recuperación).
- **Modelo de roles de PostgreSQL** en `database init`: `districom_ops` (sin superusuario) es dueño de la base, miembro de `pg_signal_backend` y `pg_read_all_stats`; la app conserva `CONNECT`, `CREATE` y `TEMPORARY`, es dueña de `public` y de lo que crea, no es miembro de ningún rol y `pg_hba.conf` la rechaza en `postgres` y `template1`. Sin revocaciones globales. Las migraciones no cambian.
- `districom_ops.write_block`: bloqueo en seis pasos (`ALLOW_CONNECTIONS false`, espera acotada de las transacciones, `pg_terminate_backend`, comprobación), reversión segura y diario `state\write-block.json` escrito en forma atómica antes de cada paso, con una máquina de estados cerrada.
- `districom-ops resume`: manual (administrador, operación dueña y motivo) o automático por el supervisor, solo desde `closed_complete` con la evidencia verificada con PostgreSQL detenido. Reconcilia los `resume` interrumpidos y, ante cualquier falla, deja la base bloqueada.
- **Excepción de `writes_resume_check`:** solo para el `resume` que tiene el bloqueo real (`LockContext`, verificado contra el sistema operativo y el registro del dueño).
- **Decisiones de Enzo del 2026-11-19** (C9‑D1 a C9‑D3): `pg_read_all_stats` solo para `districom_ops` y sin registrar textos SQL; `public` de la app con la base de `districom_ops`; una sesión de superusuario hace fallar el bloqueo sin cortarla. Una reversión que no se puede verificar deja la marca en `false`, el diario en `reverting` con `revert_failed` y solo sale por `resume`.
- **Revisión de Enzo del 2026-11-20:** `OPS_DATABASE_URL` en `districom.env` aprobado, con pruebas de que no llega al backend ni a los argumentos. `resume` deshace toda falla de persistencia posterior a `ALLOW_CONNECTIONS true` y nunca marca COMPLETED antes de tiempo; el supervisor asegura la marca ante un diario `resuming` (C9‑X8). Se documenta que C9‑B solo verifica la evidencia recibida: C10/C11 la producen y C6/C7 garantizan los backups.
- El supervisor y `services start` respetan el diario; PostgreSQL no se reinicia con un bloqueo de escrituras sin resolver. Regla nueva de C3: el Stack lee `pgdata\global\pg_control`.
- Pruebas: unidades (máquina de estados, contexto C9‑X1..X6, supervisor con SCM simulado), `db_tests` contra PostgreSQL 17.6 real (C9‑1..9, H1, M, la suite completa del backend, R y X7 con procesos matados en cada paso) y `services_tests` con los servicios reales. Sin jobs nuevos: «Windows ops (W2-C)» instala los binarios oficiales de PostgreSQL.

### Added — F1.5: revisión manual de mappings y re‑resolución (DONE, PR #88)
- **Pantalla Comercial › Datos › Mapeos** (`/comercial/datos/mapeos`). Datos muestra solo Importaciones y Mapeos (sale el ítem «Calidad», que era un marcador de fase).
  - **Cola:** tarjetas por estado, filtros (estado, sistema, tipo de código), búsqueda por código o nombre y primero los abiertos más antiguos, en palabras de negocio («Preventista AXUM», «Vendedor STORE SYS», «Cliente AXUM», «Cliente STORE SYS»).
  - **Detalle:** origen, candidatos (nunca preseleccionados), última decisión y el impacto de cada decisión contado por el backend, por ejemplo «655 eventos de no compra históricos quedarán asociados a este preventista.».
  - **Búsqueda de la entidad:** clientes por nombre, razón social o código STORE SYS, con zona; empleados activos, primero los preventistas. Nunca CUIT, teléfono ni dirección, y nunca crea entidades.
- **Re‑resolución** (`docs/IMPORTS.md §6.4`):
  - nuevo `ModuleSpec.mapping_resolvers` y registro de plataforma (`app/platform/mappings/resolvers.py`); la plataforma decide y el módulo declara qué columnas siguen al mapping y qué issues cierra;
  - Comercial registra los cuatro tipos;
  - toda decisión completa, mueve (reasignar) o desvincula (excluir) solo los hechos de ese mapping, por su id y nunca por nombre;
  - cierra los issues cuya condición desapareció.
- **Decisiones sin `commit`:** el endpoint hace el commit. `confirm`, `reassign`, `reject` y `exclude` devuelven `Decision(mapping, resolution)` y aceptan `expected_status`, que responde 409 `mapping_changed` si otra pestaña decidió antes. La re‑resolución corre dentro del bloqueo de fila.
- **Lote:** `POST /api/v1/commercial/mappings/batch-confirm` (operator, hasta 200). Es todo o nada, con el `mapping_id` del primer fallo; la pantalla solo confirma candidatos propuestos después de revisarlos.
- **API nueva** (aditiva): `GET /mappings/summary`, `q` y orden en `GET /mappings`, `GET /mappings/{id}/impact`, `GET /mappings/{id}/targets`. `MappingOut` suma tipo en palabras de negocio, primera y última importación, quién decidió, entidad, candidatos, hechos (vigentes e historial) y `resolution`.
- **Migración 0039** `commercial: mapping links for re-resolution`: `documents.customer_mapping_id` (con backfill desde el mapping STORE SYS del mismo código, solo para los tipos cuyo `codcli` es cliente) e índices sobre las columnas `*_mapping_id`. El importador de comprobantes la completa desde ahora.
- **Adopción por identidad externa exacta** (D2, Enzo 2026‑11‑17): una venta o un comprobante importado antes que el maestro que crea su cliente ya no queda pendiente para siempre.
  - Nuevo `OrphanAdoption` opcional en `FactLink`: columna del código fuente, normalización del namespace y filtro de filas elegibles. Comercial lo declara para `customer/STORE_SYS/customer` en `sale_lines` y `documents` (solo tipos cuyo `codcli` es cliente).
  - Corre cuando `observe` crea el mapping (el maestro con `created_from_master`, sin reimportar la venta) y en cada decisión, en la misma transacción: primero el `*_mapping_id`, después la re‑resolución normal (la entidad solo si está `confirmed`), y el issue `commercial.customer.unresolved_code` se cierra solo si no quedan hechos de ese código sin mapping.
  - Solo el mismo tipo, sistema, namespace y código exacto normalizado; nunca por nombre, etiqueta, CUIT, similitud, otro sistema u otro namespace. El historial `SUPERSEDED` se adopta igual.
  - La migración 0039 suma dos índices parciales por el código de las filas sin mapping y aplica la regla a los datos existentes.
- **Auditoría:** `platform.mapping.facts_resolved` por decisión (con `facts_adopted`), `platform.mapping.orphans_adopted` cuando un import crea un mapping que adopta hechos y `platform.mapping.batch_confirmed` por lote. Solo llevan ids y conteos.

### Added — Servidor: W2‑C9‑A, coordinación de operaciones (PR #87, mergeado el 2026-11-17)
- `districom_ops.oplock`: bloqueo exclusivo entre procesos (`state\operations.lock`). Lo libera el sistema operativo si el proceso muere, nunca vence, y quien no lo consigue falla nombrando al dueño.
- `maintenance open` y `close` con el bloqueo, y la ventana creada en exclusiva: se corrige la carrera de dos aperturas simultáneas.
- `services start`, `start --direct`, `stop` y `uninstall` toman el bloqueo. El arranque se niega con una ventana abierta, vencida o ilegible, un registro inválido o una operación incompleta o incierta.
- **Protocolo de arranque sin interbloqueo:** `services start` suelta el bloqueo antes de esperar, y el supervisor decide con el bloqueo tomado hasta registrar su fase. Un segundo arranque simultáneo se niega.
- **Supervisor:** fase `blocked` con su motivo (solo PostgreSQL, sin la app). Política conservadora de reinicio de PostgreSQL: no lo reinicia con el bloqueo ocupado ni con ningún motivo de `start_blockers` (ventana abierta, vencida o ilegible, registro inválido, operación incompleta o incierta), aunque no haya `maintenance.json`. Regresión C9A‑12 en unidades y en Windows.
- Pruebas C9A‑1 a C9A‑13 en unidades (también en Windows) y con servicios reales en el job «Windows services (W2-C2)». En Windows, C9A‑3 (dos procesos reales abriendo mantenimiento, con el primero detenido dentro de `open`) y C9A‑10 (el supervisor retenido con el bloqueo esperando el disco) controlan el punto de concurrencia. No se agrega ningún job.

### Changed — Servidor: propuesta W2‑C revisión 2
- Nuevo `docs/WINDOWS_W2C_PLAN.md`, copia versionada de la propuesta en su revisión 2, con las decisiones de Enzo del 2026-11-11:
  - C9 se parte en C9‑A (coordinación de operaciones: bloqueo exclusivo, carrera de `maintenance open`, supervisor con estado `blocked`) y C9‑B (bloqueo reversible de escrituras);
  - C9‑B incluye la máquina de estados del diario, el restablecimiento automático solo tras un cierre completo y `resume` auditado;
  - C9‑B incluye también el nuevo modelo de roles: `districom_ops` es dueño de la base y la app pierde el acceso a otras bases, sin revocaciones globales.
- C6 respeta el bloqueo de C9‑A. C11 y C12 dependen también del modo mantenimiento de C5. Toda operación nueva toma el bloqueo exclusivo.
- Precisiones de Enzo del 2026-11-16:
  - **Protocolo de arranque sin interbloqueo:** `services start` valida, escribe la solicitud y suelta el bloqueo antes de arrancar el Stack. El supervisor hace la validación decisiva con el bloqueo tomado y lo mantiene hasta registrar su fase.
  - **Excepción de `writes_resume_check`:** solo para el `resume` dueño del bloqueo real, con las pruebas negativas C9‑X1 a C9‑X7.
  - **`closed_complete`:** es solo candidato a recuperación automática; la app arranca recién después de reanudar y verificar las conexiones.
- `ROADMAP.md` y `docs/WINDOWS_DEPLOYMENT.md §8.5`: el nuevo orden. La siguiente es C9‑A, autorizada recién después de mergear esta revisión.

### Added — F1.4: importador AXUM «Compró / No compró» (DONE, PR #85)
- **Tipo `commercial.axum.no_purchase`** (`app/modules/commercial/imports/no_purchase.py`), en la pantalla Importaciones existente. Lee el export real de AXUM: XLSX con una hoja `Data`, encabezado con la columna A vacía, una fila `Vendedor: NN` por preventista y todas las celdas como texto (`docs/IMPORTS.md §3.6`).
  - Solo las filas con motivo crean un evento. Las filas `Si` quedan en el staging como `skipped`, con el mensaje «Compró: la fila queda trazable pero no genera un evento de no compra.». No se modelan ni se infieren visitas.
  - Fecha de negocio = día de `Fecha y Hora Subida`; las horas de subida, inicio y fin y la duración se guardan tal cual, sin combinarlas. Un inicio posterior a la subida es un aviso y no cambia el día.
  - Filas idénticas se conservan como eventos separados con `occurrence`.
- **Tabla `commercial.no_purchase_events`** (migración 0038): valores fuente del cliente, el preventista y el motivo, mappings, categoría al importar, horarios, `ACTIVE`/`SUPERSEDED`, trazabilidad a job y fila. Sin UNIQUE por fecha + cliente + preventista + motivo, un trigger impide el DELETE y el downgrade se niega si hay eventos (`DATA_MODEL.md §6.3`).
- **Cliente por `Cliente Id`:** primero el mapping `customer/AXUM/customer` exacto. Si no hay, y con la regla `commercial.axum_customer_code_matches_store_sys` activa, el cliente de STORE SYS con el mismo código **y el mismo nombre** se vincula con un mapping `confirmed` de método `rule` y un evento de auditoría. Un nombre distinto o un código que no existe queda pendiente con su issue. Nunca crea clientes ni resuelve por nombre.
- **Regla auditada:** la siembra la crea en `true` con el motivo de la decisión de Enzo; solo un admin de Comercial la cambia, con motivo (`GET/PUT /api/v1/commercial/axum-customer-code-rule`). `seed-config` reporta `settings: 2`.
- **Preventistas:** cada código del reporte (también uno con solo compras) queda como mapping `employee/AXUM/salesperson` pendiente, con issue. No se crean empleados ni se usa el vendedor de STORE SYS.
- **Motivos:** texto tal cual más la categoría de `no_purchase_reason_mappings`; COMPRA POR BEES es `OTRO_CANAL`. Un motivo nuevo queda sin categoría, con issue.
- **Reimport (`docs/IMPORTS.md §5.4`):** el mismo archivo es `duplicate`; un período sin no compras se carga; cualquier superposición pide la decisión de un admin con motivo. `replace` marca `SUPERSEDED` solo las de los preventistas del archivo; `additional` conserva todas. No se copia el reemplazo automático de ventas.
- **UI:** el resumen del detalle muestra filas del reporte, compras salteadas, no compras a cargar, clientes vinculados y pendientes, preventistas sin vincular, motivos por categoría y horarios para revisar; la decisión de admin habla de «no compras».
- **Issues nuevos:** `commercial.axum_customer.unresolved`, `commercial.axum_customer.name_mismatch`, `commercial.axum_salesperson.unmapped`, `commercial.no_purchase.reason_unmapped`.
- **ADR 018** (`AXUM «Compró / No compró»`): fuente XLSX, naturaleza del reporte, `Cliente Id`, equivalencia comprobada y regla activada, filas `Si` fuera de los eventos, fecha de subida, decisión de admin ante superposición y preventistas como espacio propio. Reemplaza ADR 014 solo en §1.2/S6, D‑B para el cliente y §2.7.4.
- **Export real de octubre** (solo local): 2761 filas de datos, 1490 `Si` salteadas, 1271 no compras; 313 clientes vinculados por la regla, 1 código inexistente, 0 nombres distintos; preventistas `01`, `02` y `40` pendientes; analizar 3,7 s y confirmar 4,5 s.
- **Tests:** `test_import_no_purchase.py` (29), `test_import_no_purchase_api.py` (7, incluida la privacidad con nombre y dirección), migración 0038 y 4 casos nuevos en `tests/imports.test.tsx`.

### Changed — Servidor: C4 DONE y requisitos pendientes
- `ROADMAP.md` y `docs/WINDOWS_DEPLOYMENT.md §8.5`: C4 DONE a nivel de implementación y pruebas automatizadas (PR #82); la corrección de la carrera de C2 mergeada (PR #83).
- Nuevo requisito para las etapas siguientes: coordinar arranque, actualización y mantenimiento, sin solicitudes simultáneas incompatibles.
- Lista de pendientes abiertos: A‑14, Windows 11 Pro físico, firewall en red real, puertos y cuentas de Store Sys, HTTPS verificado del supervisor y cierre seguro de PostgreSQL.

### Added — Servidor: W2‑C4, Firewall de Windows
- `districom-ops firewall apply|verify|remove` e `install\firewall.ps1`: reglas propias en el grupo `DistriCom`.
  - HTTP y HTTPS hacia Caddy, y Escritorio remoto, solo desde `LAN_SUBNET` y Tailscale;
  - bloqueo de 5432, 8000 y 3000 hacia el programa exacto que escucha en cada uno.
- `apply` es idempotente y corrige reglas alteradas o sobrantes; `remove` quita todas las de DistriCom y nada más. Nunca bloquea 3389 ni toca reglas de Store Sys, del Escritorio remoto, de otros programas ni los perfiles.
- `verify` es estática (reglas y perfiles). `verify --services-running` revisa además los sockets: cada puerto interno con su listener, solo en `127.0.0.1` y abierto por el programa de su regla. Un listener ausente o de otro programa es FAIL.
- Job de CI «Windows firewall (W2-C4)», con C4‑1 a C4‑4; los once jobs existentes no cambian.
- `docs/WINDOWS_DEPLOYMENT.md`: C3 DONE a nivel de implementación y CI; se describe C4; la verificación segura del certificado de Caddy desde el supervisor queda como requisito de C5.

### Fixed — Servidor: carrera de arranque de C2
- `services start` volvía en cuanto Caddy respondía a la comprobación del administrador, a veces antes de que el supervisor registrara su `service_ready` de Caddy.
- Ahora espera la señal del supervisor de ese arranque:
  - `state\start-request.json` lleva un valor nuevo por arranque;
  - el Stack lo repite en `state\supervisor.json` con su fase (`starting`, `running`, `failed`, `stopping`, `stopped`);
  - un registro anterior no cuenta, y si el Stack ya estaba en marcha cuenta solo el del servicio vivo.
- Sin esperas fijas: falla si el Stack se detiene, informa `failed` o se cumple el tiempo máximo. La comprobación final de Caddy sigue verificando el certificado.
- Regresión que reproduce la carrera paso a paso (`tests/test_start_signal_units.py`).

### Added — F1.3b: pantalla Importaciones de Comercial
- **`/comercial/datos/importaciones`** (Datos › Importaciones, ya habilitado en el menú):
  - **Subir:** archivo de STORE SYS, tipo (o detección automática), día de la foto para los maestros y alcance para ventas (completo, o filtrado con sus filtros). Sin alcance declarado, se trata como filtrado.
  - **Historial:** fecha, archivo, reporte, usuario, estado, filas con datos (`rows_processed`, sin el encabezado; `rows_detected` no cambia) y resultado.
- **Detalle `/comercial/datos/importaciones/{id}`**, en lenguaje de negocio:
  - qué encontró DistriCom: período y días, alcance, filas por estado y el resumen de cada reporte (artículos o clientes que no están en el maestro, vendedores sin vincular, listas desconocidas, zonas nuevas, precios, tipos de comprobante);
  - qué requiere atención, con sus filas (número, estado, código y observaciones; nunca las celdas del archivo);
- **Privacidad de las filas (`GET /imports/{id}/rows`):** un `viewer` del módulo ya no recibe `raw` ni `normalized` (las claves no existen en su respuesta); `operator` y `admin` las siguen recibiendo para diagnosticar. Dos schemas, `ImportRowOut` e `ImportRowDetailOut`, como los clientes en F1.2. `ImportJobItem` suma `rows_processed`.
  - qué pasa si se confirma, incluido el reemplazo previsto de ventas;
  - confirmar o descartar, la decisión de un admin con motivo obligatorio cuando una venta queda bloqueada, y el resultado.
  - La confirmación muestra su avance, no se puede mandar dos veces y, si el servidor no responde, avisa que puede haberse cargado igual.
- **API** (`docs/IMPORTS.md §8`): `GET /imports/{id}/messages` (mensajes del análisis agrupados con su cantidad de filas), `GET /imports/{id}/rows?code=`, `GET /imports?module=`. El preview de ventas suma conteos de artículos desconocidos, clientes sin resolver, vendedores sin vincular y listas desconocidas. `apiFetch` acepta `FormData`.
- **Fix de rendimiento (plataforma):** confirmar el export real de ventas (7414 líneas) tardaba 206 s porque el resultado de cada fila se escribía con su propio `UPDATE`, cuadrático en las filas. Ahora es un `UPDATE` masivo por clave primaria y las ventas se insertan con un solo flush. Por la UI: subir y analizar 2,9 s, confirmar 4,7 s. No cambia ninguna regla de los importadores.
- **Tests:**
  - backend: `test_import_screen_api.py` (resumen sin valores de filas, roles por paso, doble confirmación, archivo de 7500 líneas, historial por módulo) y `test_import_rows_privacy.py` (filas sin `raw`/`normalized` para viewer, con ellas para operator y admin, filtros y paginación del viewer, logs y auditoría sin valores del archivo);
  - frontend: `tests/imports.test.tsx` (10 casos);
  - E2E: `e2e/imports.spec.ts` (maestro, ventas completas, filtrado bloqueado con decisión de admin, archivo repetido, archivo que no es un reporte, historial), con archivos sintéticos de `e2e/store_sys_files.py`.

### Added — Servidor: W2‑C3, cuentas de servicio y permisos NTFS (DONE en implementación y CI, PR #81)
- `deploy/windows/ops/` aplica las ACL definitivas al instalar los servicios:
  - la raíz no hereda de `C:\`;
  - cada cuenta virtual recibe solo lo que lee o escribe;
  - las releases, los runtimes y las definiciones de servicio son de solo lectura para todos los servicios;
  - los secretos los lee solo su servicio.
- `permissions apply|verify` e `install\acl.ps1`: las ACL se escriben y se verifican por SID, leyendo las listas efectivas. Aplicarlas es idempotente, quita los permisos sueltos y se niega si una junction sale de su release.
- `.next\cache` del frontend pasa a `state\frontend-cache` (junction).
- Cada servicio WinSW escribe sus logs en `logs\services\<servicio>\`.
- `integrity record|verify`: SHA‑256 de runtimes, envoltorios y release en `config\integrity.json`.
- Las cuentas de servicio pueden «atravesar» (leer atributos, sin listar ni heredar) las carpetas por encima de sus permisos y el Stack la carpeta de datos de PostgreSQL: sin eso Node.js no resolvía la ruta del frontend (EPERM en `releases\`) y el Stack no podía comprobar el volumen de la base.
- Job de CI «Windows permissions (W2-C3)», con C3‑1 a C3‑5 medidos bajo siete identidades; los diez jobs existentes no cambian.
- `docs/WINDOWS_DEPLOYMENT.md §8.5`:
  - C2 queda DONE a nivel de implementación y CI;
  - se describe C3;
  - se listan los riesgos que siguen abiertos.

### Added — Servidor: W2‑C2, servicios nativos de Windows (DONE en implementación y CI, PR #80)
- `deploy/windows/ops/` incorpora cinco servicios, cada uno con su cuenta virtual:
  - PostgreSQL 17, con `pg_ctl register`;
  - backend, frontend y Caddy, con WinSW 2.12;
  - `DistriComStack`, que verifica el disco de backup y arranca la cadena en orden por disponibilidad.
- PostgreSQL nunca es dependencia en el SCM ni lo reinicia el SCM. Así Windows no puede arrancarlo sin el disco.
- **Identidad del disco:** se verifican el id de la marca, el GUID del volumen y que sea un volumen distinto del de sistema y del de datos.
- Los runtimes están fijados por versión y checksum.
- WinSW reinicia los servicios de la app tres veces como máximo.
- La parada es en orden inverso. PostgreSQL se detiene cuando no quedan sesiones de la app.
- Puertos de Caddy configurables (`HTTP_PORT`, `HTTPS_PORT`; 80 y 443 por defecto), porque en el runner de GitHub el 80 está ocupado por `http.sys`.
- Job de CI «Windows services (W2-C2)» con C2‑1 a C2‑7; los nueve jobs existentes no cambian.
- `docs/WINDOWS_DEPLOYMENT.md §8.5`:
  - C1 queda DONE;
  - se describe C2;
  - se agrega el requisito de C9 de coordinar la comprobación y el desbloqueo sin condición de carrera.

### Added — Servidor: W2‑C1, base operativa en Windows (DONE, PR #79)
- **`deploy/windows/ops/`** (`districom_ops`): solo biblioteca estándar, más `districom_backup` para las escrituras durables. Incluye:
  - las carpetas de la instalación;
  - la configuración de operación (`config.example.env`, solo nombres), que rechaza bases fuera de `127.0.0.1`, contraseñas débiles o de ejemplo, el mismo rol para la app y la operación y una LAN pública, y nombra cada problema sin mostrar su valor;
  - logs JSON que enmascaran secretos, credenciales en URL y CUIT;
  - el registro de operaciones de solo agregado, con un único final por operación;
  - la ventana de mantenimiento con su operación dueña: el vencimiento genera una alerta, pero nunca la cierra ni habilita escrituras;
  - lectura estricta del registro de operaciones: las líneas estructuralmente inválidas o inconsistentes dejan incierta su operación (o el registro entero) sin tocar el archivo; la última línea cortada por un corte se tolera y el evento siguiente la sella con `torn_line_sealed` en vez de pegarse a ella;
  - `writes_resume_check` y `districom-ops resume-check`: verificación conjunta de ventana y registro, de solo lectura, que C9 deberá consultar antes de reactivar escrituras. Una ventana ausente con una operación incompleta o incierta no alcanza.
- Regla para C2 a C13: los logs operativos no incorporan datos personales de clientes, teléfonos, direcciones ni valores completos de consultas SQL.
- Job de CI «Windows ops (W2-C)», con ruff, formato, mypy estricto y los tests C1‑1 a C1‑3 en una tabla PASS/FAIL. Los demás jobs no cambian.
- `ROADMAP.md` y `docs/WINDOWS_DEPLOYMENT.md §8.5`: W2‑C en curso por subetapas; C1 en revisión.

### Changed — Servidor: cierre de W2‑B
- `ROADMAP.md` y `docs/WINDOWS_DEPLOYMENT.md`: W2‑B queda **DONE a nivel de compatibilidad y pruebas automatizadas** (PR #75, merge `b42efa0`, aprobada por Enzo el 2026-11-06), con B‑1 a B‑10 en PASS. Siguen PENDIENTES Windows 11 Pro real, servicios nativos, Defender, hardware y convivencia con Store Sys. ADR 016 sigue «Propuesto». W2‑C pasa a propuesta en subetapas, sin autorizar.

### Fixed — Servidor: A‑11 de W2‑A dependía de una ventana fija de 8 s
- `deploy/windows/backup/tests/integration/test_crash.py`: el corte abrupto ocurre recién cuando el repositorio **muestra** transacciones confirmadas ya archivadas y hay otras confirmadas en un segmento todavía abierto, sin depender de segundos fijos. Las aserciones de A‑11 no cambian; se agrega que exista al menos una confirmada sin archivar en el momento del corte. Nuevo test de regresión con un archivador 3 s más lento por segmento, que reproduce la falla del CI de `main` del 2026-11-06 (371 confirmadas y 0 archivadas).
- `tests/integration/support.py`: cuando una espera de archivado vence, el error incluye `pg_stat_archiver` y las líneas del log del servidor sobre archivado y errores, para distinguir un archivador lento de uno que falla.

### Changed — F1.3a: ventas cerradas contra el export real de varios días
- **`commercial.store_sys.sales_lines` cerrado** contra el export de octubre 2026 con `codigo` y `cod_cliente` (7414 líneas, 27 días; solo faltan los domingos). Contrato nuevo: `codigo, descripcion, cantidad, rubro, cod_cliente, cliente, vendedor, zona, fecha, lista_de_precios`.
- **Cliente por código exacto** (`cod_cliente` → mapping `customer/STORE_SYS/customer` del maestro). Se quitó la propuesta por nombre: ya no existen el mapping `customer_name` ni el issue `commercial.sale_line.customer_pending`. Un código sin mapping deja la línea pendiente con `commercial.customer.unresolved_code`. El nombre se guarda solo como fuente.
- **Migración `0037` (sin mergear) editada:** `sale_lines.source_customer_code` (NOT NULL) y `source_customer_name` nullable. El export de un día sin `cod_cliente` ya no se acepta (`missing_columns`).
- La estrategia de reemplazo por período y scope (§5.3) no cambió: el export real la validó (reimport → `duplicate`, reproceso → reemplazo total, subconjunto de días → reemplazo solo de esos días, domingos sin filas no bloquean, `FILTERED` bloquea).
- **ADR 017** (`STORE SYS sales resolve customers by customer code`): reemplaza ADR 014 §2.6 solo en la resolución del cliente de ventas y cierra el supuesto S4. Se registra como riesgo para F1.3b el tiempo de confirmación (≈35 s para 3132 líneas).

### Added — F1.3a (revisión 1): maestro de artículos e identidad semántica de imports
- **Identidad del import** (`docs/IMPORTS.md §5.1`): antes un archivo era `duplicate` con `sha256` + tipo; ahora cada tipo declara en `ImportTypeSpec.identity` qué declaraciones también participan. Clientes y artículos: `snapshot_date` (el mismo archivo como foto de otro día se procesa: filas `unchanged`, `last_seen_on` actualizado, sin historia falsa de zona ni vendedor). Ventas: `scope` (el mismo archivo con otro scope es un import nuevo y su reemplazo pasa por las reglas de §5.3, con decisión de admin). Comprobantes: sin declaraciones. Una foto sin fecha declarada es la del día hábil de la carga y se escribe en `metadata.declared` (`metadata.defaulted`); la identidad queda en `metadata.identity`. Sin migración.
- **`commercial.store_sys.products`** desbloqueado contra el export real `lista de articulos` (`codart`, `desart`, `precio`; BIFF7). Crea productos por código, el reimport solo toca `source_*`, sin rubro en el export (todos sin categoría y no elegibles, con issue), código repetido rechazado con `commercial.product.duplicate_code`, ausentes nunca desactivados (`missing_from_master`), columnas fuera del contrato a `source_extra`. El `precio` no dice su lista: se carga con historia solo en la lista del parámetro nuevo `commercial.store_sys_articles_price_list`; sin valor (default) no se carga y se abre `commercial.product.prices_not_loaded`. Un admin del módulo lo fija con motivo (`PUT /api/v1/commercial/price-lists/articles-master`, auditado; la lista tiene que existir).
- **`precio` del maestro = Lista 1** (Enzo, 2026-11-05, por análisis del export real de ventas de octubre con importes): `commercial seed-config` lo fija como parámetro auditado con su motivo, solo si nadie lo fijó antes.
- Tests nuevos: `test_import_products.py` (12) y `test_import_identity.py` (7); el flujo de punta a punta ahora importa el maestro por la API.

### Added — F1.3a: importadores STORE SYS (clientes, comprobantes, ventas)
- **Migración `0036`** (`commercial: …`): `customer_zone_assignments` y `customer_salesperson_assignments` con vigencia, exclusión de solapes por cliente (sobre las filas no anuladas), anulación por una segunda foto del mismo día, sin DELETE (triggers). El vendedor guarda etiqueta, clave normalizada y el mapping que la resuelve; `salesperson_id` NULL mientras no está vinculado o si es pseudo‑vendedor excluido.
- **Migración `0037`** (`commercial: …`): `documents` (clave natural `document_key` única, importes tal cual, sin clase ni signo guardados) y `sale_lines` (unidades, `source_*` junto a las FK nulas, `occurrence`, `ACTIVE`/`SUPERSEDED`), ambas sin DELETE. Los downgrades se niegan si hay filas.
- **Importadores** registrados en el `ModuleSpec` de Comercial y corridos por el pipeline genérico:
  - `commercial.store_sys.customers`: crea clientes por código (único creador), refresca sus datos, aplica la foto de zona y vendedor con historia (cierre el día anterior, anulación el mismo día, foto anterior rechazada), nunca desactiva a un ausente, nunca crea empleados ni escribe `employees.external_store_id`.
  - `commercial.store_sys.documents`: tipo, letra, punto de venta y número desde `nommov`; clase, signo y universo desde `document_types`; mismo contenido → `duplicate`; otro contenido → rechazo + issue, nunca se pisa; `codcli` por mapping exacto, sin vincular en vales y retiros.
  - `commercial.store_sys.sales_lines` (**sin cerrar** hasta la muestra de varios días): producto por código (no crea productos), cliente por nombre solo como propuesta (`pending` / `ambiguous`), vendedor y zona resueltos sin inventar, filas idénticas conservadas, reemplazo por **período y scope** con bloqueo y decisión de admin cuando no se puede probar.
  - `commercial.store_sys.products`: ver «revisión 1» arriba.
- **Plataforma de importación:** el operador declara al subir la fecha de la foto (`snapshot_date`) y el scope del export (`scope`, `scope_note`), guardados en `metadata.declared` y heredados por el reproceso. Un adaptador puede detener la confirmación (`ConfirmationBlockedError` → 409, el job sigue `pending`); un admin del módulo la responde con `decision` (`replace` / `additional`) y motivo, auditado `platform.import.decision_applied`. CLI: `--snapshot-date`, `--scope`, `--scope-note`, `--decision`, `--reason`. El detalle del job trae `can_decide`.
- **Fix:** `record_issue` usaba un parámetro en el `WHERE` del `ON CONFLICT`; cuando psycopg preparaba la sentencia (más de cinco issues en una conexión) dejaba de coincidir con el índice único parcial y la confirmación fallaba. Ahora es un literal. Lo encontró la corrida contra las muestras reales.
- **Códigos de calidad nuevos:** `commercial.customer.without_zone`, `without_salesperson`, `missing_from_master`, `unresolved_code`; `commercial.seller.unmapped`; `commercial.product.unknown`, `unmapped_category`; `commercial.sale_line.customer_pending`, `product_pending`; `commercial.document.changed`.
- Tests (≈45 nuevos): los tres importadores con archivos BIFF7 sintéticos de la misma estructura que los exports reales, los casos de Enzo (alta, reimport, cambios, CUIT vacío o repetido, zona y vendedor, MISA, Boca, ausente, tipos de comprobante, codcli 0, clave duplicada o modificada, resolución de clientes, listas 1–5, cantidades, filas idénticas, períodos iguales y parciales, FULL/FILTERED, bloqueo y decisión), flujo de punta a punta por la API, CLI y migraciones `0036`/`0037`. Validado localmente contra las tres muestras reales (no commiteadas).
- `docs/IMPORTS.md` §3.2–§3.5, §5.3, §7, §8, `DATA_MODEL.md` §5–§6, `ROADMAP.md`, `PLAN.md` y `CLAUDE.md §2` actualizados. F1.2 **DONE** (PR #71).

### Added — Servidor: W2‑B, compatibilidad de la aplicación en Windows (PR #75)
- Tres jobs de CI nuevos sobre `windows-latest` con PostgreSQL 17.6 (ICU `es-AR`, logs de O7, bases descartables): backend (B‑1 a B‑6 y B‑10), frontend (B‑7) y E2E (B‑8 y B‑9, con la entrega parcial de boca repetida 10 veces). Los cinco jobs anteriores no cambian.
- `.github/actions/windows-postgres` y `deploy/windows/compat/` (chequeos de orden de textos, zona horaria, arranque del backend y componentes reutilizables; smoke del frontend standalone).
- `tzdata` como dependencia explícita del backend: Windows no trae base de zonas horarias.
- `docs/WINDOWS_DEPLOYMENT.md §8.4`: resultados y lo que sigue PENDIENTE para el laboratorio y W2‑C.

### Fixed — compatibilidad con Windows (autorizado por Enzo, 2026-11-06)
- Plataforma: una conexión que el driver ve cerrada **sin SQLSTATE** y que SQLAlchemy invalidó (en Windows el FATAL de `idle_in_transaction_session_timeout` puede perderse con el socket) ya no es un 500: responde 503 `database_connection_lost`, que pide revisar el resultado antes de reintentar. 25P03 sigue siendo `database_timeout`; cualquier otro error sin SQLSTATE no cambia; sin reintentos; el log registra solo la clase del error.
- Rendiciones › Bocas: el diálogo «Entregar efectivo» completa la caja principal si las cajas llegan después de abrirlo, sin pisar la elección del operador. Sin caja principal activa no preselecciona ninguna (antes tomaba la primera caja) y la validación sigue pidiendo una.
- Tests del backend que asumían Linux: `SYSTEMROOT` en el chequeo de configuración, lectura en UTF‑8 y permisos de solo lectura.

### Changed — Servidor: cierre de W2‑A
- `ROADMAP.md` y `docs/WINDOWS_DEPLOYMENT.md`:
  - W2‑A queda completada **como prueba de concepto y CI** (PR #72, merge `f2a7555`);
  - las pruebas de laboratorio siguen PENDIENTES como condición previa a producción: Windows 11 Pro, PostgreSQL como servicio, Defender, discos reales, corte de energía y UPS, bucket real e inmutabilidad, y esquema real;
  - ADR 016 sigue «Propuesto».
- `docs/WINDOWS_DEPLOYMENT.md §8.3`, requisitos nuevos de Enzo para el desarrollo posterior:
  - la retención se valida restaurando completo cada backup conservado, incluidas las timelines;
  - los manifiestos y las copias externas deben ser consistentes mientras se archiva WAL;
  - criterios precisos de COMPLETE, INCOMPLETE y FAILED, con el último punto realmente recuperable.

### Added — Servidor: W2‑A, prueba de concepto de backups físicos en Windows
- **`deploy/windows/backup/`**: paquete aislado. Usa solo la biblioteca estándar de Python, sobre las herramientas de PostgreSQL 17 y `rclone`, porque pgBackRest no existe en Windows. Nada de la aplicación ni del despliegue Linux lo usa. Incluye:
  - `archive_command` y `restore_command`: escritura durable con reintentos ante archivos abiertos. No sobrescribe un archivo con contenido distinto, y no escribe sin la marca del repositorio;
  - backups base en formato plain, verificados con `pg_verifybackup`;
  - PITR en una instancia aparte por hora, por nombre, por LSN o hasta el final, con resultado COMPLETE, INCOMPLETE o FAILED;
  - detección de huecos que sigue los archivos `.history`;
  - copia externa con `rclone crypt`: `copy --immutable` y un manifiesto SHA‑256 que se verifica al traerla;
  - retención que conserva todo lo que necesita un backup conservado.
- **Tests:** 56 tests (A‑1 a A‑17) con datos ficticios contra un PostgreSQL real. En el job de Windows (PostgreSQL 17.6) pasan los 56 y A‑1 a A‑17 quedan en PASS. Un plugin de pytest escribe el reporte PASS/FAIL por criterio y lista lo PENDIENTE (Defender, disco físico, corte de energía, bucket real, servicio de Windows, Windows 11 Pro, esquema real).
- **CI:** job nuevo «Windows backup PoC (W2-A)» en `windows-latest`, con PostgreSQL 17.6 oficial y `rclone` con checksum verificado. Los 4 jobs existentes no cambian.
- **Docs:**
  - `WINDOWS_DEPLOYMENT.md §8.2` (resultados) y §6: requisitos obligatorios de W2‑C para el bloqueo de escrituras y la comprobación del WAL en el cierre de jornada;
  - `ROADMAP.md`: W1 DONE y W2‑A en revisión.

### Added — F1.2: maestros, configuración y núcleo de mappings
- **Migración `0034`** (`platform: …`): `customers` (CUIT opcional, validado con `cuit_is_valid` y **no único**; `display_name_key` solo para candidatos exactos) y `external_entity_mappings` (`UNIQUE (entity_type, source_system, namespace, external_id)`, estados `pending` / `ambiguous` / `confirmed` / `rejected` / `excluded`, métodos, candidatos y decisión). Sin DELETE (triggers); el downgrade se niega si hay filas.
- **Migración `0035`** (`commercial: …`): schema `commercial` con `zones`, `zone_visit_days` (historia sin solapes, anulación el mismo día), `zone_classification_rules`, `price_lists`, `product_categories`, `source_category_mappings`, `document_types`, `no_purchase_reason_categories`, `no_purchase_reason_mappings`, `product_families`, `products` (campos `source_*` separados de los canónicos) y `product_prices` (historia sin solapes). Zonas, días, tipos, productos y precios sin DELETE.
- **`app/platform/customers/` y `app/platform/mappings/`:** alta y refresco desde el maestro (para F1.3), candidatos por nombre **exacto** normalizado (nunca similitud), resolución de solo lectura y `observe` al confirmar (un mapping existente nunca cambia de estado ni entidad), decisiones `confirm` / `reject` / `exclude` / `reassign` con permisos y motivo, auditadas `platform.mapping.*` sin códigos ni etiquetas externas. `quality.resolve_open` cierra un issue cuando su condición desaparece.
- **`app/modules/commercial/config/` y `catalog/`:** una zona nueva toma la primera regla activa **una sola vez** (`RULE`) o queda `UNCLASSIFIED` con issue `commercial.zone.unconfigured`; la configuración manual (`MANUAL`) es la única que la cambia después, con motivo y cierre/apertura de días. Tipo de comprobante nuevo → `UNCLASSIFIED` fuera del universo con issue; clasificarlo es de admin. Producto: un reimport solo toca `source_*`; la categoría llega por mapping explícito de rubro (solo si no tiene) o por un admin; sin categoría nunca es elegible (CHECK); familias explícitas. Precio igual → nada; distinto → cierre + alta; fecha anterior a la historia → rechazo.
- **Seed `commercial seed-config`** (CLI, idempotente, nunca pisa una edición): reglas BOCA DE EXPENDIO (sin visita), BANDERA (jueves), LUVI/LUMIVI (lun, mié, vie), MAJU/MAJUSA (mar, jue, vie), **sin regla para MISA**; listas 1–5; los 9 tipos de comprobante confirmados; categorías y motivos de no compra de ejemplo de Enzo. Las categorías de producto **no** se siembran (falta confirmación).
- **API** bajo `/api/v1/commercial`: clientes, mappings, zonas, reglas, listas, categorías, mapping de rubros, tipos de comprobante, motivos, productos (con historia de precios) y familias. `viewer` lee, `operator` decide mappings abiertos, `admin` del módulo configura. Ningún endpoint crea clientes, mappings, productos ni precios.
- Tests (44 nuevos): clientes y CUIT, resolución y decisiones de mappings con su auditoría, reglas de zonas (LUVI, MAJU, Bandera, Boca, MISA), regla que no pisa configuración manual, historia de días, listas 1–5, tipos de comprobante, fuente vs canónico, elegibilidad, familias, historia de precios, constraints, permisos de la API, CLI y migraciones `0034`/`0035`.
- **Categorías de producto** (Enzo, 2026-11-04): el seed agrega GASEOSAS, VINOS, CERVEZAS, JUGOS, AGUAS, BEBIDAS_BLANCAS y MERCADERIA (`PRODUCT`, elegibles por defecto), sin mappings de rubro.
- **Privacidad de clientes:** la API devuelve CUIT, dirección y teléfono solo a `operator` y `admin` del módulo; un `viewer` recibe la respuesta sin esas claves (`CustomerOut` vs `CustomerContactOut`, una sola proyección en el router). Tests de viewer, operator, admin de módulo y admin de plataforma, y de ausencia de esos datos en logs y auditoría.
- `DATA_MODEL.md`, `docs/IMPORTS.md §6`, `ROADMAP.md`, `PLAN.md` y `CLAUDE.md §2` actualizados. F1.1b **DONE** (PR #69).
### Added — Servidor: W1, ADR 016 y plan de despliegue en Windows 11 Pro
- **`docs/ADR/016-windows-native-deployment.md`**, estado **Propuesto**: DistriCom nativo en Windows 11 Pro (sin Docker, WSL, Ubuntu ni VM), en el mismo equipo que Store Sys. Servicios con WinSW, Caddy como única puerta, firewall de Windows, backups con una capa propia sobre las herramientas de PostgreSQL 17 (pgBackRest no existe para Windows), cierre de jornada como único modo de apagado. Enumera las cinco garantías que no son equivalentes al diseño Linux (madurez de los backups, aislamiento, ECC, restauración solo en Windows, equipo compartido) y su mitigación. Pasa a «Aceptado» solo después de validar W2‑A, W2‑B y W2‑C.
- **`docs/WINDOWS_DEPLOYMENT.md`:** plan de servicios, carpetas y permisos, red, backups y PITR (incluye timelines, `.history` y la diferencia entre transacción confirmada y recuperable), operación diaria, actualización y etapas W1–W9, con qué se prueba en GitHub Actions, en un laboratorio Windows 11 Pro y en el servidor.
- `docs/SERVER_REQUIREMENTS.md`: sección del equipo Windows disponible y lo que falta verificar. `ROADMAP.md`: etapas W1, W2‑A, W2‑B y W2‑C.
- Ajustes de la revisión de Enzo (2026-11-04):
  - el cierre de jornada primero impide escrituras, espera las pendientes, detiene la app, verifica el WAL hasta un LSN en los dos repositorios y detiene la base sin carreras antes de apagar;
  - durabilidad local, RAID 1, `repo1` y `repo2` separados, sin afirmaciones absolutas de «sin pérdida»;
  - el ADR exige W2‑C implementada y validada;
  - el go‑live del servidor compartido exige los dos sistemas validados a la vez;
  - el límite de 20 dispositivos de Windows no se equipara a usuarios web.
- Solo documentación. El ADR 013, `docs/OPERATIONS.md`, `deploy/`, el CI y el código no cambian.

### Added — F1.1b: infraestructura de importación de plataforma
- **Migración `0033`** (`platform: …`): `import_files`, `import_jobs`, `import_rows` (staging) y `data_quality_issues`, con CHECKs de estado, formato, motivo de falla, duplicado y período, y el índice único parcial de issues abiertos por `(code, dedupe_key)`. El downgrade se niega si hay jobs o issues.
- **`app/platform/imports/`**: originales guardados bajo `UPLOAD_DIR` (nueva variable, default `../data/uploads`) con nombre UUID, SHA‑256, límite `UPLOAD_MAX_SIZE_MB` y permisos de solo lectura; **detección por firma** (OLE2 → XLS, ZIP con partes de workbook → XLSX, texto → CSV; `.xlsm`, HTML y SpreadsheetML rechazados); lectores **XLS BIFF2‑8** (`xlrd`, incluido el BIFF7 cp1252 de STORE SYS), **XLSX** (`openpyxl` solo lectura, sin fórmulas, con tope de descompresión) y **CSV** (UTF‑8/BOM/CP1252, separador `;` `,` tab); registro de tipos por módulo (`ModuleSpec.import_types`) con detección por encabezados; pipeline subir → detectar → analizar (transacción `READ ONLY`) → preview → confirmar bajo **lock consultivo por tipo** en **una transacción**, rollback total ante cualquier falla, **duplicado por `sha256` + tipo** (revisado otra vez bajo el lock), cancelación, reproceso (admin) y recuperación de jobs interrumpidos. El adapter debe devolver exactamente un resultado por fila escribible; si omite, repite o inventa alguna, la confirmación falla entera (`adapter_contract_violation`).
- **`app/platform/quality/`**: registro de códigos por módulo (`ModuleSpec.quality_codes`) y `record_issue` (inserta o suma ocurrencias); códigos `platform.import.duplicate_file`, `invalid_row`, `missing_columns`.
- **API** `/api/v1/imports` (tipos, subir, listar, detalle, filas, issues, confirmar, cancelar, reprocesar) con permisos del módulo dueño de cada tipo; **CLI** `imports analyze|confirm|reprocess|recover`.
- Contrato de import‑linter nuevo: solo los lectores importan `xlrd`, `openpyxl` y `csv`. Dependencias: `xlrd`, `openpyxl`, `defusedxml`, `python-multipart`; de desarrollo `xlwt` y `types-openpyxl`.
- Tests con un adaptador **sintético** (`tests/imports/`) y fixtures generados en el test (BIFF7 cp1252 escrito a mano, BIFF8, XLSX, CSV): lectores, extensión engañosa, archivos dañados, topes, idempotencia, rollback, lock concurrente, recuperación, permisos y ausencia de valores de filas en logs, auditoría e issues. Sin adaptadores reales ni datos comerciales.
- `docs/IMPORTS.md` (motivos de falla, API, CLI, espera del lock, reproceso desde el archivo), `DATA_MODEL.md §7`, `docs/SECURITY.md`, `ROADMAP.md`, `PLAN.md` y `CLAUDE.md §2` actualizados. F1.1a **DONE** (PR #56).

### Added — Servidor: lista «Antes del go‑live de la app» (handoff O10)
- **`docs/OPERATIONS.md §2.1`:** once ítems obligatorios, cada uno con cómo se verifica y qué evidencia queda. No se pone en producción con un ítem en FAIL o sin evidencia. Paso 11 nuevo en la instalación.
- **Adaptado del bloque de R9‑5‑6:**
  - los comandos HTTPS usan `--resolve`, como el smoke, porque `caddy_curl` no es un comando;
  - el conteo de `csp_violation` se hace desde la hora del recorrido;
  - las áreas protegidas se asignan solo a la lista de Enzo;
  - el restore exige también el simulacro desde `repo2` (pérdida total);
  - el ítem 10 exige O6 y O7 implementados y verificados en el equipo real; un pendiente anotado no cuenta como PASS;
  - el benchmark corre sobre el dataset ficticio de `perf.generate` en un PostgreSQL descartable de la imagen de producción, nunca sobre la base de producción ni una copia suya.
- Sin cambios de código.

### Changed — Servidor: readiness en smoke y monitor, logs de PostgreSQL sin datos personales
- **Smoke y monitor usan `/api/v1/health/ready`** (R9‑5‑4, handoff O6):
  - el smoke falla si la base no está en la migración del código;
  - el monitor separa «APP DOWN», «DATABASE DOWN» y «MIGRATION MISMATCH» (atrasada o desconocida);
  - cada chequeo HTTPS tiene un timeout explícito (`HEALTH_TIMEOUT_SECONDS`, 10 s);
  - el healthcheck de Docker del backend sigue en `/api/v1/health`, y `connect_timeout` del backend no cambia.
- **Ventana de mantenimiento:** `update` y `rollback` la abren al detener la app y la cierran al terminar. El monitor informa «MAINTENANCE» en lugar de alertar, y vuelve a fallar si pasa `MAINTENANCE_MAX_MINUTES` (60).
- **PostgreSQL sin datos personales en su log** (handoff O7 de R9‑5‑3):
  - `log_error_verbosity=terse` y `log_min_error_statement=panic`;
  - además, explícitos: sin sentencias, duraciones ni parámetros.
- **`deploy/bin/db-log-detail`:** más detalle durante un incidente, con plazo máximo (`DB_LOG_DETAIL_MAX_MINUTES`, 120), motivo obligatorio y registro. Al vencer, el monitor restablece solo el nivel seguro, y da FAIL si el nivel se sube a mano.
- **`deploy/tests/run-s1.sh`:**
  - T18 (readiness, timeouts, mantenimiento) y T19 (logs sin datos personales, con un control que muestra la fuga con la configuración anterior, y el procedimiento de incidentes);
  - el generador de datos de prueba corre como `development`: desde R9‑5‑4 la validación de producción no lo dejaba arrancar con el `.env` del stack de prueba.
- Docs: OPERATIONS §3.1, §3.2, §6 y §8; SECURITY.

### Changed — Fuentes locales: el build no depende de Google Fonts
- **Inter y Manrope se sirven desde el repositorio** con `next/font/local` (`frontend/src/app/fonts/`), en lugar de `next/font/google`. El build de Next descargaba las fuentes de Google en cada compilación, y el 31/10 el CI falló tres veces porque el runner no las consiguió; un build sin Internet (el servidor propio) fallaba igual.
- **Misma identidad visual:** son los archivos que servía Google Fonts, generados desde las fuentes oficiales de google/fonts (Inter 4.001 con el tamaño óptico fijo en 14 y el peso variable; Manrope 4.505 SemiBold). Comparados glifo por glifo con lo que servía Google: contornos y anchos idénticos en 400, 500 y 600. Capturas antes/después del login y de una muestra de todos los pesos y tamaños: 0 píxeles distintos. Mismas variables (`--font-inter`, `--font-manrope`), tokens y pesos.
- Licencias SIL OFL 1.1 junto a los archivos; origen, hashes y cómo regenerarlos en `frontend/src/app/fonts/README.md`. Test `frontend/tests/fonts.test.ts`: ningún archivo vuelve a cargar fuentes de Google.

### Changed — R9‑5 DONE (aplicación)
- R9‑5‑6 **DONE** (PR #66, 2026-11-02) y, con ella, **R9‑5 y R9 DONE desde la aplicación**: lista para el piloto (S3).
- El go‑live de producción sigue **BLOCKED** hasta: S3 en el equipo real (dominio, Tailscale, bucket externo, alertas, LAN y acceso remoto, simulacro de pérdida total y benchmark con la imagen completa `deploy/postgres` y pgBackRest activo), el PR #65 de S1, el checklist O10 verificado en el equipo real (handoff enviado a S1) y la asignación de las áreas protegidas Empleados y Store Sys, que define Enzo.

### Docs — Fase 1 de Inteligencia Comercial: diseño de importación y maestros (F1.1a)
- **F1.0 aprobado por Enzo el 2026-10-30** con las decisiones D‑A…D‑K y los ajustes 1–3. Sin código ni migraciones en este cambio.
- **ADR 014** (nuevo): framework de importación en plataforma (archivo original, jobs con estados `pending`…`duplicate`/`cancelled`, lectores CSV/XLSX/**XLS BIFF**, staging, mappings, calidad); análisis en dos pasos; vínculos externos solo en `external_entity_mappings`; AXUM y STORE SYS como espacios de IDs independientes; vendedor de STORE SYS por mapping (Comercial no escribe `employees.external_store_id`); zonas con días configurables en lugar de rutas de AXUM; RETIRO fuera del universo comercial por configuración; productos con campos fuente y canónicos, `analytics_eligible`, familias explícitas y listas de precio con semántica; idempotencia de ventas por período **y scope**; no‑compras sin UNIQUE; visitas, programación y pedidos fuera de Fase 1. Reemplaza las plantillas de columnas de ADR 003 y la definición de rutas de ADR 006.
- **`docs/IMPORTS.md`** (nuevo): qué fuente alimenta qué entidad, perfil de formato de las muestras reales de STORE SYS (clientes, ventas y comprobantes: XLS BIFF7, cp1252), reglas por reporte, exclusiones, idempotencia, mappings, errores, calidad, reproceso, permisos y seguridad.
- **`DATA_MODEL.md` v0.4:** tablas de Fase 1 rediseñadas (§0, §1, §2, §4–§7, §10–§12); `localities`, `customer_types`, `brands`, `sales_channels`, `visits`, `scheduled_visits`, `orders` pasan a futuras.
- **`ARCHITECTURE.md` §6** (pipeline), estructura de paquetes y ADRs; **`ROADMAP.md`** con Fase 1 IN_PROGRESS y subfases F1.0–F1.8; **`PLAN.md`** con riesgos y decisiones actualizados con las muestras; **`docs/DATA_INTAKE.md`** con el estado de las muestras; **`docs/SECURITY.md`** con los controles de subida diseñados.
- Deuda declarada: `METRICS.md` no cambia en Fase 1, pero `visit.conversion_order` y el denominador de `visit.conversion_invoiced` suponen visitas que hoy no tienen fuente.

### Changed — R9‑5‑6: CSP en enforce y aceptación sobre PostgreSQL 17
- **La CSP pasa a enforce:** todas las páginas envían `Content-Security-Policy` (ya no `-Report-Only`) con la misma política de R9‑5‑5, `'unsafe-inline'` en scripts y estilos y sin `'unsafe-eval'` fuera de `next dev`. El navegador bloquea lo que la política no permite y lo reporta a `/api/v1/csp-report`. Antes del cambio, la suite E2E completa corrió en Report‑Only sin una sola violación.
- **Guardia de CSP en todo el E2E** (`frontend/e2e/fixtures.ts`): cada test falla si el navegador registra una violación en cualquier página de su contexto, incluidos los contextos que el test abre (una segunda persona que ingresa), aunque la funcionalidad haya andado. Todos los specs toman `test` de `./fixtures` salvo `csp.spec.ts`, que provoca violaciones a propósito; `frontend/tests/e2e-csp-guard.test.ts` lo verifica.
- `csp.spec.ts`: la política llega en enforce y sin header Report‑Only; una imagen y un script de otro origen son rechazados por el navegador por la CSP (el pedido no sale) y el reporte llega con disposición `enforce`.
- **Aceptación sobre PostgreSQL 17.11** (la versión de producción, con los parámetros de WAL de `docker-compose.prod.yml`): suite backend completa verde; `perf/bench.py` y `perf/guards.py` sobre los datasets realista y stress dentro de los criterios de R9‑4 (lecturas y Cierre del día p95 < 300 ms, Store Sys 200 p95 < 5 s). Sin cambios de código del backend.
- Bloque «Antes del go‑live de la app» entregado a S1 como handoff (`docs/OPERATIONS.md` es de S1).
- R9‑5‑5 **DONE** (PR #63, 2026-11-01).

### Added — R9‑5‑5: CSP en Report‑Only y receptor de reportes
- **Todas las páginas envían `Content-Security-Policy-Report-Only`** con la política de la propuesta R9‑5 (`default-src 'self'`; scripts y estilos `'self' 'unsafe-inline'`; imágenes `'self' data:`; fuentes y conexiones `'self'`; `frame-ancestors`, `object-src` `'none'`; `base-uri` y `form-action` `'self'`) y `report-uri /api/v1/csp-report`. El navegador no bloquea nada todavía: informa lo que bloquearía. `'unsafe-eval'` solo en `next dev`. Enforce en R9‑5‑6.
- **`POST /api/v1/csp-report`:** sin sesión ni header CSRF (única excepción, por ruta exacta), cuerpo máximo 16 KiB (413 si lo supera), 204 ante cualquier cuerpo, sin guardar nada. Loguea solo la directiva, una categoría de lo bloqueado (`inline`, `eval`, `data`, `same-origin`, `external`…, nunca la URL), la disposición y el formato; como mucho 60 líneas por minuto por proceso. Acepta el formato `report-uri` y el de la Reporting API.
- **Zod sin la sonda `new Function`:** los esquemas importan `z` de `@/lib/zod`, que activa `jitless`. Sin esto, cada página violaba `script-src` (`eval`), lo que habría impedido pasar a enforce.
- R9‑5‑4 **DONE** (PR #61, 2026-11-01).

### Changed — S2 DONE
- S2 integrada en `main` (PR #59 `d814b8d`, PR #60 `c902f64`); ADR 015 aceptado. S3 sigue pendiente en el hardware real.

### Added — R9‑5‑4: health live/ready y validación de producción
- **`GET /api/v1/health/live`:** el proceso responde; no consulta la base ni nada externo, así sigue en 200 con PostgreSQL caído.
- **`GET /api/v1/health/ready`:** PostgreSQL responde y su migración (`alembic_version`) es exactamente el head del código que corre, leído de los scripts de Alembic (nunca un número escrito a mano). Base caída, migración atrasada (`behind`) o desconocida/adelantada (`unknown`) es 503 con `status: not_ready`.
- **`GET /api/v1/health` sin cambios** (proceso + base): lo siguen usando los healthchecks de Docker, el smoke y el monitor de S1. Pasar a `/ready` es un handoff a S1.
- **Con `APP_ENV=production` la app no arranca** con una configuración insegura: `COOKIE_SECURE` distinto de true, `CORS_ORIGINS` no vacío, `ARGON2_PROFILE` distinto de standard, `LOG_LEVEL` DEBUG, o `SECRET_KEY` y la contraseña de la base (`POSTGRES_PASSWORD`, en `DATABASE_URL`) vacías, de ejemplo, placeholders o no aleatorias (la contraseña, además, con al menos 16 caracteres). Lista todos los problemas juntos, por variable, sin imprimir valores. Development y test no cambian.
- **Los errores de configuración ya no muestran el valor rechazado** (`hide_input_in_errors`): antes un `SECRET_KEY` corto o el `ARGON2_PROFILE` mal puesto imprimían el valor, y el segundo toda la configuración, `DATABASE_URL` incluida.
- R9‑5‑3 **DONE** (PR #58, 2026-10-31).

### Added — S2‑2: administración de usuarios (ADR 015)
- **Pantalla «Usuarios»** (`/usuarios`, solo administradores de plataforma) y ficha de cada usuario: alta con contraseña temporal (se muestra una vez), edición de nombre, email y rol de plataforma, activación y desactivación, reseteo de contraseña, rol por módulo, permisos de áreas protegidas, sesiones abiertas con IP y red (cerrar una o todas) y actividad de la cuenta.
- **API** `/api/v1/users` (`require_role("admin")`, cerrada también para un admin con contraseña temporal): `GET` (filtros y búsqueda), `POST`, `GET/PATCH /{id}`, `/{id}/activate`, `/{id}/deactivate`, `/{id}/reset-password`, `PUT /{id}/access`, `/{id}/sessions/{sid}/revoke`, `/{id}/sessions/revoke-all`, `GET /access-catalog`. Los cuerpos rechazan campos extra (`extra="forbid"`): no se puede colar `active`, `password`, `must_change_password` ni roles inexistentes.
- **Protecciones:** nadie cambia su propio rol de plataforma, su estado ni resetea su contraseña desde el panel (409 `own_account`); siempre queda al menos un administrador de plataforma activo, también con dos administradores degradándose a la vez (bloqueo de las filas de administradores; 409 `last_admin`); un área protegida exige un rol en su módulo (409 `area_requires_module`) y quitar el módulo quita sus áreas; el acceso a un módulo nunca da sus áreas; un administrador de plataforma no lleva filas de módulo (ya es admin en todos) pero sí áreas explícitas. Ningún usuario se borra: se desactiva.
- **Sesiones:** desactivar o resetear cierra todas las sesiones del usuario (`user_deactivated`, `password_reset`); el administrador también puede cerrarlas (`revoked_by_admin`). Cambiar roles no cierra sesiones: los permisos se leen en cada request.
- **Auditoría:** `platform.user.created`, `platform.user.updated` (solo qué campos cambiaron; el rol con antes y después), `platform.user.activated`, `platform.user.deactivated`, `platform.user.sessions_revoked`, más los existentes `platform.module_role.granted/revoked` y `platform.password.reset`. Sin emails, nombres ni contraseñas en el payload.
- Sin migraciones nuevas: usa las columnas de `0032` (S2‑1).

### Added — S2‑1: contraseñas, sesiones y verificación de `Origin` (ADR 015)
- **Cambio de contraseña propio** (`POST /auth/password`, pantalla «Mi cuenta» en `/cuenta`): pide la actual, valida mínimo 12 / máximo 256, no solo espacios ni el propio email, distinta de la actual; los fallos cuentan como intentos de login. Cierra todas las otras sesiones del usuario.
- **Contraseña temporal con cambio obligatorio:** `users.must_change_password` y `temporary_password_expires_at` (vence a las `TEMPORARY_PASSWORD_HOURS`, 72). Hasta reemplazarla, la API responde `403 password_change_required` a todo salvo `/auth/me`, `/auth/password` y `/auth/logout` (bloqueo central en `current_user`) y la app muestra solo «Elegí tu contraseña». CLI `reset-password --email ...`: genera una temporal, la muestra una vez, guarda solo el hash y cierra todas las sesiones del usuario.
- **Sesiones propias:** `GET /auth/sessions`, `POST /auth/sessions/{id}/revoke`, `POST /auth/sessions/revoke-others`; «Mi cuenta» las lista con dispositivo, IP, red, inicio y última actividad. Las sesiones de otro usuario no existen para estos endpoints (404).
- **IP real y origen, solo auditoría:** `user_sessions.access_origin` (`lan`, `tailscale`, `local`, `other`) y los eventos `LOGIN` y `platform.login.failed` (nuevo: motivo, IP y origen, sin el email tipeado) los registran. Nunca autorizan.
- **Verificación de `Origin`** en todo método mutante de `/api` (`403 origin_not_allowed`), además de `X-Requested-With`. Variable nueva `TRUSTED_ORIGINS` (vacía en producción; en desarrollo, sin definir, `http://localhost:3000`; el E2E la define para su puerto).
- Auditoría: `platform.password.changed`, `platform.password.reset`, `platform.session.revoked`, `platform.sessions.revoked`; las sesiones cerradas guardan `revoked_reason` y `revoked_by`.
- Migración `0032` (plataforma): columnas nuevas en `users` y `user_sessions`, sin tocar datos; los usuarios y sesiones existentes siguen igual.
- Docs: ADR 015, SECURITY, ARCHITECTURE §8, OPERATIONS, README; ROADMAP: **S1 DONE** (PR #54, `5d1d3f5`), S2 en curso, S3 pendiente en el hardware real.

### Changed — R9‑5‑3: logs sin datos personales y access log
- **Las excepciones se loguean sin su mensaje:** clase, cadena de clases y frames. El mensaje de un error de base traía el `DETAIL` de PostgreSQL («Failing row contains (…)») y los parámetros de la sentencia: CUIT, nombres, teléfonos, emails. Un error de base suma `sqlstate`, `constraint`, `schema`, `table`, `column` y `db_error_class`; los rechazos 409 de Rendiciones también los registran.
- **uvicorn** («Exception in ASGI application») escribe por el mismo formatter JSON: ya no hay una copia en texto plano del error.
- **Access log:** suma `user_id` (nunca el email) y `queries` (sentencias del request).
- Auditoría con el dataset realista (`backend/perf/log_audit.py`): 0 de 68 nombres, teléfonos, CUIT y emails en 544 líneas; con el formatter anterior, 4.
- Handoff a S1 (sin tocar `deploy/`): `log_error_verbosity=terse` y `log_min_error_statement=panic` en la base de producción.
- **R9‑5‑2 DONE** (aprobada por Enzo el 2026-10-30, PR #57).

### Changed — R9‑5‑2: límites de request, timeouts de PostgreSQL y no‑store
- **Cuerpo máximo de 1 MiB en bytes reales** (`REQUEST_MAX_BODY_BYTES`): 413 `request_too_large` en el formato estándar. Con `Content-Length` mayor, sin leer el cuerpo; sin él (chunked) o si el encabezado subestima, se cuenta lo recibido y se corta en el primer bloque que pasa el límite. Los archivos (`multipart/form-data`) usan `UPLOAD_MAX_SIZE_MB`. El lote Store Sys más grande posible (200 registros con todos los campos al máximo) pesa 89 KB.
- **Timeouts solo en las conexiones del backend** (opciones de conexión del engine; sin `ALTER ROLE`, sin migración): `statement_timeout` 30 s, `lock_timeout` 10 s, `idle_in_transaction_session_timeout` 60 s (`DB_*_TIMEOUT_MS`). Excederlos responde 503 `database_timeout` o `database_busy`; los commits que traducían cualquier error de base a un 409 de reglas ahora dejan pasar los timeouts, y en Store Sys el registro afectado vuelve con `database_timeout`. `migrate`, backups, restores y dumps no cambian.
- **`Cache-Control: no-store` en todas las respuestas del backend**, de forma centralizada.
- **R9‑5‑1 DONE** (aprobada por Enzo el 2026-10-30, PR #55).

### Added — S1: infraestructura del servidor propio (ADR 013)
- **Sin despliegue productivo ni cambios de código de la app**: `docker-compose.yml`, Dockerfiles, workflows, reglas de negocio y migraciones intactos. Todo lo nuevo está en `deploy/` y en docs.
- `deploy/docker-compose.prod.yml`:
  - **Caddy** es la única puerta: HTTPS, un nombre para la LAN y para Tailscale, `/api/*` directo al backend, `/api/docs` no servido, otros `Host` sin respuesta, HSTS.
  - Backend, frontend y base sin puertos publicados.
  - El backend confía en `X-Forwarded-For` solo desde Caddy, así que las sesiones registran la IP real.
  - El backend no migra al arrancar.
  - Volumen `uploads` para las importaciones de Comercial.
- **PostgreSQL 17 + pgBackRest** (`deploy/postgres`): WAL continuo (`archive_timeout` 60 s) a un disco de backup y a un bucket S3 compatible fuera del local, cifrados. Completo semanal y diferencial diario. **files-sync** copia archivos y dumps cada 5 min, cifrados con rclone crypt.
- Scripts en `deploy/bin`:
  - `init-env`, `up`, `migrate`, `backup`, `dump`, `files-sync`, `smoke` y `monitor` (HTTPS, discos, RAID, WAL, backups, certificado, Tailscale; alerta configurable);
  - `restore-drill` (restauración descartable comparada con producción por huella de la base, desde el disco o **solo desde fuera del local**, y PITR);
  - `update` (backup etiquetado → migración → smoke) y `rollback [--restore-db]`.
- Host: `deploy/host/install.sh` (Ubuntu 24.04, Docker, Tailscale, ufw, timers) y `firewall.sh` (cadena `DOCKER-USER`: 80/443 solo desde la LAN y Tailscale). Timers de systemd. Política de Tailscale versionada con mínimo privilegio y sin Funnel. Split DNS opcional (CoreDNS).
- Pruebas: `deploy/tests/run-s1.sh` sobre un stack descartable con datos ficticios.
- Docs: ADR 013, `docs/OPERATIONS.md`, `docs/SERVER_REQUIREMENTS.md`, ARCHITECTURE §10, SECURITY, README y el carril «Servidor» del ROADMAP.
- **Revisión de Enzo (2026-10-29), antes del merge:**
  - **Disco de backup:** `deploy/bin/backup-disk-init` lo marca una vez; `up`, `backup`, `dump`, `files-sync`, `update`, `rollback --restore-db` y el simulacro desde `repo1` se niegan sin un disco montado y marcado, y el monitor falla. `install.sh` se detiene sin el disco. Las pruebas usan un tmpfs montado (o `BACKUP_REQUIRE_MOUNTPOINT=0`).
  - **Red:** `LAN_SUBNET` solo privada, `LAN_INTERFACE` opcional, reglas solo para puertos publicados (nada directo a un contenedor), cadena IPv6, firewall aplicado antes de Docker, `CADDY_BIND_IP` solo IPv4, `ufw` con IPv6.
  - **Restauraciones:** `verify.sql` hashea cada fila de cada tabla de todos los schemas más la estructura; el simulacro compara en un punto de restauración con nombre, corre `pg_amcheck` y devuelve INCOMPLETE si no llega.
  - **Reversión:** `rollback --restore-db` informa qué se perdería, exige la etiqueta del backup y guarda lo descartado en un backup *pre-rollback*.
  - **Disco de backup al arrancar (decisión final de Enzo, 2026-10-30):** el punto de entrada de la imagen de la base (`deploy/postgres/districom-entrypoint.sh`) no inicia PostgreSQL sin la marca del disco, en cualquier arranque, incluido el reinicio automático de Docker o del servidor. Con el disco perdido mientras la base funciona, la base sigue y el monitor encabeza una alerta crítica de «protección de backups degradada» con el estado de cada repositorio y del RPO.
  - **Cola de WAL:** el WAL descartado por `archive-push-queue-max` se detecta (monitor y smoke en FAIL) hasta un backup completo nuevo; `deploy/bin/wal-gap`.

### Changed — R9‑5‑1: sesiones y límite de login
- **`last_seen_at` como mucho una vez por minuto por sesión** (`SESSION_TOUCH_SECONDS`, 60, máximo 60). Cada request valida revocación, usuario activo, expiración absoluta e inactividad con el valor guardado; solo si todo pasa y ya pasaron 60 s, un `UPDATE` condicional (`last_seen_at <= now − 60 s`, sesión no revocada, no vencida, no inactiva y usuario activo) lo actualiza y hace commit. Si no encuentra la fila, una relectura de solo lectura con el mismo `now` decide: otro request la tocó primero (sigue autenticado) o la sesión dejó de ser válida en el medio (este mismo request da 401). Con requests simultáneos uno solo escribe; los demás no hacen commit. La relectura solo ocurre en esa carrera, nunca dentro de la ventana. Medido: de 1 commit y 1 `UPDATE` por request a 0 dentro de la ventana (`/auth/me` 3 → 2 queries, Cajas 5 → 4). Duración máxima, inactividad, logout, revocación, cookies, CSRF y permisos sin cambios; la inactividad puede vencer hasta 60 s antes, nunca después.
- **Límite de login:** las claves IP+email cuyas fallas salieron de la ventana se descartan (y preguntar por una clave ya no la guarda), así la memoria no crece sin límite. Mismos `LOGIN_MAX_ATTEMPTS`, `LOGIN_WINDOW_SECONDS` y clave IP+email.
- `docs/SECURITY.md`: `SECRET_KEY` hoy no es una protección activa (no firma sesiones, cookies ni `preview_token`).
- **R9‑4 DONE** (aprobada por Enzo el 2026-10-29).

### Changed — CI más rápido (CI‑1, CI‑2, CI‑3, aprobados por Enzo el 2026-10-29)
- **CI‑1:** E2E y el smoke de Docker Compose dependen solo del job Frontend y corren en paralelo con el Backend. Todos los jobs siguen siendo requeridos y con el mismo nombre.
- **CI‑2:** la limpieza entre tests es un `TRUNCATE` sin `CASCADE` de una lista exacta (suma cuentas, bocas, responsables, bancos, empleados, sus funciones y combustible de cierre, que antes vaciaba el `CASCADE`). Dos tests mantienen la lista completa y prueban que el reset repone las semillas.
- **CI‑3:** `ARGON2_PROFILE=test` (solo con `APP_ENV=test`, fijado en `tests/conftest.py`) hashea con Argon2id de costo mínimo; dev y producción conservan los parámetros RFC 9106. Mismo formato de hash y misma verificación.
- **Medido en local, misma máquina y corridas seguidas:** suite backend 1.164 s → 834–841 s (−28 %); setup 272 → 181 s, test 421 → 281 s, teardown 468 → 368 s. El teardown solo: 329 → 282 ms por test.

### Changed — R9‑4: migración `0031`, guardas del ledger más rápidas
- **Aprobada por Enzo el 2026-10-29; PR #52 mergeado `68297c7`, `0031` congelada.** Mismas reglas, sin tocar datos; `downgrade` borra el índice y restaura exactamente las funciones de `0013` y `0024`.
- `assert_outlet_advances`: compara el cierre vigente con `=` en lugar de `IS NOT DISTINCT FROM`, así usa el índice de `settlement_closing_remittances` (`close_operation_id` es `NOT NULL` y una rendición `CLOSED` siempre tiene cierre vigente: mismo resultado).
- `check_account_not_negative`: para un débito de los últimos 31 días, saldo al cierre de su día = total − lo posterior, y cada día posterior suma lo suyo; un débito más viejo conserva la pasada única de `0013` (medido: empatan alrededor de 31 días hacia atrás). Mismo saldo mínimo, misma fecha y mismo mensaje.
- Índice `ix_ledger_entries_account_id_include_amount`: el total de una cuenta es un index‑only scan.
- **Medido antes/después sobre el mismo dataset stress** (`perf/guards.py`, p95): entrega a cuenta de boca 1.340 → 129 ms, cierre de boca 953 → 171 ms, pago en efectivo hoy 203 → 129 ms, a 90 días 291 → 266 ms, `account_balance` 25,5 → 13,0 ms. Lecturas sin cambios.
- **R9‑4 sin schema aprobada** (PR #51 mergeado `efc5d06`).

### Changed — R9‑4: performance con evidencia (sin migración)
- **Medición reproducible** (`backend/perf/`, `docs/PERFORMANCE.md`): generador de un año de Rendiciones por la API de la app en una base separada (realista: 24,6k operaciones y 84k asientos; stress: 96k y 332k) y benchmark HTTP local con mediana, p95, máximo, queries por request y `EXPLAIN (ANALYZE, BUFFERS)`. Nunca corre en CI.
- **Saldos sin recorrer el libro entero:** quince pantallas sumaban todos los saldos solo para mostrar el nombre de una cuenta; ahora leen las cuentas (`ledger.accounts()`). El saldo de una cuenta suma solo esa cuenta; el saldo a una fecha del último mes es el total menos lo fechado después (mismo número). El control de fondos de un débito lee solo los días posteriores a su fecha. El Cierre del día calcula la apertura como el cierre menos lo que movió el día.
- **N+1:** cheques y pendientes en vigor de una página, y pagos de cada liquidación (lista y resumen de pago), en una consulta por página.
- **Resultado en stress (p95):** Cierre del día 297 → 179 ms, movimientos de la caja con más historia 165 → 58 ms, ficha de boca 229 → 92 ms, resumen de pago del empleado 156 → 52 ms, pago en efectivo 423 → 231 ms. Montos, orden, filtros, paginación y privacidad sin cambios; un test nuevo compara el saldo de cada día y el saldo mínimo con una suma simple de asientos.

### Changed — R9‑3 DONE
- **R9‑3 DONE** (aprobada por Enzo el 2026-10-28 con sus 8 desvíos). PR #49 mergeado `e680ff7` con CI 4/4; sin código productivo ni migración. R9‑4 (performance) en curso.

### Added — R9‑3: E2E de Rendiciones de punta a punta
- Un spec E2E (`rendiciones-end-to-end.spec.ts`, escritorio y móvil) recorre R1 a R9‑2 como un solo sistema en siete fechas de negocio: saldos iniciales, reparto con Store Sys, cheque, combustible, pendiente y faltante; boca con entregas a cuenta; cobro del pendiente; depósito y acreditación del mismo cheque; pago a tercero; liquidación y pago al empleado; y la corrección de la boca con una revisión de Store Sys en espera. Verifica el ledger, Cajas y el «Cierre del día» de cada fecha, la privacidad sin el área de Empleados y la trazabilidad de punta a punta. Sin código productivo nuevo ni migración.

### Changed — R9‑2 DONE
- **R9‑2 DONE** (aprobada por Enzo el 2026-10-28 con un ajuste previo al merge: una caja o banco creado después del día no aparece en ese cierre; `created_at` decide solo la existencia de la cuenta, en el calendario de negocio). PR #47 mergeado `a8c79b9` con la suite backend completa en verde (1606 passed) y CI 4/4; sin migración. ADR 012 aceptado. R9‑3 en curso.

### Added — Rendiciones: cierre del día de cajas y bancos (R9‑2)
- **«Cierre del día»** (Rendiciones › Tesorería, `/rendiciones/cierre-del-dia`, ADR 012): por caja y banco, saldo inicial contable, ingresos y egresos del día agrupados por operación, movimiento neto y saldo final contable de una **fecha de negocio** (nunca la fecha de carga). Vista calculada: no se firma, no se congela y no guarda nada; se recalcula en cada lectura (`GET /api/v1/settlements/daily-close?on=`). Sin migración.
- **Reconciliación:** el saldo final se suma aparte del ledger y se compara con inicial + neto; si no coincide se muestra «Error de invariante del ledger», nunca una diferencia de arqueo. «Arqueo físico: No registrado» aclara que no hay arqueo, extracto ni conciliación bancaria.
- **Agrupación:** cierres de reparto y de boca por separado, entregas a cuenta de boca, cobro de pendientes, cheques acreditados y rechazados, pagos a terceros, gastos directos, adelantos, préstamos, pagos de liquidaciones, movimientos entre cajas, depósitos y extracciones, aportes y devoluciones, saldos iniciales y ajustes. Cada reverso es su propia categoría junto a lo que revierte.
- **Privacidad:** sin el área de Empleados, los movimientos de empleado (y sus reversos) se leen «Movimiento de empleado (reservado)» y suman igual.
- **Rendiciones del día:** totales (sin cerrar, cerradas, en corrección, sin esperado, Store Sys pendiente) y, por cierre vigente, esperado, justificado, diferencia y origen del esperado; una rendición en corrección muestra el cierre vigente en Cajas, nunca su borrador.
- **Cartera de cheques al final del día:** cartera y depositados sin acreditar según el ledger hasta la fecha; depositados, acreditados, rechazados y devueltos en el día.
- **Exportación:** CSV (`;`, coma decimal, BOM) y vista imprimible del navegador (sin el menú ni los controles); sin PDF. Se ve en el teléfono sin scroll lateral.
- **Cuentas del día:** una caja o banco aparece si tuvo saldo o movimiento ese día, o si está activa y ya existía (su fecha de alta en el calendario de negocio, no en UTC). Una cuenta creada después no aparece en días anteriores con todo en cero; una inactiva hoy aparece, «Hoy inactiva», donde tuvo saldo o movimiento. La fecha de alta no decide ningún importe.

### Changed — R9‑1 DONE
- **R9‑1 DONE** (aprobada por Enzo el 2026-10-27 con dos ajustes previos al merge: el downgrade de `0030` se rechaza con cualquier evento del esperado y el bloqueo de cierre no menciona Store Sys). PR #45 mergeado `61b9f77` con la suite backend completa en verde (1575 passed) y CI 4/4; `0030` congelada. R9‑2 en curso.

### Added — Rendiciones: contrato Store Sys → DistriCom del importe esperado (R9‑1)
- **Contrato canónico** (`0030`, ADR 011): `POST /api/v1/settlements/imports/store-sys/expected-amounts` recibe de 1 a 200 registros (`external_reference`, `revision`, tipo, fecha, `employee_store_code` u `outlet_code`, número opcional, importe en texto) y responde un resultado por registro. Cada registro es su propia transacción; uno malo nunca tira el lote. No hay parser de archivos, carpeta, conexión, cron ni API key: Store Sys sigue siendo externo.
- **Eventos del esperado:** todo cambio del esperado, manual o de Store Sys, es un evento de `expected_amount_events` con outcome `MANUAL`, `APPLIED`, `MATCHED`, `PENDING_CONFIRMATION`, `CONFIRMED`, `KEPT`, `REJECTED_CLOSED` o `SUPERSEDED`. La rendición apunta a su evento vigente (`expected_event_id`); las anteriores a R9‑1 quedan sin evento y se leen «Manual · anterior a integración Store Sys» (sin backfill).
- **Autoridad:** Store Sys sobre vacío o sobre su propia referencia aplica; igual a lo manual coincide; distinto de lo manual, o con la rendición en corrección, queda pendiente hasta que alguien lo acepta o mantiene el cargado con motivo; sobre una cerrada se guarda `REJECTED_CLOSED` sin tocarla. Un pendiente bloquea el cierre y la edición manual del esperado. Corregir a mano un esperado de Store Sys pide motivo.
- **Revisiones e idempotencia:** una revisión mayor es un evento nuevo; la misma con la misma huella devuelve el mismo evento; con otra huella, `external_reference_conflict`; una menor, `SUPERSEDED`. `settlement_not_found` no guarda nada y se reevalúa al reenviar.
- **Reparto sin esperado:** una rendición de reparto abre con el esperado vacío («Esperado: Sin cargar», sin diferencia definitiva) y cierra solo con esperado > 0 (`expected_amount_required`); lo completa Store Sys o se carga a mano.
- **Cierre:** congela el esperado contra el que se cerró (importe, origen, evento, referencia y revisión).
- **Downgrade de `0030`** rechazado si existe cualquier evento del esperado (manual o de Store Sys), un origen Store Sys o un reparto sin esperado: la historia del esperado nunca se borra. El bloqueo de cierre sin esperado dice «Cargá el importe esperado para cerrar la rendición.» (Store Sys no es obligatorio; antes mencionaba Store Sys).
- **Área «Integración Store Sys»** (`settlements.store_sys_import`, permiso explícito que el admin de plataforma no hereda): códigos Store Sys de empleados (`employees.external_store_id`), lectura con el área, cambio solo admin con motivo e historia auditada. La API de empleados de plataforma ya no expone el código.
- **Pantallas:** origen del esperado en el tablero, aviso de actualización de Store Sys con «Aceptar el de Store Sys» / «Mantener el cargado», historia del esperado, indicador «Store Sys pendiente» en las listas y el tablero de bocas, y la página del área.

### Changed — R8 DONE
- **R8 DONE** (2026-10-26: R8‑1 a R8‑5; `0025`–`0029` congeladas). **R8‑5** aprobada por Enzo el 2026-10-19 con sus 11 desvíos; PR #43 mergeado `144b2bb` con la suite backend completa en verde sobre el head final (1505 passed) y CI 4/4 en el PR y en `main`. Las deudas conocidas (pago con cheque, filtros en «Pagos de liquidaciones», comprobante imprimible, asistente de corrección de una liquidación pagada, tope de descuento) quedan fuera de R8. R9 espera la aprobación de Enzo.

### Added — Empleados: pago de la liquidación interna (R8‑5)
- **Pago de liquidación interna** (`0029`, documentos `employee_payouts` y `employee_payout_items`, operación `EMPLOYEE_PAYOUT`: caja o banco −ítem · cuenta interna +total). En la liquidación cerrada, bloque «Pago» con Neto, Pagado, Pendiente de pago y estado derivado («Sin pagar», «Pagada parcialmente», «Pagada»), «Registrar pago» e historia; también una `NO_ACCRUAL` con neto > 0.
- **Formulario:** fecha (desde el fin del período hasta hoy; antes es un adelanto), uno o más medios (efectivo de una caja activa, transferencia de un banco activo), importes (por defecto el pendiente completo, solo hacia abajo) y referencia; vista previa del backend con Liquidación, Ya pagado, Este pago, Quedará pendiente y las patas. Pagos parciales; nunca más que el neto pendiente del cierre vigente (el saldo de la cuenta interna no es el límite). Fondos como en adelantos y pagos.
- **Reverso** del pago entero (admin del área + operator de Rendiciones, motivo) en su fecha original; el pago revertido queda en la historia. Una liquidación con pagos vigentes no se reabre: «Esta liquidación tiene pagos vigentes. Revertí los pagos antes de reabrirla o registrá la corrección económica en una liquidación posterior.»
- **Pantallas:** Empleados › «Pagos de liquidaciones» (lista y detalle) y, en la ficha, «Liquidaciones y pagos»: el saldo de la cuenta interna («Debe a la empresa…») separado de lo pendiente de pago de las liquidaciones. En Cajas, «Pago de liquidación interna» con enlace (sin el área, «Movimiento de empleado (reservado)»), y etiquetas para `PAYROLL_CLOSE` y la cuenta técnica de sueldos, que R8‑4 había dejado sin nombre.
- **Base y concurrencia:** pagos inmutables y sin `DELETE`, 23 invariantes en la base, 11 casos de concurrencia; idempotencia del alta y del reverso.

### Changed — R8‑4 DONE
- **R8‑4 DONE** (aprobada por Enzo el 2026-10-19 con sus 10 desvíos; PR #42 mergeado `adf8a4e`; `0028` congelada). En `main`, Backend y Frontend en verde; E2E y Docker no llegaron a correr por un bloqueo de facturación de GitHub Actions (la cabeza del PR, `e0930db`, pasó los cuatro jobs). **R8‑5 autorizada** (pago de la liquidación, `0029`): una `NO_ACCRUAL` con neto > 0 se paga; fecha entre el fin del período y hoy; el límite es el neto pendiente del cierre vigente, no el saldo de la cuenta interna.

### Added — Empleados: liquidación interna y aplicaciones (R8‑4)
- **Liquidación interna** (`0028`; Empleados › «Liquidaciones internas», y «Nueva liquidación» desde la ficha), siempre «no es el recibo de sueldo legal»: `REGULAR` (no se superpone con otra del mismo empleado) o `EXTRAORDINARY` (puede), período inclusivo, fecha de pago informativa. Lista con empleado, período, tipo, estado, haberes, descuentos, créditos y neto.
- **Haberes:** Sueldo, Bono, Incentivo y Otro haber (admin del área). El sueldo se propone de la condición salarial solo en una `REGULAR` de mes completo con una sola condición; si no, aviso y carga manual con nota. Bono e incentivo son manuales (no se lee Inteligencia Comercial); «Otro haber» exige descripción.
- **Movimientos a aplicar y cuotas:** una `REGULAR` propone completo lo pendiente de la cuenta interna hasta el fin del período y las cuotas vencidas o del período; una `EXTRAORDINARY` lista los movimientos sin incluirlos y nunca aplica cuotas. Se puede excluir o aplicar una parte de un movimiento (origen, fecha, original, ya aplicado, disponible, a aplicar); una cuota se aplica entera o se excluye. Original y reverso de una rendición se muestran como «Corrección de rendición · efecto neto $0» y se cierran como dos aplicaciones.
- **Vista previa y cierre:** haberes, descuentos, créditos aplicados, neto (≥ 0, nunca recortado) y % de descuentos, calculados en el backend; cerrar exige el token de la vista previa (cualquier cambio la vence). Con haberes > 0 publica `PAYROLL_CLOSE` («Sueldos y bonos internos» +H · cuenta interna −H, en la fecha de fin del período); sin haberes, cierre `NO_ACCRUAL` sin asiento. El cierre congela haberes, aplicaciones y un snapshot.
- **Reapertura** (admin del área, motivo): el cierre anterior sigue vigente hasta el nuevo, que lo reemplaza en una transacción (revierte su `PAYROLL_CLOSE` si lo tenía y publica el propio). **Anular** solo una liquidación nunca cerrada.
- **Aplicado es derivado:** cuotas «Pendiente de aplicar» / «Aplicada» con enlace a la liquidación; saldo del préstamo = capital − cuotas aplicadas. Un movimiento aplicado no se revierte, una cuota aplicada no se posterga y un préstamo con cuotas aplicadas no se revierte hasta reabrir la liquidación. Las correcciones de rendición nunca se bloquean.
- **Base y concurrencia:** cierres, haberes y aplicaciones inmutables, sin `DELETE`, con 21 invariantes en la base; todo flujo R8 bloquea primero la cuenta interna. Privacidad: todo bajo el área; sin ella, 404 y el `PAYROLL_CLOSE` es «Movimiento de empleado (reservado)» en Cajas.

### Changed — R8‑3 DONE
- **R8‑3 DONE** (aprobada por Enzo el 2026-10-18 con un ajuste previo al merge: los reemplazos de una postergación vencen estrictamente después de la cuota postergada; PR #41 mergeado `1fffb7b`; `0027` congelada). **R8‑4 autorizada** (liquidación interna y aplicaciones, `0028`): `NO_ACCRUAL` sin haberes nuevos, cuotas propuestas solo en una liquidación regular y nunca en una extraordinaria.

### Added — Empleados: préstamos, cuotas y postergación (R8‑3)
- **Préstamo a empleado** (`0027`, documentos `employee_loans` y `employee_loan_installments`), sin interés, desde la ficha del empleado («Dar préstamo», admin del área y operator de Rendiciones): fecha, importe, caja o banco, cantidad de cuotas, primera fecha (por defecto a un mes, puede ser el mismo mes, nunca antes del préstamo). Segundo paso con las patas (Caja −P · Cuenta interna +P) y el cronograma calculado por el backend (cuotas iguales, la última absorbe el redondeo), editable antes de confirmar; tiene que sumar exacto.
- **Operación `EMPLOYEE_LOAN`**: una sola pata en la cuenta interna; fondos como un adelanto (caja nunca negativa, banco sin descubierto, en su fecha y después).
- **Postergación** de una cuota programada (admin del área, motivo obligatorio, sin movimiento de dinero): queda «Postergada» como historia y la reemplazan una o más cuotas nuevas que suman exacto su importe y vencen después de ella, en orden (postergar nunca adelanta deuda); cadenas 2 → 4 → 6, cada eslabón contra su propia fecha. Página del préstamo con cronograma, «Postergar» («Importe reemplazado / Nuevo cronograma») e historia.
- **Reverso** del préstamo entero (admin del área y operator de Rendiciones), con motivo y la fecha original: el dinero vuelve a la caja o el banco sin control de fondos, las cuotas programadas pasan a «Cancelada» y las postergadas quedan como estaban.
- **Estado y saldo derivados:** «Vigente» o «Revertido»; saldo del préstamo = capital (0 revertido), nunca desde la cuenta interna. Cuotas «Programada», «Postergada», «Cancelada»: nada se lee pagado ni aplicado (R8‑4).
- **Cajas y cuenta interna:** sin el área, «Movimiento de empleado (reservado)»; con el área, «Préstamo a empleado» con enlace. La cuenta interna muestra «Préstamo» (+P, «Le suma deuda», «Ver préstamo n.º N») y «Reverso de préstamo».
- **Base de datos:** triggers de forma, inmutabilidad, transiciones de cuota, sin `DELETE`, sin ciclos, préstamo ↔ operación ↔ cronograma exactos al commit (vigentes = capital); downgrade protegido.

### Changed — R8‑2 DONE
- **R8‑2 DONE** (aprobada por Enzo el 2026-10-17 con sus desvíos; PR #40 mergeado `a6be05c`; `0026` congelada). **R8‑3 autorizada** (préstamos, cuotas y postergación, `0027`): sin interés; la primera cuota puede vencer el mismo mes del préstamo, nunca antes de su fecha.

### Added — Empleados: consumos, adelantos y ajustes (R8‑2)
- **Movimientos de la cuenta interna** (`0026`, documento `employee_movements`), registrados desde la ficha del empleado con una confirmación calculada por el backend (efecto en palabras, saldo antes y después, patas del ledger):
  - **Consumo** (operator o admin del área): `EMPLOYEE` +X · «Consumos de empleados» −X; solo importe, sin stock.
  - **Adelanto** (admin del área y operator de Rendiciones): Caja o Banco −X · `EMPLOYEE` +X; caja nunca negativa ni banco en descubierto, en su fecha y después.
  - **Ajuste** (admin del área, excepcional, sin categorías): en contra (`EMPLOYEE` +X) o a favor (`EMPLOYEE` −X) contra «Ajustes a empleados», con motivo obligatorio.
- **Reverso** del documento entero (admin del área; el de un adelanto, también operator de Rendiciones), con motivo y la fecha original; el de un adelanto devuelve el dinero aunque la caja esté vacía. Página del movimiento con su asiento.
- **Cajas:** sin el área, el adelanto y su reverso se ven como «Movimiento de empleado (reservado)» (fecha, importe, caja, sentido); las cuentas técnicas nuevas no se listan ni se pueden abrir. Con el área, los tipos nuevos tienen nombre y enlace al movimiento.
- **Cuenta interna:** «Consumo», «Adelanto», «Ajuste en contra», «Ajuste a favor» y sus reversos, con descripción y marca «Revertido».
- **Base de datos:** triggers de forma, inmutabilidad, sin `DELETE`, cuentas técnicas cerradas, `EMPLOYEE` solo movida por tipos autorizados, documento ↔ operación exactos; upgrade y downgrade protegidos.
- **Reglas documentadas:** empleado inactivo (solo lo que documenta el pasado, solo un admin), `business_date` nunca futura y distinta de `created_at`, orden de locks (empleado → cuenta interna → caja o banco → débitos).

### Changed — R8‑1 DONE
- **R8‑1 DONE** (aprobada por Enzo el 2026-10-16 con sus desvíos; PR #39 mergeado `c88377e`; `0025` congelada). **R8‑2 autorizada** (consumos, adelantos y ajustes, `0026`): los ajustes llevan dirección, importe, motivo obligatorio y referencia opcional, sin categorías.

### Added — Empleados: privacidad, cuenta interna y condición salarial (R8‑1)
- **Arquitectura de R8 aprobada** por Enzo el 2026-10-15 con precisiones (D1–D14, A–D): ADR 010. La mención «liquidación semanal» de ADR 007 queda reemplazada por el modelo por período (sueldo base interno mensual).
- **Áreas protegidas en la plataforma:** un módulo declara áreas con autorización propia (`ModuleSpec.protected_areas`); la capa central (`require_area_access`) exige un rol en el módulo y un permiso propio del área. Rendiciones › Empleados (`settlements.employee_finance`, viewer/operator/admin) requiere permiso explícito **también para el admin de plataforma**. Sin el área: 404 sin detalles y el menú no aparece. El admin de plataforma otorga y revoca (CLI `grant-module-role --module settlements.employee_finance`, `PUT /auth/access-grants`, `POST /auth/access-grants/revoke`) sin poder leer el área antes; `/auth/me` devuelve `areas`.
- **Cajas sin el área:** no lista cuentas internas de empleados; su detalle y movimientos responden 404 como una cuenta inexistente; las operaciones de R8 (todavía no existen) se verán como «Movimiento de empleado (reservado)» con fecha, importe y caja. La rendición sigue mostrando la asignación de su diferencia.
- **Condición salarial** (migración `0025`, `employee_compensation_terms`): sueldo base interno mensual con vigencia inclusiva, sin superposición, nace abierta para un empleado activo, se termina una vez con motivo, nunca se edita ni se borra (la base lo garantiza). «Sueldo base interno (mensual). No es el recibo de sueldo legal.»
- **Cuenta interna en solo lectura:** Rendiciones › Empleados lista cada empleado con su saldo («Debe a la empresa», «La empresa le debe», «Sin saldo») y su condición; el detalle muestra los movimientos de la cuenta interna (faltantes, sobrantes, correcciones de rendición, incobrables asignados y sus reversos) con su documento, leídos del ledger. Sin aplicaciones todavía.
- **Cambio de comportamiento:** quien no tiene el área (incluido un admin de plataforma o de Rendiciones) deja de ver los saldos de las cuentas internas en Cajas. El admin E2E recibe el área en CI.

### Changed — R7 DONE
- **R7 DONE** (aprobada por Enzo el 2026-10-14: R7‑1 a R7‑4; PR #37 mergeado `cab4909`; `0021`–`0024` congeladas). Las deudas conocidas (fondo fijo, caja propia de boca, remesas de cheques, pendientes/fiado en boca, exportaciones) quedan fuera de R7.
- **R8 renombrada** «Cuenta interna y liquidación de empleados»: no se asume liquidación semanal; espera una propuesta arquitectónica aprobada antes de cualquier código.

### Added — La boca de punta a punta (R7‑4)
- **R7‑3 DONE** (aprobada por Enzo el 2026-10-14 con sus seis desvíos; PR #36 mergeado `e8b83d4`, CI de main 4/4, `0024` congelada). **R7‑4 autorizada**, sin migración.
- **Rendiciones › Bocas** («Bocas» en el menú, `/rendiciones/boca`): tablero del día con todas las bocas (fecha elegible, hoy por defecto), su estado (Sin rendición, Abierta, Cerrada, En corrección), esperado, entregas parciales, efectivo final, transferencias verificadas, cheques, gastos, total justificado y «Resta rendir o justificar» (o «Justificado por encima del esperado»); la diferencia solo con la rendición cerrada. Esperado sin cargar: «Sin cargar» y «—». Dos rendiciones del mismo día: «2 rendiciones este día» y cada una con sus cifras, nunca sumadas. Acciones: Abrir rendición, Ver rendición, Entregar efectivo, Ver corrección (Entregar efectivo en corrección solo admin). «Todas las rendiciones» conserva la lista con filtros. API `GET /outlet-settlements/board`.
- **Ficha de la boca:** «Operación de Rendiciones» con las rendiciones abiertas, la última, lo entregado y todavía no consolidado, y los accesos al historial y al tablero (`settlements-summary` ampliado).
- **Detalle de una boca, para quien no es contador:** Resumen (Esperado Store Sys, Ya entregado, Otros justificados, Resta rendir o justificar, estado) → Entregas parciales → Conteo final (con «Contá solamente el efectivo que quedó físicamente en la Boca después de las entregas parciales.», el ejemplo y lo ya entregado, también al cargarlo) → Transferencias → Cheques → Gastos → Cierre → Historia. Entregas «Entregada»/«Revertida» (motivo, quién, cuándo) y, al confirmar, «Este efectivo entra ahora a Caja principal y quedará imputado a esta rendición cuando se cierre.» En corrección: «Esta rendición está en corrección. El cierre anterior continúa siendo el vigente hasta que confirmes un nuevo cierre.» y cada entrega frente al cierre vigente.
- **Vista previa del cierre:** Esperado; Entregas parciales, Efectivo final, Transferencias, Cheques, Gastos y Total justificado; Diferencia; «Responsables de la Boca en esta fecha» como sugerencia. **Cierre cero:** «Sin movimientos financieros» y «Cerrar rendición en $0»; después «Cerrada en $0, sin movimientos financieros».
- **Historia:** apertura, cambios del esperado, entregas registradas («durante la corrección» cuando corresponde) y revertidas, cierres con «Entregas consolidadas en este cierre», diferencias, asignaciones y reaperturas (`history` de boca con `remittances` por cierre y `expected_changes`).
- **Móvil:** las tablas del detalle, del conteo, de cheques, de entregas y la lista de rendiciones de boca pasan a tarjetas en el teléfono (`Table stacked`); E2E en escritorio y móvil sin scroll horizontal.
- **Sin migración ni cambios de reglas de dinero.** Documentado en `DATA_MODEL.md §13.7.3` y ADR 009 §6.

### Added — Entregas parciales de boca (R7‑3)
- **R7‑2 DONE** (aprobada por Enzo el 2026-10-13 con sus desvíos; PR #35 mergeado `352a512`, `0023` congelada). **R7‑3 autorizada** con las respuestas a R7‑3‑Q1 a Q3.
- **Entregar efectivo** (migración `0024`): durante el día la boca entrega efectivo a cualquier caja activa (Caja principal por defecto). Cada entrega es un documento (`settlements.outlet_remittances`) con su operación `OUTLET_REMITTANCE` en Cajas: «Entregas a cuenta — {Boca}» −X, la caja +X, en el momento. Hora de la entrega (no futura, del día de la rendición en hora de Argentina), quién la llevó (opcional; sugeridos los responsables del día), referencia. Operator o admin con la rendición abierta; solo admin en corrección; nunca cerrada.
- **«Entregas a cuenta — {Boca}»** (`OUTLET_ADVANCES`): una cuenta técnica por boca, creada en su primera entrega, cerrada a todo lo que no sea una entrega de esa boca, el cierre de una rendición de esa boca y sus reversos (servicio, reglas del ledger y base). No es dinero disponible.
- **Revertir una entrega:** solo admin, con motivo, en una rendición abierta o en corrección; queda tachada con el motivo, quién y cuándo, y Cajas registra el reverso si la caja lo cubre. Nunca se edita el importe ni se borra.
- **Por encima del esperado:** no se bloquea; se confirma con «Con esta entrega lo entregado supera el importe esperado en $X.» Antes de registrar, la pantalla muestra el movimiento exacto en Cajas y pide confirmarlo.
- **Cierre:** lo entregado se suma al justificado y el cierre lo consolida (+Σ entregas vigentes en la cuenta de la boca) sin volver a mover la caja; `settlement_closing_remittances` congela qué entregas consolidó cada cierre. Una boca con varias rendiciones el mismo día nunca mezcla sus entregas; la base verifica el saldo de cada boca. El cierre cero exige cero entregas vigentes. Cualquier cambio de entregas vence la vista previa.
- **Tablero de boca mientras está abierta:** «Entregas parciales», «Efectivo final» y «Resta justificar» (o «Justificado por encima del esperado»); sin faltante ni sobrante hasta el cierre (`difference` nulo en el detalle y en la lista mientras está abierta).
- **Reapertura:** no toca las entregas; el cierre anterior sigue vigente y la cuenta de la boca se concilia en el nuevo cierre.
- **Downgrade de `0024`** rechazado si ya existe una entrega.
- **Tests:** API, SQL directo (las 18 barreras), concurrencia, migración, frontend y E2E (`docs/TESTING.md`).

### Added — Rendición de boca sin entregas parciales (R7‑2)
- **R7‑1 DONE** (aprobada por Enzo el 2026-10-11; PR #34 mergeado, `0021` y `0022` congeladas). **R7‑2 autorizada** con la respuesta a R7‑2‑Q1 (cierre administrativo cero).
- **Rendición de boca** (`type = OUTLET` en `settlements.settlements`, migración `0023`): la boca reemplaza al repartidor (`outlet_id` obligatorio, `employee_id` nulo); reparto no cambia. Alta por operator, idempotente, con la boca activa y lock por boca y día; la Rendición 2 del mismo día pide confirmación explícita. Una boca desactivada después termina sus rendiciones abiertas.
- **Importe esperado de Store Sys:** abierta puede ser nulo o ≥ 0; para cerrar es obligatorio («Cargá el importe esperado de Store Sys para cerrar la rendición.»). Un día sin ventas es $0.
- **Componentes:** los mismos de reparto (conteo, agregados, transferencias verificadas al Banco, cheques que entran a Cartera al cierre, gastos), sin pendientes (`pending_not_enabled_for_outlets`) ni combustible (`fuel_not_allowed_for_outlet`), en servicio y base.
- **«Cobranzas de boca»** (`OUTLET_COLLECTIONS`): cuenta técnica única, puede ser negativa, fuera del tablero de Cajas. El cierre de boca la mueve por −esperado; solo ese cierre y su reverso la tocan (regla del ledger y triggers).
- **Diferencias:** el mismo motor; los responsables del día se muestran como sugerencia, sin importe precargado y sin reparto automático; se puede asignar a cualquier empleado.
- **Cierre administrativo cero** (R7‑2‑Q1): una boca de $0 sin ningún movimiento se cierra **sin operación de ledger** ni patas de $0, con su cierre (`settlement_closings.kind = ADMINISTRATIVE_ZERO`, snapshot), versión, token de vista previa, usuario e instante, auditoría, estado CLOSED e historia. La base lo verifica al commit; $0,01 de cualquier componente lo impide. Reparto nunca cierra sin operación. Reabrir un cierre cero no revierte nada; financiero → cero revierte el cierre anterior.
- **Cierre en vigor documental:** `settlements.current_closing_id` y `settlement_reopenings.closing_id`; el estado financiero se deriva del cierre documental, no solo de la operación.
- **Pantallas:** «Rendiciones de boca» en el menú (`/rendiciones/boca`: lista con filtros, alta) y `/rendiciones/boca/{id}` (tablero, carga, vista previa, cierre, reapertura, historia) reutilizando las de reparto; «N rendiciones abiertas» en `/bocas/{id}`. Un enlace a una rendición de boca desde un cheque, gasto o Cajas abre la pantalla de boca.
- **Downgrade de `0023`** rechazado si ya existe una rendición de boca.
- **Tests:** API, cierre cero (los 12 casos), SQL directo, migración, frontend y E2E (`docs/TESTING.md`).

### Added — Bocas de expendio y responsables (R7‑1)
- **Arquitectura de R7 aprobada** por Enzo el 2026-10-11 (alternativa B, decisiones D1–D9, ajustes 1–5) y fijada en **ADR 009**, que separa lo decidido de lo implementado. Solo R7‑1 autorizada.
- **Maestro de bocas de expendio en plataforma** (`public.outlets`, migración `0021`): código obligatorio, único e inmutable (`^[A-Z0-9-]{2,20}$`, en mayúsculas), nombre corregible con clave normalizada única (no hay dos bocas con nombres operativamente iguales), descripción opcional, activación, auditoría `platform.outlet.*` y sin DELETE. Pantalla `/bocas` (escritorio y teléfono) con Nueva boca, Corregir, Desactivar (con advertencia) y Reactivar para el admin de plataforma; consulta para todos. Ficha `/bocas/{id}` con los cambios del maestro.
- **Responsables de boca en Rendiciones** (`settlements.outlet_responsibilities`, migración `0022`): por día, sin turnos, varios a la vez, un empleado en varias bocas; nunca el mismo empleado dos veces en la misma boca con días superpuestos (exclusión GiST). Cualquier empleado activo, sin función nueva. Se termina una vez, con motivo; la historia no se reescribe y nada se borra. Boca o empleado inactivos: no hay nuevas, las existentes se leen y se terminan. Consulta por fecha inclusiva (`on`). En la ficha de la boca, para usuarios de Rendiciones: «Responsables del día», historia, «Sumar responsable» y «Terminar» (admin de Rendiciones).
- **No incluye** rendición `OUTLET`, cuentas técnicas, entregas parciales ni pantallas de boca (R7‑2 a R7‑4).

### Added — Pagos y terceros: consolidación y cierre de R6 (R6‑3)
- **R6‑3 DONE y R6 DONE:** aprobada por Enzo el 2026-10-11 (R6‑1, R6‑2 y R6‑3); PR #32 mergeado; `0018`, `0019` y `0020` congeladas. Las deudas conocidas (cheque entregado que vuelve rechazado, adjuntos) quedan documentadas y no bloquean. R7 empieza por una propuesta.
- **Ficha del tercero, tarjeta «Pagos»:** cantidad y total de pagos vigentes, revertidos (quedan en la historia y no suman), desglose **por concepto** (Mercadería, Gastos/servicios, Devoluciones, Otros) y **por medio** (Efectivo, Transferencia, Cheques; en un pago mixto cada ítem suma a su medio), «Cheques entregados» (número, banco, importe, fecha de entrega, pago, estado actual, «Ver cheque» y «Ver pago»; un cheque recuperado tras un reverso queda marcado «Recuperado» y no cuenta como entregado) y la lista paginada. Nunca muestra saldo, deuda ni cuenta corriente: «Estos importes muestran pagos registrados. DistriCom no está calculando deuda pendiente con este tercero.»
- **API:** `GET /settlements/payments/third-parties/{id}/summary` y `GET /settlements/payments/third-parties/{id}/cheques` (paginado). Todo calculado en el backend.
- **Filtros de Pagos completos en la base:** se suman categoría, medio (un pago mixto aparece si contiene el medio), cheque, número de cheque y referencia (del pago o de un ítem) a tercero, concepto, fechas, estado y cuenta; paginado en el backend. El resumen dice explícitamente que los revertidos se listan pero no suman.
- **Sin migración:** las consultas usan los índices existentes; no hizo falta proponer `0021`.
- **E2E final de R6** (`e2e/r6-payments-final.spec.ts`, escritorio y móvil): pago con Caja + transferencia + dos cheques, saldos, cheques Entregados, ficha con totales y cheques, filtros, reverso bloqueado sin recuperación, reverso con los dos recuperados, saldos y Cartera restituidos, pago Revertido que deja de sumar y cheques marcados Recuperado, sin scroll horizontal.
- **Fecha de negocio en tests (deuda):** los tests de Rendiciones ya no calculan «hoy» al importar (40 constantes y 22 defaults reemplazados por `today()`/`yesterday()`/`days_ago(n)` de `tests/modules/settlements/days.py`, resueltos al usarlos); un test mueve el reloj a través de la medianoche de Buenos Aires y un guard con `ast` impide que vuelva. Los E2E de cajas, reparto y combustible usan `businessDay()` en vez del reloj de la máquina.
- **Tests:** 14 de API (totales, desglose, cheques entregados y recuperados, filtros, paginación, validación); 4 de frontend; regresión y guard de fechas.

### Added — Cheques de cartera como medio de pago (R6‑2)
- **R6‑2 DONE:** aprobada por Enzo el 2026-10-10 con dos ajustes (cheque vencido no se entrega; `CREDITED` confirmado con test dedicado); PR #31 mergeado; `0020` congelada. R6‑3 autorizada.
- **Pagos con cheques:** un pago combina efectivo, transferencias y uno o más cheques de la cartera, cada uno por su importe nominal entero (sin fracciones, vuelto ni saldo a favor). El cheque tiene que estar en cartera en la fecha del pago y sin otra salida después, no solo hoy (`cheque_not_in_portfolio`, `cheque_not_in_portfolio_on_date`, `cheque_amount_mismatch`). Patas: Cartera de cheques −nominal con su `cheque_id` por cheque, contrapartida del concepto.
- **Estado «Entregado» (`DELIVERED`)**, derivado del pago vigente; nunca convive con Depositado, Acreditado, Rechazado ni Devuelto. Precedencia documentada en `cheques/state.py` y `DATA_MODEL.md §13.6.1`. Un cheque entregado no se deposita, devuelve ni vuelve a entregar.
- **Cheque vencido no se entrega** (ajuste de Enzo): si la `business_date` del pago es posterior al último día de presentación, `cheque_presentation_expired` como en el depósito, sin override; la base lo repite. Un diferido todavía no pagadero sí se entrega. El selector lo muestra no elegible y Cartera no ofrece «Entregar».
- **Eventos** `DELIVERED` y `RECOVERED_FROM_PAYMENT` en `cheque_events` con `payment_id` y operación.
- **Reverso con recuperación física por cheque:** `recovered_cheque_ids`; si falta uno no hay reverso (`cheque_recovery_required`), sin reversos parciales. Reverso espejo, eventos y vuelta a Cartera en una transacción; un pago sin cheques no pide confirmación.
- **Migración `0020`** (sin tablas nuevas): `cheque_events.payment_id`, CHECKs de eventos, `check_payment_item` y `verify_payment` extendidos (ítem CHEQUE por el nominal, pata exacta por cheque, un pago vigente por cheque, cartera continua desde la fecha, un `DELIVERED` por cheque, reverso espejo y recuperación completa); el downgrade se rechaza si ya se entregó un cheque.
- **Pantallas:** medio «Cheque» en «Registrar pago» con selector de cheques en cartera e importe bloqueado; confirmación «Cheque n.º … desde Cartera de cheques»; «Entregar» en Cartera y en el detalle del cheque (precarga el pago); estado «Entregado» con tercero, pago y fecha y «Ver pago»; documento «Entregado a tercero» en la historia del cheque; reverso con una confirmación por cheque y «Cheque recuperado y devuelto a Cartera».
- **Tests:** API, SQL directo, concurrencia A–F, frontend y E2E (`docs/TESTING.md`).

### Added — Terceros y pagos con efectivo/transferencia (R6‑1)
- **R6‑1 DONE:** aprobada por Enzo el 2026-10-10 con sus desvíos documentados; PR #29 mergeado; `0018` y `0019` congeladas. R6‑2 autorizada.
- **Propuesta R6 aprobada** por Enzo el 2026-10-09 con precisiones (D1–D8); solo R6‑1 autorizada. Registra **pagos realizados**, no cuentas a pagar: sin deuda, saldo por tercero, factura ni vencimiento.
- **Migración `0018`** (`platform: third parties master`): `public.third_parties` (nombre, `name_key` no único, CUIT opcional de 11 dígitos con dígito verificador validado en la base por `public.cuit_is_valid` y único parcial, notas, activo). Sin DELETE; autor y alta inmutables.
- **Migración `0019`** (`settlements: payments to third parties`): `payments` + `payment_items` (multi-medio, a lo sumo un ítem por cuenta), operación `PAYMENT` (cada medio −importe, una contrapartida +total) y tres cuentas técnicas nuevas: «Pagos por mercadería», «Devoluciones a terceros» y «Otros pagos» (un pago de gasto va a «Gastos operativos»). Son clasificadores de adónde fue el dinero; no son cuentas a pagar, deuda, inventario valorizado ni compras devengadas. Guardas y verificación diferida de pago ⇔ ítems ⇔ operación ⇔ patas ⇔ reverso.
- **Reglas:** tercero activo (tomado `FOR SHARE`, así una desactivación concurrente espera); `EXPENSE` con categoría activa y nunca combustible; `OTHER` solo admin y con descripción; efectivo de una caja activa y transferencia de un banco activo elegido; cheque rechazado con `payment_method_not_enabled`; fecha de hoy o pasada; importe = suma exacta de los medios (el total que manda la pantalla se verifica); fondos: una caja nunca negativa y un banco nunca entra ni se profundiza en descubierto. Corrección financiera = reverso (admin, motivo, pago entero, fecha original) + pago nuevo; corrección descriptiva (admin, motivo) de referencias y descripción, sin ledger. Cajas no revierte un pago.
- **Terceros:** CUIT duplicado bloquea; mismo nombre cuando a uno le falta CUIT avisa y seguir exige confirmación con motivo, auditada; nunca se fusionan. Alta rápida del operator durante un pago, al maestro, auditada con su origen; corregir, desactivar y reactivar es del admin de plataforma.
- **API:** `/api/v1/third-parties` (consulta para todos; alta y corrección del admin de plataforma) y `/api/v1/settlements/payments` (listado con suma vigente, detalle, alta, reverso, corrección descriptiva) + `POST /api/v1/settlements/third-parties` (alta rápida), idempotentes por `client_request_id`.
- **Pantallas:** «Terceros» (`/terceros`) en la navegación de plataforma, con búsqueda, activos/todos, alta, corrección, desactivación y ficha con «Cambios del maestro» y, para usuarios de Rendiciones, sus pagos. «Pagos» (`/rendiciones/pagos`) habilitado en el menú: filtros, suma vigente, tabla en escritorio y tarjetas en el teléfono; «Registrar pago» con tercero (o alta rápida), fecha, concepto, categoría, referencia, descripción y varios medios con total, aplicado, falta y sobra; confirmación con cada pata antes de «Confirmar pago»; detalle con medios, movimiento, reverso, corrección e historia.
- **Tests:** 21 de terceros, 22 de CUIT, 35 de API de pagos, 19 de invariantes con SQL directo, 5 de concurrencia, migraciones `0018`/`0019`; 25 de frontend; E2E en escritorio y móvil sin cheques.

### Added — Historial consolidado de combustible (R5‑4)
- **R5‑4 DONE y R5 DONE:** aprobada por Enzo el 2026-10-09 con la barrera fail safe de `0017`; PR #27 mergeado; `0017` congelada. R6‑1 autorizada.
- **Migración `0017`** (`settlements: fuel loads published by each close`): `settlement_closing_fuel_loads`, la foto append-only de las cargas que publica cada cierre, verificada al commit contra las cargas de la rendición; backfill de los cierres vigentes de rendiciones cerradas, con una barrera fail safe: si hay una rendición en corrección con combustible del cierre vigente, la migración aborta sin cambiar nada («Finalice el nuevo cierre antes de actualizar»). Así una rendición reabierta conserva su combustible vigente hasta el nuevo cierre. No es una tabla agregada ni una segunda contabilidad.
- **API** `GET /api/v1/settlements/fuel-loads` (una fila por carga real de rendición o gasto directo, con estado En rendición abierta / Publicado / En corrección / Anulado / Revertido; filtros por vehículo, empleado, fechas de negocio, origen y estado; paginado; resumen de litros, gasto y precio promedio ponderado del combustible vigente) y `GET /fuel-loads/employees`.
- **Pantallas:** «Combustible» (`/rendiciones/combustible`) habilitado en el menú: resumen arriba, filtros, tabla en escritorio y tarjetas en el teléfono, origen enlazado a la rendición o al gasto directo, nota de lo que propone una corrección, dos vacíos distintos. Ficha del vehículo (`/vehiculos/{id}`) con «Cambios del maestro» y, para usuarios de Rendiciones, «Cargas de combustible» y «Ver historial completo de combustible». Sin km/l, consumo ni exportación.
- **Tests:** 23 de API (los pedidos por Enzo), 5 de invariantes, 6 de migración (incluida la barrera), 13 de frontend, E2E de 20 pasos en escritorio y móvil.

### Added — Gastos directos desde Caja/Banco (R5‑3)
- **R5‑3 DONE:** aprobada por Enzo el 2026-10-09 con sus desvíos documentados; PR #25 mergeado; `0016` congelada. R5‑4 autorizada.
- **Migración `0016`** (`settlements: direct expenses from a cash box or the bank`): `expenses.origin` suma `DIRECT`; `settlement_id` pasa a nulo; `paid_from_account_id`, `business_date`, `operation_id` y `reversal_operation_id`, con CHECK por origen. Los gastos existentes quedan `SETTLEMENT` sin ningún otro cambio. Operación nueva `DIRECT_EXPENSE` (cuenta pagadora −X, Gastos operativos +X), operación de documento: Cajas no la revierte.
- **Reglas:** cuenta pagadora solo Caja o Banco activos (`invalid_payment_account`); fecha de hoy o pasada, nunca futura, con fondos validados desde esa fecha; el Banco no tiene la excepción de los rechazos de cheque, así que un gasto nunca crea ni profundiza un descubierto; categoría activa; combustible sin importe manual, con vehículo activo y empleado elegido explícitamente (`fuel_employee_required`), importe calculado con el mismo `delivery/fuel.py`.
- **Inmutable:** importe, categoría, cuenta, fecha, vehículo, empleado, litros, precio, origen y operación. Se corrige con «Revertir gasto» (admin, motivo, fecha original) y un gasto nuevo. La corrección descriptiva (admin, motivo) cambia solo la descripción y el odómetro, auditada, sin ledger.
- **Base de datos:** guardas de inmutabilidad, cuenta pagadora válida, correspondencia exacta gasto ⇔ operación ⇔ patas ⇔ reverso (triggers diferidos), una operación por gasto, carga congelada salvo el odómetro.
- **API** `GET/POST /api/v1/settlements/expenses`, `GET /expenses/{id}`, `POST /expenses/{id}/reverse`, `POST /expenses/{id}/descriptive`, idempotentes por `client_request_id`.
- **Pantallas:** «Registrar gasto» en Cajas (operator y admin) con cuenta pagadora, fecha, categoría, descripción e importe, o los campos de combustible con el total calculado; antes de registrar, una confirmación con la cuenta −X, Gastos operativos +X, fecha, vehículo y empleado. «Gastos directos» (`/rendiciones/cajas/gastos`) con filtros y resumen de combustible, y detalle con el movimiento, el reverso y la historia; «Revertir gasto» y «Corregir descripción» solo para admin. La operación en Cajas enlaza a su gasto.
- **Tests:** 31 de API, 35 de invariantes con SQL directo, 5 de concurrencia (gasto contra traspaso, dos gastos, mismo pedido, dos reversos, gasto contra rechazo de cheque en el Banco), 2 de migración; 12 de frontend; E2E desktop y móvil.

### Added — Combustible en rendición (R5‑2)
- **R5‑2 DONE:** aprobada por Enzo el 2026-10-09 con sus desvíos documentados; PR #23 mergeado; `0015` congelada. R5‑3 autorizada.
- **Migración `0015`** (`settlements: fuel loads, FUEL category and legacy flag`): `expense_categories.code` (único, inmutable, ningún endpoint lo asigna); la categoría `FUEL` reutiliza «Combustible» si existía (mismo id, nombre, estado e historia) o se crea; `expenses.origin` (`SETTLEMENT`); `expenses.legacy_fuel_without_detail`, que la migración pone en true solo en los gastos de combustible ya existentes; tabla `settlements.fuel_loads` 1:1 con el gasto (vehículo, quién cargó, litros, precio por litro, odómetro opcional).
- **Importe calculado:** litros × precio por litro, redondeado al centavo (HALF_UP), guardado solo en `expenses.amount`. Un gasto de combustible no acepta importe manual (`fuel_amount_is_computed`) y exige su detalle (`fuel_detail_required`); otra categoría no acepta detalle (`fuel_detail_not_allowed`); cambiar entre combustible y otra categoría da `fuel_category_change`.
- **Base de datos:** triggers que exigen carga en todo gasto FUEL vigente salvo legacy, importe exacto, rendición abierta, vehículo y empleado activos al cargarlos o cambiarlos, sin DELETE, código inmutable y legacy solo true→false (un INSERT con true o un UPDATE false→true fallan).
- **Cierre:** sin operación nueva; el token de la vista previa incluye cada carga, así que corregir litros, precio, vehículo, empleado u odómetro después de la vista previa da `settlement_preview_stale`. Reabrir no toca el ledger y la carga vuelve a ser editable.
- **Pantalla:** al elegir «Combustible» el gasto pide vehículo (solo activos), quién cargó (el repartidor por defecto), litros, precio y odómetro, y muestra el total estimado; el importe oficial lo calcula el sistema. «Corregir carga» y «Cargar detalle» (gastos históricos sin detalle, marcados «Sin detalle (histórico)»). En Configuración, la categoría muestra la etiqueta «Combustible».

### Added — Vehículos de plataforma (R5‑1)
- **R5‑1 DONE:** aprobada por Enzo el 2026-10-09; PR #21 mergeado; `0014` congelada. R5‑2 autorizada.
- **R5 aprobada:** propuesta de combustible, vehículos y gastos directos aprobada por Enzo el 2026-10-09 con sus decisiones 1–4; solo R5‑1 autorizada.
- **`public.vehicles`** (migración `0014`, `platform: vehicles master`): patente normalizada (mayúsculas, sin espacios, puntos ni guiones; `A–Z`/`0–9`, 5 a 10 caracteres), única por `plate_key`; descripción obligatoria; activo/inactivo; autor y último editor. Sin marca, modelo ni año. La base rechaza borrar un vehículo y cambiar su autor o su alta.
- **API** `GET /api/v1/vehicles` (`include_inactive`), `GET /{id}` con la historia de cambios, `POST` y `PATCH /{id}`. Leer: todo usuario autenticado. Escribir: solo el admin de plataforma (un admin u operador de Rendiciones recibe 403). Sin DELETE. `plate_display` (`AB 123 CD`, `ABC 123`) se calcula, no se guarda. Duplicado o corrección hacia una patente ajena: 409 `vehicle_plate_taken` con el vehículo que la tiene, también cuando dos altas compiten a la vez (lo decide la clave única). `service.active()` (422 `invalid_vehicle`) es lo que usará R5‑2 para no aceptar un vehículo inactivo en registros nuevos.
- **Auditoría:** `platform.vehicle.created`, `.plate_changed`, `.description_changed`, `.activated`, `.deactivated`, cada una con usuario, antes, después e instante. Un PATCH que no cambia nada no registra nada.
- **Pantalla `/vehiculos`** (navegación de plataforma, junto a Configuración, visible para todos): lista de activos o todos, patente con formato visual, estado, historia de cada vehículo; solo el admin de plataforma ve «Nuevo vehículo», «Corregir» y «Desactivar/Activar».
- **Tests:** 17 de integración (alta, normalización, duplicado, carrera de dos altas, descripción, patente inválida, corrección de descripción y de patente, conflicto, desactivar/reactivar, inactivo legible, DELETE rechazado por la base, permisos de operator, admin de Rendiciones y admin de plataforma, auditoría), 17 unitarios de patentes, migración `0014` abajo/arriba; 6 de frontend; E2E de administración y consulta.

### Added — Pantallas de la cartera de cheques (R4‑3)
- **R4 DONE:** aprobada por Enzo el 2026-10-09; PR #19 mergeado.
- **R4‑2 DONE:** aprobada por Enzo el 2026-10-08 tras verificar la regla de Banco en descubierto; PR #18 mergeado; `0013` congelada. R4‑3 no agrega migraciones.
- **`/rendiciones/cheques`:** cartera global con tipo, tipo de pago, banco, número, importe, librador, quién lo entregó, origen, emisión, pagadero desde, presentar hasta, estado y ubicación. Filtros por estado, tipo, banco, origen, pagadero, vencidos y vencen pronto; el estado derivado y la paginación los resuelve el backend (`GET /cheques` con `state`, `issuer_bank_id`, `payable`, `expired`, `expiring_soon`). En el teléfono, una tarjeta por cheque.
- **Vencen pronto:** setting `settlements.cheque_expiring_soon_days` (default 7). `ChequeOut` suma `expires_in_days`, `expiring_soon`, `location_label` y el depósito y la acreditación vigentes. Un cheque vencido muestra «Vencido» y no se puede seleccionar para depositar; uno no pagadero dice «Disponible para depósito desde…». No hay renovación.
- **Depósito y acreditación por lote:** selección múltiple desde la cartera, «Crear boleta de depósito» con cheques, total, banco, fecha, número de boleta y notas, y un resumen antes de confirmar; la acreditación usa el banco del depósito. Nada se deposita ni acredita solo.
- **Detalle `/rendiciones/cheques/{id}`:** estado (los 9), instrumento, origen con enlaces, documentos (ver, revertir) e historia desde `cheque_events`. Página de cada documento del ciclo (`/rendiciones/cheques/documentos/{tipo}/{id}`).
- **Rechazo** en tránsito o después de acreditado, con fecha, motivo bancario y responsable; avisa «El rechazo volverá a reconocer una deuda por $X a nombre de …» y, si estaba acreditado, «El banco será debitado por $X. Esto puede dejar la cuenta en descubierto.»; después, «Ver nuevo pendiente».
- **Devolución** solo admin, desde cartera, con motivo y responsable. No existe «Entregar cheque» (reservado a R6).
- **Cajas:** bloque «Valores — no disponibles para gastar» con Cartera y Cheques depositados (importe y cantidad, enlace a la lista filtrada), nunca sumado al dinero. «Banco en descubierto» con saldo negativo, explicación y enlaces al cheque y al movimiento de cada rechazo que lo causó (`AccountOut.overdraft_causes`), sin ajuste automático.
- **Rendición:** sección Cheques con carga (físico con «Recibí el cheque físicamente», ECHEQ declarado), efecto en la rendición («Justifica la rendición» / «Pendiente de verificación: bloquea el cierre»), verificar o rechazar la verificación, corregir la decisión (admin), corregir y anular.
- **Pendientes:** «Cheque» como tercer medio de cobro. Físico: Pendiente −X y Cartera +X con enlace al cheque creado; ECHEQ: queda declarado («Este ECHEQ todavía no fue verificado. El saldo pendiente continúa vigente.») con Verificar / Rechazar verificación. Un cheque mayor al saldo se bloquea en pantalla. El origen «Cheque #N» y los cobros con cheque enlazan al cheque.
- **Reversos** (admin) de depósito, acreditación, rechazo, devolución y cobro con cheque, con motivo y el aviso «La corrección se registrará en la fecha financiera original. El movimiento no se eliminará.»; `cheque_has_activity` y `pending_has_activity` se explican sin ofrecer ajustes alternativos.
- **Permisos e idempotencia:** viewer solo lee; operator carga, verifica, deposita, acredita, rechaza y cobra con cheque; admin además devuelve, revierte y corrige. Toda escritura usa `useWriteAction` (`client_request_id`, intento incierto persistido, mismo cuerpo al reintentar, doble envío bloqueado).
- **Arreglo:** el filtro «Todavía no pagaderos» se enviaba vacío (`payable=false` se descartaba).
- **Tests:** 7 de API (filtros, paginación, ubicación, vencimientos, setting, banco, causas del descubierto); 19 de frontend nuevos (lista, filtros, depósito con vencidos deshabilitados, detalle y permisos, rechazo con aviso de descubierto, devolución, reverso con `cheque_has_activity`, Valores, descubierto, cheques en rendición, cobro con cheque, ECHEQ en pendiente); E2E A–F (físico → cierre → depósito → acreditación; ECHEQ que bloquea el cierre; pendiente → cheque → rechazo → nuevo pendiente → efectivo; acreditación → rechazo → descubierto → ingreso; devolución; lista y detalle en el teléfono).

### Added — Ciclo financiero del cheque (R4‑2)
- **R4‑1 DONE:** aprobada por Enzo el 2026-10-07 con sus dos ajustes; PR #17 mergeado; `0011` y `0012` congeladas.
- **Documentos del ciclo** (migración `0013`, `settlements: cheque financial cycle`): `cheque_deposits` + ítems, `cheque_credits` + ítems, `cheque_rejections`, `cheque_returns`. Append‑only, cada uno con exactamente una operación del ledger, cambian solo para registrar su reverso. Operaciones `CHEQUE_DEPOSIT`, `CHEQUE_CREDIT`, `CHEQUE_REJECTION`, `CHEQUE_RETURN`.
- **Depósito:** una boleta es una operación con un par de patas por cheque (Cartera −X / Depositados +X, cada una con su `cheque_id`). Nunca un cheque vencido, ni siquiera un admin (`cheque_presentation_expired`, también en la base), ni uno aún no pagadero (`cheque_not_yet_payable`) o fuera de cartera (`cheque_not_in_portfolio`).
- **Acreditación**, también por lote: Depositados −X por cheque, Banco +total, en la cuenta del depósito (`bank_account_mismatch`).
- **Rechazo** (operator o admin) en tránsito (Depositados −X) o después de acreditar (Banco −X), siempre con Pendientes +X y un **pendiente nuevo** con responsable (el elegido, si no el repartidor de la rendición, si no el responsable del pendiente cobrado con ese cheque).
- **Banco en descubierto:** solo el rechazo de un cheque acreditado puede crear o profundizar un saldo negativo del Banco; los ingresos lo reducen; cualquier otro débito exige que todos los saldos de cierre de día desde su fecha sigan ≥ 0. El Banco sigue `allow_negative = false` y la base lo repite (`check_account_not_negative`). Cajas muestra «Banco en descubierto» (`overdrawn`, `overdrawn_label`).
- **Devolución** (admin, con motivo) de un cheque en cartera, incluido uno vencido: Cartera −X, Pendientes +X y un pendiente nuevo.
- **Pendientes generalizados:** `origin_type` `SETTLEMENT` · `CHEQUE_REJECTION` · `CHEQUE_RETURN` con FK reales y exactamente un origen; listado y detalle muestran el origen; filtro `origin_type`.
- **Cobrar un pendiente con cheque** (`POST /pending-collections/{id}/cheque-receipts`): físico atómico (Pendientes −X, Cartera +X); ECHEQ declarado no baja nada y al verificarlo revalida saldo (`pending_amount_exceeds_balance`); sin parcial ni saldo a favor.
- **Reversos** (admin, motivo) de depósito, acreditación, rechazo y devolución en la fecha del documento, atómicos con el documento y la anulación del pendiente creado; bloqueados con actividad posterior (`cheque_has_activity`, `pending_has_activity`).
- **Estados derivados** `CREDITED`, `REJECTED`, `RETURNED`; `presentation_expired` en la lista; `documents` en el detalle del cheque.
- **API:** `POST/GET /cheque-deposits`, `/cheque-credits`, `/cheques/{id}/rejection`, `/cheques/{id}/return`, sus `GET` y `/reverse`, y la verificación del ECHEQ recibido en un pendiente.
- **Tests:** API del ciclo, los 10 escenarios de descubierto, 8 tests directos contra PostgreSQL de `check_account_not_negative` (ingresos que reducen sin cancelar, débitos ordinarios y retroactivos rechazados, segundo rechazo que profundiza, SQL crudo), concurrencia (boleta doble, reintento, rechazo vs. reverso, dos ECHEQ, extracción vs. rechazo) e invariantes de base.

### Added — Modelo, cartera y cheques en rendición (R4‑1)
- **Catálogo de bancos de la plataforma** (migración `0011`, `platform: financial institutions catalog`): tabla `financial_institutions` por código BCRA (el entero oficial, sin formato de ceros como identidad), denominación oficial, origen `BCRA` o `MANUAL` y activa. Sembrada con el snapshot oficial de 59 entidades de la API de Cheques del BCRA (`/cheques/v1.0/entidades`, corte 2026-10-07); la API expone `bcra_code` entero y el cheque, `bank_bcra_code`. Un código oficial nunca cambia ni se borra (triggers); un admin de plataforma agrega una entidad faltante con motivo (`bank_code_taken` si el código existe) y activa o desactiva, auditado. `GET/POST/PATCH /api/v1/financial-institutions`.
- **Cheques** (migración `0012`, `settlements: cheques…`): tablas `cheques`, `cheque_events` (historia append-only, independiente de `audit_events`) y `settlement_closing_cheques` (qué puso en cartera cada cierre); columna `ledger_entries.cheque_id`; cuentas técnicas «Cartera de cheques» (`CHEQUE_PORTFOLIO`) y «Cheques depositados» (`CHEQUES_IN_TRANSIT`, preparada para R4‑2), sin negativo y fuera del dinero disponible; operaciones `CHEQUE_OPENING_BALANCE` y `CHEQUE_OWNER_CONTRIBUTION`.
- **Físico y ECHEQ, común y diferido:** `kind` y `payment_type` separados. Plazos como reglas del instrumento, fijos y sin setting: un común se presenta hasta `issue_date + 30`; un diferido exige `issue_date < payment_date <= issue_date + 360` (`deferred_term_exceeded`, también en la base) y se presenta hasta `payment_date + 30`. Un cheque vencido al recibirlo se rechaza (`cheque_presentation_expired`).
- **Identidad** (encapsulada en `cheques/identity.py`): físico por banco, cuenta, número y sucursal (o CBU); ECHEQ por su identificador electrónico o, si no se ve, por banco, CBU, número y CUIT del librador. Duplicado con identidad completa: `cheque_duplicate`. Incompleta: posible duplicado que exige confirmación con motivo, guardada en la historia. Bloqueo consultivo por banco y número más índices únicos parciales para la concurrencia.
- **En la rendición** (`/deliveries/{id}/cheques`): alta idempotente, corrección, anulación con motivo y verificación. Un físico se registra solo con «Recibí el cheque físicamente» (quién y cuándo); un ECHEQ queda `DECLARED`, no justifica y bloquea el cierre (`settlement_has_unverified_echeqs`) hasta verificarlo o rechazar su verificación (`VERIFICATION_REJECTED`, estado propio). Un admin corrige una decisión con motivo mientras el cheque no esté publicado. El tablero suma los cheques que justifican y cuenta los ECHEQ sin verificar.
- **Cierre:** una pata en Cartera de cheques por cheque, con su `cheque_id`; snapshot por cierre; el token de vista previa cambia con cualquier cambio material de un cheque. En una corrección, un cheque agregado no entra hasta el nuevo cierre y uno marcado para quitar sigue en cartera hasta entonces; solo se quita uno que sigue en cartera (`cheque_has_activity`).
- **Inmutabilidad:** con efecto financiero, importe, tipo, identidad, fechas y quién lo entregó no cambian (`cheque_published_immutable`, y la base lo exige); librador y notas los corrige un admin con motivo (`POST /cheques/{id}/descriptive`).
- **Altas administrativas** (admin): `POST /cheques/opening-balance` y `/cheques/owner-contribution`; un ECHEQ entra verificado y con identidad verificable.
- **Lectura:** `GET /cheques` (filtros por rendición, tipo, origen y en cartera), `GET /cheques/{id}` con eventos y cierres, `GET /cheques/summary` («Valores»: cartera y depositados). Los movimientos de Cajas muestran el `cheque_id` de cada pata.
- **Base de datos:** cada pata en una cuenta de cheques nombra su cheque y lo mueve entero; al commit cada cheque está entero en a lo sumo un lugar, y solo si es físico o ECHEQ verificado y no anulado; el snapshot de un cierre es exactamente sus patas en cartera; las altas administrativas mueven solo su propio cheque.
- **Tests:** los 40 pedidos para R4‑1 (API, invariantes de base, concurrencia y reglas unitarias) más el catálogo de bancos.

### Added — Pantallas de pendientes de cobro (R3‑3)
- **R3 DONE:** pendientes de cobro completos (R3‑1, R3‑2 y R3‑3 aprobados).
- **Pendientes dentro de la rendición** (`/rendiciones/repartos/{id}`): sección «Pendientes» con cliente, importe de carga, importe vigente, estado, saldo, responsable y fecha esperada. Con la rendición abierta, el operator agrega (responsable preseleccionado: el repartidor), corrige y anula con motivo. Durante una corrección, cada pendiente separa lo vigente de lo que aplicará el nuevo cierre («Vigente: $100.000 · Nuevo importe propuesto: $70.000», «Marcado para quitar en esta corrección. Sigue vigente por $100.000 hasta confirmar el nuevo cierre»); nunca se muestra anulado antes del nuevo cierre.
- **`/rendiciones/pendientes`:** por defecto Pendiente y Parcial, paginada en el backend, con cliente, rendición, repartidor, responsable, importe vigente, cobrado, resuelto, saldo, antigüedad, estado, alerta y fecha esperada. Filtros por cliente, repartidor, responsable, estado, antigüedad y «Solo en alerta». Un Parcial siempre muestra «Cobrado · Resuelto · Saldo». La alerta («En alerta · 2 días», con el saldo) y la fecha esperada vencida se muestran por separado.
- **`/rendiciones/pendientes/{id}`:** origen, estado financiero, cobros (medio, cuenta, fecha de negocio, quién y cuándo, reverso), resoluciones (partes empresa y empleados, motivo, reverso) e historia desde `pending_collection_events`, con enlaces a Cajas.
- **Registrar cobro** (operator y admin), desde el detalle o como acción rápida de la lista: relee el pendiente al abrir, ofrece «Cobrar saldo completo», solo cajas activas para efectivo y bancos activos para transferencia, y nunca acredita sin un paso de confirmación con cliente, saldo actual, importe, medio, cuenta y fecha de negocio.
- **Resolver saldo** (admin): explica cuándo usarlo, reparte entre la empresa y uno o varios empleados, muestra a resolver, asignado y falta asignar, y no confirma hasta la suma exacta. **Revertir** cobros y resoluciones (admin, con motivo), avisando que se corrige en la fecha original sin borrar el movimiento; `insufficient_funds` se explica sin ajustes automáticos. **Cambiar responsable** (admin) sin reabrir la rendición. A un operator no se le muestran estas acciones.
- **Alertas:** tarjeta «Pendientes en alerta» en el Inicio de Rendiciones (cantidad, saldo y «Ver pendientes» con el filtro de alerta) e insignia discreta con la cantidad junto a «Pendientes» en el menú, que deja de estar deshabilitado.
- **Horas de alerta editables:** `GET`/`PUT /settlements/pending-alert-settings` (lectura para todo el módulo, edición solo admin, de 1 a 720 horas, auditado) guardan `settlements.pending_alert_hours` en `app_settings`; se editan en la configuración del módulo («Alertar pendientes después de [24] horas»). `/configuracion` sigue mostrando el mismo valor.
- **Cajas:** el origen «Pendiente de cobro #N» de un cobro, una resolución o sus reversos enlaza al pendiente; Cajas sigue sin ofrecer revertirlos.
- **Idempotencia:** alta, cobro, resolución y reversos usan el mismo patrón que R1/R2 (un `client_request_id` por apertura del formulario, el mismo en cada reintento, intento incierto guardado hasta confirmarlo o descartarlo, sin doble envío). El hook de escritura de rendiciones se generalizó para servir a ambos documentos.
- **Tests:** 22 de frontend nuevos (111 en total) y 6 E2E nuevos: flujo principal ($100.000, cobro de $60.000 en efectivo, resoluciones de $20.000 a la empresa y a un empleado, reverso y historia), cobro total por transferencia, corrección rechazada por debajo de lo cobrado y luego cerrada, alerta en Inicio y menú, configuración de horas y uso en el teléfono. Un test de API más para las horas de alerta.

### Fixed
- **E2E en CI:** el navegador de Playwright corre en la zona horaria del negocio (`America/Argentina/Buenos_Aires`). En un runner en UTC, entre las 21:00 y las 24:00 de Buenos Aires los formularios mandaban la fecha de mañana y el backend la rechazaba como futura.

### Added — Cobros, resoluciones y alertas de pendientes (R3‑2)
- **Base de datos:** migración `0010` (`settlements: pending collection receipts and resolutions`). Tablas `pending_collection_receipts`, `pending_collection_resolutions` y `pending_resolution_allocations`, append-only: nada se borra y lo único que cambia en un cobro o una resolución es su reverso, una vez y con sus cuatro campos. Cuenta técnica «Incobrables» (`UNCOLLECTIBLE`, sin negativo), separada de Diferencias de rendición y fuera del tablero de Cajas. Operaciones `PENDING_COLLECTION` y `PENDING_WRITE_OFF`. Eventos `RECEIPT_RECORDED`, `RECEIPT_REVERSED`, `RESOLVED` y `RESOLUTION_REVERSED`, que apuntan a la fila sin duplicar importes. La base exige: cada fila coincide con su operación; ninguna de esas operaciones sin su fila; ningún reverso sin su fila marcada en el mismo commit; las partes de una resolución suman exactamente y coinciden con sus patas; lo aplicado nunca supera el importe vigente; con la rendición cerrada solo cambia el responsable.
- **Cobros** (operator): `POST /pending-collections/{id}/receipts`, idempotente. Efectivo a una caja, transferencia a un banco: Pendientes −X, Caja o Banco +X, en la fecha en que pagó el cliente (no anterior a la rendición ni futura). Parciales: de $100.000, $60.000 deja `PARTIAL` con $40.000 y $40.000 más lo deja `COLLECTED`. El saldo nunca se guarda.
- **Resoluciones** (admin, con motivo): `POST /pending-collections/{id}/resolutions`, total o parcial, a la empresa (Incobrables), a uno o varios empleados (su cuenta interna) o mixta, con la suma exacta de las partes. Idempotente.
- **Reversos** (admin, con motivo, idempotentes): `POST …/receipts/{rid}/reverse` y `…/resolutions/{rid}/reverse`, con `ledger.reverse_document_operation`. Llevan la fecha de negocio de la operación original y se validan contra los saldos desde esa fecha: revertir un cobro cuyo efectivo ya salió de la caja da `insufficient_funds`. Revertir una resolución también revierte la parte de cada empleado, aunque su cuenta quede negativa. Cajas no revierte cobros ni resoluciones (`operation_owned_by_document`).
- **Responsable después del cierre** (admin): `PATCH /pending-collections/{id}/responsible`, sin ledger ni reapertura, con evento y auditoría.
- **Con actividad, las reglas de R3‑1 quedan activas:** una corrección no baja el importe por debajo de lo aplicado, no anula el pendiente ni le cambia el cliente. Durante una corrección se cobra contra el importe vigente, y un cobro deja vieja la vista previa del cierre.
- **Lista global y alertas:** `GET /pending-collections` muestra por defecto `OPEN` y `PARTIAL`, con filtros por estado, cliente, repartidor, responsable, rendición, antigüedad y alerta, y por fila la rendición, el repartidor, lo vigente, cobrado, resuelto, saldo, antigüedad, alerta, fecha esperada vencida y cambio propuesto. `GET /pending-collections/summary`: cantidad y saldo de los pendientes en alerta (vigentes, con saldo y registrados hace más de `settlements.pending_alert_hours`, 24 por defecto), calculado al leer.
- **Frontend:** Cajas reconoce la cuenta «Incobrables» y las operaciones «Cobro de pendiente» y «Resolución de pendiente», y no ofrece revertirlas.
- **Tests:** 50 de API (los 55 pedidos, salvo los que van a la base o a concurrencia, más idempotencia de resoluciones y filtros), 6 de invariantes de la base (incluido el reverso huérfano por SQL y el cambio de responsable en SQL) y 2 de concurrencia ($70.000 + $70.000 sobre $100.000; cobro contra resolución).

### Added — Pendientes de cobro en la rendición y en el cierre (R3‑1)
- **Base de datos:** migración `0009` (`settlements: pending collections in settlement and close`). Tablas `pending_collections` (la carga del pendiente, con identidad estable entre versiones de la rendición), `settlement_closing_pendings` (qué publicó cada cierre por pendiente, append-only) y `pending_collection_events` (historia de dominio, append-only). Cuenta técnica «Pendientes de cobro» (`PENDING_COLLECTIONS`, sin negativo), fuera del tablero de Cajas. La base exige que un pendiente no se borre, que solo cambie con la rendición abierta, que un anulado no cambie más, que un cierre publique solo pendientes vivos de su rendición y que lo publicado sume exactamente su pata en el ledger.
- **Carga** (operator, rendición abierta, también durante una corrección): `POST /deliveries/{id}/pending-collections` (idempotente por `client_request_id`), `PATCH …/{pid}` y `POST …/{pid}/void` con motivo. Cliente en texto, importe, motivo, responsable (por defecto el repartidor; cualquier empleado activo si se elige) y fecha esperada opcional, no anterior a la rendición. Cada campo cambiado y la anulación quedan en `pending_collection_events` y en la auditoría.
- **Cierre:** los pendientes no anulados justifican la rendición y van a Pendientes de cobro. El ejemplo de Enzo: Cobranzas −1.000.000; Caja +800.000; Banco +100.000; Pendientes de cobro +100.000. El cierre congela por pendiente el importe y el cliente publicados; el cierre de una corrección reemplaza al anterior con efecto neto. El `preview_token` incluye cada pendiente (id, importe, cliente, responsable, anulado y aplicado).
- **Importe vigente durante una corrección:** es siempre el del cierre vigente. Cambiar el importe o marcar el pendiente para quitar durante una corrección no cambia lo vigente, ni el saldo, ni la lista global, hasta confirmar el nuevo cierre; la API lo informa aparte («Modificación pendiente de confirmar en la rendición», «Marcado para quitar en la corrección»). Un pendiente agregado en la corrección no está vigente hasta cerrar.
- **Reglas sobre lo aplicado** (decisión 8): la carga nunca baja de lo cobrado o resuelto (`pending_below_applied`), no se anula con actividad (`pending_has_activity`) ni cambia de cliente (`pending_customer_locked`), al editar y otra vez al cerrar con todo bloqueado. En R3‑1 todavía no hay acreditaciones, así que lo aplicado es cero.
- **Lectura:** cada rendición y su vista previa incluyen sus pendientes con estado derivado (`DRAFT`, `VOIDED`, `OPEN`, `PARTIAL`, `COLLECTED`, `RESOLVED`), importe vigente, saldo y cambio propuesto. `GET /pending-collections` lista los pendientes vigentes en Cajas y `GET /pending-collections/{id}` muestra lo publicado por cada cierre y su historial.
- **Tests:** 23 de API (los 20 pedidos, Casos A y B), 8 de invariantes de la base, 18 unitarios de estado y 1 de concurrencia (cierre contra cambio de un pendiente).

### Added — Pantallas de rendición de reparto (R2‑3)
- **`/rendiciones/repartos`:** rendiciones por fecha, repartidor y estado financiero (Sin cerrar, Cerrada, En corrección), con esperado, justificado y diferencia, paginadas en el backend. «Nueva rendición» (operator) pide fecha, repartidor con la función vigente ese día, importe esperado, referencia y notas; el número lo asigna el sistema y, si el repartidor ya tiene una rendición ese día, avisa y pide confirmarlo.
- **`/rendiciones/repartos/{id}`:** tablero fijo con los totales del backend (esperado, efectivo, transferencias verificadas, cheques, gastos, pendiente, justificado y diferencia). Conteo por billete solo con las denominaciones activas, caja sugerida editable y subtotal visual. Agregados con caja, usuario y hora, que se anulan con motivo y nunca se editan. Transferencias Declarada / Verificada / Rechazada con quién decidió y cuándo; una declarada muestra que bloquea el cierre; el operator verifica o rechaza y un admin corrige una decisión con motivo. Gastos por categoría; los anulados siguen a la vista con el motivo.
- **Cerrar rendición:** pide la vista previa, muestra sus importes, guarda su token, deja asignar la diferencia y exige «Confirmar cierre» (también con «Rendición balanceada — Diferencia $0»), enviando el mismo token. La diferencia se reparte entre uno o varios empleados (y la empresa, solo admin y con motivo), mostrando diferencia total, asignado y lo que falta; la confirmación queda bloqueada hasta la suma exacta. Si la rendición cambió (`settlement_preview_stale`), no reintenta: avisa, carga una vista previa nueva y pide confirmar otra vez.
- **Reabrir para corregir** (admin, con motivo) y banner «Esta rendición está siendo corregida. El cierre anterior continúa vigente en Cajas hasta que confirmes el nuevo cierre.». **Historial** en orden: creación, cierres, diferencias con sus asignaciones, reaperturas, reversos y nuevos cierres, armado con las tablas de dominio.
- **Idempotencia en pantalla:** cada alta usa el `client_request_id` creado al abrir el formulario; un pedido incierto (red, timeout, 5xx), incluido un cierre o una reapertura, queda guardado y al reabrir se ofrece reenviarlo igual o descartarlo con advertencia. Un segundo clic mientras se espera se ignora.
- **API:** `GET /api/v1/settlements/employees` (empleados activos, para asignar una diferencia sin acceso a la administración de empleados) y filtro `financial_state` en `GET /deliveries`.
- **Configuración de Rendiciones** (`/rendiciones/configuracion`): categorías de gastos. Un admin lista, crea, renombra, activa y desactiva; nada se borra. Una categoría desactivada deja de ofrecerse para gastos nuevos y los gastos ya cargados la conservan. Mantiene la normalización de nombres, el rechazo de duplicados (avisa si el duplicado está desactivado), la auditoría y los permisos (viewer y operator solo leen).
- **Menú:** «Rendiciones de reparto» y «Configuración del módulo» quedan habilitados.
- **Tests:** 24 de frontend, 3 de backend y 4 E2E (flujo completo de 18 pasos, vista previa vencida, lista en el teléfono y administración de categorías). Los E2E corren de a uno porque comparten el ledger.

### Added — Cierre y reapertura de rendiciones hacia el ledger (R2‑2)
- **Base de datos:** migración `0008` (`settlements: settlement close and reopen`). Cuentas técnicas Cobranzas de reparto, Gastos operativos y Diferencias de rendición; tipo `EMPLOYEE` con `accounts.employee_id` (una cuenta interna por empleado); operación `SETTLEMENT_CLOSE`; columnas de cierre vigente y reapertura en `settlements`; tablas `settlement_closings`, `settlement_differences` y `difference_allocations`. La base exige que las asignaciones sumen exactamente la diferencia, que una rendición tenga un solo cierre vigente y que una rendición cerrada apunte a su propio cierre; cierres y asignaciones no se modifican ni se borran y una diferencia solo se marca reemplazada.
- **Cerrar rendición** (`POST /deliveries/{id}/close`, operator): siempre explícito y confirmado, también con diferencia $0. En una transacción bloquea la rendición, recalcula todos los totales desde la base, exige que no queden transferencias `DECLARED`, valida la asignación de la diferencia y publica un `SETTLEMENT_CLOSE` con la fecha de la rendición: Cobranzas de reparto −esperado, cada caja + su efectivo, cada banco + sus transferencias verificadas, Gastos operativos + gastos, y la diferencia a las cuentas internas de los empleados o a Diferencias de rendición.
- **Faltante y sobrante:** se asignan a uno o varios empleados (operator, queda quién decidió y cuándo) o, solo con admin y motivo, a la empresa. Las cuentas internas se crean al primer uso; saldo positivo es lo que el empleado le debe a la empresa. Un sobrante nunca se asume de la empresa. Con diferencia cero no se crea ninguna diferencia.
- **Reabrir** (`POST /deliveries/{id}/reopen`, admin con motivo): sube la versión y descongela la carga sin tocar el ledger; el estado financiero pasa a `BEING_CORRECTED` y el cierre anterior sigue vigente en Cajas. El nuevo cierre publica juntos el reverso del anterior y el cierre nuevo (`replace_operation`), en la fecha original, validando solo el efecto neto: corregir de $1.000.000 a $1.000.500 necesita lugar para +$500 aunque el efectivo ya se haya depositado. La diferencia anterior queda reemplazada, nunca borrada.
- **Vista previa vinculante:** `closing-preview` devuelve un `preview_token`, la huella de todo lo que puede alterar el cierre (esperado, líneas de conteo con su caja, agregados vigentes, transferencias con su estado y banco, gastos vigentes, diferencia y patas). El cierre exige ese token y, si la rendición cambió desde la vista previa (aunque la diferencia sea la misma), responde `409 settlement_preview_stale` sin escribir nada. Vale también para el nuevo cierre después de una reapertura.
- **Reaperturas como dato de dominio:** tabla `settlement_reopenings` (append-only) con versión de origen y destino, cierre que siguió vigente, motivo, usuario y momento. `/history` se reconstruye desde cierres, reaperturas, diferencias y asignaciones, sin leer la auditoría.
- **Idempotencia y concurrencia:** el cierre se identifica por rendición y versión; repetirlo devuelve el mismo cierre y con otro contenido es `409 idempotency_conflict`. Orden de bloqueo fijo: rendición y luego cuentas por id.
- **Lectura:** `financial_state` (`NOT_CLOSED`, `CLOSED`, `BEING_CORRECTED`) con una explicación, cierre vigente y diferencia vigente con sus asignaciones en el detalle; `financial_state` en la lista; `GET /deliveries/{id}/closing-preview` (diferencia, impedimentos y patas) y `GET /deliveries/{id}/history` (cierres, reaperturas y diferencias de todas las versiones).
- **Errores:** `settlement_preview_stale`, `settlement_already_closed`, `settlement_not_closed`, `settlement_concurrent_change`, `declared_transfers_pending`, `difference_not_fully_allocated`, `difference_allocation_mismatch`, `company_allocation_requires_admin`, `reason_required`, `confirmation_required`, `invalid_allocation`, `idempotency_conflict`, `insufficient_funds`, sin detalles de PostgreSQL.
- **Ledger:** `replace_operation` en `ledger/service.py`; `reverse_operation` rechaza un cierre de rendición (`409 operation_owned_by_document`).
- **Cajas (frontend):** las cuentas técnicas y las internas de empleados no aparecen en el tablero; el detalle de un cierre muestra su rendición y no ofrece revertirlo.
- **Tests:** 57 de backend nuevos (los 29 pedidos, vista previa vinculante, historial de reaperturas, concurrencia, invariantes de la base y `replace_operation`) y 2 de frontend. Los tests de rendición cerrada de R2‑1 ahora cierran por el flujo real.

### Added — Rendiciones de reparto: alta y carga, sin ledger (R2‑1)
- **Base de datos:** migración `0007` (`settlements: delivery settlements intake`) con `settlements.settlements`, `cash_count_lines`, `cash_additions`, `settlement_transfers`, `transfer_status_events`, `expense_categories` y `expenses`. La base impide borrar filas de una rendición, editar un agregado (solo se anula), cambiar repartidor, fecha o número de una rendición, y cualquier cambio en la carga de una rendición `CLOSED`.
- **Más de una rendición por día:** `sequence_number` generado por el sistema bajo un advisory lock por repartidor y día, con UNIQUE (`type`, `employee_id`, `business_date`, `sequence_number`) como última barrera. Solo se elige un empleado activo con `settlements.delivery_driver` vigente ese día (`GET /drivers`). El alta es idempotente: el mismo `client_request_id` devuelve la misma rendición (200) y con otro contenido es `409 idempotency_conflict`. La respuesta trae las otras rendiciones del mismo día para que la pantalla avise.
- **Conteo por denominación** con destino por línea (Caja principal o Caja de cambio), reemplazable mientras la rendición está abierta y auditado. Las líneas copian código y valor de la denominación, así que cambiar o desactivar la configuración no altera conteos anteriores.
- **Denominaciones configurables:** parámetro `settlements.cash_denominations` (`GET`/`PUT /cash-denominations`, edición solo admin y auditada) con código estable, valor, activo y caja sugerida. Arranca con $20.000, $10.000, $2.000 y $1.000 (sugeridos a Caja principal) y $500, $200 y $100 (a Caja de cambio); sin monedas ni billetes de menos de $100. Un código no se borra ni cambia de valor: se desactiva.
- **Agregados:** importe, caja, descripción opcional, usuario y hora; nunca modifican el conteo y se anulan con motivo, conservando quién y cuándo.
- **Transferencias** `DECLARED` / `VERIFIED` / `REJECTED`: solo las verificadas justifican dinero. El operador verifica o rechaza (con motivo); un admin corrige o deshace una decisión con motivo. Cada decisión queda en `transfer_status_events`.
- **Gastos** con categorías editables por un admin (sin categorías fijas en código), corrección mientras la rendición está abierta y anulación con motivo.
- **Tablero calculado por el backend:** esperado, efectivo contado y agregado por caja, transferencias por estado, cheques y pendientes (en 0 hasta R4 y R3), gastos, justificado y diferencia con su tipo (faltante, sobrante o sin diferencia). También en la lista de rendiciones.
- **API** bajo `/api/v1/settlements` (`/deliveries`, `/drivers`, `/expense-categories`, `/cash-denominations`), con `viewer` que lee, `operator` que carga y `admin` que corrige decisiones y configura. Escrituras sobre una rendición cerrada: `409 settlement_closed`.
- **Plataforma:** `set_setting` para guardar el valor de un parámetro validado por su dueño; `/configuracion` muestra legible un parámetro que es una lista.
- **Tests:** 39 de backend nuevos: los 19 pedidos para R2‑1, concurrencia de la secuencia, invariantes de la base con SQL directo, permisos y errores; uno de frontend.

### Added — Pantalla Cajas de Rendiciones (R1‑3)
- **`/rendiciones/cajas`:** tarjetas de Caja principal, Caja de cambio, Banco y cuentas de aporte de socios con el saldo que devuelve la API (formato argentino, `tabular-nums`); las cuentas técnicas Saldo inicial y Ajustes no aparecen en el tablero. Movimientos de la cuenta elegida, del más reciente al más antiguo y paginados en el backend, con fecha de negocio, tipo, descripción, importe con signo, usuario, fecha y hora de registro, origen, marca de revertida y acceso al detalle.
- **Acciones por rol:** `operator` mueve entre cajas, deposita y extrae del banco; `admin` además carga saldo inicial, registra aportes y devoluciones de socios, crea cuentas de aporte y hace ajustes (separados como operación administrativa). Los botones que el usuario no puede usar no se muestran.
- **Formularios** con `client_request_id` creado al abrir y reusado en reintentos (también tras errores de red), `business_date` explícita, envío bloqueado mientras se espera, importes escritos a la argentina (`1.500,50`) y mensajes claros para `insufficient_funds` (con la fecha histórica si corresponde), `idempotency_conflict`, `operation_already_reversed`, `account_inactive`, `account_name_taken`, `invalid_legs`, `future_business_date` y `reason_required`.
- **Operaciones sin confirmar:** si una operación termina en error de red, timeout o 5xx, su pedido exacto (endpoint, cuerpo con el mismo `client_request_id` y un resumen legible) queda en `sessionStorage` por formulario y usuario. Al reabrir el formulario se ofrece «Reintentar la misma operación» (mismo id, mismo cuerpo) o descartarla tras una advertencia; el tablero las lista. Una respuesta definitiva la borra.
- **`Dialog` accesible:** atrapa el foco (Tab y Shift+Tab no salen del panel y el foco que escapa vuelve), mantiene Escape, título accesible y devolución del foco al disparador.
- **Rol del módulo en la barra superior:** dentro de un módulo se muestra el rol efectivo en ese módulo (Lector, Operador, Administrador; el admin de plataforma es Administrador en todos); en páginas de plataforma, el rol de plataforma.
- **Detalle de operación** (`/rendiciones/cajas/operaciones/{id}`) con sus patas, cuentas técnicas incluidas, autor, fechas, reverso u operación original; **Revertir operación** con confirmación y motivo obligatorio.
- **API:** los movimientos de una cuenta incluyen `created_by_name` (campo nuevo, compatible).
- **Tests:** 21 de frontend (saldos, permisos, formularios, estados, reintento con el mismo id, errores, detalle, reverso) y E2E del flujo completo con admin, operador y lector (desktop) más la vista móvil.

### Added — API de cajas de Rendiciones (R1‑2)
- **Endpoints** bajo `/api/v1/settlements`: lectura de cuentas con saldo (a hoy o a una fecha), cuenta, movimientos paginados con filtro de fechas y detalle de operación con sus patas (`viewer`); traspaso entre cajas, depósito y extracción bancaria (`operator`); saldo inicial, aporte y devolución a socio, ajuste con motivo, reverso y alta de cuenta de socio (`admin`).
- **Idempotencia por HTTP:** cada operación lleva `client_request_id` (UUID); `201` cuando se registra, `200` con la misma operación al reintentar, `409 idempotency_conflict` si el id llega con otro contenido.
- **Errores** con el contrato estándar (`insufficient_funds`, `account_inactive`, `operation_already_reversed`, `invalid_legs`, `account_name_taken`, `forbidden`…). Si la base rechaza una operación al confirmarla, la API responde `409 invalid_ledger_operation` sin detalles de PostgreSQL.
- **Cuentas de socio:** migración `0006` (`settlements: account name key`) agrega `name_key`, el nombre sin mayúsculas, acentos ni espacios repetidos, único entre todas las cuentas (activas o de baja): «Juan Pérez» y «juan  perez» no pueden coexistir. Alta auditada (`settlements.account.created`).
- **Importes** en las respuestas siempre como texto con dos decimales (`"1500.00"`).
- **Tests:** permisos por endpoint y rol, idempotencia por HTTP, errores y validaciones, saldo insuficiente actual e histórico, cuentas de socio duplicadas, backfill de `name_key`.

### Added — Núcleo del ledger de Rendiciones (R1‑1)
- **Base de datos:** migración `0005` (`settlements: ledger core`) con `settlements.accounts`, `financial_operations` y `ledger_entries`, y las cuentas del sistema Caja principal, Caja de cambio, Banco (las tres sin saldo negativo), Saldo inicial y Ajustes. La base garantiza al commit que cada operación tiene al menos dos patas que suman cero y que ninguna cuenta sin negativo permitido queda en rojo, ni hoy ni al cierre de un día pasado afectado por una operación retroactiva; operaciones y patas no admiten UPDATE ni DELETE; una caja no puede habilitar negativo; ajustes y reversos exigen motivo; una operación se revierte una sola vez.
- **Servicio de operaciones** (`app/modules/settlements/ledger/service.py`), única puerta de escritura del ledger: `post_operation` y `reverse_operation` en la transacción de quien llama, con rol mínimo y forma de patas por tipo (`ledger/rules.py`), idempotencia por `client_request_id` + huella SHA‑256 del comando (`409 idempotency_conflict` si el mismo id llega con otro contenido), bloqueo `FOR NO KEY UPDATE` en orden de id de las cuentas que pierden valor (`409 insufficient_funds`), auditoría `settlements.operation.posted` / `.reversed` con `{action, before, after}`. Lectura: saldos por cuenta (a hoy o a una fecha de negocio) y movimientos paginados con su reverso.
- **ADR 008:** idempotencia, concurrencia y única puerta de escritura del ledger.
- **Tests:** servicio contra PostgreSQL, invariantes de la base escribiendo SQL directo, concurrencia con dos transacciones (sin sobregiro, sin duplicados, sin deadlock), reglas y huella (unit), guardia de única puerta sobre el código de `app/`, migración up/down/up y cuentas sembradas.

### Added — Roles por módulo y esqueleto de Rendiciones (R0, PR 3)
- **Roles por módulo (Etapa 1):** migración `0003` con `user_module_roles` (`viewer < operator < admin`, único por usuario y módulo); los `viewer` existentes conservan `viewer` en Comercial. El administrador de plataforma es `admin` en todos los módulos; los demás usuarios ven solo los módulos asignados. `require_module_access` admite `operator`. CLI `grant-module-role` / `revoke-module-role`, auditados con antes/después.
- **Módulo Rendiciones (`settlements`):** registrado en backend y frontend; migración `0004` crea el schema `settlements` vacío; `GET /api/v1/settlements/status` (rol del usuario, 403 sin acceso); parámetro `settlements.pending_alert_hours` (24); función de empleado `settlements.delivery_driver` (Repartidor). Alembic compara todos los schemas (`include_schemas`).
- **Frontend:** `/rendiciones` con el logo oficial (versión web recortada, fondo transparente, `frontend/public/brand/districom-rendiciones.png`) y navegación por fases R1–R8 deshabilitada; home de plataforma con selector de módulos (con un solo módulo redirige); menú para cambiar de módulo bajo el wordmark; pantalla "sin acceso" para rutas de módulos sin rol.
- **Tests:** acceso por rol y módulo, migración de roles, CLI, configuración por módulo, selector y bloqueo de rutas; E2E de selector, cambio de módulo y usuario sin acceso a Rendiciones.

### Changed
- La home `/` deja de redirigir siempre a Comercial: muestra los módulos del usuario cuando tiene más de uno.

### Added — Empleados en plataforma (R0, PR 2)
- **Base de datos:** migración `0002` (`platform: employees and employee functions`): `employees` (identidad única, baja lógica, IDs externos con unicidad parcial) y `employee_functions` (períodos con vigencia; exclusion constraint que impide solapar la misma función y CHECK de rango).
- **Backend:** paquete `app/platform/parties/` con servicio, API `/api/v1/employees` (listar con búsqueda, estado, función y paginación; alta; edición; baja lógica que cierra funciones vigentes; reactivación; asignar y cerrar funciones; códigos de función) solo para administradores de plataforma. Registro de funciones por módulo vía `ModuleSpec.employee_functions` (Comercial registra `commercial.salesperson`). `has_function()` para que los módulos validen funciones por fecha.
- **Auditoría:** helper `record_change` con la convención `{action, before, after}` (ADR 007); el teléfono nunca se audita, solo `phone_changed`.
- **Frontend:** pantallas **Empleados** (`/empleados`, `/empleados/nuevo`, `/empleados/[id]`) con historia de funciones, visibles en la navegación solo para administradores de plataforma.
- **Tests:** API, reglas e invariantes de base de empleados; registro de funciones; componentes de frontend; E2E de alta → función → baja.

### Added — Módulo Rendiciones aprobado (ADR 007)
- **Documentación:** ADR 007 registra el segundo módulo, **Rendiciones** (`settlements`, `/rendiciones`): empleados y roles por módulo adelantados a plataforma, clientes como texto + `customer_id` opcional hasta que exista el maestro, ledger propio (entradas inmutables, operaciones balanceadas e idempotentes, reversos, sin saldos editables), alertas internas de pendientes y logo oficial del módulo. `ARCHITECTURE.md` v0.3 (§4.6 ledger, roles Etapa 1, selector de módulos), `DATA_MODEL.md` v0.3 (`user_module_roles`, `employees` y `employee_functions` en R0, §13 modelo conceptual de Rendiciones), `ROADMAP.md` v0.4 (carril Rendiciones R0–R9, PL‑1 en DONE, PL‑2 dividido), `CLAUDE.md`, `PLAN.md §13`, README.
- **Marca:** logo oficial de DistriCom Rendiciones en `docs/brand/districom-rendiciones-original.png` y sus reglas de uso en `docs/BRAND.md`.

### Changed — Plataforma modular (ADR 006)
- **Documentación:** DistriCom pasa a describirse como plataforma modular (núcleo compartido + módulos) con Inteligencia Comercial como único módulo en desarrollo. ADR 006; `ARCHITECTURE.md` v0.2 (estructura `platform/` + `modules/`, regla de dependencias, excepción analítica acotada al módulo, patrón para agregar módulos, acceso por módulo en etapas); `CLAUDE.md`, `ROADMAP.md` (carril Plataforma), README.
- **Backend reorganizado:** `auth`, `audit`, `settings_store` (ahora `settings`) y `sources` pasan a `app/platform/`; `app/modules/` aloja los módulos. Sin cambios de comportamiento, tablas ni endpoints.
- **Configuración por scope:** parámetros con claves `platform.*` (moneda, inicio de semana) y `commercial.*` (los 14 de `METRICS.md §6`), cada scope con defaults y etiquetas junto a su dueño; `GET /api/v1/settings` devuelve secciones según los permisos del usuario y la pantalla Configuración muestra "General" e "Inteligencia Comercial". La zona horaria de negocio queda solo como variable de entorno `BUSINESS_TIMEZONE` (ya no figura como parámetro).
- **Acceso por módulo (Etapa 0):** `require_module_access(módulo, rol mínimo)` y `GET /auth/me` con `modules: [{key, name, role}]`, derivados del rol de plataforma; el módulo comercial se monta en `/api/v1/commercial` (sin endpoints todavía).
- **Frontend modular:** Inteligencia Comercial vive bajo `/comercial` (Inicio y la navegación del módulo); `/` redirige al módulo; la sidebar muestra el nombre del módulo, su navegación y las páginas de plataforma (Configuración); la sección "Comercial" pasa a llamarse "Equipo y clientes"; título de la app y login dicen "DistriCom".
- **Límites verificados en CI:** `import-linter` (capas api → modules → platform → db → core e independencia entre módulos) y reglas `no-restricted-imports` de ESLint en el frontend.
- **Modelo de datos (`DATA_MODEL.md` v0.2, aún no implementado):** ownership por plataforma/módulo y schema `commercial`; `employees` + `employee_functions` (identidad única y funciones con historia) reemplazan a `salespeople`; identidad de `customers` en plataforma con `commercial.customer_profiles` para segmentación y derivados; rutas documentadas como rutas de preventa; catálogo `suppliers` diferido; tipos de import y de mapping extensibles por registro en lugar de CHECK.

### Added
- `docs/DATA_INTAKE.md`: exportaciones reales que hacen falta de AXUM y STORE SYS, período recomendado y qué se valida en cada archivo, como entrada a la Fase 1.

### Changed
- `PLAN.md` y `ROADMAP.md`: Fase 0 en DONE; Fase 1 en preparación (análisis de datos reales, sin implementación).

## [0.1.0] — 2026-10-02 · Fase 0

### Added
- **Marca DistriCom:** paleta oficial como design tokens, Manrope SemiBold para marca y títulos, Inter para la interfaz, wordmark vectorial (color, negativo, monocromo), ícono DC, favicon y app icons, guía `docs/BRAND.md`.
- **Métricas:** `route.schedule_compliance` (cumplimiento de visitas programadas, por visita cliente‑día) separada de `route.coverage` (cobertura de cartera, por cliente único), con drill‑downs distintos y escenarios verificables a mano para la Fase 3.
- **Arquitectura:** excepción documentada para que `analytics/` lea el modelo canónico directamente (solo lectura); importación dividida en lectores por formato y adaptadores por sistema, para sumar `.xls` o APIs sin tocar la lógica.
- **Backend (FastAPI):** configuración por variables de entorno que falla al arrancar si falta `DATABASE_URL` o `SECRET_KEY`; logging JSON con `request_id` por request; errores normalizados `{code, message, details, request_id}` que nunca devuelven los datos enviados; `GET /api/v1/health` que verifica la base (503 si está caída).
- **Base de datos:** SQLAlchemy 2 + Alembic. Migración `0001` con `users`, `user_sessions`, `app_settings`, `audit_events` y `source_systems` (AXUM, STORE_SYS, MANUAL, DEMO), más extensiones `citext` y `btree_gist`.
- **Autenticación:** usuarios locales con Argon2id; sesiones server-side (solo se guarda el hash del token) en cookie HttpOnly/SameSite=Lax; expiración por inactividad (8 h) y absoluta (7 días); límite de intentos de login; roles `admin` y `viewer`; protección CSRF por header; auditoría de logins; CLI `create-admin`.
- **Parámetros comerciales:** los 17 defaults de `METRICS.md §6` en código, con overrides en `app_settings`; `GET /api/v1/settings` (solo admin).
- **Frontend (Next.js 16):** tokens de diseño con colores funcionales, componentes base, layout con sidebar jerárquica (módulos futuros deshabilitados con su fase), login con redirección segura, logout, página Inicio con estado vacío y página Configuración con los parámetros.
- **Calidad:** 29 tests de backend contra PostgreSQL real, 13 tests de frontend, 8 E2E (desktop y móvil); ruff, mypy strict, eslint, prettier, tsc.
- **Infraestructura:** Docker Compose (db, backend, frontend), Dockerfiles sin root, CI en GitHub Actions (lint, tipos, tests, build, E2E y smoke test de Compose), scripts de backup y restore de prueba.
- **Documentación:** README completo, ADRs 001–005, `docs/TESTING.md`, `docs/SECURITY.md`, `docs/UX_GUIDELINES.md`.
- Documentos de planificación de Fase 0: guía operativa (`CLAUDE.md`), plan con riesgos y decisiones pendientes (`PLAN.md`), arquitectura (`ARCHITECTURE.md`), modelo de datos (`DATA_MODEL.md`), catálogo formal de métricas con IDs estables (`METRICS.md`) y roadmap de 12 fases (`ROADMAP.md`).
