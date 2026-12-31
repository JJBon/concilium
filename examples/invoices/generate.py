"""Write the made-up invoices example: a customer master file and four transaction files.

    python examples/invoices/generate.py [OUT_DIR]

Deterministic (a fixed seed): the committed files are this script's output, and a test checks
that they still are. Every company name, tax id, number and amount is invented; tax ids use the
999 range, which no real register here issues. The files:

- ``customers.csv``: the customer master, one row per customer, the tax id written as digits;
- ``invoices.csv``: invoices, each to a customer by tax id;
- ``invoice_lines.csv``: the invoices' lines, each an item and an amount;
- ``credit_notes.csv``: credit notes, each reversing (part of) one invoice, by invoice number;
- ``accruals.csv``: month-end accruals per customer, with the invoice that settled each one
  once it has been invoiced.

The planted hazards (see answers.json) are:

- the tax id is written three ways outside the master file: ``999.000.013``, ``999 000 013``
  and ``999000013`` (it matches only once the separators are removed, issue #16);
- two customers with the same name and different tax ids (they must not merge);
- one item on 500 invoice lines (a hub fed from a transaction file, issue #17);
- credit notes point to an invoice by its number, written in lower case on a few: a
  transaction that refers to another transaction (issue #22);
- accruals not yet invoiced have no invoice number;
- one credit note names an invoice number that no invoice has.
"""

from __future__ import annotations

import csv
import random
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

SEED = 20261231
CUSTOMERS = 60
INVOICES = 400
ITEMS = 150
LINES_OF_THE_BUSY_ITEM = 500
OTHER_LINES = 1000
CREDIT_NOTES = 40
ACCRUALS = 120

WORDS = """
    Alder Birchwood Copperfield Dunmore Elmstead Fernhill Glasswing Hollowell Ironvale
    Juniper Kestrel Larkspur Millbrook Northgate Oakmere Pinecrest Quillon Rookwood
    Saltmarsh Thistledown Umberly Vantor Willowby Yewdale Zephyrine
""".split()
TRADES = """Tiles Paper Freight Textiles Hardware Optics Ceramics Pumps Seeds Lamps Cables Glass""".split()
FORMS = ["SAS", "Ltda", "SA"]
CITIES = ["Northbury", "Eastwick", "Southmoor", "Westfold", "Midvale"]
CUSTOMER_COLUMNS = ["customer_no", "name", "tax_id", "city", "updated_at"]
INVOICE_COLUMNS = ["invoice_no", "customer_tax_id", "issued_on", "due_on", "total"]
LINE_COLUMNS = ["line_id", "invoice_no", "item_code", "quantity", "unit_price", "amount"]
CREDIT_COLUMNS = ["credit_note_no", "invoice_no", "customer_tax_id", "issued_on", "amount"]
ACCRUAL_COLUMNS = ["accrual_id", "customer_tax_id", "period_end", "amount", "invoice_no"]
BUSY_ITEM = "SKU-4242"


def tax_id(n: int) -> str:
    """A made-up tax id in the 999 range, as digits."""
    return f"999{n:06d}"


def written(t: str, rng: random.Random) -> str:
    """The tax id as another system writes it: with dots, with spaces, or as digits."""
    r = rng.random()
    if r < 0.6:
        return f"{t[:3]}.{t[3:6]}.{t[6:]}"
    if r < 0.85:
        return f"{t[:3]} {t[3:6]} {t[6:]}"
    return t


def _day(rng: random.Random, start: date, end: date) -> date:
    return start + timedelta(days=rng.randrange((end - start).days + 1))


def _stamp(d: date, rng: random.Random) -> str:
    t = datetime(d.year, d.month, d.day, rng.randrange(8, 18), rng.randrange(60))
    return t.strftime("%Y-%m-%d %H:%M:%S")


def _money(x: float) -> str:
    return f"{x:.2f}"


def build() -> dict[str, list[dict[str, str]]]:
    rng = random.Random(SEED)
    names = [f"{w} {t}" for w in WORDS for t in TRADES]
    rng.shuffle(names)
    ids = rng.sample(range(1, 999_999), CUSTOMERS)
    customers = []
    for i in range(1, CUSTOMERS + 1):
        name = f"{names[i]} {FORMS[i % 3]}"
        if i == 41:  # the same name as customer 12, another company (another tax id)
            name = customers[11]["name"]
        customers.append(
            {
                "customer_no": f"C{i:04d}",
                "name": name,
                "tax_id": tax_id(ids[i - 1]),
                "city": rng.choice(CITIES),
                "updated_at": _stamp(_day(rng, date(2025, 1, 1), date(2025, 12, 31)), rng),
            }
        )

    # invoices: every one to a customer of the master file, the tax id written another way
    invoices = []
    for k in range(1, INVOICES + 1):
        c = rng.choice(customers)
        issued = _day(rng, date(2026, 1, 2), date(2026, 11, 30))
        invoices.append(
            {
                "invoice_no": f"FV-{k:05d}",
                "customer_tax_id": written(c["tax_id"], rng),
                "issued_on": issued.isoformat(),
                "due_on": (issued + timedelta(days=rng.choice([30, 30, 45, 60]))).isoformat(),
                "total": "0.00",
            }
        )

    # lines: one item on 500 of them, the rest among the other items
    items = [f"SKU-{1000 + k}" for k in rng.sample(range(1, 3000), ITEMS - 1)]
    codes = [BUSY_ITEM] * LINES_OF_THE_BUSY_ITEM + [rng.choice(items) for _ in range(OTHER_LINES)]
    rng.shuffle(codes)
    lines, totals, count = [], {}, {}
    for code in codes:
        inv = invoices[rng.randrange(INVOICES)]["invoice_no"]
        count[inv] = count.get(inv, 0) + 1
        qty = rng.choice([1, 1, 2, 3, 5, 10])
        price = rng.choice([12.5, 19.9, 45.0, 80.0, 120.0, 250.0])
        amount = round(qty * price, 2)
        totals[inv] = round(totals.get(inv, 0.0) + amount, 2)
        lines.append(
            {
                "line_id": f"{inv}-{count[inv]:02d}",
                "invoice_no": inv,
                "item_code": code,
                "quantity": str(qty),
                "unit_price": _money(price),
                "amount": _money(amount),
            }
        )
    lines.sort(key=lambda r: r["line_id"])
    for inv in invoices:
        inv["total"] = _money(totals.get(inv["invoice_no"], 0.0))

    # credit notes: each reverses part of one invoice; a few write its number in lower case,
    # and one names a number that no invoice has
    by_no = {i["invoice_no"]: i for i in invoices}
    credited = rng.sample([i for i in invoices if float(i["total"]) > 0], CREDIT_NOTES)
    credits = []
    for k, inv in enumerate(credited, start=1):
        cust = next(c for c in customers if c["tax_id"] == _digits(inv["customer_tax_id"]))
        number = inv["invoice_no"]
        if k in (3, 17, 29):
            number = number.lower()
        if k == CREDIT_NOTES:
            number = "FV-09999"
        issued = date.fromisoformat(by_no[inv["invoice_no"]]["issued_on"]) + timedelta(days=12)
        credits.append(
            {
                "credit_note_no": f"NC-{k:04d}",
                "invoice_no": number,
                "customer_tax_id": written(cust["tax_id"], rng),
                "issued_on": min(issued, date(2026, 12, 20)).isoformat(),
                "amount": _money(round(float(inv["total"]) * rng.choice([0.1, 0.25, 0.5]), 2)),
            }
        )

    # accruals: month-end, per customer; once invoiced, the invoice that settled it
    accruals = []
    month_ends = [date(2026, m + 1, 1) - timedelta(days=1) for m in range(1, 12)]
    for k in range(1, ACCRUALS + 1):
        c = rng.choice(customers)
        end = rng.choice(month_ends)
        mine = [
            i
            for i in invoices
            if _digits(i["customer_tax_id"]) == c["tax_id"] and i["issued_on"] > end.isoformat()
        ]
        settled = mine and rng.random() < 0.7
        accruals.append(
            {
                "accrual_id": f"AC-{k:04d}",
                "customer_tax_id": written(c["tax_id"], rng),
                "period_end": end.isoformat(),
                "amount": _money(rng.choice([150.0, 420.0, 980.0, 1500.0])),
                "invoice_no": min(mine, key=lambda i: i["issued_on"])["invoice_no"]
                if settled
                else "",
            }
        )
    return {
        "customers": customers,
        "invoices": invoices,
        "invoice_lines": lines,
        "credit_notes": credits,
        "accruals": accruals,
    }


def _digits(s: str) -> str:
    return "".join(ch for ch in s if ch.isdigit())


COLUMNS = {
    "customers": CUSTOMER_COLUMNS,
    "invoices": INVOICE_COLUMNS,
    "invoice_lines": LINE_COLUMNS,
    "credit_notes": CREDIT_COLUMNS,
    "accruals": ACCRUAL_COLUMNS,
}


def write(out: Path) -> None:
    for name, rows in build().items():
        with open(out / f"{name}.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=COLUMNS[name], lineterminator="\n")
            w.writeheader()
            w.writerows(rows)


if __name__ == "__main__":
    write(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent)
