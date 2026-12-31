"""Batch and incremental runs agree: a randomised differential test (review 2, item 8) and the
two cases it found. Synthetic records from a tiny alphabet, so that keys, names, postcodes and
phones collide often; corrections, missing keys, oversized blocks and the guards."""

import csv
import random
import warnings

import pytest

from concilium import Engine, EntityType


def definition(variant: int, **more) -> EntityType:
    d = {
        "entity": {"name": "org"},
        "fields": {"record_id": "record_id", "source": "source", "observed_at": "updated_at",
                   "status": "status", "corrects": "corrects"},
        "status_values": {"confirmed": ["confirmed"]},
        "key": {"fields": ["reg"]},
        "match_rules": [
            {"name": "exact-key", "kind": "exact", "fields": ["reg"]},
            {"name": "name-postcode", "kind": "normalised", "fields": ["name", "postcode"],
             "when_key_missing": True},
            {"name": "phone", "kind": "normalised", "fields": ["phone"], "when_key_missing": True},
        ],
        "candidate_rules": [{"name": "same-name", "kind": "normalised", "fields": ["name"]}],
        "sources": {"precedence": ["s1", "s2", "s3"]},
        "attributes": {
            "name": {"survivorship": ["correction_supersedes", "confirmed_beats_proposed",
                                      "most_recent"]},
            "postcode": {"survivorship": ["source_precedence"]},
            "phone": {"survivorship": ["most_sources"]},
        },
        "views": [{"name": "current"}, {"name": "confirmed_only", "only_confirmed": True}],
        "blocking": {"max_block_size": 4},
        # references to this type's own entities: a parent by key, an earlier record by id
        "references": {"parent": {"type": "org", "by": "key"},
                       "branch_of": {"type": "org", "by": "record_id"}},
    }  # fmt: skip
    if variant >= 1:
        d["key_guard"] = {"fields": ["name", "postcode"]}
    if variant >= 2:
        d["lookalike_guard"] = {"names": ["name"], "contact": ["postcode"]}
    if variant == 3:
        d["keyless"] = {"bridges": "merge"}
    return EntityType.from_dict({**d, **more})


FIELDS = ["record_id", "source", "reg", "name", "postcode", "phone", "status", "updated_at",
          "corrects", "parent", "branch_of"]  # fmt: skip


def records(rng: random.Random, n: int) -> list[dict]:
    out = []
    for i in range(n):
        r = {"record_id": f"r{i:02d}", "source": rng.choice(["s1", "s2", "s3"]),
             "reg": rng.choice([None, None, "K1", "K2", "k1", "K3"]),
             "name": rng.choice(["Alder", "alder ltd", "Birch", "Cedar", "Alder"]),
             "postcode": rng.choice(["P1", "P2", None]),
             "phone": rng.choice(["1", "2", None]),
             "status": rng.choice(["confirmed", "proposed"]),
             "updated_at": f"2026-01-{rng.randint(1, 9):02d}",
             "corrects": f"r{rng.randrange(i):02d}" if i and rng.random() < 0.15 else None,
             "parent": rng.choice([None, None, "K1", "k2", "K9"]),
             "branch_of": rng.choice([None, "r00", "r03", "r99"])}  # fmt: skip
        out.append(r)
    return out


def batch(et, recs, tmp_path) -> Engine:
    f = tmp_path / "r.csv"
    with open(f, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, FIELDS)
        w.writeheader()
        w.writerows({k: r.get(k) for k in FIELDS} for r in recs)
    e = Engine(et)
    e.load_batch(str(f))
    return e


def incremental(et, recs, rng=None) -> Engine:
    e = Engine(et)
    i = 0
    while i < len(recs):
        k = rng.randint(1, 4) if rng else 1
        e.add_records(recs[i : i + k])
        i += k
    return e


@pytest.mark.parametrize("seed", range(40))
def test_random_arrivals_give_the_batch_result(seed, tmp_path):
    warnings.simplefilter("ignore")
    rng = random.Random(seed)
    et = definition(seed % 4)
    recs = records(rng, rng.randint(4, 14))
    order = recs[:]
    rng.shuffle(order)
    want = batch(et, recs, tmp_path).snapshot(canonical=True)
    assert incremental(et, order, rng).snapshot(canonical=True) == want


def test_a_correction_kept_apart_supersedes_nothing(tmp_path):
    """r08 corrects r00 but carries another key: it is asked about, not merged. Batch runs let
    it supersede r00's name inside r00's own entity anyway; incremental runs did not."""
    et = EntityType.from_dict(
        {
            "entity": {"name": "org"},
            "fields": {
                "record_id": "record_id",
                "source": "source",
                "observed_at": "updated_at",
                "corrects": "corrects",
            },
            "key": {"fields": ["reg"]},
            "match_rules": [{"name": "exact-key", "kind": "exact", "fields": ["reg"]}],
            "attributes": {"name": {"survivorship": ["correction_supersedes", "most_recent"]}},
            "views": [{"name": "current"}],
        }  # fmt: skip
    )
    recs = [
        {"record_id": "r00", "source": "s2", "reg": "K3", "name": "Birch",
         "updated_at": "2026-01-08"},
        {"record_id": "r08", "source": "s2", "reg": "K2", "name": "Birch",
         "updated_at": "2026-01-03", "corrects": "r00"},
        {"record_id": "r05", "source": "s3", "reg": "K3", "name": "Alder",
         "updated_at": "2026-01-07"},
    ]  # fmt: skip
    b = batch(et, recs, tmp_path)
    i = incremental(et, recs)
    for e in (b, i):
        k3 = e.entity_of("r00")
        assert e.records_of(k3) == ["r00", "r05"]
        (name,) = [v for v in e.view("current", k3) if v["attribute"] == "name"]
        assert (name["value"], name["rule"]) == ("Birch", "most_recent")
        assert [c["rule"] for c in e.open_candidates()] == ["correction"]
    assert b.snapshot(canonical=True) == i.snapshot(canonical=True)


def test_a_block_that_grows_too_big_lets_a_keyless_bridge_merge(tmp_path):
    """r12 has no key; on arrival it links to K1 (name and postcode) and K2 (phone), so it is a
    bridge, kept apart. Once the phone block grows past max_block_size its pairs drop, and a
    batch run merges r12 with r09 (K1). The incremental run must bring r09 into scope."""
    warnings.simplefilter("ignore")
    et = definition(0)
    recs = [
        {"record_id": "r03", "source": "s1", "reg": "K2", "name": "alder ltd", "postcode": "P1",
         "phone": "1", "status": "proposed", "updated_at": "2026-01-03"},
        {"record_id": "r09", "source": "s3", "reg": "K1", "name": "Cedar", "postcode": "P1",
         "status": "proposed", "updated_at": "2026-01-06"},
        {"record_id": "r12", "source": "s2", "name": "Cedar", "postcode": "P1", "phone": "1",
         "status": "proposed", "updated_at": "2026-01-09"},
        {"record_id": "r10", "source": "s1", "reg": "K2", "name": "Alder", "phone": "1",
         "status": "confirmed", "updated_at": "2026-01-02"},
        {"record_id": "r01", "source": "s1", "reg": "K3", "name": "Alder", "postcode": "P1",
         "phone": "1", "status": "proposed", "updated_at": "2026-01-08"},
        {"record_id": "r02", "source": "s2", "reg": "k1", "name": "Alder", "phone": "1",
         "status": "confirmed", "updated_at": "2026-01-04"},
    ]  # fmt: skip
    b = batch(et, recs, tmp_path)
    i = incremental(et, recs)
    assert b.entity_of("r12") == b.entity_of("r09")
    assert i.entity_of("r12") == i.entity_of("r09")
    assert b.snapshot(canonical=True) == i.snapshot(canonical=True)


def test_the_correction_joins_are_hash_joins():
    """Review 2, item 9: COALESCE(t.record_id = c.corrects AND ..., FALSE) as a join condition
    compared every pair of records (0.24 s at 10k records, 3.5 s at 40k, with no corrections)."""
    from concilium import sql

    e = Engine(definition(0))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        e.add_records(
            [{"record_id": f"r{i}", "source": "s1", "reg": f"K{i}", "name": "Alder",
              "updated_at": "2026-01-01", "corrects": "r0" if i else None} for i in range(3)]
        )  # fmt: skip
    plan = (
        " ".join(
            str(r) for r in e.db.query("EXPLAIN " + sql.ambiguous_corrections(e.et, e.t.records))
        )
        .upper()
        .replace("_", " ")
    )
    assert "HASH JOIN" in plan
    assert not any(j in plan for j in ("NESTED LOOP", "BLOCKWISE NL", "CROSS PRODUCT"))


def versions_of(rng: random.Random, recs: list[dict]) -> list[dict]:
    """[intake] versions: some records get later (or earlier) versions with other values."""
    out = []
    for r in recs:
        days = rng.sample(range(10, 28), rng.choice([0, 0, 1, 2]))
        out.append(r)
        for d in days:
            out.append({**r, "updated_at": f"2026-01-{d:02d}",
                        "reg": rng.choice([r["reg"], None, "K2"]),
                        "name": rng.choice([r["name"], "Birch"]),
                        "phone": rng.choice([r["phone"], "3"]),
                        "status": rng.choice(["confirmed", "proposed"])})  # fmt: skip
    return out


@pytest.mark.parametrize("seed", range(20))
def test_random_versions_give_the_batch_result(seed, tmp_path):
    warnings.simplefilter("ignore")
    rng = random.Random(1000 + seed)
    et = definition(seed % 4, intake={"versions": True})
    recs = versions_of(rng, records(rng, rng.randint(4, 10)))
    order = recs[:]
    rng.shuffle(order)
    want = batch(et, recs, tmp_path).snapshot(canonical=True)
    assert incremental(et, order, rng).snapshot(canonical=True) == want
