"""Match evidence from any matcher: a pairs table, checked, and everything after it the engine's.

``[probabilistic] matcher = "<name>"`` with ``matcher_version``: the caller passes the pairs
(record_id_l, record_id_r, match_probability, optional explanation or bf_<comparison>) with
``load_batch(..., pairs=)`` and ``add_records(..., pairs=)``. The thresholds, guards, bridges,
cannot-links, lineage and the steward queue are the engine's, as for a Splink model.
"""

import csv
import itertools
import random
import warnings

import pytest
from test_probabilistic import RECORDS, definition, rec, together

from concilium import ConfigError, Engine, EntityType, Person
from concilium.matching import UnvalidatedThreshold
from concilium.ontology import query_text, validate

# the hand-written model's probabilities for RECORDS (see test_probabilistic)
PAIRS = [
    {"record_id_l": "a1", "record_id_r": "a2", "match_probability": 0.996},
    {"record_id_l": "b2", "record_id_r": "b1", "match_probability": 0.987},  # either order
    {"record_id_l": "c1", "record_id_r": "c2", "match_probability": 0.589},
    {"record_id_l": "d1", "record_id_r": "d2", "match_probability": 0.453},
]


def ext(**extra) -> EntityType:
    d = definition()
    d["probabilistic"] = {
        "name": "org-model",
        "matcher": "acme-matcher",
        "matcher_version": "2.1",
        **extra,
    }
    return EntityType.from_dict(d)


def batch(et, records=RECORDS, pairs=PAIRS, tmp_path=None):
    e = Engine(et)
    e.add_records(records, pairs=pairs)
    return e


def test_the_thresholds_apply_to_the_given_pairs():
    e = batch(ext())
    assert together(e, "a1", "a2")
    assert not together(e, "b1", "b2") and not together(e, "c1", "c2")
    asked = {(c["a"], c["b"]): c for c in e.open_candidates()}
    assert set(asked) == {("b1", "b2"), ("c1", "c2")}
    assert all(c["rule"] == "org-model" for c in asked.values())
    stored = e.db.query(f"SELECT a, b FROM {e.t.evidence} ORDER BY a")
    assert [(r["a"], r["b"]) for r in stored] == [("a1", "a2"), ("b1", "b2"), ("c1", "c2")]


def test_the_lineage_records_the_matcher_its_version_and_hash():
    e = batch(ext(model_sha256="ab" * 32))
    (pair,) = e.db.query(f"SELECT * FROM {e.t.pairs}")
    assert (pair["rule"], pair["matcher"], pair["matcher_version"]) == (
        "org-model",
        "acme-matcher",
        "2.1",
    )
    assert pair["model_sha256"] == "ab" * 32 and pair["probability"] == 0.996
    assert pair["merge_at"] == 0.99
    g = e.to_rdf()
    conforms, report = validate(g)
    assert conforms, report
    (row,) = g.query(query_text("CQ14"))
    assert (str(row.matcher), str(row.version), str(row.modelHash)) == (
        "acme-matcher",
        "2.1",
        "ab" * 32,
    )


def test_a_matcher_without_a_model_hash_is_exported_without_one():
    e = batch(ext())
    g = e.to_rdf()
    conforms, report = validate(g)
    assert conforms, report
    (row,) = g.query(query_text("CQ14"))
    assert row.modelHash is None and str(row.version) == "2.1"


def test_an_explanation_comes_from_the_table_or_from_its_bayes_factors():
    pairs = [
        {**PAIRS[1], "explanation": "name equal; city differs"},
        {**PAIRS[2], "bf_name": 15.0, "bf_postcode": 90, "bf_city": 0.105},
    ]
    e = batch(ext(), pairs=pairs)
    q = {(i["a"], i["b"]): i["question"] for i in e.steward_queue() if i["kind"] == "candidate"}
    assert "name equal; city differs" in q[("b1", "b2")]
    assert "name: Bayes factor 15 (for)" in q[("c1", "c2")]
    assert "city: Bayes factor 0.105 (against)" in q[("c1", "c2")]


def test_splinks_own_output_columns_are_accepted():
    pairs = [
        {
            **p,
            "match_weight": 3.2,
            "match_key": "0",
            "gamma_name": 2,
            "name_l": "x",
            "name_r": "y",
            "tf_city_l": 0.1,
            "bf_tf_adj_city": 1.0,
        }
        for p in PAIRS
    ]
    assert batch(ext(), pairs=pairs).snapshot(canonical=True) == batch(ext()).snapshot(
        canonical=True
    )


def test_pairs_from_a_file(tmp_path):
    path = tmp_path / "pairs.csv"
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(PAIRS[0]))
        w.writeheader()
        w.writerows(PAIRS)
    data = tmp_path / "records.csv"
    with open(data, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(RECORDS[0]))
        w.writeheader()
        w.writerows(RECORDS)
    e = Engine(ext())
    e.load_batch(data, pairs=path)
    assert e.snapshot(canonical=True) == batch(ext()).snapshot(canonical=True)


@pytest.mark.parametrize(
    "pairs, message",
    [
        ([{"record_id_l": "a1", "record_id_r": "a2"}], "match_probability"),
        ([{**PAIRS[0], "probability": 0.9}], r"columns \['probability'\]"),
        ([{**PAIRS[0], "match_probability": 1.5}], r"probability in \[0, 1\]"),
        ([{**PAIRS[0], "match_probability": "high"}], r"probability in \[0, 1\]"),
        ([{**PAIRS[0], "match_probability": "nan"}], r"probability in \[0, 1\]"),
        ([{**PAIRS[0], "record_id_r": "a1"}], "two different record ids"),
        ([{**PAIRS[0], "record_id_r": None}], "two different record ids"),
        ([{**PAIRS[0], "record_id_r": "zz"}], r"record ids \['zz'\] are not loaded"),
        ([PAIRS[0], {**PAIRS[0], "record_id_l": "a2", "record_id_r": "a1"}], "given twice"),
    ],
)
def test_a_bad_pairs_table_is_refused_and_nothing_is_loaded(pairs, message):
    e = Engine(ext())
    with pytest.raises(ValueError, match=message):
        e.add_records(RECORDS, pairs=pairs)
    assert e.stats()["records"] == 0


def test_pairs_are_needed_for_a_matcher_and_refused_without_one(tmp_path):
    with pytest.raises(ValueError, match="pass them with pairs="):
        Engine(ext()).add_records(RECORDS)
    rules_only = EntityType.from_dict(definition())
    with pytest.raises(ValueError, match="no \\[probabilistic\\] matcher"):
        Engine(rules_only).add_records(RECORDS, pairs=PAIRS)


def test_an_added_pair_names_a_new_record():
    e = batch(ext(), RECORDS[:4], PAIRS[:2])
    with pytest.raises(ValueError, match="names no new record"):
        e.add_records(RECORDS[4:6], pairs=[PAIRS[0]])


def test_a_matcher_of_another_version_is_refused_until_load_batch():
    e = batch(ext(), RECORDS[:4], PAIRS[:2])
    later = Engine(ext(matcher_version="2.2"), e.db)
    with pytest.raises(ValueError, match="run load_batch again"):
        later.add_records(RECORDS[4:6], pairs=[PAIRS[2]])


def test_the_threshold_rule_holds_for_any_matcher():
    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter("always")
        et = ext(merge_at=0.95)
    assert any(issubclass(x.category, UnvalidatedThreshold) for x in w)
    assert et.probabilistic.merge_at == 0.95
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert ext().probabilistic.merge_at == 0.99


@pytest.mark.parametrize(
    "extra, message",
    [
        ({"matcher": "splink"}, "not 'splink'"),
        ({"matcher_version": ""}, "matcher_version"),
        ({"term_frequencies": True}, "for a Splink model"),
        ({"model": "m.json"}, "not both"),
        ({"colour": "red"}, "unknown settings"),
    ],
)
def test_a_bad_matcher_setting_is_refused(extra, message):
    with pytest.raises(ConfigError, match=message):
        ext(**extra)


def pairs_of(records, everything=PAIRS):
    ids = {r["record_id"] for r in records}
    return [p for p in everything if p["record_id_l"] in ids and p["record_id_r"] in ids]


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
def test_incremental_equals_batch_when_each_pair_comes_with_its_later_record(seed):
    more = [
        rec("e1", "Elm Lighting", "EL5 5EE", "Elmore", key="REG-1"),
        rec("e2", "Elm Lighting", "EL5 5EE", "Elmore", key="REG-2"),
        rec("e3", "Elm Lighting", "EL5 5EE", "Elmore"),  # no key: links both keys, a bridge
    ]
    records = RECORDS + more
    everything = PAIRS + [
        {"record_id_l": a, "record_id_r": b, "match_probability": 0.999}
        for a, b in itertools.combinations(["e1", "e2", "e3"], 2)
    ]
    full = batch(ext(), records, everything)
    assert not together(full, "e3", "e1") and not together(full, "e3", "e2")
    assert {c["rule"] for c in full.open_candidates() if "e3" in (c["a"], c["b"])} == {
        "keyless-bridge"
    }
    order = records[:]
    random.Random(seed).shuffle(order)
    inc, seen = Engine(ext()), []
    for r in order:
        before = pairs_of(seen, everything)
        seen.append(r)
        new = [p for p in pairs_of(seen, everything) if p not in before]
        inc.add_records([r], pairs=new)
    assert inc.snapshot(canonical=True) == full.snapshot(canonical=True)


def test_a_person_settles_a_candidate_from_a_matcher():
    e = batch(ext())
    cand = next(c for c in e.open_candidates() if c["a"] == "b1")
    e.resolve(cand["candidate_id"], same=True, decided_by=Person("s1"), question="Same?")
    assert together(e, "b1", "b2")
    conforms, report = validate(e.to_rdf())
    assert conforms, report
