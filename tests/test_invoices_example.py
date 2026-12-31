"""The made-up invoices example (examples/invoices): its files are its generator's output, and
they hold the hazards its generator plants. Every name, tax id and amount is invented; tax ids
are in the 999 range. Nothing prints a value."""

import csv
import filecmp
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

INVOICES = Path(__file__).resolve().parents[1] / "examples" / "invoices"
FILES = ("customers.csv", "invoices.csv", "invoice_lines.csv", "credit_notes.csv", "accruals.csv")


def rows(name):
    with open(INVOICES / name, newline="") as f:
        return list(csv.DictReader(f))


def test_the_data_is_the_generators_output(tmp_path):
    subprocess.run(
        [sys.executable, str(INVOICES / "generate.py"), str(tmp_path)], check=True, timeout=60
    )
    for name in FILES:
        assert filecmp.cmp(tmp_path / name, INVOICES / name, shallow=False), name


def test_the_planted_hazards():
    customers, invoices = rows("customers.csv"), rows("invoices.csv")
    assert len(customers) == 60 and len(invoices) == 400
    tax = {c["tax_id"] for c in customers}
    assert all(re.fullmatch(r"999\d{6}", t) for t in tax)
    # one tax id written three ways outside the master file, each found once separators go
    for written in ("customer_tax_id",):
        forms = Counter(
            "dots" if "." in r[written] else "spaces" if " " in r[written] else "digits"
            for r in invoices
        )
        assert set(forms) == {"dots", "spaces", "digits"}
        assert {re.sub(r"\D", "", r[written]) for r in invoices} <= tax
    # two customers with one name and two tax ids
    names = Counter(c["name"] for c in customers)
    assert [n for n, k in names.items() if k > 1] and len(set(names)) == len(customers) - 1
    # one item on 500 invoice lines
    items = Counter(r["item_code"] for r in rows("invoice_lines.csv"))
    assert items.most_common(1)[0][1] == 500
    # credit notes name an invoice: a few in lower case, one that no invoice has
    numbers = {r["invoice_no"] for r in invoices}
    credit = [r["invoice_no"] for r in rows("credit_notes.csv")]
    assert sum(1 for c in credit if c.islower()) == 3
    assert sum(1 for c in credit if c.upper() not in numbers) == 1
    # accruals not invoiced yet have no invoice number
    accruals = rows("accruals.csv")
    assert 0 < sum(1 for a in accruals if not a["invoice_no"]) < len(accruals)
