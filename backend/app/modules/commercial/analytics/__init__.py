"""Read-only analytics of Inteligencia Comercial (METRICS.md v0.2, F2.1).

Money comes only from `documents` (classified by `document_types`); volume and product will come only from `sale_lines`
(F2.2). The two are never mixed row by row. Every metric is defined once in `metrics/registry.py` with the same `id` as
in METRICS.md; the API, the series and the drill-downs all read it from there. Nothing here writes.
"""
