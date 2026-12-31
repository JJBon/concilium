"""Phase 2's acceptance (review 3, S11): the library example loads into one store, a type per
hub and link of its model, and the planted hazards of answers.json come out as it expects.
The checks read the made-up files for their facts; nothing prints a value."""

import csv
import json
import tomllib
import warnings
from pathlib import Path

import duckdb
import pytest

from concilium import DuckDBBackend, EntityType, cli
from concilium.export import export
from concilium.model import load_model
from concilium.model_store import definition_files, entity_definitions, load, summary

LIBRARY = Path(__file__).resolve().parents[1] / "examples" / "library"
ANSWERS = json.loads((LIBRARY / "answers.json").read_text(encoding="utf-8"))


def rows(name):
    with open(LIBRARY / name, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    warnings.simplefilter("ignore")
    path = tmp_path_factory.mktemp("library") / "library.duckdb"
    db = DuckDBBackend(path)
    engines = load(load_model(LIBRARY / "model.toml"), db)
    yield path, db, engines
    db.con.close()


def test_the_entity_definitions_are_the_models():
    """The files next to the model are its derivation, so the two cannot drift apart."""
    m = load_model(LIBRARY / "model.toml")
    files = definition_files(m)
    assert sorted(files) == ["item.entity.toml", "loan.entity.toml", "member.entity.toml"]
    for name, text in files.items():
        assert (LIBRARY / name).read_text(encoding="utf-8") == text, (
            f"{name}: run concilium model entities"
        )
    for t, d in entity_definitions(m).items():
        assert EntityType.from_toml(LIBRARY / f"{t}.entity.toml") == EntityType.from_dict(d)
    assert cli.main(["model", "entities", str(LIBRARY / "model.toml"), "--check"]) == 0
    member = tomllib.loads((LIBRARY / "member.entity.toml").read_text(encoding="utf-8"))
    assert member["intake"] == {"versions": True}  # members.csv keeps versions (the model says)
    assert member["key"]["fields"] == ["email"] and member["sources"]["precedence"] == [
        "members",
        "events",
    ]


def test_one_store_holds_every_type(store):
    path, db, e = store
    assert list(e) == ["member", "item", "loan"]
    s = summary(e)
    members, events, loans = rows("members.csv"), rows("events.csv"), rows("loans.csv")
    assert s["member"]["records"] == len({r["member_no"] for r in members}) + len(events)
    assert s["member"]["record_versions"] == len(members) + len(events)
    assert s["item"]["entities"] == len({r["item_code"] for r in loans})
    assert s["loan"]["records"] == s["loan"]["entities"] == len(loans)
    # every type's tables are in the one file
    names = {r["table_name"].split("__")[0] for r in db.query(
        "SELECT table_name FROM information_schema.tables WHERE table_name LIKE '%\\_\\_%' "
        "ESCAPE '\\'")}  # fmt: skip
    assert {"member", "item", "loan"} <= names


def test_two_members_with_one_name_stay_apart(store):
    _, _, e = store
    m = e["member"]
    rosa = [r for r in rows("members.csv") if r["member_no"] in ("M0012", "M0041")]
    assert len({r["name"] for r in rosa}) == 1 and len({r["email"] for r in rosa}) == 2
    assert m.entity_of("M0012") != m.entity_of("M0041")


def test_an_email_in_capitals_matches(store):
    _, _, e = store
    m = e["member"]
    ev = next(r for r in rows("events.csv") if r["attendee_id"] == "EV-009")
    assert ev["email"] != ev["email"].lower()
    member = next(r for r in rows("members.csv") if r["email"] == ev["email"].lower())
    assert m.entity_of("EV-009") == m.entity_of(member["member_no"])


def test_phone_changes_are_versions(store):
    _, _, e = store
    m = e["member"]
    members = rows("members.csv")
    changed = sorted({r["member_no"] for r in members if [x["member_no"] for x in members].count(
        r["member_no"]) > 1})  # fmt: skip
    assert changed == ["M0007", "M0023", "M0035"]
    for no in changed:
        versions = m.record_versions(no)
        assert len(versions) == 2 and versions[0]["phone"] != versions[1]["phone"]
        assert versions[0]["name"] == versions[1]["name"]
        latest = max((r for r in members if r["member_no"] == no), key=lambda r: r["updated_at"])
        (g,) = m.golden("current", m.entity_of(no))
        assert g["phone"] == latest["phone"]  # members before events, its latest version
    # M0007 came to an event (EV-004) before the change: one member, the new phone
    assert m.entity_of("EV-004") == m.entity_of("M0007")


def test_attendees_without_email_join_by_name_and_phone(store):
    _, _, e = store
    m = e["member"]
    keyless = [r["attendee_id"] for r in rows("events.csv") if not r["email"]]
    assert len(keyless) == 5
    joined = [a for a in keyless if any(r.startswith("M") for r in m.records_of(m.entity_of(a)))]
    assert len(joined) == 4  # four of them are members with the same name and phone
    # a household phone is not a key: two attendees who share one stay apart
    assert m.entity_of("EV-029") != m.entity_of("EV-030")


def test_every_loan_points_to_an_entity(store):
    _, _, e = store
    m, loans = e["member"], e["loan"]
    refs = loans.references()
    assert len(refs) == 2 * len(rows("loans.csv"))
    assert {r["status"] for r in refs} == {"resolved"} and loans.unresolved_references() == []
    by_attendee = [r for r in refs if r["field"] == "member_ref" and r["record_id"] in {
        x["loan_id"] for x in rows("loans.csv") if x["member_ref"].startswith("EV-")}]  # fmt: skip
    assert len(by_attendee) == 16
    for r in by_attendee:
        ref = next(x["member_ref"] for x in rows("loans.csv") if x["loan_id"] == r["record_id"])
        assert r["entity_id"] == m.entity_of(ref) and r["resolved_by"] == "record_id"
    items = [r for r in refs if r["field"] == "item_code"]
    assert {r["resolved_by"] for r in items} == {"key"}


def test_the_possible_duplicate_is_asked_not_merged(store):
    _, _, e = store
    m = e["member"]
    assert m.entity_of("EV-025") != m.entity_of("M0057")
    (c,) = m.open_candidates()
    assert {c["a"], c["b"]} == {"EV-025", "M0057"}
    assert m.stats()["open_conflicts"] == 0


def test_each_view_has_its_golden_satellite(store):
    _, db, e = store
    for t, eng in e.items():
        assert eng.golden_tables == {"current": f"{t}__golden_current"}
        assert db.has_table(f"{t}__golden_current")
        assert len(eng.golden("current")) == eng.stats()["entities"]
    (g,) = e["loan"].golden("current", e["loan"].entity_of(rows("loans.csv")[0]["loan_id"]))
    assert set(g) >= {"loaned_on", "loaned_on__text", "days", "late_fee", "late_fee__text"}


def test_the_export_holds_only_the_allowed_tables(store, tmp_path):
    _, db, e = store
    out = tmp_path / "warehouse.duckdb"
    counts = export(db, out)
    allowed = {f"{t}__{x}" for t in e for x in ("golden_current", "entities", "aliases",
                                                "entity_ids")} | {"loan__references"}  # fmt: skip
    assert set(counts) == allowed
    con = duckdb.connect(str(out), read_only=True)
    got = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    con.close()
    assert got == allowed | {"concilium_export"}


def test_the_command_loads_the_model_and_prints_counts_only(tmp_path, capsys):
    warnings.simplefilter("ignore")
    db = tmp_path / "library.duckdb"
    assert cli.main(["model", "load", str(LIBRARY / "model.toml"), "--db", str(db)]) == 0
    out = capsys.readouterr().out
    got = json.loads(out)
    assert got["member"]["open_candidates"] == 1 and got["loan"]["unresolved_references"] == {}
    assert "@" not in out and "M0012" not in out  # counts, no values
    # loading again keeps the store (same definitions) and gives the same counts
    assert cli.main(["model", "load", str(LIBRARY / "model.toml"), "--db", str(db)]) == 0
    assert json.loads(capsys.readouterr().out) == got


def test_the_answer_key_names_these_hazards():
    """The hazards checked above are the ones answers.json lists for the store (phase 2)."""
    text = json.dumps(ANSWERS["hazards"])
    for planted in ("M0012", "EV-009", "M0007", "EV-029", "EV-025", "attendee ids"):
        assert planted in text


def _copy(tmp_path):
    import shutil

    for name in ("members.csv", "events.csv", "loans.csv", "questions.md", "model.toml"):
        shutil.copy(LIBRARY / name, tmp_path / name)
    return tmp_path / "model.toml"


def test_a_record_id_used_by_two_sources_is_refused(tmp_path):
    model = _copy(tmp_path)
    ev = tmp_path / "events.csv"
    text = ev.read_text(encoding="utf-8")
    first = rows("events.csv")[0]["attendee_id"]
    ev.write_text(text.replace(first, rows("members.csv")[0]["member_no"], 1), encoding="utf-8")
    db = DuckDBBackend()
    with pytest.raises(Exception, match="a record id is used by two of its sources"):
        load(load_model(model), db)
    assert not db.has_table("member__records")  # nothing of the type was loaded


def test_refers_to_a_column_that_is_not_a_record_id_is_refused(tmp_path):
    from concilium.config import ConfigError

    model = _copy(tmp_path)
    model.write_text(
        model.read_text(encoding="utf-8").replace('"events.attendee_id"', '"events.email"'),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="'events.email' is not the record id of a source"):
        entity_definitions(load_model(model))
