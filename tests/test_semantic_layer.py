"""Phase 4's acceptance on the library example (issue #6): `concilium build` loads the store
(the engine reconciles), exports it, builds the dbt project from the export (the business
vault's golden satellites, the reconciled links, the information marts) with MetricFlow's
semantic models on the marts (issue #41) and its metrics, and checks the project against the
model through the ontology.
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
import tomllib
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest
from dbt_run import dbt, library_project, mf_rows
from library_accepted import LIBRARY, PERSON

from concilium import cli
from concilium.build import EXPORT_NAME, build, export_vars
from concilium.dbt_check import check_dbt, joined_graph
from concilium.model import dump_model, load_model
from concilium.model_dbt import generate
from concilium.ontology import query_text

pytestmark = pytest.mark.dbt
ANSWERS = json.loads((LIBRARY / "answers.json").read_text(encoding="utf-8"))
QUESTION = "Records EV-025 (events) and M0057 (members): do they describe the same member?"
METRICS = ("loans_per_month", "average_loan_days", "late_fees")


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
    # the accepted draft has its information marts (issue #41), built with the rest
    m = load_model(model)
    assert m.dimensions and m.facts and {e.accepted_by for e in m.dimensions + m.facts} == {PERSON}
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
    assert lines[1].split(",")[0] not in captured.err  # review 4, m2: counts only, no id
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
    current = "valid_to IS NULL AND business_to IS NULL"  # held now, true now (issue #34)
    assert warehouse(out, f"SELECT COUNT(*) FROM sat_member_golden WHERE {current}") == [(members,)]
    # the business history held now: a row per period, one current per stable id
    assert warehouse(out, "SELECT COUNT(DISTINCT entity_id) FROM sat_member_golden WHERE "
                          "valid_to IS NULL") == [(members,)]  # fmt: skip
    assert warehouse(out, "SELECT COUNT(*) FROM dim_member_v1") == [(members,)]
    # every reconciled value names the records it came from
    assert warehouse(
        out,
        "SELECT COUNT(*) FROM sat_member_golden WHERE name IS NOT NULL AND len(name__records) = 0",
    ) == [(0,)]
    # every stable id holds its records itself before any merge
    assert warehouse(out, "SELECT COUNT(*) FROM member_ids WHERE current_id <> entity_id") == [(0,)]
    assert warehouse(out, "SELECT COUNT(*) FROM fct_loan_v1") == [(300,)]
    # the semantic views are gone: MetricFlow reads the marts (issue #41)
    views = {t for (t,) in warehouse(out, "SELECT table_name FROM information_schema.tables")}
    assert not views & {"member_current", "item_current", "loan_facts", "member_rows",
                        "item_rows", "loan_rows"}  # fmt: skip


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


BEFORE = json.loads((Path(__file__).parent / "fixtures" / "library-metrics-before-marts.json")
                    .read_text(encoding="utf-8"))  # fmt: skip


def _number(x: str | None) -> str | None:
    """A metric value as MetricFlow prints it, compared to 6 decimal places."""
    return None if x in (None, "") else f"{Decimal(x):.6f}"


def _answers(rows: list[dict], group: str | None) -> dict:
    return {(r[group] if group else "total"): tuple(_number(r[m]) for m in METRICS)
            for r in rows}  # fmt: skip


def _engine_answers(out: Path, library: Path, group: str | None, *, at_date: bool = False) -> dict:
    """Each metric as the engine gives it, without dbt or MetricFlow: the loans of loans.csv,
    each with the stable entity ids the engine resolved its member and item to (the export's
    loan__references), and a member's name as the engine reconciled it (its golden view): the
    current one, or with ``at_date`` the one true at the loan's date (business time, #34)."""
    when = "CAST(l.loaned_on AS TIMESTAMP)"
    true = (f"g.business_from <= {when} AND (g.business_to IS NULL OR g.business_to > {when})"
            if at_date else "g.business_to IS NULL")  # fmt: skip
    by = {None: "'total'", "metric_time__month": "strftime(date_trunc('month', CAST(l.loaned_on "
          "AS DATE)), '%Y-%m-%d %H:%M:%S')", "member": "m.entity_id", "item": "i.entity_id",
          "member__name": "g.name"}[group]  # fmt: skip
    sql = f"""
        SELECT {by} AS k, COUNT(l.loan_id), AVG(CAST(l.days AS INTEGER)),
               SUM(CAST(l.late_fee AS DECIMAL(8, 2)))
        FROM read_csv(?, all_varchar = true) AS l
        LEFT JOIN x.loan__references AS m ON m.record_id = l.loan_id AND m.field = 'member_ref'
        LEFT JOIN x.loan__references AS i ON i.record_id = l.loan_id AND i.field = 'item_code'
        LEFT JOIN x.member__golden_current AS g ON g.entity_id = m.entity_id AND g.valid_to IS NULL
            AND {true}
        GROUP BY 1"""
    con = duckdb.connect()
    try:
        con.execute(f"ATTACH '{out / EXPORT_NAME}' AS x (READ_ONLY)")
        got = con.execute(sql, [str(library / "loans.csv")]).fetchall()
    finally:
        con.close()
    # no version true at a loan's date: MetricFlow shows the empty group as an empty text
    return {"" if k is None else k: (_number(str(n)), _number(str(avg)), _number(str(fee)))
            for k, n, avg, fee in got}  # fmt: skip


@pytest.mark.parametrize("group", [None, "metric_time__month", "member", "item", "member__name"])
def test_every_metric_gives_the_numbers_it_gave_before_the_marts(built, tmp_path, group):
    """Issue #41, piece 4: the metrics are computed from the information marts now (fct_loan_v1
    and its dimensions), and give the same numbers as on the semantic views before, for every
    metric, in total and by each grouping (BEFORE, recorded from the earlier project), and the
    numbers the engine gives (the export and the source file, no dbt)."""
    tmp, out, _, _ = built
    args = ["--metrics", ",".join(METRICS), *(["--group-by", group] if group else [])]
    now = _answers(mf_rows(out, tmp_path / "now.csv", *args), group)
    assert now == _answers(BEFORE[group or "total"], group)
    assert now == _engine_answers(out, tmp / "library", group)


RENAMED_ON = "2026-03-15 12:00:00"


@pytest.fixture(scope="module")
def built_type2(packages, tmp_path_factory):
    """The library with its dimension member as type 2, and made-up renames: three members with
    loans before and after RENAMED_ON get a version of their members record, observed then,
    with another name, so the name a loan is grouped by depends on the loan's date."""
    import csv

    tmp = tmp_path_factory.mktemp("type2")
    out = library_project(tmp, packages)
    lib = tmp / "library"
    path = lib / "model.toml"
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    next(d for d in data["dimensions"] if d["name"] == "member")["history"] = "type2"
    path.write_text(dump_model(data), encoding="utf-8")
    generate(load_model(path), out, data_dir=lib)
    with open(lib / "loans.csv", newline="", encoding="utf-8") as f:
        loans = list(csv.DictReader(f))
    day = RENAMED_ON[:10]
    sides: dict[str, set[bool]] = {}
    for r in loans:
        sides.setdefault(r["member_ref"], set()).add(r["loaned_on"] < day)
    with open(lib / "members.csv", newline="", encoding="utf-8") as f:
        members = list(csv.DictReader(f))
    known = {r["member_no"] for r in members}
    renamed = sorted(k for k, s in sides.items() if s == {True, False} and k in known)[:3]
    assert len(renamed) == 3
    for k in renamed:
        last = max((r for r in members if r["member_no"] == k), key=lambda r: r["updated_at"])
        members.append({**last, "name": last["name"].split()[0] + " Marlow",
                        "updated_at": RENAMED_ON})  # fmt: skip
    with open(lib / "members.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(members[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(members)
    done = build(path, db=tmp / "store.duckdb", dbt_dir=out, echo=quiet)
    return tmp, out, path, done


@pytest.mark.parametrize("group", [None, "member", "member__name"])
def test_a_type2_dimension_groups_each_event_under_its_version_at_that_date(built_type2,
                                                                           tmp_path, group):  # fmt: skip
    """Issue #34: MetricFlow joins a type 2 dimension on business time, so each loan is under
    the member's version true at the loan's date (the renamed members' loans before
    RENAMED_ON under the old name, after it under the new), and every metric gives the numbers
    the engine gives with no dbt (the export's golden business history and the source file).
    Before #34 the versions were processing time and every loan was under an empty name."""
    tmp, out, _, done = built_type2
    assert done["check"].violations == []
    args = ["--metrics", ",".join(METRICS), *(["--group-by", group] if group else [])]
    got = _answers(mf_rows(out, tmp_path / "type2.csv", *args), group)
    assert got == _engine_answers(out, tmp / "library", group, at_date=True)
    if group == "member__name":
        assert sum(1 for k in got if k.endswith(" Marlow")) == 3  # renamed: loans after
        assert Decimal(got.get("", ("0",))[0] or 0) < 10  # none, or a few dated before any version
        old = _engine_answers(out, tmp / "library", group)  # by the current name only
        assert got != old


def test_mq17_says_which_time_each_history_answers(built, built_type2):
    """MQ17 (issue #34): the golden satellites keep both times; a type 2 dimension's validity
    window is business time, and its known_from processing time."""
    for (_, out, model, _), dim in ((built, None), (built_type2, "dim_member_v2")):
        g = joined_graph(load_model(model), out)
        got = {tuple(str(x) if x is not None else None for x in r)
               for r in g.query(query_text("MQ17"))}  # fmt: skip
        golden = {("sat_member_golden", "sat_member_golden", c, k, None, None) for c, k in (
            ("valid_from", "processing time"), ("valid_to", "processing time"),
            ("business_from", "business time"), ("business_to", "business time"))}  # fmt: skip
        assert golden <= got
        marts = {r for r in got if r[0].startswith("dim_member")}
        if dim is None:  # type 1: no history of its own
            assert marts == set()
            continue
        assert marts == {
            ("dim_member", dim, "business_from", "business time", "member", "start"),
            ("dim_member", dim, "business_to", "business time", "member", "end"),
            ("dim_member", dim, "known_from", "processing time", None, None),
        }


def test_a_type2_validity_window_in_processing_time_is_refused(built_type2, tmp_path):
    """model check --dbt: a type 2 dimension a metric is grouped through joins on business
    time; a window moved by hand to known_from (processing time) is refused by name, besides
    the drift."""
    tmp, out, model, _ = built_type2
    edited = _edited(out, tmp_path)
    yml = edited / "models" / "semantic" / "_semantic_models.yml"
    text = yml.read_text(encoding="utf-8")
    start = "          validity_params:\n            is_start: true\n            is_end: false\n"
    assert text.count(start) == 1
    text = text.replace(start, "", 1)
    known = '      - name: "known_from"\n        type: "time"\n        type_params:\n' \
            '          time_granularity: "day"\n'  # fmt: skip
    assert text.count(known) == 1
    text = text.replace(known, known + start, 1)
    yml.write_text(text, encoding="utf-8")
    done = _parse(edited, tmp / "dbt" / EXPORT_NAME)
    assert done.returncode == 0, done.stdout[-2000:]
    v = check_dbt(load_model(model), edited).violations
    want = [x for x in v if x.startswith("dimension 'member': is type 2")]
    assert want == [
        f"dimension 'member': is type 2 and the metric {mt} is grouped through it, but the "
        "start of its semantic model member's validity window, known_from, is not business "
        "time (processing time): an event would join the version Concilium held at its date, "
        "not the one true then; the window is business_from and business_to (generate again)"
        for mt in sorted(METRICS)
    ]
    assert "models/semantic/_semantic_models.yml: not what was generated (edited by hand): " \
           "edit the model and generate again" in v  # fmt: skip


def test_mq04_names_the_metricflow_metric_of_each_metric(built):
    tmp, out, model, _ = built
    g = joined_graph(load_model(model), out)
    rows = [tuple(None if v is None else str(v) for v in r) for r in g.query(query_text("MQ04"))]
    got = {(r[0], r[1], r[2], r[4], r[7], r[8], r[9]) for r in rows}
    assert got == {
        (
            "loans_per_month",
            "count",
            "loan_id",
            "Q2",
            "loans_per_month",
            "loan_loan_id_count",
            "loan",
        ),
        (
            "average_loan_days",
            "average",
            "days",
            "Q3",
            "average_loan_days",
            "loan_days_average",
            "loan",
        ),
        ("late_fees", "sum", "late_fee", "Q4", "late_fees", "loan_late_fee_sum", "loan"),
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
    for kind, node_kind in (("metric", "metric"), ("dimension", "semantic model"),
                            ("fact", "semantic model"), ("attribute", "measure")):  # fmt: skip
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
    fee = '      - name: "loan_late_fee_sum"\n        agg: "sum"\n'
    assert fee in text
    text = text.replace(fee, '      - name: "loan_late_fee_sum"\n        agg: "max"\n', 1)
    text += (
        '\n  - name: "fees_by_hand"\n    label: "fees by hand"\n    type: "simple"\n'
        '    type_params:\n      measure: "loan_late_fee_sum"\n'
    )
    yml.write_text(text, encoding="utf-8")
    done = _parse(edited, tmp / "dbt" / EXPORT_NAME)
    assert done.returncode == 0, done.stdout[-2000:]
    r = check_dbt(load_model(model), edited)
    again = ": edit the model and generate again"
    assert r.violations == [
        "models/semantic/_semantic_models.yml: not what was generated (edited by hand)" + again,
        "MetricFlow metric 'fees_by_hand' (models/semantic/_semantic_models.yml): implements no "
        "element of the model (it has no meta.concilium): drift; add the element to the model "
        "and generate again, or remove the node",
        "MetricFlow metric 'fees_by_hand' (models/semantic/_semantic_models.yml): the model "
        "does not generate it (added by hand, or renamed): drift; add the element to the model "
        "and generate again, or remove the node",
        "attribute 'joined_on' of satellite 'member_members': its dimension joined_on in the "
        "semantic model member is categorical: its datatype date needs a time dimension",
        "dimension 'joined_on' of semantic model 'member': its time_granularity is none in the "
        "project; the model generates day" + again,
        "dimension 'joined_on' of semantic model 'member': its type is categorical in the "
        "project; the model generates time" + again,
        "measure 'loan_late_fee_sum' of semantic model 'loan': its agg is max in the project; the "
        "model generates sum" + again,
        "metric 'late_fees': its MetricFlow metric late_fees measures the max of late_fee "
        "(loan_late_fee_sum); the model says the sum of late_fee",
    ]


def test_a_dropped_measure_is_refused_by_name(built, tmp_path):
    tmp, out, model, _ = built
    edited = _edited(out, tmp_path)
    yml = edited / "models" / "semantic" / "_semantic_models.yml"
    text = yml.read_text(encoding="utf-8")
    a = text.index('      - name: "loan_days_average"')
    b = text.index('      - name: "loan_late_fee_sum"')
    m = text.index('  - name: "average_loan_days"')
    n = text.index('  - name: "late_fees"')
    yml.write_text(text[:a] + text[b:m] + text[n:], encoding="utf-8")  # measure and metric
    done = _parse(edited, tmp / "dbt" / EXPORT_NAME)
    assert done.returncode == 0, done.stdout[-2000:]
    r = check_dbt(load_model(model), edited)
    gone = (": the model generates it, and it is not in the project's semantic manifest "
            "(removed, renamed or disabled): edit the model and generate again")  # fmt: skip
    assert r.violations == [
        "models/semantic/_semantic_models.yml: not what was generated (edited by hand): edit "
        "the model and generate again",
        "MetricFlow metric 'average_loan_days'" + gone,
        "measure 'loan_days_average' of semantic model 'loan'" + gone,
        "metric 'average_loan_days': has no MetricFlow metric in the dbt project",
    ]
    # a measure dropped while a metric still uses it: dbt (MetricFlow) refuses it by name
    yml.write_text(text[:a] + text[b:], encoding="utf-8")
    done = _parse(edited, tmp / "dbt" / EXPORT_NAME)
    assert done.returncode != 0 and "loan_days_average" in done.stdout


def test_without_an_export_the_check_fails_unless_vault_only(built, tmp_path):
    """Review 4, S8: a project parsed without an export has its layers off; that is not a
    pass, it is said and refused, unless the person asks for the vault alone."""
    tmp, out, model, _ = built
    edited = _edited(out, tmp_path)
    assert dbt(edited, "parse").returncode == 0
    r = check_dbt(load_model(model), edited)
    assert len(r.violations) == 1 and "parsed without an export" in r.violations[0]
    assert "--vault-only" in r.violations[0]
    r = check_dbt(load_model(model), edited, vault_only=True)
    assert r.violations == [] and r.counts["semantic_models"] == 0
    assert any("--vault-only" in n for n in r.notes)
    args = ["model", "check", str(model), "--dbt", str(edited)]
    assert cli.main(args) == 1
    assert cli.main([*args, "--vault-only"]) == 0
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


def _mart(out: Path, ids: dict[str, str]) -> dict:
    """What the marts say for these records' members (issue #41): the loans of each in
    fct_loan_v1, and how many members dim_member_v1 has; they, and the key crosswalk
    member_keys, follow the stable ids too."""
    loans = "SELECT COUNT(*) FROM fct_loan_v1 WHERE member_entity_id = ?"
    found = {rid: warehouse(out, loans, [eid])[0][0] for rid, eid in ids.items()}
    # the key crosswalk follows too: each record's row names the id that holds it now
    keys = "SELECT entity_id FROM member_keys WHERE record_id = ?"
    assert {rid: warehouse(out, keys, [rid]) for rid in ids} == {
        rid: [(eid,)] for rid, eid in ids.items()}  # fmt: skip
    return found | {"dimension": warehouse(out, "SELECT COUNT(*) FROM dim_member_v1")[0][0]}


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
    marts = _mart(out, before)
    assert [marts[r] for r in ("M0057", "EV-025")] == [got[r][0] for r in ("M0057", "EV-025")]
    members = marts["dimension"]
    first = datetime.now(UTC).replace(tzinfo=None)  # the engine's clock

    # the person decides they are the same member: the next build moves M0057's loans
    decision = _decide(store, model)
    build(model, db=store, dbt_dir=out, echo=quiet)
    merged = _ids(out)
    assert merged["M0057"] == merged["EV-025"] == before["EV-025"]  # the smallest record's id
    got = _fees(out, tmp_path, merged)
    assert got["members"] == key["merged"]["members"]
    assert got["M0057"][:2] == (key["merged"]["loans"], key["merged"]["late_fees"])
    # the marts, rebuilt in full, restate the history: one member fewer, the loans moved
    assert _mart(out, merged) == {"M0057": key["merged"]["loans"],
                                  "EV-025": key["merged"]["loans"], "dimension": members - 1}  # fmt: skip
    # through which stable id: the absorbed id now points to the one that kept the records
    assert warehouse(out, "SELECT current_id FROM member_ids WHERE entity_id = ?",
                     [before["M0057"]]) == [(merged["M0057"],)]  # fmt: skip
    # MQ07: M0057's name came from M0057 alone under its own id until the merge, and now
    # from both records under the kept id (the current row Concilium held: no business end)
    as_of = (
        "SELECT entity_id, name__records FROM sat_member_golden WHERE list_contains("
        "name__records, 'M0057') AND business_to IS NULL AND valid_from <= ? AND (valid_to IS "
        "NULL OR valid_to > ?)"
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
    marts = _mart(out, split)
    assert [marts[r] for r in ("M0057", "EV-025")] == [key["split"][r]["loans"]
                                                       for r in ("M0057", "EV-025")]  # fmt: skip
    assert marts["dimension"] == members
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
               str(r.get("entityColumn")), str(r.get("fact")), str(r.get("factColumn")),
               str(r.get("metric")), str(r.get("semanticModel")), str(r.get("entity")))
              for r in rows if str(r["hub"]) == "member"}  # fmt: skip
    assert member == {
        ("member_ids", "current_id", "loan_entities", "member_ref__entity_id", "fct_loan",
         "member_entity_id", m, "loan", "member")
        for m in ("loans_per_month", "average_loan_days", "late_fees")
    }  # fmt: skip


def test_mq16_names_the_marts_and_columns_each_metric_reads(built):
    """MQ16 (issue #41): each metric reads a column of the fact's mart, in time by another, and
    is grouped by member through the fact's role column and the dimension's entity id."""
    _, out, model, _ = built
    g = joined_graph(load_model(model), out)
    got = {tuple(str(x) for x in r) for r in g.query(query_text("MQ16"))}
    fact = [(m, "measure", "loan", "fct_loan_v1", c) for m, c in (
        ("loans_per_month", "loan_id"), ("average_loan_days", "days"), ("late_fees", "late_fee"))]  # fmt: skip
    time = [(m, "time", "loan", "fct_loan_v1", "loaned_on") for m in METRICS]
    by = [("late_fees", "by member", "loan", "fct_loan_v1", "member_entity_id"),
          ("late_fees", "by member", "member", "dim_member_v1", "entity_id")]  # fmt: skip
    assert got == {*fact, *time, *by}


# ---------------------------------------------------------------------------- review 4
# One test per finding of the fourth review, from its probes (made-up data, counts only).

SEMANTIC = Path("models/semantic/_semantic_models.yml")


def _copy_built(built, tmp_path: Path) -> tuple[Path, Path, Path]:
    """A copy of the built library (its model, store and project), to change and build again."""
    tmp, _, _, _ = built
    shutil.copytree(tmp, tmp_path / "w", symlinks=True)
    w = tmp_path / "w"
    return w / "library" / "model.toml", w / "store.duckdb", w / "dbt"


def _loans(model: Path) -> tuple[Path, list[str]]:
    f = model.parent / "loans.csv"
    return f, f.read_text(encoding="utf-8").splitlines()


def _metric_loans(out: Path, tmp: Path) -> int:
    rows = mf_rows(out, tmp / "all.csv", "--metrics", "loans_per_month")
    return sum(int(r["loans_per_month"]) for r in rows)


def test_m5_a_back_dated_loan_is_counted(built, tmp_path):
    """M5 (p02) and issue #34: a loan dated before every loaded one reaches the metrics: the
    load date is the load time, so the vault's high-water mark (on) passes a late row, and the
    build compares the engine's records with the warehouse's and checks that the load skipped
    no staged row."""
    model, store, out = _copy_built(built, tmp_path)
    f, rows = _loans(model)
    head = rows[0].split(",")
    late = dict(zip(head, rows[1].split(","), strict=True))
    # a day before every loaded loan: a copy of a loan on its own day would be a second row of
    # one member, item and day, which the link's one_row_per refuses (#40)
    first = min(date.fromisoformat(r.split(",")[head.index("loaned_on")]) for r in rows[1:])
    late.update({"loan_id": "L09001", "loaned_on": (first - timedelta(days=1)).isoformat()})
    f.write_text("\n".join([*rows, ",".join(late[h] for h in head)]) + "\n", encoding="utf-8")
    done = build(model, db=store, dbt_dir=out, echo=quiet, load_time="2099-01-01 09:00:00")
    assert done["records"][("loan", "loans")] == len(rows)  # one more than before
    assert warehouse(out, "SELECT COUNT(*) FROM loan_entities") == [(len(rows),)]
    assert _metric_loans(out, tmp_path) == len(rows)
    # in the vault at the build's load time, its business date kept
    assert warehouse(out, "SELECT timezone('UTC', ldts), loaned_on FROM nhl_loan WHERE "
                     "loan_id = 'L09001'") == [(datetime(2099, 1, 1, 9), date.fromisoformat(
                         late["loaned_on"]))]  # fmt: skip


def test_the_build_refuses_a_load_time_not_after_the_last_load(built, tmp_path, capsys):
    """Issue #34: with a load time at or before the warehouse's latest load, the high-water
    mark would skip every row; the build stops before loading, with both times."""
    model, store, out = _copy_built(built, tmp_path)
    before = store.read_bytes()
    args = ["build", str(model), "--db", str(store), "--dbt", str(out), "--load-time",
            "2026-01-01"]  # fmt: skip
    assert cli.main(args) == 2
    err = capsys.readouterr().err
    assert err.startswith("error: load: the load time 2026-01-01 00:00:00 is not after the "
                          "warehouse's latest load (")  # fmt: skip
    assert err.endswith("give a later --load-time (or none: now); nothing was loaded\n")
    assert store.read_bytes() == before


def test_a_warehouse_from_before_load_times_needs_a_full_refresh(built, tmp_path, capsys):
    """Issue #34: a warehouse whose load dates were business dates (its satellites have no
    observed_at) is named, and nothing is loaded; --full-refresh builds a new one from the
    files, which then takes loads again."""
    model, store, out = _copy_built(built, tmp_path)
    con = duckdb.connect(str(out / "warehouse.duckdb"))
    try:  # the satellites as the old convention built them
        for s in ("sat_member_members_v0", "sat_member_events_v0"):
            con.execute(f"ALTER TABLE {s} DROP COLUMN observed_at")
    finally:
        con.close()
    args = ["build", str(model), "--db", str(store), "--dbt", str(out)]
    assert cli.main(args) == 2
    assert capsys.readouterr().err == (
        "error: load: the warehouse warehouse.duckdb was built before load times (issue #34): "
        "its load dates are business dates, and sat_member_events_v0, sat_member_members_v0 "
        "have no observed_at; rebuild it from the source files with --full-refresh (the rows "
        "no longer in the files are not kept); nothing was loaded\n"
    )
    done = build(model, db=store, dbt_dir=out, echo=quiet, full_refresh=True)
    assert done["check"].violations == []
    assert warehouse(out, "SELECT COUNT(*) FROM sat_member_members_v0 WHERE observed_at IS "
                     "NULL") == [(0,)]  # fmt: skip


def test_m5_a_corrected_loan_is_counted_once_and_builds_again(built, tmp_path):
    """M5 and S1 (p13): the source corrects a loan (another member, another date); the link
    holds both versions, the reconciled rows hold the current one, and the next build passes."""
    model, store, out = _copy_built(built, tmp_path)
    f, rows = _loans(model)
    head = rows[0].split(",")
    cells = rows[-1].split(",")
    cells[head.index("loaned_on")] = "2026-12-05"
    rows[-1] = ",".join(cells)
    f.write_text("\n".join(rows) + "\n", encoding="utf-8")
    for _ in range(2):
        build(model, db=store, dbt_dir=out, echo=quiet)
        rid = cells[head.index("loan_id")]
        assert warehouse(out, "SELECT COUNT(*) FROM loan_entities WHERE loan_id = ?",
                         [rid]) == [(1,)]  # fmt: skip
        assert _metric_loans(out, tmp_path) == len(rows) - 1


def test_m5_the_build_refuses_a_warehouse_that_disagrees_with_the_engine(built, tmp_path):
    """M5: the counts are compared per source and per link, and a mismatch is a failure."""
    from concilium.build import compare_counts

    model, _, out = _copy_built(built, tmp_path)
    m = load_model(model)
    good = {("loan", "loans"): 300, ("member", "members"): 57, ("member", "events"): 40}
    assert compare_counts(m, good, out / "warehouse.duckdb", out) == []
    bad = compare_counts(m, good | {("loan", "loans"): 301}, out / "warehouse.duckdb", out)
    assert bad and all("301" in x and "300" in x for x in bad)


def test_s1_a_failed_build_leaves_the_last_good_warehouse(built, tmp_path):
    """S1 (p08): the build goes to a copy, swapped in only when dbt and the check pass; a
    failed one leaves the warehouse, the export and target/ of the last good build."""
    from concilium.build import BuildFailed

    model, store, out = _copy_built(built, tmp_path)
    before = warehouse(out, "SELECT COUNT(*) FROM loan_entities")
    export = (out / EXPORT_NAME).read_bytes()
    manifest = (out / "target" / "manifest.json").read_bytes()
    f, rows = _loans(model)
    head = rows[0].split(",")
    cells = rows[1].split(",")
    cells[head.index("late_fee")] = "n/a"  # dbt's cast test fails the build
    extra = list(cells)
    extra[head.index("loan_id")] = "L09002"
    f.write_text("\n".join([*rows, ",".join(extra)]) + "\n", encoding="utf-8")
    with pytest.raises(BuildFailed) as e:
        build(model, db=store, dbt_dir=out, echo=quiet)
    assert e.value.step == "dbt build"
    assert warehouse(out, "SELECT COUNT(*) FROM loan_entities") == before
    assert (out / EXPORT_NAME).read_bytes() == export
    assert (out / "target" / "manifest.json").read_bytes() == manifest
    assert not (out / ".concilium-build").exists()


def _edit_yaml(out: Path, tmp_path: Path, edit) -> Path:
    import yaml

    edited = _edited(out, tmp_path)
    doc = yaml.safe_load((edited / SEMANTIC).read_text(encoding="utf-8"))
    edit(doc)
    (edited / SEMANTIC).write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return edited


def _sm(doc, name):
    return next(s for s in doc["semantic_models"] if s["name"] == name)


def _mt(doc, name):
    return next(m for m in doc["metrics"] if m["name"] == name)


def _set(path, value):
    def f(doc):
        *head, last = path
        x = doc
        for k in head:
            x = k(x) if callable(k) else x[k]
        x[last] = value

    return f


def _named(kind, name):
    return lambda xs: next(x for x in xs[kind] if x["name"] == name)


DRIFT = {  # p03, p03b, p07, p16: each changes an answer or what an answer means
    "metric_filter": _set([lambda d: _mt(d, "late_fees"), "filter"],
                          "{{ Dimension('loan__loaned_on') }} >= '2026-06-01'"),
    "measure_filter": _set([lambda d: _mt(d, "late_fees"), "type_params", "measure"],
                           {"name": "loan_late_fee_sum", "fill_nulls_with": 7}),
    "entity_expr": _set([lambda d: _sm(d, "loan"), _named("entities", "member"), "expr"],
                        "item_entity_id"),
    "dimension_expr": _set([lambda d: _sm(d, "member"), _named("dimensions", "name"), "expr"],
                           "joined_on"),
    "metric_grain": _set([lambda d: _mt(d, "late_fees"), "time_granularity"], "year"),
    "dimension_grain": _set([lambda d: _sm(d, "loan"), _named("dimensions", "loaned_on"),
                             "type_params", "time_granularity"], "month"),
    "non_additive": _set([lambda d: _sm(d, "loan"), _named("measures", "loan_late_fee_sum"),
                          "non_additive_dimension"], {"name": "loaned_on"}),
    "borrowed_iri": _set([lambda d: _sm(d, "member"), _named("dimensions", "name"), "config",
                          "meta", "concilium"], "urn:concilium:model:library/link/loan"),
    "no_meta": lambda d: _sm(d, "loan")["entities"][1].pop("config"),
    "renamed_metric": _set([lambda d: _mt(d, "late_fees"), "name"], "fees_total"),
    "disabled_metric": _set([lambda d: _mt(d, "average_loan_days"), "config", "enabled"], False),
    "model_ref": _set([lambda d: _sm(d, "loan"), "model"], "ref('nhl_loan')"),
    # an older version of the mart, or the latest unpinned: not what the model generates
    "model_version": _set([lambda d: _sm(d, "member"), "model"], "ref('dim_item', v=1)"),
}  # fmt: skip


@pytest.mark.parametrize("name", sorted(DRIFT))
def test_m1_every_property_metricflow_reads_is_checked(built, tmp_path, name):
    """M1, M2, M3, S5 (p03, p03b, p07, p16): an edit to anything MetricFlow reads is refused
    by the comparison with what the model generates, besides the file's own hash (S2)."""
    tmp, out, model, _ = built
    edited = _edit_yaml(out, tmp_path, DRIFT[name])
    done = _parse(edited, tmp / "dbt" / EXPORT_NAME)
    if done.returncode != 0:  # dbt itself refused it: also not passed
        return
    r = check_dbt(load_model(model), edited)
    by_file = [v for v in r.violations if v.startswith(str(SEMANTIC.as_posix()))]
    assert by_file, name
    assert [v for v in r.violations if v not in by_file], name


def test_s2_a_hand_edit_to_generated_sql_is_refused(built, tmp_path):
    """S2 (p03b): a generated SQL file edited by hand (the current rows' filter dropped), with
    nothing MetricFlow reads changed, is named; CRLF line ends are not an edit."""
    tmp, out, model, _ = built
    edited = _edited(out, tmp_path)
    sql = edited / "models" / "marts" / "dim_member_v1.sql"
    text = sql.read_text(encoding="utf-8")
    sql.write_bytes(text.replace("\n", "\r\n").encode("utf-8"))
    assert _parse(edited, tmp / "dbt" / EXPORT_NAME).returncode == 0
    assert check_dbt(load_model(model), edited).violations == []
    sql.write_text(text.replace("\nWHERE g.valid_to IS NULL", ""), encoding="utf-8")
    assert check_dbt(load_model(model), edited).violations == [
        "models/marts/dim_member_v1.sql: not what was generated (edited by hand): edit the "
        "model and generate again"
    ]


def test_s5_a_project_that_disables_its_layers_is_refused(built, tmp_path):
    """S5 (p04): turning the semantic layer off in dbt_project.yml, with the export given, is
    named node by node."""
    tmp, out, model, _ = built
    edited = _edited(out, tmp_path)
    p = edited / "dbt_project.yml"
    text = p.read_text(encoding="utf-8")
    on = "+enabled: \"{{ var('concilium_export', '') != '' }}\""
    i = text.index("semantic-models:")
    off = text[:i] + text[i:].replace(on, "+enabled: false")  # semantic models and metrics
    p.write_text(off, encoding="utf-8")
    assert _parse(edited, tmp / "dbt" / EXPORT_NAME).returncode == 0
    v = check_dbt(load_model(model), edited).violations
    assert "dbt_project.yml: not what was generated (edited by hand): edit the model and " \
           "generate again" in v  # fmt: skip
    assert sum("disabled (enabled: false) by hand" in x for x in v) == 6  # 3 and 3
    # the semantic models alone: dbt refuses it (a metric uses their measures)
    p.write_text(text[:i] + text[i:].replace(on, "+enabled: false", 1), encoding="utf-8")
    assert _parse(edited, tmp / "dbt" / EXPORT_NAME).returncode != 0


def test_s6_personal_attributes_are_no_dimension(built):
    """S6: the satellites' phone is personal (suggest drafts it so), and so is the member's key
    (email): the dimension mart and its semantic model have neither, and MetricFlow cannot list
    them."""
    tmp, out, model, _ = built
    m = load_model(model)
    assert {s.name: s.personal for s in m.satellites} == {
        "member_members": ("phone",),
        "member_events": ("phone",),
    }
    semantic = json.loads((out / "target" / "semantic_manifest.json").read_text("utf-8"))
    dims = {sm["name"]: {d["name"] for d in sm["dimensions"]} for sm in
            semantic["semantic_models"]}  # fmt: skip
    assert "name" in dims["member"] and not {"phone", "email"} & dims["member"]
    assert not {"phone", "email"} & {ms["expr"] for sm in semantic["semantic_models"]
                                     for ms in sm.get("measures", [])}  # fmt: skip
    mart = (out / "models" / "marts" / "dim_member_v1.sql").read_text("utf-8")
    assert "phone" not in mart and "email" not in mart
    ignored = (out / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert {"*.duckdb", "target/", "dbt_packages/"} <= set(ignored)  # the data stays out of git


def test_s3_a_model_with_no_metrics_builds(packages, tmp_path):
    """S3 (p12): no metric, no MetricFlow check; the build passes and says so."""
    lines = []
    out = library_project(
        tmp_path, packages, leave={"metrics": {"loans_per_month", "average_loan_days", "late_fees"}}
    )
    model = tmp_path / "library" / "model.toml"
    done = build(model, db=tmp_path / "store.duckdb", dbt_dir=out, echo=lines.append)
    assert done["check"].violations == []
    assert "no metric for MetricFlow to check" in lines[2]
