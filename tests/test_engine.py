"""Each pipeline step on the small organisation example."""

import pytest

from concilium import Engine, GuardError, Model, Person
from concilium.backend import DuckDBBackend


def ent(engine, rid):
    return engine.entity_of(rid)


def value(engine, view, rid, attribute):
    rows = [r for r in engine.view(view, ent(engine, rid)) if r["attribute"] == attribute]
    assert len(rows) == 1
    return rows[0]


def test_stats(engine):
    assert engine.stats() == {
        "records": 9,
        "entities": 5,
        "open_conflicts": 4,
        "open_candidates": 1,
        "oversized_blocks": 0,
        "unparsed_observed_at": 0,
    }


def test_clusters(engine):
    assert engine.records_of(ent(engine, "r01")) == ["r01", "r02", "r03", "r04"]
    assert engine.records_of(ent(engine, "r05")) == ["r05", "r06"]
    for rid in ("r07", "r08", "r09"):
        assert engine.records_of(ent(engine, rid)) == [rid]


def test_match_rules_recorded(engine):
    pairs = {
        (r["a"], r["b"]): r["rule"] for r in engine.db.query(f"SELECT * FROM {engine.t.pairs}")
    }
    assert pairs[("r01", "r04")] == "exact-key"
    assert pairs[("r01", "r02")] == "normalised-key"  # REG-001 vs reg-001
    assert pairs[("r02", "r03")] == "name-postcode"  # r03 has no key; "Limited" becomes "ltd"
    assert ("r01", "r03") not in pairs  # "alder bakery" is not "alder bakery ltd"


def test_name_postcode_needs_a_missing_key(org_type):
    # Same name and postcode but different keys: not the same organisation.
    e = Engine(org_type)
    for rid, key in (("x1", "K-1"), ("x2", "K-2")):
        e.add_record(
            {
                "record_id": rid,
                "source": "crm",
                "registry_id": key,
                "name": "Elm Ltd",
                "postcode": "Z1",
                "updated_at": "2026-01-01",
            }
        )
    assert ent(e, "x1") != ent(e, "x2")


def test_survivorship_most_recent(engine):
    v = value(engine, "current", "r01", "name")
    assert (v["value"], v["rule"], v["status"]) == ("Alder Bakery Ltd", "most_recent", "settled")
    assert engine.lineage("current", ent(engine, "r01"), "name") == ["r04"]


def test_survivorship_correction_supersedes(engine):
    v = value(engine, "current", "r01", "phone")
    assert (v["value"], v["rule"]) == ("0100 000001", "correction_supersedes")
    assert engine.lineage("current", ent(engine, "r01"), "phone") == ["r01", "r04"]


def test_survivorship_agreement_with_normalisation(engine):
    v = value(engine, "current", "r05", "name")  # "Birch & Sons" and "Birch and Sons"
    assert v["rule"] == "agreement"
    assert engine.lineage("current", ent(engine, "r05"), "name") == ["r05", "r06"]


def test_views_differ(engine):
    # r03 is a proposed web record: it wins on recency in current, not in confirmed_only.
    assert value(engine, "current", "r01", "city")["value"] == "East Town"
    assert value(engine, "confirmed_only", "r01", "city")["value"] == "Easton"


def test_source_precedence(org_type):
    e = Engine(org_type)
    e.add_records(
        [
            {
                "record_id": "p1",
                "source": "web",
                "registry_id": "K",
                "postcode": "AA1",
                "updated_at": "2026-02-01",
            },
            {
                "record_id": "p2",
                "source": "registry",
                "registry_id": "K",
                "postcode": "BB2",
                "updated_at": "2026-01-01",
            },
        ]
    )
    v = value(e, "current", "p1", "postcode")
    assert (v["value"], v["rule"]) == ("BB2", "source_precedence")


def test_conflicts_are_queued(engine):
    queue = engine.steward_queue()
    conflicts = [q for q in queue if q["kind"] == "conflict"]
    assert {
        (ent(engine, "r01"), "current"),
        (ent(engine, "r01"), "confirmed_only"),
        (ent(engine, "r05"), "current"),
        (ent(engine, "r05"), "confirmed_only"),
    } == {(c["entity_id"], c["view"]) for c in conflicts}
    c = next(
        c for c in conflicts if c["entity_id"] == ent(engine, "r01") and c["view"] == "current"
    )
    assert {(x["source"], x["value"]) for x in c["claims"]} == {
        ("registry", "1998"),
        ("crm", "1999"),
    }
    v = value(engine, "current", "r01", "founded_year")
    assert (v["value"], v["status"]) == (None, "conflict")


def test_candidates_are_queued(engine):
    cands = [q for q in engine.steward_queue() if q["kind"] == "candidate"]
    assert [(c["a"], c["b"], c["rule"]) for c in cands] == [("r07", "r08", "same-name")]


def _conflict(engine, rid="r01", view="current"):
    return next(
        c
        for c in engine.open_conflicts()
        if c["entity_id"] == ent(engine, rid) and c["view"] == view
    )["conflict_id"]


Q = "The registry says 1998 and the CRM says 1999. Which founding year is right?"


def test_guard_rejects_model_and_missing_question(engine):
    cid = _conflict(engine)
    with pytest.raises(GuardError):
        engine.resolve(cid, value="1998", decided_by=Model("model-a"), question=Q)
    with pytest.raises(GuardError):
        engine.resolve(cid, value="1998", decided_by="steward-1", question=Q)
    with pytest.raises(GuardError):
        engine.resolve(cid, value="1998", decided_by=Person("steward-1"), question="  ")
    with pytest.raises(GuardError):
        engine.propose(cid, value="1998", proposed_by=Person("steward-1"), reason="x")
    assert engine.decisions() == []


def test_proposal_changes_nothing(engine):
    cid = _conflict(engine)
    before = engine.snapshot()
    pid = engine.propose(
        cid,
        value="1998",
        proposed_by=Model("model-a"),
        reason="The registry is authoritative for founding dates.",
    )
    assert engine.snapshot() == before
    assert cid in {c["conflict_id"] for c in engine.open_conflicts()}
    assert engine.decisions()[0]["decision_id"] == pid


def test_person_resolves_conflict(engine):
    cid = _conflict(engine)
    pid = engine.propose(cid, value="1998", proposed_by=Model("model-a"), reason="registry")
    did = engine.resolve(cid, value="1998", decided_by=Person("steward-1"), question=Q, accepts=pid)
    v = value(engine, "current", "r01", "founded_year")
    assert (v["value"], v["status"], v["decision_id"]) == ("1998", "decided", did)
    assert engine.lineage("current", ent(engine, "r01"), "founded_year") == ["r01"]
    assert cid not in {c["conflict_id"] for c in engine.open_conflicts()}
    # the other view's conflict is a separate question
    assert value(engine, "confirmed_only", "r01", "founded_year")["status"] == "conflict"
    with pytest.raises(ValueError):
        engine.resolve(cid, value="1999", decided_by=Person("steward-2"), question=Q)


def test_resolve_value_must_be_a_candidate(engine):
    with pytest.raises(ValueError):
        engine.resolve(_conflict(engine), value="2001", decided_by=Person("s"), question=Q)


def test_person_merges_candidate(engine):
    cand = engine.open_candidates()[0]
    engine.resolve(
        cand["candidate_id"],
        same=True,
        decided_by=Person("steward-1"),
        question="Are these two records the same organisation?",
    )
    assert ent(engine, "r07") == ent(engine, "r08")
    assert engine.open_candidates() == []
    # now they disagree on city and founding year; city settles on recency
    assert value(engine, "current", "r07", "city")["value"] == "Northam"


def test_person_keeps_candidate_apart(engine):
    cand = engine.open_candidates()[0]
    engine.resolve(
        cand["candidate_id"],
        same=False,
        decided_by=Person("steward-1"),
        question="Are these two records the same organisation?",
    )
    assert ent(engine, "r07") != ent(engine, "r08")
    assert engine.open_candidates() == []


def test_records_are_immutable(engine):
    with pytest.raises(ValueError, match="immutable"):
        engine.add_record({"record_id": "r01", "source": "crm", "updated_at": "2026-05-01"})


def test_changed_at_kept_when_value_unchanged(org_type):
    from datetime import datetime

    e = Engine(org_type)
    t1, t2 = datetime(2026, 1, 1), datetime(2026, 6, 1)
    e.add_record(
        {
            "record_id": "a",
            "source": "crm",
            "registry_id": "K",
            "name": "Oak",
            "city": "X",
            "updated_at": "2026-01-01",
        },
        now=t1,
    )
    e.add_record(
        {
            "record_id": "b",
            "source": "crm",
            "registry_id": "K",
            "name": "Oak",
            "city": "Y",
            "updated_at": "2026-02-01",
        },
        now=t2,
    )
    rows = {r["attribute"]: r["changed_at"] for r in e.view("current", ent(e, "a"))}
    assert rows["city"] == t2  # changed
    # entity id is stable here (min record id "a"), and the name did not change
    assert rows["name"] == t1


def test_persists_in_a_file(tmp_path, org_type):
    from conftest import ORG_RECORDS

    path = tmp_path / "state.duckdb"
    Engine(org_type, DuckDBBackend(path)).load_batch(ORG_RECORDS)
    again = Engine(org_type, DuckDBBackend(path))
    assert again.stats()["entities"] == 5
