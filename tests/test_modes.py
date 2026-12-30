"""Batch and incremental modes give the same result on the same data."""

import random

import pytest
from conftest import ORG_RECORDS, read_records

from concilium import Engine, Person


def batch(org_type):
    e = Engine(org_type)
    e.load_batch(ORG_RECORDS)
    return e


def incremental(org_type, records, one_by_one=True):
    e = Engine(org_type)
    if one_by_one:
        for r in records:
            e.add_record(r)
    else:
        e.add_records(records)
    return e


@pytest.mark.parametrize("seed", [None, "reverse", 1, 2, 3])
def test_one_by_one_equals_batch(org_type, seed):
    records = read_records()
    if seed == "reverse":
        records.reverse()
    elif seed is not None:
        random.Random(seed).shuffle(records)
    # ids depend on arrival order; everything else must be equal (see concilium.cluster)
    assert incremental(org_type, records).snapshot(canonical=True) == batch(org_type).snapshot(
        canonical=True
    )


def test_add_records_equals_batch(org_type):
    assert incremental(org_type, read_records(), one_by_one=False).snapshot(
        canonical=True
    ) == batch(org_type).snapshot(canonical=True)


def test_incremental_touches_only_its_entity(org_type):
    e = batch(org_type)
    e.add_record(
        {
            "record_id": "r10",
            "source": "web",
            "registry_id": "REG-004",
            "name": "Dogwood Tools",
            "city": "Easton",
            "updated_at": "2026-04-01",
        }
    )
    scope = set(e.last_scope)
    assert scope == {"r09", "r10"}
    e.add_record(
        {
            "record_id": "r11",
            "source": "web",
            "name": "Fir Lane Books",
            "postcode": "FL1 1FF",
            "updated_at": "2026-04-01",
        }
    )
    scope = set(e.last_scope)
    assert scope == {"r11"}


def test_decisions_survive_both_modes(org_type):
    q = "Which founding year is right?"
    a = incremental(org_type, read_records()[:6])
    conflict = next(
        c
        for c in a.open_conflicts()
        if c["entity_id"] == a.entity_of("r05") and c["view"] == "current"
    )
    a.resolve(conflict["conflict_id"], value="2004", decided_by=Person("s1"), question=q)
    for r in read_records()[6:]:
        a.add_record(r)
    cand = a.open_candidates()[0]  # exists only once r07 and r08 are in
    a.resolve(cand["candidate_id"], same=True, decided_by=Person("s1"), question=q)
    assert a.entity_of("r07") == a.entity_of("r08")

    # a batch reload on the same database keeps the decisions and gives the same state
    b = Engine(org_type, a.db)
    b.load_batch(ORG_RECORDS)
    assert b.snapshot() == a.snapshot()
    assert b.entity_of("r07") == b.entity_of("r08")
