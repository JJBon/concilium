"""Revising a person's decision (maintainer, 2026-12-29): ``Engine.revise`` supersedes it.

Both decisions stay in the history; the new one names the one it supersedes, and only it is in
force. The lineage (``Engine.decisions``, ``earlier_decisions``) and the RDF export
(``mdm:supersedes``, CQ16) show the supersession. Only a person revises; a model cannot.
"""

import pytest
from test_cannot_link import RECS, different, et, held_pairs, write

from concilium import Engine, GuardError, Model, Person
from concilium.ontology import MDM, query_text, validate


def kept_apart() -> tuple[Engine, str]:
    e = Engine(et())
    e.add_records(RECS)
    return e, different(e, "a", "b")


def test_revising_a_different_lets_the_records_join():
    e, first = kept_apart()
    assert len({e.entity_of(r) for r in "abc"}) == 3
    new = e.revise(first, same=True, decided_by=Person("s2"), question="Same after all?")
    assert len({e.entity_of(r) for r in "abc"}) == 1
    assert not held_pairs(e)
    by_id = {d["decision_id"]: d for d in e.decisions()}
    assert by_id[first]["value"] == "different" and by_id[new]["value"] == "same"
    assert by_id[new]["supersedes"] == first and by_id[new]["decided_by"] == "s2"


def test_revising_a_same_keeps_them_apart():
    e = Engine(et())
    e.add_records(RECS[:2])
    (item,) = e.open_candidates()  # the key guard asks about a and b
    same = e.resolve(item["candidate_id"], same=True, decided_by=Person("s1"), question="Same?")
    assert e.entity_of("a") == e.entity_of("b")
    e.revise(same, same=False, decided_by=Person("s2"), question="Different after all?")
    assert e.entity_of("a") != e.entity_of("b")
    e.add_record(RECS[2])  # c links both: it joins neither, as for any "different"
    assert len({e.entity_of(r) for r in "abc"}) == 3


def test_revising_settles_two_contradicting_sames():
    e, first = kept_apart()
    held = held_pairs(e)
    e.resolve(held[("b", "c")]["candidate_id"], same=True, decided_by=Person("s2"), question="?")
    (ac,) = e.open_candidates()
    e.resolve(ac["candidate_id"], same=True, decided_by=Person("s3"), question="?")
    assert len({e.entity_of(r) for r in "abc"}) == 3  # neither "same" wins
    x = held_pairs(e)[("a", "c")]
    with pytest.raises(ValueError, match="revise the earlier 'different'"):
        e.resolve(x["candidate_id"], same=True, decided_by=Person("s4"), question="?")
    e.revise(first, same=True, decided_by=Person("s4"), question="a and b are one?")
    assert len({e.entity_of(r) for r in "abc"}) == 1
    assert not e.open_candidates()


def conflicted() -> tuple[Engine, dict]:
    from conftest import ORG_RECORDS, ORG_TYPE

    from concilium import EntityType

    e = Engine(EntityType.from_toml(ORG_TYPE))
    e.load_batch(ORG_RECORDS)
    (c,) = [c for c in e.open_conflicts() if c["attribute"] == "founded_year" and c["view"] == "current"][:1]  # fmt: skip
    return e, c


def test_revising_a_conflict_choice():
    e, c = conflicted()
    values = sorted({x["value"] for x in e.claims(c["conflict_id"])})
    first = e.resolve(
        c["conflict_id"], value=values[0], decided_by=Person("s1"), question="Which year?"
    )
    year = {v["attribute"]: v for v in e.view("current", c["entity_id"])}["founded_year"]
    assert (year["value"], year["decision_id"]) == (values[0], first)
    new = e.revise(first, value=values[1], decided_by=Person("s2"), question="Which year, again?")
    year = {v["attribute"]: v for v in e.view("current", c["entity_id"])}["founded_year"]
    assert (year["value"], year["decision_id"], year["status"]) == (values[1], new, "decided")
    assert {d["decision_id"] for d in e.decisions()} >= {first, new}
    (earlier,) = e.earlier_decisions(year["conflict_id"])
    assert earlier["decision_id"] == first and earlier["superseded_by"] == new
    with pytest.raises(ValueError, match="one of the conflicting values"):
        e.revise(new, value="1066", decided_by=Person("s3"), question="?")


def test_only_a_person_revises_and_only_a_decision_in_force():
    e, first = kept_apart()
    with pytest.raises(GuardError):
        e.revise(first, same=True, decided_by=Model("agent"), question="?")
    with pytest.raises(GuardError):
        e.revise(first, same=True, decided_by=Person("s2"), question=" ")
    with pytest.raises(ValueError, match="already says 'different'"):
        e.revise(first, same=False, decided_by=Person("s2"), question="?")
    with pytest.raises(KeyError):
        e.revise("dec-nope", same=True, decided_by=Person("s2"), question="?")
    new = e.revise(first, same=True, decided_by=Person("s2"), question="?")
    with pytest.raises(ValueError, match=f"already superseded by {new}"):
        e.revise(first, same=False, decided_by=Person("s3"), question="?")
    # a model's proposal is not a decision
    e2, c2 = conflicted()
    prop = e2.propose(c2["conflict_id"], value=e2.claims(c2["conflict_id"])[0]["value"],
                      proposed_by=Model("agent"), reason="the registry")  # fmt: skip
    with pytest.raises(ValueError, match="proposal, not a decision"):
        e2.revise(prop, value="x", decided_by=Person("s1"), question="?")


def test_the_revision_is_in_the_rdf_export_and_lasts_a_reload(tmp_path):
    e, first = kept_apart()
    new = e.revise(first, same=True, decided_by=Person("s2"), question="Same after all?")
    g = e.to_rdf()
    conforms, report = validate(g)
    assert conforms, report
    revs = [(str(s), str(o)) for s, o in g.subject_objects(MDM.supersedes)]
    assert revs == [
        (
            f"urn:concilium:organisation/decision/{new}",
            f"urn:concilium:organisation/decision/{first}",
        )
    ]
    (row,) = g.query(query_text("CQ16"))
    assert (str(row.by).rsplit("/", 1)[1], str(row.says), str(row.earlierSaid)) == (
        "s2",
        "same entity",
        "not the same entity",
    )
    reload = Engine(et(), e.db)
    reload.load_batch(write(tmp_path / "r.csv", et(), RECS))
    assert len({reload.entity_of(r) for r in "abc"}) == 1
    assert reload.snapshot() == e.snapshot()
