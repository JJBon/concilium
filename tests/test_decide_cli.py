"""``concilium decide``: the person answers in a terminal, as themselves (no MCP needed).

It is what the MCP server's ``resolve`` sends a person to when the client cannot ask them.
The question it prints is the one recorded; the options come from the claims.
"""

import shutil
from pathlib import Path

import pytest
from test_cannot_link import RECS, et

from concilium import Engine, Model, Person
from concilium.backend import DuckDBBackend
from concilium.cli import main
from concilium.steward import (
    NotAnswerable,
    decide_command,
    question_for,
    record,
    revision_for,
)

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def town(tmp_path):
    data = tmp_path / "data"
    shutil.copytree(ROOT / "tutorial" / "data", data)
    toml, db = data / "entity.toml", tmp_path / "town.duckdb"
    assert main(["run", str(toml), str(data / "records.csv"), "--db", str(db)]) == 0
    return str(toml), str(db)


def opened(town):
    from concilium import EntityType

    toml, db = town
    return Engine(EntityType.from_toml(toml), DuckDBBackend(db))


def first(town, kind):
    e = opened(town)
    try:
        return next(i for i in e.steward_queue() if i["kind"] == kind)
    finally:
        e.db.con.close()


def decisions(town):
    e = opened(town)
    try:
        return e.decisions()
    finally:
        e.db.con.close()


def test_decide_records_the_choice_as_the_person_running_it(town, capsys):
    toml, db = town
    item = first(town, "conflict")
    value = str(item["claims"][-1]["value"])
    args = ["decide", toml, "--db", db, "--item", item["item_id"], "--choice", value]
    assert main([*args, "--person", "Sam Steward", "--yes"]) == 0
    out = capsys.readouterr().out
    (d,) = decisions(town)
    assert (d["kind"], d["decided_by"], d["value"]) == ("person", "Sam Steward", value)
    assert out.startswith(d["question"])  # the question printed is the one recorded
    assert f"Recorded {d['decision_id']}" in out


def test_the_person_comes_from_concilium_person(town, monkeypatch):
    toml, db = town
    monkeypatch.setenv("CONCILIUM_PERSON", "Ana Steward")
    item = first(town, "candidate")
    args = ["decide", toml, "--db", db, "--item", item["item_id"], "--choice", "same", "--yes"]
    assert main(args) == 0
    (d,) = decisions(town)
    assert (d["decided_by"], d["value"]) == ("Ana Steward", "same")


def test_without_a_person_nothing_is_recorded(town, monkeypatch, capsys):
    toml, db = town
    monkeypatch.delenv("CONCILIUM_PERSON", raising=False)
    item = first(town, "candidate")
    args = ["decide", toml, "--db", db, "--item", item["item_id"], "--choice", "same", "--yes"]
    assert main(args) == 2
    assert "who decides?" in capsys.readouterr().err
    assert decisions(town) == []


@pytest.mark.parametrize(
    "extra, message",
    [
        (["--choice", "2042", "--yes"], "is not one of the options"),
        (["--choice", "same"], "confirm with --yes"),  # no terminal to ask in
        ([], "give --choice"),
    ],
)
def test_a_bad_or_unconfirmed_answer_records_nothing(town, capsys, extra, message):
    toml, db = town
    item = first(town, "candidate" if "same" in extra else "conflict")
    args = ["decide", toml, "--db", db, "--item", item["item_id"], "--person", "Sam", *extra]
    assert main(args) == 2
    err = capsys.readouterr().err
    assert message in err and "Traceback" not in err
    assert decisions(town) == []


def test_an_unknown_or_answered_item_is_a_clear_error(town, capsys):
    toml, db = town
    assert main(["decide", toml, "--db", db, "--item", "nope", "--person", "S"]) == 2
    assert "no open conflict or possible duplicate 'nope'" in capsys.readouterr().err
    item = first(town, "candidate")["item_id"]
    base = ["decide", toml, "--db", db, "--item", item, "--person", "S", "--yes"]
    assert main([*base, "--choice", "same"]) == 0
    assert main([*base, "--choice", "different"]) == 2
    assert "already decided by a person" in capsys.readouterr().err


def test_in_a_terminal_it_asks_for_the_choice_and_the_confirmation(town, monkeypatch, capsys):
    toml, db = town
    item = first(town, "conflict")
    answers = iter(["2", "y"])
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    assert main(["decide", toml, "--db", db, "--item", item["item_id"], "--person", "Sam"]) == 0
    (d,) = decisions(town)
    assert d["value"] == list(dict.fromkeys(str(c["value"]) for c in item["claims"]))[1]
    out = capsys.readouterr().out
    assert "  1. " in out and "  2. " in out


def test_in_a_terminal_saying_no_records_nothing(town, monkeypatch):
    toml, db = town
    item = first(town, "candidate")
    answers = iter(["same", "n"])
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    assert main(["decide", toml, "--db", db, "--item", item["item_id"], "--person", "S"]) == 1
    assert decisions(town) == []


def test_revising_a_decision(town):
    toml, db = town
    item = first(town, "candidate")["item_id"]
    base = ["decide", toml, "--db", db, "--person", "Sam", "--yes"]
    assert main([*base, "--item", item, "--choice", "same"]) == 0
    (d,) = decisions(town)
    assert main([*base, "--decision", d["decision_id"], "--choice", "different"]) == 0
    old, new = decisions(town)
    assert new["supersedes"] == old["decision_id"] and new["value"] == "different"
    assert "Revise it" in new["question"]
    from concilium.shown import quoted_block

    assert quoted_block(old["question"]) in new["question"]  # the earlier question, quoted
    # the superseded one cannot be revised again
    assert main([*base, "--decision", d["decision_id"], "--choice", "same"]) == 2


# ---------------------------------------------------------------------- the questions


def test_a_conflict_offers_the_claimed_values_and_shows_suggestions(town):
    e = opened(town)
    item = next(i for i in e.steward_queue() if i["kind"] == "conflict")
    claimed = list(dict.fromkeys(str(c["value"]) for c in item["claims"]))
    pid = e.propose(item["item_id"], proposed_by=Model("m"), reason="newest", value=claimed[0])
    q = question_for(e, item["item_id"])
    assert q.options == tuple(claimed) and q.kind == "conflict"
    assert "A suggestion (not a decision)" in q.text and "m suggests" in q.text
    (did,) = record(e, q, claimed[0], Person("Sam"), accepts=pid)
    d = next(x for x in e.decisions() if x["decision_id"] == did)
    assert d["accepts"] == pid and d["question"] == q.text


def test_accepts_is_kept_only_when_the_person_chose_what_was_proposed(town):
    e = opened(town)
    item = next(i for i in e.steward_queue() if i["kind"] == "candidate")
    pid = e.propose(item["item_id"], proposed_by=Model("m"), reason="same phone", same=True)
    q = question_for(e, item["item_id"])
    (did,) = record(e, q, "different", Person("Sam"), accepts=pid)
    assert next(x for x in e.decisions() if x["decision_id"] == did)["accepts"] is None


def test_record_needs_a_person_and_an_option(town):
    e = opened(town)
    item = next(i for i in e.steward_queue() if i["kind"] == "candidate")
    q = question_for(e, item["item_id"])
    with pytest.raises(TypeError, match="only a Person"):
        record(e, q, "same", Model("m"))
    with pytest.raises(ValueError, match="not one of the options"):
        record(e, q, "maybe", Person("Sam"))
    assert e.decisions() == []


def test_a_record_linked_to_both_sides_is_asked_which_side_it_is_on():
    e = Engine(et())
    e.add_records(RECS)
    (item,) = [c for c in e.open_candidates() if (c["a"], c["b"]) == ("a", "b")]
    e.resolve(item["candidate_id"], same=False, decided_by=Person("s1"), question="Same?")
    held = [c for c in e.open_candidates() if c["rule"] == "cannot-link"]
    q = question_for(e, held[0]["candidate_id"])
    assert q.kind == "side" and q.contested == "c" and q.options == ("a", "b", "none")
    ids = record(e, q, "a", Person("Sam"))
    assert len(ids) == 2
    assert e.entity_of("c") == e.entity_of("a") != e.entity_of("b")


def test_a_proposal_cannot_be_revised_and_unknown_decisions_are_clear(town):
    e = opened(town)
    item = next(i for i in e.steward_queue() if i["kind"] == "candidate")
    pid = e.propose(item["item_id"], proposed_by=Model("m"), reason="r", same=True)
    with pytest.raises(NotAnswerable, match="a model's proposal"):
        revision_for(e, pid)
    with pytest.raises(NotAnswerable, match="no decision"):
        revision_for(e, "dec-nope")


def test_the_command_quotes_what_it_names(town):
    e = opened(town)
    cmd = decide_command(e, "c-1", person="Sam O'Neil")
    toml, db = town
    assert cmd == (
        f"concilium decide {Path(toml).as_posix()} --db {Path(db).as_posix()} --item c-1 "
        "--choice <choice> --person 'Sam O'\"'\"'Neil'"
    )
    assert "--decision d-1" in decide_command(e, "d-1", person=None, revise=True)
    assert decide_command(Engine(et()), "x", person=None).startswith(
        "concilium decide <entity.toml> --db <database>"
    )


def test_accepts_names_the_proposal_the_person_accepted(town):
    toml, db = town
    item = first(town, "candidate")
    e = opened(town)
    pid = e.propose(item["item_id"], proposed_by=Model("m"), reason="same phone", same=True)
    e.db.con.close()
    args = ["decide", toml, "--db", db, "--item", item["item_id"], "--choice", "same"]
    assert main([*args, "--accepts", pid, "--person", "Sam", "--yes"]) == 0
    d = next(x for x in decisions(town) if x["kind"] == "person")
    assert d["accepts"] == pid
    assert f"--accepts {pid}" in decide_command(opened(town), "x", person=None, accepts=pid)
