"""The synthetic files of the demo, with the structure of the real exports (docs/IMPORTS.md §3.2-§3.6): the same
sheet names, the raw field names in row 1, codes as numbers, dates as dates; AXUM grouped by «Vendedor: NN» with
every cell as text. XLSX for all of them: the readers take any format, the adapters only look at the headers.

No value comes from a real file: names are built from invented words, CUITs are the empty placeholder STORE SYS
writes, addresses are «CALLE DEMO N»."""

import io
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

from openpyxl import Workbook

NO_CUIT = "  -        -"
CUSTOMER_HEADER = ["codigo", "fantasia", "razons", "direccion", "telefono", "cuit", "zona", "vend"]
ARTICLE_HEADER = ["codart", "desart", "precio"]
DOCUMENT_HEADER = ["fechor", "nommov", "nombre", "codcli", "netosa", "total", "descue", "fechas"]
SALES_HEADER = [
    "codigo",
    "descripcion",
    "cantidad",
    "rubro",
    "cod_cliente",
    "cliente",
    "vendedor",
    "zona",
    "fecha",
    "lista_de_precios",
]
AXUM_HEADER = [
    "",
    "Cliente Id",
    "Nombre",
    "Direccion",
    "Compro?",
    "Fecha y Hora Subida",
    "Hora Ini.",
    "Hora Fin.",
    "Minutos",
]


def _book(sheet_name: str, rows: Sequence[Sequence[Any]]) -> bytes:
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = sheet_name
    for row in rows:
        sheet.append(list(row))
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def customers_file(rows: Sequence[Sequence[Any]]) -> bytes:
    return _book("clientes", [CUSTOMER_HEADER, *rows])


def articles_file(rows: Sequence[Sequence[Any]]) -> bytes:
    return _book("lista de articulos", [ARTICLE_HEADER, *rows])


def documents_file(rows: Sequence[Sequence[Any]]) -> bytes:
    return _book("comprobantes emitidos", [DOCUMENT_HEADER, *rows])


def sales_file(rows: Sequence[Sequence[Any]]) -> bytes:
    return _book("ventas", [SALES_HEADER, *rows])


def axum_visit(code: str, name: str, result: str, day: date, minute: int) -> list[str]:
    """One row of the report: the visit starts `minute` minutes after 8:00 (wrapping within the working day, for a
    large demo) and lasts half a minute."""
    minute %= 14 * 60
    start = datetime(day.year, day.month, day.day, 8 + minute // 60, minute % 60)
    return [
        "",
        code,
        name,
        "CALLE DEMO",
        result,
        f"{day:%d/%m/%Y} {start.hour:02d}:{start.minute:02d}:30",
        f"{start:%H:%M}:00",
        f"{start:%H:%M}:30",
        "0:30",
    ]


def axum_file(groups: Sequence[tuple[str, Sequence[Sequence[str]]]]) -> bytes:
    """`groups`: (salesperson code, rows) in order, written as AXUM writes them."""
    rows: list[Sequence[Any]] = [AXUM_HEADER]
    for index, (salesperson, visits) in enumerate(groups):
        if index:
            rows.append([None] * len(AXUM_HEADER))
        rows.append([f"Vendedor: {salesperson}"])
        rows.extend(visits)
    return _book("Data", rows)
