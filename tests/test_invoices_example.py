"""The made-up invoices example (examples/invoices): its files are its generator's output, and
they hold the hazards its generator plants. Every name, tax id and amount is invented; tax ids
are in the 999 range. Nothing prints a value."""

import csv
import filecmp
import re
import subprocess
import sys
from collections import Counter
from decimal import Decimal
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


# ------------------------------------------------------------------ issue #35: one column name, two links

# two metrics that sum a column called amount on two links: the measures were both amount_sum,
# which MetricFlow refuses (a field test on Windows)
TWO_AMOUNTS = [
    {"name": "credited_per_month", "question": "Q3",
     "measure": {"link": "credit_note", "column": "amount", "agg": "sum"},
     "time": "issued_on", "grain": "month",
     "why": "Q3 asks how much we credit: a sum of the credit notes' amount, by the month issued"},
    {"name": "accrued_per_month", "question": "Q2",
     "measure": {"link": "accrual", "column": "amount", "agg": "sum"},
     "time": "period_end", "grain": "month",
     "why": "Q2 asks how much we invoice each month: accruals are amounts to invoice, by period end"},
]  # fmt: skip


def _with_metrics(to: Path, metrics: list[dict], edit=None) -> Path:
    """The accepted invoices model (Test Person) with ``metrics``, accepted too; ``edit``
    changes the model's data first."""
    import copy
    import tomllib

    from library_accepted import PERSON, accept

    from concilium.model import dump_model

    path = accept(to, example=INVOICES)
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    data["metrics"] = [{**copy.deepcopy(m), "accepted_by": PERSON} for m in metrics]
    if edit:
        edit(data)
    path.write_text(dump_model(data), encoding="utf-8")
    return path


def test_two_links_with_one_column_name_give_two_measures(tmp_path):
    from concilium.model import load_model
    from concilium.model_dbt import measure_names, render

    m = load_model(_with_metrics(tmp_path / "invoices", TWO_AMOUNTS))
    assert measure_names(m) == {"credited_per_month": "credit_note_amount_sum",
                                "accrued_per_month": "accrual_amount_sum"}  # fmt: skip
    _, w = render(m, tmp_path / "dbt")
    sem = w.data["models/semantic/_semantic_models.yml"]
    measures = {s["name"]: [x["name"] for x in s.get("measures", [])]
                for s in sem["semantic_models"]}  # fmt: skip
    assert measures["credit_note"] == ["credit_note_amount_sum"]
    assert measures["accrual"] == ["accrual_amount_sum"]
    # the metrics keep the names the model gives them: they are what people query
    assert [x["name"] for x in sem["metrics"]] == ["credited_per_month", "accrued_per_month"]


def _accrual_as_credit(data):
    """The link accrual renamed credit, and its amount note_amount: its measure would be
    credit_note_amount_sum, as credit_note's amount is."""
    lk = next(x for x in data["links"] if x["name"] == "accrual")
    lk["name"] = "credit"
    lk["payload"]["note_amount"] = lk["payload"].pop("amount")
    data["metrics"][1]["measure"] = {"link": "credit", "column": "note_amount", "agg": "sum"}
    for c in data["checks"]:
        c["target"] = c["target"].replace("accrual.amount", "credit.note_amount")
        c["target"] = c["target"].replace("accrual.", "credit.")


def _satellite_as_golden(data):
    """The satellite customer_customers renamed customer_golden: its dbt model would be
    sat_customer_golden, the hub customer's golden satellite."""
    data["satellites"][0]["name"] = "customer_golden"
    for c in data["checks"]:
        c["target"] = c["target"].replace("customer_customers.", "customer_golden.")


COLLISIONS = {
    "two measures": (
        _accrual_as_credit,
        "metric 'credited_per_month': its MetricFlow measure credit_note_amount_sum has the same "
        "name as the MetricFlow measure of metric 'accrued_per_month': rename one of them",
    ),
    "a satellite and a golden satellite": (
        _satellite_as_golden,
        "hub 'customer': its dbt model sat_customer_golden has the same name as the dbt model of "
        "satellite 'customer_golden': rename one of them",
    ),
}


@pytest.mark.parametrize("name", sorted(COLLISIONS))
def test_two_elements_that_would_give_one_name_are_refused_by_name(tmp_path, capsys, name):
    from concilium import cli
    from concilium.model import check_model, load_model
    from concilium.model_dbt import GenerateRefused, plan

    edit, message = COLLISIONS[name]
    path = _with_metrics(tmp_path / "invoices", TWO_AMOUNTS, edit)
    m = load_model(path)
    assert message in check_model(m).violations
    with pytest.raises(GenerateRefused) as e:
        plan(m)
    assert f"the model is not well formed: {message}" in e.value.reasons
    assert cli.main(["model", "check", str(path)]) == 1
    assert message in capsys.readouterr().out
    assert cli.main(["model", "generate", str(path), "--out", str(tmp_path / "dbt")]) == 2
    assert message in capsys.readouterr().err and not (tmp_path / "dbt").exists()


def test_the_build_shows_the_tools_errors_without_values():
    """When dbt or MetricFlow fails, the build shows their first errors: whole while dbt parses
    the project, by node and error class once SQL runs (a database's message can quote a value).
    The output here is made up, in dbt's and MetricFlow's formats."""
    from concilium.build import tool_errors

    parse = (
        "10:00:00  Running with dbt=1.12.8\n"
        "10:00:01  [WARNING]: Argument columns_dict in the yaml for macro x has an invalid type.\n"
        "10:00:01  [WARNING]: Found measure with name amount_sum in multiple semantic models with "
        "names (['credit_note'])\n"
        "10:00:01  [ERROR]: Encountered an error:\nParsing Error\n"
        "  Semantic Manifest validation failed.\n"
    )
    assert tool_errors(parse) == [
        "[WARNING] Found measure with name amount_sum in multiple semantic models with names "
        "(['credit_note'])",
        "[ERROR] Encountered an error: Parsing Error: Semantic Manifest validation failed.",
    ]
    ran = (
        "10:00:00  Concurrency: 1 threads (target='dev')\n"
        "10:00:02  [ERROR]: in model prep_x (models/staging/prep_x.sql)\n"
        "10:00:02    Runtime Error in model prep_x (models/staging/prep_x.sql)\n"
        "  Conversion Error: Could not convert string 'Z0099' to INT32\n"
        "  \n  LINE 3: select cast(code as integer) ...\n"
        "10:00:02  \n"
        "10:00:02  [ERROR]: in test concilium_casts_x (models/staging/_staging.yml)\n"
        "10:00:02    Got 1 result, configured to fail if != 0\n"
        "10:00:02  [WARNING]: in test concilium_none_held_x (models/staging/_staging.yml)\n"
        "10:00:02  Done. PASS=1 WARN=1 ERROR=2 SKIP=0 TOTAL=4\n"
    )
    got = tool_errors(ran)
    assert got == [
        "[ERROR] in model prep_x (models/staging/prep_x.sql): Runtime Error: Conversion Error "
        "(the database's own message is left out: it can quote a row's values)",
        "[ERROR] in test concilium_casts_x (models/staging/_staging.yml): Got 1 result, "
        "configured to fail if != 0",
    ]
    mf = (
        "• ERROR: with metric `credited_per_month`  - Unable to query metric `credited_per_month`\n"
        "Received following error from data warehouse:\nRuntime Error\n"
        '  Constraint Error: Duplicate key "code: Z0099" violates primary key constraint\n'
    )
    assert tool_errors(mf, ran=True) == [
        "[ERROR] with metric `credited_per_month` - Unable to query metric `credited_per_month`: "
        "Runtime Error: Constraint Error (the database's own message is left out: it can quote "
        "a row's values)"
    ]
    assert "Z0099" not in "".join(got + tool_errors(mf, ran=True))


@pytest.fixture(scope="module")
def two_amounts(packages, tmp_path_factory):
    """The two-amount model built once (concilium build): its model, store and project."""
    from dbt_run import place_packages

    from concilium.build import build
    from concilium.model import load_model
    from concilium.model_dbt import generate

    tmp = tmp_path_factory.mktemp("two_amounts")
    model = _with_metrics(tmp / "invoices", TWO_AMOUNTS)
    out = tmp / "dbt"
    generate(load_model(model), out)
    place_packages(out, packages)
    done = build(model, db=tmp / "store.duckdb", dbt_dir=out, echo=lambda _: None)
    return tmp, model, out, done


def _by_month(name: str, day: str, amount: str = "amount") -> dict[str, Decimal]:
    out: dict[str, Decimal] = {}
    for r in rows(name):
        out[r[day][:7]] = out.get(r[day][:7], Decimal(0)) + Decimal(r[amount])
    return out


@pytest.mark.dbt
def test_two_metrics_on_one_column_name_build_and_metricflow_answers_both(two_amounts):
    from dbt_run import mf_rows

    tmp, _, out, done = two_amounts
    assert done["check"].violations == []
    got = mf_rows(out, tmp / "q.csv", "--metrics", "credited_per_month,accrued_per_month",
                  "--group-by", "metric_time__month", "--order", "metric_time__month")  # fmt: skip
    for metric, (file, day) in {"credited_per_month": ("credit_notes.csv", "issued_on"),
                                "accrued_per_month": ("accruals.csv", "period_end")}.items():  # fmt: skip
        answer = {r["metric_time__month"][:7]: Decimal(r[metric]) for r in got if r[metric]}
        assert answer == _by_month(file, day), metric


@pytest.mark.dbt
def test_a_failed_dbt_build_says_what_dbt_said(two_amounts, tmp_path):
    """The project as the generator wrote it before issue #35 (both measures amount_sum): dbt
    refuses to parse it, and the build says why, not only "see why"."""
    import shutil

    from concilium import cli

    tmp, _, _, _ = two_amounts
    shutil.copytree(tmp, tmp_path / "w", symlinks=True)
    w = tmp_path / "w"
    yml = w / "dbt" / "models" / "semantic" / "_semantic_models.yml"
    text = yml.read_text(encoding="utf-8")
    for name in ("credit_note_amount_sum", "accrual_amount_sum"):
        assert f'"{name}"' in text
        text = text.replace(f'"{name}"', '"amount_sum"')
    yml.write_text(text, encoding="utf-8")
    args = ["build", str(w / "invoices" / "model.toml"), "--db", str(w / "store.duckdb"),
            "--dbt", str(w / "dbt")]  # fmt: skip
    import contextlib
    import io

    err = io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        assert cli.main(args) == 2
    text = err.getvalue()
    assert "error: dbt build: dbt could not build the project; dbt said:" in text
    assert "Found measure with name amount_sum in multiple semantic models" in text
    assert "Parsing Error: Semantic Manifest validation failed." in text
    assert "for its whole output (the warehouse is the last good build's)" in text
    assert "999" not in text  # counts and messages, never a value (tax ids are 999...)


# ------------------------------------------------------------------ issue #36: a model nobody accepted


def test_build_on_a_model_nobody_accepted_says_so_and_accepts_nothing(tmp_path, capsys):
    """``concilium build`` on the committed draft: it checks the model before anything else and
    stops as model generate does (exit 2, as for an invalid model), loading nothing; a person
    accepts the elements, never the build."""
    from concilium import cli

    before = (INVOICES / "model.toml").read_bytes()
    store, out = tmp_path / "store.duckdb", tmp_path / "dbt"
    args = ["build", str(INVOICES / "model.toml"), "--db", str(store), "--dbt", str(out)]
    assert cli.main(args) == 2
    err = capsys.readouterr().err
    assert err.startswith("error: model: the model model.toml cannot be built yet (37); "
                          "nothing was loaded:\n  - no hub can be generated\n")  # fmt: skip
    assert "  - hub 'customer': not accepted by a person (accepted_by)" in err
    assert "  ... and 29 more (concilium model generate lists each one)" in err
    assert ('29 elements are not accepted by a person: a person reviews each one and sets '
            'accepted_by = "<their name>" on the ones they accept') in err  # fmt: skip
    assert "is not a generated project" not in err
    assert not store.exists() and not out.exists()
    assert (INVOICES / "model.toml").read_bytes() == before  # nothing accepted
    # model generate gives the same explanation, each reason listed
    assert cli.main(["model", "generate", str(INVOICES / "model.toml"), "--out", str(out)]) == 2
    gen = capsys.readouterr().err
    assert "  - check 'accrual.amount': not accepted by a person (accepted_by)" in gen
    assert "29 elements are not accepted by a person" in gen and not out.exists()
