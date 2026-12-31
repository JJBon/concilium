"""Stable entity ids: assigned once, kept across new records, merges, splits and reloads.

The first test is the review's probe 1 (docs/reviews/2026-12-29-critical-review.md, B1): before
ids were persisted, a new record with a smaller record id changed the entity id, and the
person's decision on the entity was lost.
"""

import csv
import random
import tomllib

from conftest import ORG_RECORDS, ORG_TYPE, read_records

from concilium import Engine, EntityType, Person
from concilium.cluster import new_id


def org(**over) -> EntityType:
    with open(ORG_TYPE, "rb") as f:
        d = tomllib.load(f)
    d.update(over)
    return EntityType.from_dict(d)


def rec(rid, key, name, postcode=None, src="crm", when="2026-01-01", **kw):
    return {
        "record_id": rid,
        "source": src,
        "registry_id": key,
        "name": name,
        "postcode": postcode,
        "status": "confirmed",
        "updated_at": when,
        **kw,
    }


def write(path, et, records):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=et.input_columns(), extrasaction="ignore")
        w.writeheader()
        w.writerows(records)
    return path


def test_probe1_a_decision_survives_an_agreeing_record_with_a_smaller_id(engine):
    item = next(
        i
        for i in engine.steward_queue()
        if i["kind"] == "conflict"
        and {c["value"] for c in i["claims"]} == {"1998", "1999"}
        and i["view"] == "current"
    )
    ent = item["entity_id"]

    def open_on_founding_year():
        return [c for c in engine.open_conflicts() if c["attribute"] == "founded_year"]

    engine.resolve(item["item_id"], value="1998", decided_by=Person("p1"), question="Which?")
    before = open_on_founding_year()  # the other view's conflict on it stays open
    engine.add_record(
        rec("a00", "REG-001", "Alder Bakery", "EA1 1AA", src="registry", when="2026-05-01")
        | {"city": "Easton", "founded_year": "1998"}
    )
    assert engine.entity_of("a00") == engine.entity_of("r01") == ent
    (fy,) = [v for v in engine.view("current", ent) if v["attribute"] == "founded_year"]
    assert (fy["value"], fy["status"]) == ("1998", "decided")
    assert open_on_founding_year() == before
    assert not [c for c in before if c["view"] == "current" and c["entity_id"] == ent]


def test_a_fresh_batch_names_each_entity_after_its_smallest_record(engine):
    for rid in ("r01", "r05", "r09"):
        assert engine.entity_of(rid) == new_id(rid)


def test_new_records_keep_the_id_whatever_their_record_ids():
    e = Engine(org())
    e.add_record(rec("m5", "K1", "Ash Tools"))
    first = e.entity_of("m5")
    for rid in ("a1", "z9", "0"):
        e.add_record(rec(rid, "K1", "Ash Tools"))
        assert e.entity_of(rid) == first


def test_a_merge_keeps_the_oldest_id_and_the_other_becomes_an_alias():
    e = Engine(org())
    e.add_record(rec("r8", "K8", "Cedar Garden", "SO4"))  # issued first
    e.add_record(rec("r7", None, "Cedar Garden", "NO3", src="web"))  # smaller record id
    older, younger = e.entity_of("r8"), e.entity_of("r7")
    assert older != younger
    (cand,) = e.open_candidates()
    e.resolve(cand["candidate_id"], same=True, decided_by=Person("s1"), question="Same?")
    assert e.entity_of("r7") == e.entity_of("r8") == older
    # lookups by the absorbed id still work
    assert e.current_id(younger) == older
    assert e.records_of(younger) == ["r7", "r8"]
    assert e.view("current", younger) == e.view("current", older)
    assert e.lineage("current", younger, "name") == e.lineage("current", older, "name")
    h = e.entity_history(older)
    assert h["aliases"] == [younger] and h["origin"] == "new"


def test_aliases_follow_a_chain_of_merges():
    e = Engine(org())
    for rid, name in (("c1", "Ash"), ("c2", "Birch"), ("c3", "Cedar")):
        e.add_record(rec(rid, f"K{rid}", name))
    a, b, c = (e.entity_of(r) for r in ("c1", "c2", "c3"))
    e.add_record(rec("w1", "Kc2", "Ash"))  # same key as c2, same name as c1: a candidate
    e.add_record(rec("w2", "Kc3", "Birch"))
    for cand in e.open_candidates():
        e.resolve(cand["candidate_id"], same=True, decided_by=Person("s1"), question="Same?")
    assert {e.entity_of(r) for r in ("c1", "c2", "c3", "w1", "w2")} == {a}
    assert e.current_id(b) == a and e.current_id(c) == a
    assert sorted(e.entity_history(a)["aliases"]) == sorted([b, c])


def test_a_split_leaves_the_id_with_the_larger_part(tmp_path):
    et = org(keyless={"bridges": "merge"})
    keyed = [
        rec("a1", "K1", "Ash Tools", "P1"),
        rec("a2", "K1", "Ash Tools", "P1"),
        rec("b0", "K2", "Ash Tools", "P1"),
    ]
    bridge = rec("w9", None, "Ash Tools", "P1", src="web")
    e = Engine(et)
    e.load_batch(write(tmp_path / "1.csv", et, [*keyed, bridge]))
    (merged,) = {e.entity_of(r) for r in ("a1", "a2", "b0", "w9")}
    e.load_batch(write(tmp_path / "2.csv", et, keyed))  # the bridge is gone: a split
    assert e.entity_of("a1") == e.entity_of("a2") == merged  # 2 of the 3 remaining records
    part = e.entity_of("b0")
    assert part != merged
    h = e.entity_history(part)
    assert (h["origin"], h["parent"]) == ("split", merged)


def test_a_tied_split_leaves_the_id_with_the_part_with_the_smallest_record(tmp_path):
    et = org(keyless={"bridges": "merge"})
    keyed = [rec("b1", "K1", "Ash Tools", "P1"), rec("a1", "K2", "Ash Tools", "P1")]
    e = Engine(et)
    e.load_batch(write(tmp_path / "1.csv", et, [*keyed, rec("w", None, "Ash Tools", "P1")]))
    (merged,) = {e.entity_of(r) for r in ("a1", "b1", "w")}
    e.load_batch(write(tmp_path / "2.csv", et, keyed))
    assert e.entity_of("a1") == merged != e.entity_of("b1")


def test_ids_are_never_reused(tmp_path):
    et = org(keyless={"bridges": "merge"})
    keyed = [rec("a1", "K1", "Ash Tools", "P1"), rec("a2", "K1", "Ash Tools", "P1")]
    lone = rec("b0", "K2", "Ash Tools", "P1")
    e = Engine(et)
    e.load_batch(write(tmp_path / "1.csv", et, [*keyed, lone]))
    b_id = e.entity_of("b0")
    assert b_id == new_id("b0")
    e.load_batch(write(tmp_path / "2.csv", et, [*keyed, lone, rec("w", None, "Ash Tools", "P1")]))
    assert e.entity_of("b0") == e.entity_of("a1") == new_id("a1")  # the older id kept
    assert e.current_id(b_id) == new_id("a1")
    e.load_batch(write(tmp_path / "3.csv", et, [*keyed, lone]))  # split again
    assert e.entity_of("b0") not in (b_id, new_id("a1"))  # a new id: b_id was issued before
    assert e.entity_of("b0") == new_id("b0", 1)


def test_the_same_history_gives_the_same_ids():
    def run():
        e = Engine(org())
        recs = read_records()
        random.Random(5).shuffle(recs)
        for r in recs:
            e.add_record(r)
        return {r["record_id"]: e.entity_of(r["record_id"]) for r in recs}

    assert run() == run()


def test_reloading_keeps_every_id(engine):
    before = {r: engine.entity_of(r) for r in engine.records_of(engine.entity_of("r01"))}
    snap = engine.snapshot()
    again = Engine(engine.et, engine.db)
    again.load_batch(ORG_RECORDS)
    assert {r: again.entity_of(r) for r in before} == before
    assert again.snapshot() == snap


def test_incremental_ids_differ_from_batch_but_the_state_is_equal_up_to_renaming(org_type):
    batch = Engine(org_type)
    batch.load_batch(ORG_RECORDS)
    inc = Engine(org_type)
    for r in reversed(read_records()):  # r02 arrives before r01: its id stays
        inc.add_record(r)
    assert inc.entity_of("r01") == new_id("r04")  # the first record of that entity to arrive
    assert batch.entity_of("r01") == new_id("r01")
    assert inc.snapshot() != batch.snapshot()
    assert inc.snapshot(canonical=True) == batch.snapshot(canonical=True)


def test_item_ids_come_from_an_unambiguous_encoding():
    """Review 2: the candidate id was the MD5 of a|b, so the pairs (x|y, z) and (x, y|z) had the
    same id, and a decision on one answered the other. Each part is length-prefixed now."""
    e = Engine(org())
    e.add_records(
        [
            rec("x|y", "K1", "Alder Bakery"),
            rec("z", "K2", "Alder Bakery"),
            rec("x", "K3", "Birch Pantry"),
            rec("y|z", "K4", "Birch Pantry"),
        ]
    )
    cands = [i for i in e.steward_queue() if i["kind"] in ("candidate", "candidate_group")]
    pairs = [p for i in cands for p in i.get("pairs", [i])]
    ids = {(p["a"], p["b"]): p["item_id"] for p in pairs}
    assert set(ids) == {("x|y", "z"), ("x", "y|z")}
    assert len(set(ids.values())) == 2
    e.resolve(ids[("x|y", "z")], same=False, decided_by=Person("p1"), question="Same?")
    left = [i for i in e.steward_queue() if i["kind"] in ("candidate", "candidate_group")]
    assert [(p["a"], p["b"]) for i in left for p in i.get("pairs", [i])] == [("x", "y|z")]
    from concilium import sql

    got = e.db.query(
        f"SELECT {sql.tuple_id(*map(repr, ['a|', 'b']))} AS one, "
        f"{sql.tuple_id(*map(repr, ['a', '|b']))} AS two"
    )[0]
    assert got["one"] != got["two"]
