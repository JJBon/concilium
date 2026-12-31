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

import pytest

INVOICES = Path(__file__).resolve().parents[1] / "examples" / "invoices"
FILES = ("customers.csv", "invoices.csv", "invoice_lines.csv", "credit_notes.csv", "accruals.csv")


def rows(name):
    with open(INVOICES / name, newline="", encoding="utf-8") as f:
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


# ------------------------------------------------------------------ the draft and the store


def test_the_committed_draft_is_the_suggestion():
    import json

    from concilium.model_suggest import suggest_model

    s = suggest_model(
        [INVOICES / f for f in FILES], questions=INVOICES / "questions.md", relative_to=INVOICES
    )
    assert (INVOICES / "model.toml").read_text(encoding="utf-8") == s["toml"]
    answers = json.loads((INVOICES / "answers.json").read_text(encoding="utf-8"))
    hubs = {h["name"]: h for h in s["model"]["hubs"]}
    for a in answers["MQ01"]:
        h = hubs[a["hub"]]
        assert h["business_key"] == [a["key"]]
        assert [f"{x}.{(h.get('key_columns') or {}).get(x, h['business_key'])[0]}"
                for x in h["sources"]] == a["sources"]  # fmt: skip
        assert (h.get("normalise") or {}).get(a["key"]) == a.get("normalise")
        missing = [e for e in a["evidence"] if e not in h["why"]]
        assert not missing, (a["hub"], missing)
    links = {lk["name"]: lk for lk in s["model"]["links"]}
    for a in answers["MQ02"]:
        lk = links[a["link"]]
        assert lk["hubs"] == a["hubs"] and lk["from"]["source"] + ".csv" == a["file"]
        assert (
            (a.get("ask", "") in lk.get("ask", ""))
            if "ask" in a
            else "#22" not in lk.get("ask", "")
        )


def test_the_accepted_model_loads_as_the_answer_key_says(tmp_path):
    import warnings

    from library_accepted import accept

    from concilium.backend import DuckDBBackend
    from concilium.model import load_model
    from concilium.model_store import load, summary

    warnings.simplefilter("ignore")
    m = load_model(accept(tmp_path / "invoices", example=INVOICES))
    db = DuckDBBackend(tmp_path / "s.duckdb")
    e = load(m, db)
    s = summary(e)
    customers = rows("customers.csv")
    assert s["customer"]["entities"] == len(customers)  # one name, two tax ids: two
    for link in ("invoice_customer", "credit_note", "accrual"):
        refs = [r for r in e[link].references() if r["field"] == "customer_tax_id"]
        assert refs and {r["status"] for r in refs} == {"resolved"}, link
    items = Counter(r["item_code"] for r in rows("invoice_lines.csv"))
    assert s["item"]["records"] == s["item"]["entities"] == len(items)
    credit = [r for r in e["credit_note"].references() if r["field"] == "invoice_no"]
    assert sorted(r["status"] for r in credit).count("not_found") == 1
    accrued = [r for r in e["accrual"].references() if r["field"] == "invoice_no"]
    assert {r["status"] for r in accrued} == {"resolved"}
    assert len(accrued) == sum(1 for a in rows("accruals.csv") if a["invoice_no"])


@pytest.mark.dbt
def test_the_accepted_model_builds_its_vault(packages, tmp_path):
    import duckdb
    from dbt_run import dbt, place_packages
    from library_accepted import accept

    from concilium.model import load_model
    from concilium.model_dbt import ERROR_KEY, UNKNOWN_KEY, generate

    out = tmp_path / "dbt"
    generate(load_model(accept(tmp_path / "invoices", example=INVOICES)), out)
    place_packages(out, packages)
    done = dbt(out, "build")
    assert done.returncode == 0, done.stdout[-3000:]
    con = duckdb.connect(str(out / "warehouse.duckdb"), read_only=True)
    ghosts = f"('{UNKNOWN_KEY}', '{ERROR_KEY}')"

    def n(sql):
        return con.execute(sql).fetchone()[0]

    items = {r["item_code"] for r in rows("invoice_lines.csv")}
    assert n(f"SELECT count(*) FROM hub_item WHERE hk_item_h NOT IN {ghosts}") == len(items)
    assert n(f"SELECT count(*) FROM hub_customer WHERE hk_customer_h NOT IN {ghosts}") == 60
    real = f"FROM nhl_invoice_customer WHERE hk_invoice_customer_l NOT IN {ghosts}"
    assert n(f"SELECT count(*) {real}") == 400
    assert n(f"SELECT count(*) {real} AND hk_customer_h = '{UNKNOWN_KEY}'") == 0
