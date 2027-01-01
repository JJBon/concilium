"""What one row is (``one_row_per``, issue #40): declared in the model file, mapped onto RDF
(``mdl:oneRowPer``) and checked by the model shapes, drafted by ``model suggest`` from the
profile, tested by the generated dbt project, held to by ``model check --dbt``, and answered by
MQ12 from the model alone. A key smaller than what one row is fails ``concilium build``, naming
the element and the declared grain.

The fee example is made up here: 12 loans, each with one fee a month for three months, so one
row per loan per month (``["loan", "period_end"]``); keyed by the loan alone, every per-loan
metric would count three times. Every loan number, branch code and amount is invented. Nothing
prints a value."""

import csv
import json
import shutil
import tomllib
from pathlib import Path

import pytest
from library_accepted import PERSON, accept
from rdflib import URIRef

from concilium.config import ConfigError
from concilium.model import check_model, dump_model, load_model, model_graph, parse_model
from concilium.ontology import MDL, query_text

ROOT = Path(__file__).resolve().parents[1]


def write_fees(to: Path) -> Path:
    """The made-up fee files (loans.csv, fees.csv) in ``to``, and the draft model
    ``model suggest`` writes for them (model.toml); returns ``to``."""
    from concilium.model_suggest import suggest_model

    to.mkdir(parents=True, exist_ok=True)
    loans = [
        {"ledger_id": f"LG{i:03d}", "loan_no": f"L{i:04d}", "branch_code": f"BR{1 + i % 3:02d}",
         "opened_on": f"2026-0{1 + i % 6}-1{i % 10}", "product": ["home", "car", "study"][i % 3]}
        for i in range(1, 13)
    ]  # fmt: skip
    fees, n = [], 0
    for month in ("2026-07-31", "2026-08-31", "2026-09-30"):
        for loan in loans:
            n += 1
            fees.append({"fee_id": f"F{n:05d}", "loan_no": loan["loan_no"],
                         "branch_code": loan["branch_code"], "period_end": month,
                         "amount": f"{(n * 7) % 40 + 5}.50"})  # fmt: skip
    for name, rows in (("loans.csv", loans), ("fees.csv", fees)):
        with open(to / name, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
            w.writeheader()
            w.writerows(rows)
    s = suggest_model([to / "loans.csv", to / "fees.csv"], relative_to=to)
    (to / "model.toml").write_text(s["toml"], encoding="utf-8")
    return to


@pytest.fixture(scope="module")
def fees(tmp_path_factory) -> Path:
    return write_fees(tmp_path_factory.mktemp("fees-example"))


def draft(fees: Path) -> dict:
    return tomllib.loads((fees / "model.toml").read_text(encoding="utf-8"))


def accepted(fees: Path, to: Path, grain: list[str] | None = None) -> Path:
    """The fee example accepted by Test Person in ``to`` (as a person would leave it), with the
    link fee's one_row_per set to ``grain`` (default: as drafted)."""
    path = accept(to, example=fees)
    if grain is not None:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        next(x for x in data["links"] if x["name"] == "fee")["one_row_per"] = grain
        path.write_text(dump_model(data), encoding="utf-8")
    return path


def fee_link(data: dict) -> dict:
    return next(x for x in data["links"] if x["name"] == "fee")


# ---------------------------------------------------------------------------- the model file


def _hub_twice(d):
    fee_link(d)["hubs"] = ["loan", "loan"]


GRAIN_ERRORS = {
    "a name the link does not have": (
        lambda d: fee_link(d).__setitem__("one_row_per", ["loan", "month"]),
        "[[links]] 'fee' one_row_per: 'month' is not a hub it joins, one of from.columns or a "
        "payload column",
    ),
    "a hub the link joins twice": (
        lambda d: (_hub_twice(d), fee_link(d).__setitem__("one_row_per", ["loan"])),
        "[[links]] 'fee' one_row_per: 'loan' is a hub it joins 2 times (loan_no, branch_code): "
        "name the column of the reference instead",
    ),
    "one reference named twice": (
        lambda d: fee_link(d).__setitem__("one_row_per", ["loan", "loan_no"]),
        "[[links]] 'fee' one_row_per: 'loan_no' names what 'loan' names already",
    ),
    "an empty list": (
        lambda d: fee_link(d).__setitem__("one_row_per", []),
        "[[links]] 'fee' one_row_per: a list of at least one name, what one row is (the hubs it "
        "joins and its payload columns); a metric's time grain is the metric's grain",
    ),
    "a satellite's other hub": (
        lambda d: d["satellites"][0].__setitem__("one_row_per", ["branch"]),
        "[[satellites]] 'loan_loans' one_row_per: 'branch' is not its parent ('loan') or one of "
        "its attributes",
    ),
    "one_row_per on a metric": (
        lambda d: d.setdefault("metrics", []).append(
            {
                "name": "fees_total",
                "question": "Q1",
                "one_row_per": ["loan"],
                "measure": {"link": "fee", "column": "amount", "agg": "sum"},
            }
        ),  # fmt: skip
        "[[metrics]] 'fees_total': unknown key(s) one_row_per",
    ),
}


@pytest.mark.parametrize("case", sorted(GRAIN_ERRORS))
def test_the_loader_refuses_a_grain_it_cannot_resolve(fees, case):
    change, message = GRAIN_ERRORS[case]
    d = draft(fees)
    change(d)
    with pytest.raises(ConfigError) as e:
        parse_model(d, base_dir=fees)
    assert str(e.value).startswith(message), str(e.value)


def test_one_row_per_is_not_the_metric_grain(fees):
    """A metric's ``grain`` is a time grain (month); ``one_row_per`` is the row grain: each is
    refused where the other belongs."""
    d = draft(fees)
    fee_link(d)["grain"] = "month"
    with pytest.raises(ConfigError, match="unknown key"):
        parse_model(d, base_dir=fees)


def test_one_row_per_round_trips_through_the_file_rdf_and_mq12(fees):
    m = parse_model(tomllib.loads(dump_model(draft(fees))), base_dir=fees)
    lk = next(x for x in m.links if x.name == "fee")
    assert lk.one_row_per == ("loan", "period_end")
    g = model_graph(m)
    # the link's reference and payload column, and the satellite's parent
    assert sorted(str(o).removeprefix(m.base) for o in g.objects(None, MDL.oneRowPer)) == [
        "hub/loan", "link/fee/attribute/period_end", "link/fee/reference/1"]  # fmt: skip
    assert check_model(m).violations == []
    rows = [tuple(None if v is None else str(v) for v in r) for r in g.query(query_text("MQ12"))]
    assert rows == [
        ("fee", "link", "period_end", "column", "period_end"),
        ("fee", "link", "loan", "reference", "loan_no"),
        ("loan_loans", "satellite", "loan", "parent", None),
    ]


def test_the_shapes_refuse_a_grain_of_another_element(fees):
    """An RDF form not from the loader (a graph edited by hand): mdl:oneRowPer must name a
    reference, the parent or an attribute of that element, and only on a link or satellite."""
    m = parse_model(draft(fees), base_dir=fees)
    g = model_graph(m)
    g.add((URIRef(m.base + "link/fee"), MDL.oneRowPer,
           URIRef(m.base + "satellite/loan_loans/attribute/product")))  # fmt: skip
    g.add((URIRef(m.base + "hub/branch"), MDL.oneRowPer, URIRef(m.base + "hub/loan")))
    found = check_model(m, graph=g).violations
    assert ("link 'fee': declares one row per product, which is not one of its hub references, "
            "its parent or its columns: one_row_per names the hubs a link joins, a satellite's "
            "parent, and the element's own payload or attributes (attribute 'product' of "
            "satellite 'loan_loans')") in found  # fmt: skip
    assert ("hub 'branch': declares what one row is (one_row_per), and only a link or a "
            "satellite can") in found  # fmt: skip


# ---------------------------------------------------------------------------- model suggest


def test_suggest_drafts_one_row_per_loan_and_month(fees):
    """The smallest column set unique on the current rows, its hub references first: the loan
    alone repeats (three months), the loan and the period end do not."""
    d = draft(fees)
    lk = fee_link(d)
    assert lk["one_row_per"] == ["loan", "period_end"]
    assert ("one row per loan and period_end: loan_no + period_end are together unique on all "
            "36 current rows of fees that have them (a sample can be unique by chance: is that "
            "what one row is?)") in lk["why"]  # fmt: skip
    assert "accepted_by" not in lk  # a person accepts it, with the link
    sat = d["satellites"][0]
    assert sat["one_row_per"] == ["loan"]
    assert "loan_no is unique on all 12 current rows of loans" in sat["why"]


def test_the_committed_examples_draft_their_grains():
    """The invoices' drafts (the library's are MQ12's answer in its answers.json): a record id
    that keys a hub gives the hub, a file with no unique key-like set its own row id."""
    m = load_model(ROOT / "examples" / "invoices" / "model.toml")
    got = {e.name: e.one_row_per for e in (*m.links, *m.satellites)}
    assert got == {
        "invoice_customer": ("invoice",), "invoice_line": ("line_id",),
        "credit_note": ("invoice",), "accrual": ("accrual_id",),
        "customer_customers": ("customer",),
    }  # fmt: skip
    assert all(e.accepted_by is None for e in (*m.links, *m.satellites))


# ---------------------------------------------------------------------------- model generate


def test_generate_writes_a_uniqueness_test_of_the_grain(fees, tmp_path):
    from concilium.model_dbt import render

    _, w = render(load_model(accepted(fees, tmp_path / "fees")), tmp_path / "dbt")
    stg = {x["name"]: x for x in w.data["models/staging/_staging.yml"]["models"]}
    (test,) = stg["stg_fees"]["data_tests"]
    body = test["concilium_one_row_per"]
    assert body["name"] == "link_fee_one_row_per_loan_period_end"
    assert body["arguments"] == {"columns": ["hk_loan_h", "period_end"], "record_id": ["fee_id"],
                                 "hash_key": "hk_fee_l"}  # fmt: skip
    meta = body["config"]["meta"]
    assert (meta["concilium_role"], meta["concilium_element"]) == ("row_grain", "link 'fee'")
    assert meta["concilium_one_row_per"] == ["loan", "period_end"]
    assert "severity" not in body["config"]  # an error: it stops the build
    (sat,) = stg["stg_loans"]["data_tests"]
    assert sat["concilium_one_row_per"]["arguments"]["rows"] == ["hk_loan_h", "branch_code",
                                                                  "product"]  # fmt: skip
    # datavault4dbt brings no dbt_utils: the test is the project's own macro, no new package
    assert "dbt_utils" not in w.files["packages.yml"]
    assert "{%- test concilium_one_row_per(" in w.files["macros/concilium.sql"]


# ---------------------------------------------------------------------------- with dbt


def _project(fees: Path, tmp: Path, packages: Path, grain=None) -> tuple[Path, Path]:
    from dbt_run import place_packages

    from concilium.model_dbt import generate

    model = accepted(fees, tmp / "fees", grain)
    out = tmp / "dbt"
    generate(load_model(model), out)
    place_packages(out, packages)
    return model, out


@pytest.mark.dbt
def test_a_key_smaller_than_one_row_fails_the_build(fees, packages, tmp_path, capsys):
    """The acceptance of issue #40: fees keyed by the loan alone fail concilium build, which
    names the element and the declared grain; with the grain the draft gives, it passes."""
    from concilium import cli
    from concilium.build import BuildFailed, build

    model, out = _project(fees, tmp_path, packages, grain=["loan"])
    with pytest.raises(BuildFailed) as e:
        build(model, db=tmp_path / "store.duckdb", dbt_dir=out, echo=lambda _: None)
    text = str(e.value)
    assert e.value.step == "dbt build" and e.value.code == 1
    assert "dbt build failed (1: link_fee_one_row_per_loan" in text
    assert ("link 'fee': the model says one row per loan (one_row_per = [\"loan\"]), and 12 "
            "values of loan have more than one row: the declared grain is smaller than what "
            "one row is, or the source repeats rows") in text  # fmt: skip
    assert "[ERROR] in test link_fee_one_row_per_loan" in text  # what dbt said
    assert not (out / "warehouse.duckdb").exists()  # all or nothing: no warehouse was built
    # the command says the same, exit 1, and no value
    args = ["build", str(model), "--db", str(tmp_path / "store.duckdb"), "--dbt", str(out)]
    assert cli.main(args) == 1
    err = capsys.readouterr().err
    assert "link 'fee': the model says one row per loan" in err
    assert "L0001" not in err and "BR01" not in err

    # the grain the draft gives (one row per loan per month) builds
    data = tomllib.loads(model.read_text(encoding="utf-8"))
    fee_link(data)["one_row_per"] = ["loan", "period_end"]
    model.write_text(dump_model(data), encoding="utf-8")
    assert cli.main(["model", "generate", str(model), "--out", str(out)]) == 0
    done = build(model, db=tmp_path / "store.duckdb", dbt_dir=out, echo=lambda _: None)
    assert done["check"].violations == []
    results = json.loads((out / "target" / "run_results.json").read_text(encoding="utf-8"))
    grains = {r["unique_id"].split(".")[2]: r["status"] for r in results["results"]
              if "_one_row_per_" in r["unique_id"]}  # fmt: skip
    assert grains == {"link_fee_one_row_per_loan_period_end": "pass",
                      "satellite_loan_loans_one_row_per_loan": "pass"}  # fmt: skip


@pytest.fixture(scope="module")
def fee_built(fees, packages, tmp_path_factory):
    from concilium.build import build

    tmp = tmp_path_factory.mktemp("fee_built")
    model, out = _project(fees, tmp, packages)
    build(model, db=tmp / "store.duckdb", dbt_dir=out, echo=lambda _: None)
    return tmp, model, out


def _staging(out: Path) -> Path:
    return out / "models" / "staging" / "_staging.yml"


@pytest.mark.dbt
def test_the_check_refuses_a_removed_or_changed_grain_test(fee_built, tmp_path, capsys):
    """A hand edit to the grain test is refused by name by model check --dbt (and so by the
    build's check): removed, testing other columns, or made a warning."""
    from concilium import cli

    tmp, _, _ = fee_built
    shutil.copytree(tmp, tmp_path / "w", symlinks=True)
    model, out = tmp_path / "w" / "fees" / "model.toml", tmp_path / "w" / "dbt"
    yml = _staging(out)
    text = yml.read_text(encoding="utf-8")
    args = ["model", "check", str(model), "--dbt", str(out), "--parse"]
    assert cli.main(args) == 0, capsys.readouterr()
    capsys.readouterr()

    start = text.index('      - concilium_one_row_per:\n          name: "link_fee')
    end = text.index("  - name: ", start)
    removed = text[:start] + text[end:]
    if "    data_tests:\n  - name: " in removed:  # its only test: the key goes with it
        removed = removed.replace("    data_tests:\n  - name: ", "  - name: ", 1)
    edits = {
        "removed": (
            removed,
            "link 'fee': declares one row per loan, period_end (one_row_per), and the dbt "
            "project has no test of it (concilium_one_row_per on stg_fees): removed by hand; "
            "edit the model and generate again",
        ),
        "other columns": (
            text.replace('              - "hk_loan_h"\n              - "period_end"\n',
                         '              - "hk_loan_h"\n', 1),
            "link 'fee': declares one row per loan, period_end (one_row_per), and its test "
            "link_fee_one_row_per_loan_period_end tests one row per hk_loan_h on stg_fees; the "
            "model generates it on hk_loan_h, period_end of stg_fees: edit the model and "
            "generate again",
        ),
        "a warning": (
            text.replace('            where: "hk_fee_l NOT IN',
                         '            severity: "warn"\n            where: "hk_fee_l NOT IN', 1),
            "link 'fee': its row grain test link_fee_one_row_per_loan_period_end is a warning: "
            "a key smaller than one row would not stop the build; edit the model and generate "
            "again",
        ),
    }  # fmt: skip
    for name, (edited, message) in edits.items():
        assert edited != text, name
        yml.write_text(edited, encoding="utf-8")
        assert cli.main(args) == 1, name
        out_text = capsys.readouterr().out
        assert f"  - {message}" in out_text, (name, out_text)
        assert "models/staging/_staging.yml: not what was generated (edited by hand)" in out_text
    yml.write_text(text, encoding="utf-8")
    assert cli.main(args) == 0


@pytest.mark.dbt
def test_the_grain_tests_of_the_library_and_invoices_pass(packages, tmp_path):
    """The committed drafts' grains, accepted as drafted, build (the acceptance's other half;
    test_semantic_layer.py and test_invoices_example.py build them with metrics as well)."""
    from dbt_run import place_packages

    from concilium.build import build
    from concilium.model_dbt import generate

    for name in ("library", "invoices"):
        model = accept(tmp_path / name / "m", example=ROOT / "examples" / name)
        out = tmp_path / name / "dbt"
        generate(load_model(model), out)
        place_packages(out, packages)
        done = build(model, db=tmp_path / name / "s.duckdb", dbt_dir=out, echo=lambda _: None)
        assert done["check"].violations == [], name
        results = json.loads((out / "target" / "run_results.json").read_text(encoding="utf-8"))
        grains = [r["status"] for r in results["results"] if "_one_row_per_" in r["unique_id"]]
        m = load_model(model)
        assert grains == ["pass"] * len([e for e in (*m.links, *m.satellites) if e.one_row_per])
        assert grains, name


def test_accept_leaves_the_committed_drafts_unaccepted():
    """The helper accepts in a copy; the committed models stay drafts."""
    for name in ("library", "invoices"):
        text = (ROOT / "examples" / name / "model.toml").read_text(encoding="utf-8")
        assert f'accepted_by = "{PERSON}"' not in text
        assert "\naccepted_by" not in text
