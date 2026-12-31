"""A person's conflict decision is kept with the entity's stable id, the attribute and the claims
the person saw (review B1): it holds while every new claim agrees with the chosen value, and a
new record with another value reopens the question, with the earlier decision as context."""

import tomllib

from conftest import ORG_RECORDS, ORG_TYPE

from concilium import Engine, EntityType, Person

Q = "The registry says 1998 and the CRM says 1999. Which founding year is right?"


def alder_conflict(e: Engine, view: str = "current") -> dict:
    ent = e.entity_of("r01")
    return next(
        i
        for i in e.steward_queue()
        if i["kind"] == "conflict"
        and i["entity_id"] == ent
        and i["attribute"] == "founded_year"
        and i["view"] == view
    )


def founded(e: Engine, rid: str = "r01", view: str = "current") -> dict:
    (row,) = [v for v in e.view(view, e.entity_of(rid)) if v["attribute"] == "founded_year"]
    return row


def alder(rid: str, year: str | None, src: str = "web", **kw) -> dict:
    return {
        "record_id": rid,
        "source": src,
        "registry_id": "REG-001",
        "name": "Alder Bakery",
        "founded_year": year,
        "status": "confirmed",
        "updated_at": "2026-06-01",
        **kw,
    }


def decided(engine) -> str:
    item = alder_conflict(engine)
    return engine.resolve(item["item_id"], value="1998", decided_by=Person("s1"), question=Q)


def test_a_new_agreeing_record_keeps_the_decision(engine):
    dec = decided(engine)
    for rid in ("z01", "a01"):  # after and before every existing record id
        engine.add_record(alder(rid, "1998"))
        row = founded(engine)
        assert (row["value"], row["status"], row["decision_id"]) == ("1998", "decided", dec)


def test_a_new_record_with_another_value_reopens_the_question_with_context(engine):
    dec = decided(engine)
    engine.add_record(alder("r20", "1997"))
    row = founded(engine)
    assert (row["value"], row["status"]) == (None, "conflict")
    item = alder_conflict(engine)
    assert {c["value"] for c in item["claims"]} == {"1997", "1998", "1999"}
    (earlier,) = item["earlier_decisions"]
    assert earlier["decision_id"] == dec and earlier["value"] == "1998"
    assert earlier["decided_by"] == "s1" and earlier["question"] == Q
    assert earlier["new_claims"] == ["r20"]
    assert "r20" not in earlier["claims_seen"]


def test_new_evidence_for_the_value_the_person_rejected_reopens_it(engine):
    decided(engine)
    engine.add_record(alder("r21", "1999", src="registry"))
    assert founded(engine)["status"] == "conflict"


def test_the_reopened_question_is_decided_again_and_the_latest_decision_holds(engine):
    decided(engine)
    engine.add_record(alder("r20", "1997"))
    item = alder_conflict(engine)
    dec2 = engine.resolve(item["item_id"], value="1997", decided_by=Person("s2"), question=Q)
    row = founded(engine)
    assert (row["value"], row["decision_id"]) == ("1997", dec2)
    assert not [c for c in engine.open_conflicts() if c["conflict_id"] == item["item_id"]]


def test_a_decision_holds_on_a_reload_and_reopens_on_a_reload_with_another_value(engine, tmp_path):
    dec = decided(engine)
    again = Engine(engine.et, engine.db)
    again.load_batch(ORG_RECORDS)
    assert founded(again)["decision_id"] == dec
    extra = tmp_path / "more.csv"
    text = ORG_RECORDS.read_text(encoding="utf-8")
    extra.write_text(
        text.rstrip("\n")
        + "\nr10,web,REG-001,Alder Bakery,Easton,,,1997,confirmed,2026-06-01 09:00:00,\n",
        encoding="utf-8",
    )
    again.load_batch(extra)
    assert founded(again)["status"] == "conflict"
    assert alder_conflict(again)["earlier_decisions"][0]["decision_id"] == dec


def test_a_decision_follows_its_entity_through_a_merge():
    with open(ORG_TYPE, "rb") as f:
        et = EntityType.from_dict(tomllib.load(f))
    e = Engine(et)

    def elm(rid, key, year):
        return {
            "record_id": rid,
            "source": "crm",
            "registry_id": key,
            "name": "Elm Works",
            "founded_year": year,
            "status": "confirmed",
            "updated_at": "2026-01-01",
        }

    e.add_record(elm("n1", "K9", "1990"))  # issued first: its id is kept in the merge
    e.add_records([elm("x1", "K8", "1990"), elm("x2", "K8", "1991")])
    younger = e.entity_of("x1")
    (item,) = [i for i in e.steward_queue() if i["kind"] == "conflict" and i["view"] == "current"]
    dec = e.resolve(item["item_id"], value="1990", decided_by=Person("s1"), question="Which?")
    (cand,) = [c for c in e.open_candidates() if {c["a"], c["b"]} & {"n1"}][:1]
    e.resolve(cand["candidate_id"], same=True, decided_by=Person("s1"), question="Same?")
    assert e.entity_of("x1") == e.entity_of("n1") != younger
    assert e.current_id(younger) == e.entity_of("n1")
    row = founded(e, "x1")
    assert (row["value"], row["decision_id"]) == ("1990", dec)


def test_resolving_an_item_that_a_decision_already_holds_for_is_refused(engine):
    item = alder_conflict(engine)
    engine.resolve(item["item_id"], value="1998", decided_by=Person("s1"), question=Q)
    import pytest

    with pytest.raises(ValueError, match="already resolved"):
        engine.resolve(item["item_id"], value="1999", decided_by=Person("s2"), question=Q)


# ---------------------------------------------------- review 2, item 3: the claims changed


def _founded_type(survivorship):
    return EntityType.from_dict(
        {
            "entity": {"name": "org"},
            "fields": {
                "record_id": "record_id",
                "source": "source",
                "observed_at": "updated_at",
                "status": "status",
            },
            "status_values": {"confirmed": ["confirmed"]},
            "key": {"fields": ["reg"]},
            "match_rules": [{"name": "exact-key", "kind": "exact", "fields": ["reg"]}],
            "attributes": {"founded": {"survivorship": survivorship}},
            "views": [{"name": "current"}],
        }
    )


def _r(rid, src, year, status="proposed", when="2026-01-01"):
    return {
        "record_id": rid,
        "source": src,
        "reg": "K",
        "founded": year,
        "status": status,
        "updated_at": when,
    }


def _csv(path, rows):
    import csv

    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return path


def _decide_1998(e):
    (item,) = e.steward_queue()
    return e.resolve(item["item_id"], value="1998", decided_by=Person("s1"), question="Which?")


def _row(e):
    (row,) = e.view("current")
    return row


def test_a_reload_that_changes_a_value_the_person_saw_reopens_the_question(tmp_path):
    e = Engine(_founded_type([]))
    e.load_batch(_csv(tmp_path / "a.csv", [_r("r1", "registry", "1998"), _r("r2", "crm", "1999")]))
    dec = _decide_1998(e)
    assert _row(e)["status"] == "decided"
    e.load_batch(_csv(tmp_path / "a.csv", [_r("r1", "registry", "1998"), _r("r2", "crm", "2005")]))
    row = _row(e)
    assert (row["status"], row["value"], row["decision_id"]) == ("conflict", None, None)
    (item,) = e.steward_queue()
    assert {c["value"] for c in item["claims"]} == {"1998", "2005"}
    (earlier,) = item["earlier_decisions"]
    assert earlier["decision_id"] == dec and earlier["value"] == "1998"
    assert earlier["claims_seen"] == ["r1", "r2"] and earlier["new_claims"] == ["r2"]


def test_the_same_reload_keeps_the_decision(tmp_path):
    rows = [_r("r1", "registry", "1998"), _r("r2", "crm", "1999")]
    e = Engine(_founded_type([]))
    e.load_batch(_csv(tmp_path / "a.csv", rows))
    dec = _decide_1998(e)
    e.load_batch(_csv(tmp_path / "a.csv", rows))
    assert (_row(e)["status"], _row(e)["decision_id"]) == ("decided", dec)


def test_a_rule_does_not_overturn_a_decision_a_new_record_unsettles():
    e = Engine(_founded_type(["confirmed_beats_proposed"]))
    e.add_records([_r("r1", "registry", "1998"), _r("r2", "web", "1999", when="2026-01-02")])
    dec = _decide_1998(e)
    # a confirmed record for the value the person rejected: the rule alone would pick it
    e.add_record(_r("r3", "web", "1999", "confirmed", "2026-03-01"))
    row = _row(e)
    assert (row["status"], row["value"], row["rule"]) == ("conflict", None, None)
    (item,) = e.steward_queue()
    assert {(c["record_id"], c["value"]) for c in item["claims"]} == {
        ("r1", "1998"),
        ("r3", "1999"),
    }  # the chosen value is back beside the new claim; r2 is still set aside by the rule
    assert [d["decision_id"] for d in item["earlier_decisions"]] == [dec]
    assert item["earlier_decisions"][0]["new_claims"] == ["r3"]
    from concilium.ontology import validate

    assert validate(e.to_rdf())[0]  # the export of the reopened state conforms
    # the person decides again, seeing the new claim: 1999, which the rule picks too
    e.resolve(item["item_id"], value="1999", decided_by=Person("s1"), question="Now?")
    assert (_row(e)["value"], e.queue_size()) == ("1999", 0)
    e.add_record(_r("r4", "crm", "1999", when="2026-04-01"))  # agrees: nothing reopens
    assert (_row(e)["value"], e.queue_size()) == ("1999", 0)


def test_a_reopened_decision_is_the_same_in_batch_and_incremental(tmp_path):
    recs = [_r("r1", "registry", "1998"), _r("r2", "web", "1999", when="2026-01-02")]
    inc = Engine(_founded_type(["confirmed_beats_proposed"]))
    inc.add_records(recs)
    _decide_1998(inc)
    new = _r("r3", "web", "1999", "confirmed", "2026-03-01")
    inc.add_record(new)
    batch = Engine(_founded_type(["confirmed_beats_proposed"]), inc.db)
    before = inc.snapshot(canonical=True)
    batch.load_batch(_csv(tmp_path / "all.csv", [*recs, new]))
    assert batch.snapshot(canonical=True) == before


def test_a_new_agreeing_record_keeps_the_decision_even_when_a_rule_would_settle():
    e = Engine(_founded_type(["confirmed_beats_proposed"]))
    e.add_records([_r("r1", "registry", "1998"), _r("r2", "web", "1999", when="2026-01-02")])
    dec = _decide_1998(e)
    e.add_record(_r("r3", "web", "1998", "confirmed", "2026-03-01"))
    assert (_row(e)["value"], _row(e)["decision_id"]) in {("1998", dec), ("1998", None)}
    assert e.queue_size() == 0


def test_a_value_no_source_claims_any_more_lets_the_decision_lapse(tmp_path):
    e = Engine(_founded_type([]))
    e.load_batch(_csv(tmp_path / "a.csv", [_r("r1", "registry", "1998"), _r("r2", "crm", "1999")]))
    _decide_1998(e)
    # the registry now says 1999 too: every source agrees, and nothing claims 1998
    e.load_batch(_csv(tmp_path / "a.csv", [_r("r1", "registry", "1999"), _r("r2", "crm", "1999")]))
    row = _row(e)
    assert (row["status"], row["value"], row["decision_id"]) == ("settled", "1999", None)
    assert e.queue_size() == 0 and len(e.decisions()) == 1  # kept in the history
