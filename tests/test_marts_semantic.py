"""MetricFlow's semantic models on the information marts (issue #41, piece 4): one per dimension
(``dim_<name>``, its entity the hub keyed by the stable entity id, its columns as dimensions; a
type 2 dimension as MetricFlow's slowly changing dimension) and one per fact (``fct_<name>``, a
foreign entity per role, its text and dates as dimensions, the measures), each over the latest
version of its mart, pinned; the metrics keep their names and meaning and are computed from the
facts. The semantic views are gone. The model check refuses a metric no fact projects, one whose
time is not in its fact, and one on a personal column; ``generate`` leaves out a metric whose
fact is not accepted, or that has no time.

The first tests need no dbt; the last builds a library variant where a hub is joined twice
(concilium[dbt], offline, datavault4dbt from pytest's cache, tests/dbt_run.py). The models are
the examples accepted in temporary folders by "Test Person" (tests/library_accepted.py).
Made-up data; nothing prints a value. The same numbers as before the marts, for every metric,
are in tests/test_semantic_layer.py."""

import csv
import tomllib
from pathlib import Path

import pytest
from library_accepted import accept

from concilium.model import check_model, dump_model, load_model
from concilium.model_dbt import SEMANTIC, generate, plan, render

INVOICES = Path(__file__).resolve().parents[1] / "examples" / "invoices"


def edit(path: Path, change) -> Path:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(dump_model(data), encoding="utf-8")
    return path


def section(data: dict, kind: str, name: str) -> dict:
    return next(x for x in data[kind] if x["name"] == name)


def semantic(path: Path, out: Path) -> dict:
    _, w = render(load_model(path), out)
    return w.data[SEMANTIC]


def by_name(items: list[dict]) -> dict[str, dict]:
    return {x["name"]: x for x in items}


# ---------------------------------------------------------------------------- what is generated


def test_a_semantic_model_per_mart_over_its_latest_version(tmp_path):
    sem = semantic(accept(tmp_path / "lib"), tmp_path / "dbt")
    sms = by_name(sem["semantic_models"])
    assert list(sms) == ["member", "item", "loan"]
    member, item, loan = sms["member"], sms["item"], sms["loan"]
    # a dimension: its hub's entity, keyed by the stable entity id; its columns as dimensions
    assert member["model"] == "ref('dim_member', v=1)"
    assert member["config"]["meta"]["concilium"].endswith("/dimension/member")
    assert [(e["name"], e["type"], e["expr"]) for e in member["entities"]] == [
        ("member", "primary", "entity_id")]  # fmt: skip
    assert [(d["name"], d["type"]) for d in member["dimensions"]] == [
        ("name", "categorical"), ("joined_on", "time"), ("signed_up_on", "time")]  # fmt: skip
    assert [d["name"] for d in item["dimensions"]] == ["item_code"]  # the business key
    # a fact: a foreign entity per role on its role column, its text and dates, the measures
    assert loan["model"] == "ref('fct_loan', v=1)" and loan["primary_entity"] == "loan"
    assert [(e["name"], e["type"], e["expr"]) for e in loan["entities"]] == [
        ("member", "foreign", "member_entity_id"), ("item", "foreign", "item_entity_id")]  # fmt: skip
    assert [d["name"] for d in loan["dimensions"]] == ["loan_id", "loaned_on"]
    assert [(m["name"], m["expr"], m["agg_time_dimension"]) for m in loan["measures"]] == [
        ("loan_loan_id_count", "loan_id", "loaned_on"),
        ("loan_days_average", "days", "loaned_on"),
        ("loan_late_fee_sum", "late_fee", "loaned_on"),
    ]
    # the metrics keep their names; nothing is on a vault table or a view of its own
    assert [m["name"] for m in sem["metrics"]] == ["loans_per_month", "average_loan_days",
                                                   "late_fees"]  # fmt: skip
    assert all(s["model"].startswith(("ref('dim_", "ref('fct_")) for s in sms.values())


def test_no_personal_column_is_a_dimension_or_a_measure(tmp_path):
    sem = semantic(accept(tmp_path / "lib"), tmp_path / "dbt")
    names = {d["name"] for s in sem["semantic_models"] for d in s["dimensions"]}
    names |= {m["expr"] for s in sem["semantic_models"] for m in s.get("measures", [])}
    assert not names & {"phone", "email"}  # personal in the satellites and the hub's key


def test_the_semantic_views_are_gone(tmp_path):
    out = tmp_path / "dbt"
    generate(load_model(accept(tmp_path / "lib")), out)
    semantic_dir = sorted(p.name for p in (out / "models" / "semantic").iterdir())
    assert semantic_dir == ["_semantic.yml", "_semantic_models.yml", "metricflow_time_spine.sql"]
    sql = {p.stem for p in (out / "models").rglob("*.sql")}
    assert not sql & {"member_current", "item_current", "loan_facts", "member_rows", "item_rows",
                      "loan_rows"}  # fmt: skip


def test_a_new_mart_version_moves_the_semantic_model(tmp_path):
    path = accept(tmp_path / "lib")
    out = tmp_path / "dbt"
    generate(load_model(path), out)
    edit(path, lambda d: section(d, "dimensions", "member")["columns"].remove("signed_up_on"))
    done = generate(load_model(path), out)
    assert done["marts"]["dim_member"] == 2
    text = (out / SEMANTIC).read_text(encoding="utf-8")
    assert "ref('dim_member', v=2)" in text and "ref('dim_member', v=1)" not in text
    assert "signed_up_on" not in text
    assert (out / "models" / "marts" / "dim_member_v1.sql").is_file()  # for SQL consumers


def test_a_type2_dimension_is_a_slowly_changing_one(tmp_path):
    path = accept(tmp_path / "lib")
    edit(path, lambda d: section(d, "dimensions", "member").update(history="type2"))
    member = by_name(semantic(path, tmp_path / "dbt")["semantic_models"])["member"]
    assert [(e["name"], e["type"]) for e in member["entities"]] == [("member", "natural")]
    assert member["primary_entity"] == "member_version"
    dims = by_name(member["dimensions"])
    # the validity window is business time (issue #34): an event joins the version true at its
    # date; known_from (processing time: since when Concilium holds the row) is a time too
    assert dims["business_from"]["type_params"]["validity_params"] == {"is_start": True,
                                                                       "is_end": False}  # fmt: skip
    assert dims["business_to"]["type_params"]["validity_params"] == {"is_start": False,
                                                                     "is_end": True}  # fmt: skip
    assert dims["known_from"] == {"name": "known_from", "type": "time",
                                  "type_params": {"time_granularity": "day"},
                                  "config": dims["known_from"]["config"]}  # fmt: skip
    assert "valid_from" not in dims and "valid_to" not in dims


def test_a_key_named_like_its_hub_is_the_entity_not_a_dimension(tmp_path):
    """The invoices' hub invoice is keyed by invoice: MetricFlow gives a name one kind, and the
    entity invoice (one per stable entity id) already groups by it."""
    path = accept(tmp_path / "invoices", example=INVOICES)
    sms = by_name(semantic(path, tmp_path / "dbt")["semantic_models"])
    assert sms["invoice"]["dimensions"] == []
    assert [e["name"] for e in sms["invoice"]["entities"]] == ["invoice"]
    assert [d["name"] for d in sms["customer"]["dimensions"]] == ["tax_id", "name", "city"]


def _joined_twice(lib: Path) -> Path:
    """The library with a second reference to member on each loan (returned_to, made up): the
    link joins member twice, so the fact uses the dimension member under two roles."""
    path = accept(lib)
    f = lib / "loans.csv"
    with open(f, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    refs = [r["member_ref"] for r in rows]
    with open(f, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=[*rows[0], "returned_to"], lineterminator="\n")
        w.writeheader()
        for i, r in enumerate(rows):
            w.writerow({**r, "returned_to": refs[(i + 1) % len(refs)]})

    def change(d):
        lk = section(d, "links", "loan")
        lk["hubs"] = ["member", "item", "member"]
        lk["from"]["columns"] = ["member_ref", "item_code", "returned_to"]
        lk["refers_to"]["returned_to"] = ["members.member_no", "events.attendee_id"]
        lk["one_row_per"] = ["member_ref", "item", "loaned_on"]

    return edit(path, change)


def test_a_hub_joined_twice_joins_under_each_role(tmp_path):
    sms = by_name(semantic(_joined_twice(tmp_path / "lib"), tmp_path / "dbt")["semantic_models"])
    assert [(e["name"], e["type"]) for e in sms["member"]["entities"]] == [
        ("member", "primary"), ("member_ref", "unique"), ("returned_to", "unique")]  # fmt: skip
    assert [(e["name"], e["expr"]) for e in sms["loan"]["entities"]] == [
        ("member_ref", "member_ref_entity_id"), ("item", "item_entity_id"),
        ("returned_to", "returned_to_entity_id")]  # fmt: skip


# ---------------------------------------------------------------------------- what is refused


def _violations(path: Path) -> list[str]:
    return check_model(load_model(path)).violations


def test_a_metric_no_fact_projects_is_refused_by_name(tmp_path):
    path = edit(accept(tmp_path / "lib"),
                lambda d: section(d, "facts", "loan")["columns"].remove("late_fee"))  # fmt: skip
    assert _violations(path) == [
        "metric 'late_fees': measures late_fee of the link loan, and no fact of loan projects "
        "it: metrics are computed from the information marts; add late_fee to the columns of a "
        "fact of loan, or a [[facts]] of it (model suggest drafts one)"
    ]
    # a model with metrics and no marts at all (written before #41) is refused the same way
    path = edit(accept(tmp_path / "lib2"), lambda d: (d.pop("facts"), d.pop("dimensions")))
    assert len(_violations(path)) == 3
    assert all("no fact of loan projects it" in v for v in _violations(path))


def test_a_metric_whose_time_is_not_in_its_fact_is_refused(tmp_path):
    path = edit(accept(tmp_path / "lib"),
                lambda d: section(d, "facts", "loan")["columns"].remove("loaned_on"))  # fmt: skip
    v = _violations(path)
    assert len(v) == 3 and all(
        "is in time by loaned_on, and no fact of loan that projects" in x for x in v)  # fmt: skip


def test_a_metric_on_a_personal_column_is_refused(tmp_path):
    path = edit(accept(tmp_path / "lib"),
                lambda d: section(d, "links", "loan").update(personal=["late_fee"]))  # fmt: skip
    v = _violations(path)
    assert "metric 'late_fees': measures late_fee, which is personal: a personal column is never " \
           "in a mart, so no metric measures it; measure another column" in v  # fmt: skip


def test_a_metric_whose_fact_is_not_accepted_is_left_out(tmp_path):
    path = accept(tmp_path / "lib", leave={"facts": {"loan"}})
    p = plan(load_model(path))
    assert p.model.metrics == ()
    assert "metric 'late_fees': its fact 'loan' is not generated" in p.left_out
    _, w = render(load_model(path), tmp_path / "dbt")
    sem = w.data[SEMANTIC]
    assert "metrics" not in sem and [s["name"] for s in sem["semantic_models"]] == ["member",
                                                                                     "item"]  # fmt: skip


def test_a_metric_with_no_time_is_left_out_with_why(tmp_path):
    path = edit(accept(tmp_path / "lib"), lambda d: section(d, "metrics", "late_fees").pop("time"))
    p = plan(load_model(path))
    assert [m.name for m in p.model.metrics] == ["loans_per_month", "average_loan_days"]
    assert ("metric 'late_fees': it has no time, and MetricFlow puts every measure in time by a "
            "date of its semantic model: the fact 'loan' has no load time (a mart holds only the "
            "model's columns); name one of its date or timestamp columns "
            '(time = "<column>")') in p.left_out  # fmt: skip


# ---------------------------------------------------------------------------- with dbt


@pytest.mark.dbt
def test_a_hub_joined_twice_is_grouped_by_each_role_in_metricflow(packages, tmp_path):
    """A fact that uses member under two roles (member_ref, returned_to) builds, passes the
    check, and MetricFlow groups its metrics by either role's attributes; by the hub's own
    name it refuses: which role would be a guess."""
    from dbt_run import mf, mf_rows, place_packages

    from concilium.build import build

    path = _joined_twice(tmp_path / "lib")
    out = tmp_path / "dbt"
    generate(load_model(path), out)
    place_packages(out, packages)
    done = build(path, db=tmp_path / "store.duckdb", dbt_dir=out, echo=lambda _line: None)
    assert done["check"].violations == []
    for role in ("member_ref", "returned_to"):
        got = mf_rows(out, tmp_path / f"{role}.csv", "--metrics", "loans_per_month",
                      "--group-by", f"{role}__name")  # fmt: skip
        assert sum(int(r["loans_per_month"]) for r in got) == 300, role
    ambiguous = mf(out, "query", "--metrics", "loans_per_month", "--group-by", "member__name")
    assert ambiguous.returncode != 0 and "multiple matching join paths" in ambiguous.stdout
