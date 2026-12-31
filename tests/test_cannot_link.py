"""A person's "different" is a cannot-link constraint between the two records (review B2).

No rule, model or bridge may put the two records in one entity again, not even through a third
record: a link that would do so is held and becomes a question for a person (rule
``cannot-link``). Probe 2 of the review is the first test.
"""

import copy
import csv
import random

import pytest
from test_key_guard import GUARD, definition, rec

from concilium import Engine, EntityType, GuardError, Model, Person


def et(**extra):
    d = definition()
    d["key_guard"] = copy.deepcopy(GUARD)
    d.update(extra)
    return EntityType.from_dict(d)


RECS = [
    rec("a", "K1", "Alder Bakery", "Easton", "1998"),
    rec("b", "K1", "Quince Logistics", "Northam", "2019", when="2026-02-01"),
    rec("c", "K1", "Alder Bakery", "Northam", "2019", when="2026-03-01"),
]


def different(e, a, b, by="s1"):
    (item,) = [c for c in e.open_candidates() if (c["a"], c["b"]) == (a, b)]
    return e.resolve(item["candidate_id"], same=False, decided_by=Person(by), question="Same?")


def write(path, typ, records):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=typ.input_columns(), extrasaction="ignore")
        w.writeheader()
        w.writerows(records)
    return path


def held_pairs(e):
    return {(c["a"], c["b"]): c for c in e.open_candidates() if c["rule"] == "cannot-link"}


def test_probe2_different_is_enforced_and_survives_a_reload(tmp_path):
    typ = et()
    e = Engine(typ)
    e.add_records(RECS)
    assert len({e.entity_of(r) for r in "abc"}) == 1
    different(e, "a", "b")
    # c is linked to both: it joins neither, and a person is asked which side it is on
    assert len({e.entity_of(r) for r in "abc"}) == 3
    assert set(held_pairs(e)) == {("a", "c"), ("b", "c")}
    (group,) = [i for i in e.steward_queue() if i["kind"] == "candidate_group"]
    assert group["question"].startswith("c is linked to records that a person decided")
    assert "or none?" in group["question"]
    q = group["pairs"][0]["question"]
    assert "records a and b in one organisation" in q and "s1 decided" in q
    reload = Engine(typ, e.db)
    reload.load_batch(write(tmp_path / "r.csv", typ, RECS))
    assert len({reload.entity_of(r) for r in "abc"}) == 3
    assert reload.snapshot() == e.snapshot()


def test_no_later_record_can_join_them():
    e = Engine(et())
    e.add_records(RECS)
    different(e, "a", "b")
    # a record that agrees with both: same key, a's name, b's city and year
    e.add_record(rec("d", "K1", "Alder Bakery", "Northam", "2019", when="2026-04-01"))
    e.add_record(rec("w", None, "Alder Bakery", "Northam", "2019", "web", "2026-05-01"))
    assert e.entity_of("a") != e.entity_of("b")
    held = [c for c in e.open_candidates() if c["rule"] == "cannot-link"]
    assert held and all("s1 decided" in e._explain(c)["question"] for c in held)


def test_a_person_answers_which_side_and_the_other_link_stays_a_question():
    e = Engine(et())
    e.add_records(RECS)
    different(e, "a", "b")
    held = held_pairs(e)
    e.resolve(
        held[("b", "c")]["candidate_id"], same=True, decided_by=Person("s2"), question="c is b?"
    )
    assert e.entity_of("c") == e.entity_of("b") != e.entity_of("a")
    (held2,) = e.open_candidates()
    assert (held2["a"], held2["b"], held2["rule"]) == ("a", "c", "cannot-link")
    e.resolve(held2["candidate_id"], same=False, decided_by=Person("s2"), question="c is a?")
    assert not e.open_candidates()
    assert e.entity_of("c") == e.entity_of("b") != e.entity_of("a")


def test_different_for_both_sides_keeps_it_on_its_own():
    e = Engine(et())
    e.add_records(RECS)
    different(e, "a", "b")
    held = held_pairs(e)
    answers = {c["candidate_id"]: False for c in held.values()}
    e.resolve_many(answers, decided_by=Person("s2"), question="Is c a, b or neither?")
    assert len({e.entity_of(r) for r in "abc"}) == 3
    assert not e.open_candidates()


def test_answered_one_at_a_time_a_different_frees_the_other_link():
    e = Engine(et())
    e.add_records(RECS)
    different(e, "a", "b")
    held = held_pairs(e)
    e.resolve(held[("a", "c")]["candidate_id"], same=False, decided_by=Person("s2"), question="?")
    assert e.entity_of("c") == e.entity_of("b") != e.entity_of("a")
    assert not e.open_candidates()


def test_resolve_many_checks_every_answer_before_storing_any():
    e = Engine(et())
    e.add_records(RECS)
    different(e, "a", "b")
    (ac, bc) = (c["candidate_id"] for _, c in sorted(held_pairs(e).items()))
    before = e.decisions()
    with pytest.raises(KeyError):
        e.resolve_many({ac: False, "nope": False}, decided_by=Person("s2"), question="?")
    with pytest.raises(GuardError):
        e.resolve_many({ac: False, bc: True}, decided_by=Model("m"), question="?")
    assert e.decisions() == before


def test_people_who_contradict_each_other_are_asked_and_cannot_override():
    e = Engine(et(candidate_rules=[]))
    e.add_records(RECS)
    different(e, "a", "b")
    held = held_pairs(e)
    e.resolve(
        held[("b", "c")]["candidate_id"], same=True, decided_by=Person("s2"), question="c is b?"
    )
    (held2,) = e.open_candidates()
    # a third person says c is a as well: that would join a and b
    e.resolve(held2["candidate_id"], same=True, decided_by=Person("s3"), question="c is a?")
    # neither "same" wins by order: c joins neither, and both are asked again
    assert len({e.entity_of(r) for r in "abc"}) == 3
    contra = held_pairs(e)
    assert set(contra) == {("a", "c"), ("b", "c")}
    assert all("decided to be the same" in e._explain(c)["question"] for c in contra.values())
    with pytest.raises(ValueError, match="only same=False"):
        e.resolve(
            contra[("a", "c")]["candidate_id"], same=True, decided_by=Person("s4"), question="?"
        )
    e.resolve(contra[("a", "c")]["candidate_id"], same=False, decided_by=Person("s4"), question="?")
    assert e.entity_of("c") == e.entity_of("b") != e.entity_of("a")
    assert not e.open_candidates()


def test_a_model_merge_is_held_too(tmp_path):
    pytest.importorskip("splink", reason="needs concilium[splink]")
    import test_lookalike_guard as L

    typ = L.entity_type(tmp_path, rules=(), model=True)
    e = Engine(typ)
    e.add_records(L.SAME)  # the model merges all three
    assert len({e.entity_of(r) for r in ("s1", "s2", "s3")}) == 1
    # a person says the typo record is another business (the candidate is made by hand here:
    # the model asks only between its two thresholds)
    e.db.insert_rows(
        e.t.candidates,
        ["candidate_id", "a", "b", "rule", "probability", "explanation"],
        [["by-hand", "s1", "s3", "by-hand", None, None]],
    )
    e.resolve("by-hand", same=False, decided_by=Person("s1"), question="Same?")
    assert e.entity_of("s1") != e.entity_of("s3")
    e.add_record(L.rec("s4", None, "Birch Tools", "BI3 3CC", "0100 333", source="web"))
    assert e.entity_of("s1") != e.entity_of("s3")
    held = [c for c in e.open_candidates() if c["rule"] == "cannot-link"]
    assert held and all("org-model" in e._explain(c)["question"] for c in held)


@pytest.mark.parametrize("seed", [None, "reverse", 1, 2])
def test_incremental_equals_batch_under_cannot_link(tmp_path, seed):
    typ = et()
    records = RECS + [
        rec("d", "K1", "Alder Bakery", "Northam", "2019", when="2026-04-01"),
        rec("e", "K2", "Quince Logistics", "Northam", "2019", when="2026-04-02"),
        rec("f", None, "Quince Logistics", None, None, "web", "2026-04-03"),
    ]
    batch = Engine(typ)
    batch.add_records(RECS)
    different(batch, "a", "b")
    batch.load_batch(write(tmp_path / "all.csv", typ, records))
    order = list(records[3:])
    if seed == "reverse":
        order.reverse()
    elif seed is not None:
        random.Random(seed).shuffle(order)
    inc = Engine(typ)
    inc.add_records(RECS)
    different(inc, "a", "b")
    for r in order:
        inc.add_record(r)
    assert inc.snapshot(canonical=True) == batch.snapshot(canonical=True)
    assert inc.entity_of("a") != inc.entity_of("b")


# ------------------------------------------------- a third record, in any order (maintainer, A3)

THIRD = [
    rec("c", "K1", "Alder Bakery", "Northam", "2019", when="2026-03-01"),  # links a and b
    rec("d", "K1", "Alder Bakery", "Easton", "1998", when="2026-03-02"),  # a's twin, links c
    rec("e", "K1", "Quince Logistics", "Northam", "2019", when="2026-03-03"),  # b's twin
    rec("f", "K2", "Birch Tools", "Weston", "2001", when="2026-03-04"),  # unrelated
]


@pytest.mark.parametrize(
    "order", [(0, 1, 2, 3), (3, 2, 1, 0), (1, 0, 3, 2), (2, 3, 0, 1), (1, 3, 2, 0)]
)
def test_a_record_linked_to_both_sides_joins_neither_in_any_arrival_order(tmp_path, order):
    typ = et()
    base = RECS[:2]
    batch = Engine(typ)
    batch.add_records(base)
    different(batch, "a", "b")
    batch.load_batch(write(tmp_path / "all.csv", typ, base + THIRD))
    inc = Engine(typ)
    inc.add_records(base)
    different(inc, "a", "b")
    for i in order:
        inc.add_record(THIRD[i])
    assert inc.snapshot(canonical=True) == batch.snapshot(canonical=True)
    for e in (inc, batch):
        # the twins join their side; c, linked to both, joins neither and is asked about
        assert e.entity_of("d") == e.entity_of("a") != e.entity_of("b") == e.entity_of("e")
        assert e.entity_of("c") not in {e.entity_of("a"), e.entity_of("b")}
        assert {p for p in held_pairs(e) if "c" in p} == {
            ("a", "c"),
            ("b", "c"),
            ("c", "d"),
            ("c", "e"),
        }


def test_the_side_does_not_depend_on_record_ids_or_rule_order():
    from concilium.cluster import constrained_components

    def run(edges):
        clusters, held, _ = constrained_components("abcxyz", edges, [("a", "b")])
        return clusters, sorted((h[0], h[1]) for h in held)

    # c links a by the first rule and b by the second, then the other way round
    one = run([("a", "c", "rule-1"), ("b", "c", "rule-2"), ("x", "y", "rule-1")])
    two = run([("b", "c", "rule-1"), ("a", "c", "rule-2"), ("x", "y", "rule-1")])
    assert one[0] == two[0] == [["a"], ["b"], ["c"], ["x", "y"], ["z"]]
    assert one[1] == two[1] == [("a", "c"), ("b", "c")]


def test_a_chain_between_the_sides_splits_where_it_is_equally_near_both():
    import itertools

    from concilium.cluster import constrained_components

    chain = [("a", "c1", "r"), ("c1", "c2", "r"), ("c2", "c3", "r"), ("c3", "b", "r")]
    seen = set()
    for edges in itertools.permutations(chain):
        clusters, held, _ = constrained_components(
            ["a", "b", "c1", "c2", "c3"], edges, [("b", "a")]
        )
        seen.add((tuple(map(tuple, clusters)), tuple(sorted(h[:2] for h in held))))
    # c1 is nearest a, c3 nearest b, c2 equally near both: it joins neither
    assert seen == {
        ((("a", "c1"), ("b", "c3"), ("c2",)), (("c1", "c2"), ("c2", "c3"))),
    }
