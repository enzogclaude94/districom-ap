"""Hand-verifiable documents for the money metrics of F2.1 (METRICS.md v0.2 §4.1-§4.2).

Executable specification: the analytics tests import these documents through the real STORE SYS import and compare the
metrics with `expected`. Do not change an expected value without changing METRICS.md in the same commit.

DAY (a Friday) has, in the commercial universe: FACTURA A 1.000,00 + FACTURA B 500,00 + two counter tickets
(COMP. INTERNO X, Enzo F2.0 D1) 300,00 and 200,00 - a return 100,00 - a credit note 50,00 = 1.850,00 over 4 sale
tickets → 462,50. Outside it: a receipt (total 9.999,00) and a FACTURA without letter (punto de venta 0000, net 0,
total 777,00), which stays UNCLASSIFIED (D2) and is shown in quality. Without the counter tickets the day would be
1.350,00 over 2 tickets → 675,00.
"""

from datetime import date, timedelta
from decimal import Decimal

DAY = date(2026, 10, 23)  # a Friday: a business day
PREVIOUS_DAY = DAY - timedelta(days=1)

CUSTOMERS = ((1, "CLIENTE SINTETICO UNO"), (2, "CLIENTE SINTETICO DOS"))

# (nommov, codcli, netosa, total, day). codcli 0 = Consumidor Final: a document without a customer.
DAY_DOCUMENTS: tuple[tuple[str, int, Decimal, Decimal, date], ...] = (
    ("FACTURA A 0003-00000001", 1, Decimal("1000.00"), Decimal("1210.00"), DAY),
    ("FACTURA B 0003-00000002", 2, Decimal("500.00"), Decimal("605.00"), DAY),
    ("COMP. INTERNO X 0002-00000003", 0, Decimal("300.00"), Decimal("363.00"), DAY),
    ("COMP. INTERNO X 0002-00000004", 1, Decimal("200.00"), Decimal("242.00"), DAY),
    ("DEVOLUCION X 0002-00000005", 1, Decimal("100.00"), Decimal("-100.00"), DAY),
    ("NOTA DE CREDITO A 0003-00000006", 2, Decimal("50.00"), Decimal("-60.50"), DAY),
    ("RECIBOS X 0002-00000007", 1, Decimal("0"), Decimal("9999.00"), DAY),
    ("FACTURA  0000-00000008", 1, Decimal("0"), Decimal("777.00"), DAY),
)

# One more business day before DAY, for comparisons and series: 1.000,00 over 1 ticket.
PREVIOUS_DAY_DOCUMENTS: tuple[tuple[str, int, Decimal, Decimal, date], ...] = (
    ("FACTURA A 0003-00000009", 1, Decimal("1000.00"), Decimal("1210.00"), PREVIOUS_DAY),
)

EXPECTED_DAY = {
    "money.net_sales": Decimal("1850.00"),
    "money.invoice_count": 4,
    "money.avg_ticket": Decimal("462.50"),
    "money.returns": Decimal("150.00"),
    "quality.unclassified_documents": 1,
    "quality.unclassified_net": Decimal("0.00"),
    "quality.documents_customer_resolved": Decimal("0.8333"),  # 5 of the 6 universe documents have a customer
    "quality.documents_days_loaded": Decimal("1.0000"),
}

# The same day where COMP. INTERNO X is still UNCLASSIFIED (a database seeded before F2.1, until an admin reclassifies).
EXPECTED_DAY_BEFORE_RECLASSIFICATION = {
    "money.net_sales": Decimal("1350.00"),
    "money.invoice_count": 2,
    "money.avg_ticket": Decimal("675.00"),
    "quality.unclassified_documents": 3,
    "quality.unclassified_net": Decimal("500.00"),  # weight 500 / (1.500 + 500) = 0,25 → coverage 0,75: UNRELIABLE
}

# DAY compared with PREVIOUS_DAY: (1.850 - 1.000) / 1.000 = 0,85; tickets (4 - 1) / 1 = 3; ticket (462,50 - 1.000) /
# 1.000 = -0,5375.
EXPECTED_VARIATION = {
    "money.net_sales": (Decimal("1000.00"), Decimal("0.8500")),
    "money.invoice_count": (1, Decimal("3.0000")),
    "money.avg_ticket": (Decimal("1000.00"), Decimal("-0.5375")),
}
