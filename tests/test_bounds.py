"""Bounds (review B5 and 1.4): long chains, oversized blocks, a queue a person can read.

- Clustering is one pass of union-find: a chain of any length finishes, the same every time.
- A block (records equal on the columns a rule compares) bigger than ``max_block_size`` is not
  compared pairwise: it is recorded, counted in the stats and warned about.
- The steward queue groups possible duplicates by the entities they link and pages through
  them: 1,000 records with one name are one item, not 499,500.
- A keyless record that bridges two keys is asked about by default (``keyless.bridges``).
"""

import random
import time
import tomllib
import warnings

import pytest
from conftest import ORG_RECORDS, ORG_TYPE

from concilium import ConfigError, Engine, EntityType, Person
from concilium.engine import OversizedBlockWarning


def org(**over) -> EntityType:
    d = tomllib.loads(ORG_TYPE.read_text(encoding="utf-8"))
    d.update(over)
    return EntityType.from_dict(d)


def chain(n: int) -> list[dict]:
    """The reviewer's chain.py: keyed records bridged by keyless web records."""
    out = []
    for i in range(n):
        base = {"source": "crm", "updated_at": "2026-01-01", "registry_id": f"K{i}"}
        out.append(
            {**base, "record_id": f"a{i:05d}", "name": f"Org {i - 1}", "postcode": f"P{i - 1}"}
        )
        out.append({**base, "record_id": f"c{i:05d}", "name": f"Org {i}", "postcode": f"P{i}"})
        out.append(
            {**base, "record_id": f"b{i:05d}", "source": "web", "registry_id": None,
             "name": f"Org {i}", "postcode": f"P{i}"}
        )  # fmt: skip
    return out


def same_name(n: int, name: str = "City Pharmacy", prefix: str = "r") -> list[dict]:
    return [
        {"record_id": f"{prefix}{i:05d}", "source": "crm", "registry_id": f"{prefix}K{i}", "name": name,
         "city": "Easton", "status": "confirmed", "updated_at": "2026-01-01"}
        for i in range(n)
    ]  # fmt: skip


def batch(et, records) -> Engine:
    e = Engine(et)
    e.add_records(records) if records else None
    return e


# ------------------------------------------------------------------------------ chains


@pytest.mark.parametrize("bridges", ["merge", "ask"])
def test_a_chain_of_1800_records_finishes_and_is_deterministic(bridges):
    et = org(keyless={"bridges": bridges})
    recs = chain(600)
    t = time.monotonic()
    one = batch(et, recs)
    assert time.monotonic() - t < 60
    two = batch(et, list(reversed(recs)))
    assert one.snapshot(canonical=True) == two.snapshot(canonical=True)
    s = one.stats()
    assert s["records"] == 1800
    if bridges == "merge":  # each keyless record joins two keys: the whole chain is one entity
        assert s["entities"] == 1
    else:  # each bridge is asked about: 600 keys, 600 bridge records on their own
        assert s["entities"] == 1199
        assert "keyless-bridge" in {c["rule"] for c in one.open_candidates()}


def test_a_chain_built_one_record_at_a_time_equals_the_batch():
    et = org(keyless={"bridges": "merge"})
    recs = chain(15)
    whole = batch(et, recs)
    e = Engine(et)
    order = recs[:]
    random.Random(3).shuffle(order)
    for r in order:
        e.add_record(r)
    assert e.snapshot(canonical=True) == whole.snapshot(canonical=True)
    assert e.stats()["entities"] == 1


# ---------------------------------------------------------------------- oversized blocks


def test_an_oversized_block_is_skipped_counted_and_warned_about():
    et = org(blocking={"max_block_size": 5})
    e = Engine(et)
    with pytest.warns(OversizedBlockWarning, match="more than 5 records") as told:
        e.add_records(same_name(8))
    text = " ".join(str(w.message) for w in told)
    assert "city pharmacy" not in text.lower() and "City Pharmacy" not in text  # no values
    assert e.stats()["open_candidates"] == 0 and e.stats()["oversized_blocks"] == 1
    (b,) = e.oversized_blocks()
    assert (b["block"], b["size"], b["rules"]) == ("city pharmacy", 8, "same-name")
    small = Engine(et)
    small.add_records(same_name(5))  # at the limit: compared
    assert small.stats()["open_candidates"] == 10 and small.stats()["oversized_blocks"] == 0


def test_a_block_that_grows_too_big_drops_its_pairs_as_a_batch_run_would():
    et = org(blocking={"max_block_size": 4})
    recs = same_name(6)
    # keyless records merged by name and postcode: the merge rule's block grows too big too
    recs += [
        {"record_id": f"w{i}", "source": "web", "name": "Corner Shop", "postcode": "EA1 1AA",
         "updated_at": "2026-01-02"}
        for i in range(6)
    ]  # fmt: skip
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", OversizedBlockWarning)
        whole = Engine(et)
        whole.add_records(recs)
        e = Engine(et)
        for r in recs:
            e.add_record(r)
    assert e.snapshot(canonical=True) == whole.snapshot(canonical=True)
    # same-name on both names, and name + postcode on the keyless records
    assert e.stats()["oversized_blocks"] == whole.stats()["oversized_blocks"] == 3
    # the keyless records were merged while their block was small, and split once it was not
    assert len({e.entity_of(f"w{i}") for i in range(6)}) == 6


def test_the_block_size_is_checked():
    for bad in (1, "10", True):
        with pytest.raises(ConfigError, match="max_block_size"):
            org(blocking={"max_block_size": bad})
    with pytest.raises(ConfigError, match="max_block_size and max_comparisons"):
        org(blocking={"size": 3})


# ------------------------------------------------------------------------ the queue


def test_the_default_block_size_is_200():
    assert org().max_block_size == 200
    with pytest.warns(OversizedBlockWarning, match="more than 200 records"):
        e = batch(org(), same_name(201))
    assert e.stats()["open_candidates"] == 0 and e.stats()["oversized_blocks"] == 1
    assert batch(org(), same_name(200)).stats()["open_candidates"] == 200 * 199 // 2


def test_one_common_name_is_one_queue_item_and_fast():
    # a limit raised on purpose: 1,000 records with one name are compared pairwise
    e = batch(org(blocking={"max_block_size": 1000}), same_name(1000))
    assert e.stats()["open_candidates"] == 499_500
    t = time.monotonic()
    q = e.steward_queue()
    assert time.monotonic() - t < 30
    (item,) = q
    assert item["kind"] == "candidate_group" and item["pair_count"] == 499_500
    assert len(item["records"]) == 1000 and len(item["pairs"]) == 50
    assert all(p["kind"] == "candidate" and p["question"] for p in item["pairs"])
    assert e.queue_size() == 1
    # each pair is answered on its own; the group stays until all are
    p = item["pairs"][0]
    e.resolve(p["item_id"], same=False, decided_by=Person("sam"), question=p["question"])
    assert e.steward_queue(pairs_per_item=5)[0]["pair_count"] == 499_499


def test_the_queue_pages_through_its_items():
    e = Engine(EntityType.from_toml(ORG_TYPE))
    e.load_batch(ORG_RECORDS)
    e.add_records(same_name(4) + same_name(3, "Harbour Cafe", "h"))
    full = e.steward_queue()
    assert e.queue_size() == len(full)
    pages = [e.steward_queue(limit=2, offset=o) for o in range(0, len(full) + 2, 2)]
    assert [i["item_id"] for p in pages for i in p] == [i["item_id"] for i in full]
    assert e.steward_queue(limit=0) == []
    with pytest.raises(ValueError):
        e.steward_queue(offset=-1)


def test_a_bridge_record_is_asked_about_by_default():
    d = tomllib.loads(ORG_TYPE.read_text(encoding="utf-8"))
    d.pop("keyless", None)
    assert EntityType.from_dict(d).keyless_bridges == "ask"
    e = Engine(EntityType.from_dict(d))
    e.add_records(chain(2))
    (group,) = [i for i in e.steward_queue() if i["kind"] != "conflict"]
    assert group["kind"] == "candidate_group" and "keyless-bridge" in group["rules"]
    assert e.entity_of("c00000") != e.entity_of("a00001")  # not glued
