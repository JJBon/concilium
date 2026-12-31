"""Phase 4's acceptance on the library example (issue #6): `concilium build` loads the store
(the engine reconciles), exports it, builds the dbt project from the export (the business
vault's golden satellites, the reconciled links, the semantic views) with MetricFlow's
semantic models and metrics, and checks the project against the model through the ontology.
MetricFlow answers the metric questions of questions.md as answers.json says (MQ04); the golden
satellite says which records a reconciled value came from and when it held (MQ07); a merge and
a split decided by a person move the loans in late_fees, through the stable entity id (MQ08);
every semantic model and metric traces back to an element (MQ11), and a hand edit to them is
refused by name.

These tests run dbt and MetricFlow (concilium[dbt]), offline: datavault4dbt comes from pytest's
cache (see tests/dbt_run.py). The decisions are made by the test, standing in for the person,
as the engine's own tests do. Made-up data; nothing prints a value.
"""

import json
import shutil
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest
from dbt_run import dbt, library_project, mf_rows
from library_accepted import LIBRARY, PERSON

from concilium import cli
from concilium.build import EXPORT_NAME, build, export_vars
from concilium.dbt_check import check_dbt, joined_graph
from concilium.model import load_model
from concilium.ontology import query_text

pytestmark = pytest.mark.dbt
ANSWERS = json.loads((LIBRARY / "answers.json").read_text(encoding="utf-8"))
QUESTION = "Records EV-025 (events) and M0057 (members): do they describe the same member?"


def quiet(_line: str) -> None:
    pass


def warehouse(out: Path, sql: str, params=None) -> list[tuple]:
    con = duckdb.connect(str(out / "warehouse.duckdb"), read_only=True)
    try:
        return con.execute(sql, params or []).fetchall()
    finally:
        con.close()


@pytest.fixture(scope="module")
def built(packages, tmp_path_factory):
    tmp = tmp_path_factory.mktemp("semantic")
    out = library_project(tmp, packages)
    model = tmp / "library" / "model.toml"
    done = build(model, db=tmp / "store.duckdb", dbt_dir=out, echo=quiet)
    return tmp, out, model, done


# ---------------------------------------------------------------------------- concilium build


def test_build_runs_the_four_steps_and_prints_counts_only(packages, tmp_path, capsys):
    out = library_project(tmp_path, packages)
    model = tmp_path / "library" / "model.toml"
    args = ["build", str(model), "--db", str(tmp_path / "store.duckdb"), "--dbt", str(out)]
    assert cli.main(args) == 0
    text = capsys.readouterr().out
    lines = text.splitlines()
    assert [x.split(":")[0] for x in lines] == ["1/4 load", "2/4 export", "3/4 dbt build",
                                                "4/4 check"]  # fmt: skip
    assert "505 records of 3 types" in lines[0] and "1 open item for a person" in lines[0]
    assert "MetricFlow's checks passed" in lines[2]
    assert "3 semantic models, 3 metrics" in lines[3]
    assert "@" not in text and "M0057" not in text  # counts, never a value
    assert (out / EXPORT_NAME).is_file()


def test_build_stops_at_the_first_failure_with_a_plain_message(packages, tmp_path, capsys):
    out = library_project(tmp_path, packages)
    model = tmp_path / "library" / "model.toml"
    shutil.rmtree(out / "dbt_packages")
    args = ["build", str(model), "--db", str(tmp_path / "store.duckdb"), "--dbt", str(out)]
    assert cli.main(args) == 2
    err = capsys.readouterr().err
    assert "run dbt deps in" in err and not (tmp_path / "store.duckdb").exists()
    library_project(tmp_path / "again", packages)
    lib, out2 = tmp_path / "again" / "library", tmp_path / "again" / "dbt"
    args = ["build", str(lib / "model.toml"), "--db", str(tmp_path / "again" / "store.duckdb"),
            "--dbt", str(out2)]  # fmt: skip
    loans = lib / "loans.csv"
    good = loans.read_text(encoding="utf-8")
    lines = good.splitlines()
    loans.write_text("\n".join([*lines, lines[1]]) + "\n", encoding="utf-8")  # a loan id twice
    assert cli.main(args) == 2
    captured = capsys.readouterr()
    assert "error: load: duplicate record id" in captured.err
    assert not (out2 / EXPORT_NAME).exists()
    head, first, *rest = lines  # a late fee that is not a decimal: the engine counts it, and
    cells = first.split(",")  # dbt's cast test fails the build
    cells[head.split(",").index("late_fee")] = "n/a"
    loans.write_text("\n".join([head, ",".join(cells), *rest]) + "\n", encoding="utf-8")
    assert cli.main(args) == 1
    captured = capsys.readouterr()
    assert "error: dbt build: dbt build failed (1: concilium_casts" in captured.err
    assert "n/a" not in captured.err + captured.out  # the test's name, never its rows
    assert "4/4" not in captured.out


# ---------------------------------------------------------------------------- business vault


def test_the_golden_satellite_holds_one_current_row_per_stable_id(built):
    _, out, _, done = built
    members = done["load"]["member"]["entities"]
    assert warehouse(out, "SELECT COUNT(*) FROM sat_member_golden WHERE valid_to IS NULL") == [
        (members,)
    ]
    assert warehouse(out, "SELECT COUNT(*) FROM member_current") == [(members,)]
    # every reconciled value names the records it came from
    assert warehouse(
        out,
        "SELECT COUNT(*) FROM sat_member_golden WHERE name IS NOT NULL AND len(name__records) = 0",
    ) == [(0,)]
    # every stable id holds its records itself before any merge
    assert warehouse(out, "SELECT COUNT(*) FROM member_ids WHERE current_id <> entity_id") == [(0,)]
    assert warehouse(out, "SELECT COUNT(*) FROM loan_facts") == [(300,)]


# ---------------------------------------------------------------------------- MQ04: metrics


def test_metricflow_answers_the_metric_questions(built, tmp_path):
    _, out, _, _ = built
    key = ANSWERS["metrics"]
    q2 = mf_rows(out, tmp_path / "q2.csv", "--metrics", "loans_per_month", "--group-by",
                 "metric_time__month", "--order", "metric_time__month")  # fmt: skip
    got = {r["metric_time__month"][:7]: int(r["loans_per_month"]) for r in q2}
    assert got == key["Q2"]["by_month"]
    q3 = mf_rows(out, tmp_path / "q3.csv", "--metrics", "average_loan_days", "--order",
                 "average_loan_days")  # fmt: skip
    assert f"{Decimal(q3[0]['average_loan_days']):.2f}" == key["Q3"]["value"]
    q4 = mf_rows(out, tmp_path / "q4.csv", "--metrics", "late_fees", "--group-by", "member",
                 "--order", "member")  # fmt: skip
    assert len(q4) == key["Q4"]["members"]
    assert f"{sum(Decimal(r['late_fees']) for r in q4):.2f}" == key["Q4"]["total"]


def test_mq04_names_the_metricflow_metric_of_each_metric(built):
    tmp, out, model, _ = built
    g = joined_graph(load_model(model), out)
    rows = [tuple(None if v is None else str(v) for v in r) for r in g.query(query_text("MQ04"))]
    got = {(r[0], r[1], r[2], r[4], r[7], r[8], r[9]) for r in rows}
    assert got == {
        ("loans_per_month", "count", "loan_id", "Q2", "loans_per_month", "loan_id_count", "loan"),
        ("average_loan_days", "average", "days", "Q3", "average_loan_days", "days_average", "loan"),
        ("late_fees", "sum", "late_fee", "Q4", "late_fees", "late_fee_sum", "loan"),
    }


# ---------------------------------------------------------------------------- MQ11


def test_the_project_matches_the_model_and_every_semantic_node_traces_back(built):
    tmp, out, model, done = built
    r = done["check"]
    assert r.violations == []
    assert (r.counts["semantic_models"], r.counts["metrics"]) == (3, 3)
    g = joined_graph(load_model(model), out)
    found = [(str(x.kind), x.element, str(x.nodeKind) if x.nodeKind else None, x.node)
             for x in g.query(query_text("MQ11"))]  # fmt: skip
    assert [x for x in found if x[1] is None] == []  # nothing untraced
    for kind, node_kind in (("metric", "metric"), ("hub", "semantic model"),
                            ("link", "semantic model"), ("attribute", "measure")):  # fmt: skip
        done_ = {str(e) for k, e, nk, _ in found if k == kind and nk == node_kind}
        assert done_, (kind, node_kind)
    metrics = {str(e) for k, e, nk, _ in found if k == "metric" and nk == "metric"}
    assert metrics == {"loans_per_month", "average_loan_days", "late_fees"}


def _edited(out: Path, tmp: Path) -> Path:
    edited = tmp / "dbt"
    shutil.copytree(out, edited, ignore=shutil.ignore_patterns("*.duckdb", "target", "logs"))
    return edited


def _parse(edited: Path, export: Path):
    return dbt(edited, "parse", "--vars", export_vars(export))


def test_a_hand_edit_to_the_semantic_layer_is_refused_by_name(built, tmp_path):
    tmp, out, model, _ = built
    edited = _edited(out, tmp_path)
    yml = edited / "models" / "semantic" / "_semantic_models.yml"
    text = yml.read_text(encoding="utf-8")
    # a dimension of the wrong type, a measure that sums no longer, and a metric added by hand
    joined = '      - name: "joined_on"\n        type: "time"\n        type_params:\n' \
             '          time_granularity: "day"\n'  # fmt: skip
    assert joined in text
    text = text.replace(joined, '      - name: "joined_on"\n        type: "categorical"\n', 1)
    fee = '      - name: "late_fee_sum"\n        agg: "sum"\n'
    assert fee in text
    text = text.replace(fee, '      - name: "late_fee_sum"\n        agg: "max"\n', 1)
    text += (
        '\n  - name: "fees_by_hand"\n    label: "fees by hand"\n    type: "simple"\n'
        '    type_params:\n      measure: "late_fee_sum"\n'
    )
    yml.write_text(text, encoding="utf-8")
    done = _parse(edited, tmp / "dbt" / EXPORT_NAME)
    assert done.returncode == 0, done.stdout[-2000:]
    r = check_dbt(load_model(model), edited)
    assert r.violations == [
        "MetricFlow metric 'fees_by_hand' (models/semantic/_semantic_models.yml): implements no "
        "element of the model (it has no meta.concilium): drift; add the element to the model "
        "and generate again, or remove the node",
        "attribute 'joined_on' of satellite 'member_members': its dimension joined_on in the "
        "semantic model member is categorical: its datatype date needs a time dimension",
        "metric 'late_fees': its MetricFlow metric late_fees measures the max of late_fee "
        "(late_fee_sum); the model says the sum of late_fee",
    ]


def test_a_dropped_measure_is_refused_by_name(built, tmp_path):
    tmp, out, model, _ = built
    edited = _edited(out, tmp_path)
    yml = edited / "models" / "semantic" / "_semantic_models.yml"
    text = yml.read_text(encoding="utf-8")
    a = text.index('      - name: "days_average"')
    b = text.index('      - name: "late_fee_sum"')
    m = text.index('  - name: "average_loan_days"')
    n = text.index('  - name: "late_fees"')
    yml.write_text(text[:a] + text[b:m] + text[n:], encoding="utf-8")  # measure and metric
    done = _parse(edited, tmp / "dbt" / EXPORT_NAME)
    assert done.returncode == 0, done.stdout[-2000:]
    r = check_dbt(load_model(model), edited)
    assert r.violations == [
        "metric 'average_loan_days': has no MetricFlow metric in the dbt project"
    ]
    # a measure dropped while a metric still uses it: dbt (MetricFlow) refuses it by name
    yml.write_text(text[:a] + text[b:], encoding="utf-8")
    done = _parse(edited, tmp / "dbt" / EXPORT_NAME)
    assert done.returncode != 0 and "days_average" in done.stdout


def test_without_an_export_the_semantic_layer_is_off_and_said_so(built, tmp_path):
    tmp, out, model, _ = built
    edited = _edited(out, tmp_path)
    assert dbt(edited, "parse").returncode == 0
    r = check_dbt(load_model(model), edited)
    assert r.violations == []
    assert r.counts["semantic_models"] == 0
    assert any("parsed without an export" in n for n in r.notes)
    # model check --parse parses with the export's layers on, so they are checked
    args = ["model", "check", str(model), "--dbt", str(edited), "--parse"]
    assert cli.main(args) == 0
    assert check_dbt(load_model(model), edited).counts["semantic_models"] == 3


# ---------------------------------------------------------------------------- MQ07, MQ08


def _fees(out: Path, tmp: Path, record_ids: dict[str, str]) -> dict[str, tuple[int, str]]:
    """late_fees and loans by member (MetricFlow), for the members that hold these records."""
    rows = mf_rows(out, tmp / "fees.csv", "--metrics", "late_fees,loans_per_month",
                   "--group-by", "member", "--order", "member")  # fmt: skip
    by = {r["member"]: r for r in rows}
    found = {}
    for rid, eid in record_ids.items():
        r = by[eid]
        found[rid] = (int(r["loans_per_month"]), f"{Decimal(r['late_fees']):.2f}", eid)
    return found | {"members": len(rows)}


def _ids(out: Path) -> dict[str, str]:
    """The current stable id of M0057's and EV-025's member, from the golden satellite."""
    rows = warehouse(
        out,
        "SELECT r, entity_id FROM (SELECT entity_id, unnest(name__records) AS r FROM "
        "sat_member_golden WHERE valid_to IS NULL) WHERE r IN ('M0057', 'EV-025')",
    )
    return dict(rows)


def _decide(store: Path, model: Path, decision: str | None = None) -> str:
    """The test, standing in for the person, answers the possible duplicate: the same member
    (a merge), or, revising that answer, not the same (a split)."""
    from concilium import DuckDBBackend
    from concilium.engine import Person
    from concilium.model_store import load

    db = DuckDBBackend(store)
    try:
        e = load(load_model(model), db)["member"]
        if decision is None:
            (c,) = e.open_candidates()
            return e.resolve(c["candidate_id"], same=True, decided_by=Person(PERSON),
                             question=QUESTION)  # fmt: skip
        return e.revise(decision, same=False, decided_by=Person(PERSON), question=QUESTION)
    finally:
        db.con.close()


def test_a_merge_and_a_split_move_the_loans_through_the_stable_id(packages, tmp_path):
    key = ANSWERS["MQ08"]
    out = library_project(tmp_path, packages)
    model = tmp_path / "library" / "model.toml"
    store = tmp_path / "store.duckdb"
    build(model, db=store, dbt_dir=out, echo=quiet)
    before = _ids(out)
    got = _fees(out, tmp_path, before)
    assert got["members"] == key["before"]["members"]
    for rid in ("M0057", "EV-025"):
        assert got[rid][:2] == (key["before"][rid]["loans"], key["before"][rid]["late_fees"])
    first = datetime.now(UTC).replace(tzinfo=None)  # the engine's clock

    # the person decides they are the same member: the next build moves M0057's loans
    decision = _decide(store, model)
    build(model, db=store, dbt_dir=out, echo=quiet)
    merged = _ids(out)
    assert merged["M0057"] == merged["EV-025"] == before["EV-025"]  # the smallest record's id
    got = _fees(out, tmp_path, merged)
    assert got["members"] == key["merged"]["members"]
    assert got["M0057"][:2] == (key["merged"]["loans"], key["merged"]["late_fees"])
    # through which stable id: the absorbed id now points to the one that kept the records
    assert warehouse(out, "SELECT current_id FROM member_ids WHERE entity_id = ?",
                     [before["M0057"]]) == [(merged["M0057"],)]  # fmt: skip
    # MQ07: M0057's name came from M0057 alone under its own id until the merge, and now
    # from both records under the kept id
    as_of = (
        "SELECT entity_id, name__records FROM sat_member_golden WHERE list_contains("
        "name__records, 'M0057') AND valid_from <= ? AND (valid_to IS NULL OR valid_to > ?)"
    )
    assert warehouse(out, as_of, [first, first]) == [(before["M0057"], ["M0057"])]
    now = datetime.now(UTC).replace(tzinfo=None)
    assert warehouse(out, as_of, [now, now]) == [(merged["M0057"], ["EV-025", "M0057"])]

    # the person revises it: not the same member, a split; the loans move back
    _decide(store, model, decision)
    build(model, db=store, dbt_dir=out, echo=quiet)
    split = _ids(out)
    assert split["EV-025"] == merged["EV-025"] and split["M0057"] not in before.values()
    got = _fees(out, tmp_path, split)
    assert got["members"] == key["split"]["members"]
    for rid in ("M0057", "EV-025"):
        assert got[rid][:2] == (key["split"][rid]["loans"], key["split"][rid]["late_fees"])
    assert warehouse(out, "SELECT origin, parent FROM member_ids WHERE entity_id = ?",
                     [split["M0057"]]) == [("split", merged["M0057"])]  # fmt: skip


def test_mq07_and_mq08_say_where_the_answers_are(built):
    tmp, out, model, _ = built
    g = joined_graph(load_model(model), out)
    from rdflib import Literal

    rows = [r.asdict() for r in g.query(query_text("MQ07"),
                                         initBindings={"attribute": Literal("name")})]  # fmt: skip
    want = ANSWERS["MQ07"]["member"]
    assert {(str(r.get("golden")), str(r.get("key")), str(r.get("records")), str(r.get("from")),
             str(r.get("to")), str(r.get("semanticModel")), str(r.get("pit"))) for r in rows} == {
        (want["golden"], want["key"], "name__records", want["from"], want["to"],
         want["semantic_model"], want["pit"])
    }  # fmt: skip
    rows = [r.asdict() for r in g.query(query_text("MQ08"))]
    member = {(str(r.get("ids")), str(r.get("current")), str(r.get("linkRows")),
               str(r.get("entityColumn")), str(r.get("metric")), str(r.get("entity")))
              for r in rows if str(r["hub"]) == "member"}  # fmt: skip
    assert member == {
        ("member_ids", "current_id", "loan_entities", "member_ref__entity_id", m, "member")
        for m in ("loans_per_month", "average_loan_days", "late_fees")
    }
