"""The look-alike guard: names that strongly disagree with contact details that agree are asked.

Different organisations at one address behind one phone (a business centre, a parent and its
subsidiary, a successor on the premises) agree on everything but the name. Neither a model nor a
rule merges such a pair; a person is asked, with the evidence and the question. The cases here
are generic and hand-written.
"""

import copy
import random
from importlib.util import find_spec

import pytest
import sqlglot
from test_probabilistic import level, scores, stamp, write_model

from concilium import ConfigError, DuckDBBackend, Engine, EntityType, Person
from concilium.backend import transpile

GUARD = {"names": ["name"], "contact": ["postcode", "phone"], "normalise": {"name": "name_key"}}


def lookalike_model() -> dict:
    """A model that, like one trained by EM on data with look-alikes, overrates a shared postcode
    and phone: with them, even a different name scores above 0.99."""
    return stamp(
        {
            "link_type": "dedupe_only",
            "sql_dialect": "duckdb",
            "unique_id_column_name": "record_id",
            "probability_two_random_records_match": 0.01,
            "blocking_rules_to_generate_predictions": [
                {"blocking_rule": 'l."postcode" = r."postcode"', "sql_dialect": "duckdb"},
                {"blocking_rule": 'l."phone" = r."phone"', "sql_dialect": "duckdb"},
            ],
            "comparisons": [
                {
                    "output_column_name": "name",
                    "comparison_levels": [
                        level('"name_l" IS NULL OR "name_r" IS NULL', "null", null=True),
                        level('"name_l" = "name_r"', "exact match", 0.8, 0.001),
                        level(
                            'jaro_winkler_similarity("name_l", "name_r") >= 0.9',
                            "Jaro-Winkler >= 0.9",
                            0.15,
                            0.01,
                        ),
                        level("ELSE", "all other comparisons", 0.3, 0.98),
                    ],
                },
                {
                    "output_column_name": "postcode",
                    "comparison_levels": [
                        level('"postcode_l" IS NULL OR "postcode_r" IS NULL', "null", null=True),
                        level('"postcode_l" = "postcode_r"', "exact match", 0.95, 0.001),
                        level("ELSE", "all other comparisons", 0.05, 0.999),
                    ],
                },
                {
                    "output_column_name": "phone",
                    "comparison_levels": [
                        level('"phone_l" IS NULL OR "phone_r" IS NULL', "null", null=True),
                        level('"phone_l" = "phone_r"', "exact match", 0.95, 0.0005),
                        level("ELSE", "all other comparisons", 0.05, 0.9995),
                    ],
                },
            ],
        }
    )


def definition(tmp_path=None, *, guard=GUARD, rules=("postcode-phone",), model=False) -> dict:
    match_rules = [{"name": "exact-key", "kind": "exact", "fields": ["registry_id"]}]
    if "postcode-phone" in rules:
        match_rules.append(
            {
                "name": "postcode-phone",
                "kind": "normalised",
                "fields": ["postcode", "phone"],
                "when_key_missing": True,
            }
        )
    if "postcode" in rules:
        match_rules.append(
            {
                "name": "postcode",
                "kind": "normalised",
                "fields": ["postcode"],
                "when_key_missing": True,
            }
        )
    if "phone" in rules:
        match_rules.append(
            {"name": "phone", "kind": "normalised", "fields": ["phone"], "when_key_missing": True}
        )
    d = {
        "entity": {"name": "organisation"},
        "fields": {"record_id": "record_id", "source": "source", "observed_at": "updated_at"},
        "key": {"fields": ["registry_id"]},
        "match_rules": match_rules,
        "attributes": {
            a: {"survivorship": ["most_recent"]} for a in ("name", "street", "postcode", "phone")
        },
        "views": [{"name": "current"}],
        # a matching key for names: legal forms dropped, word order ignored
        "normalisers": {"name_key": ["casefold", "punctuation", "drop:legal-forms", "sort_words"]},
    }
    if guard is not None:
        d["lookalike_guard"] = copy.deepcopy(guard)
    if model:
        path, digest = write_model(tmp_path, lookalike_model())
        d["probabilistic"] = {"name": "org-model", "model": path.name, "model_sha256": digest}
    return d


def entity_type(tmp_path=None, **kw) -> EntityType:
    return EntityType.from_dict(definition(tmp_path, **kw), base_dir=tmp_path)


def rec(rid, key, name, postcode, phone, street=None, source="crm"):
    return {
        "record_id": rid,
        "source": source,
        "registry_id": key,
        "name": name,
        "street": street,
        "postcode": postcode,
        "phone": phone,
        "updated_at": None,
    }


# a business centre: two tenants at one postcode, behind one switchboard number
CENTRE = [
    rec("c1", "REG-1", "Alder Bakery", "EA1 1AA", "0100 111", source="registry"),
    rec("c2", None, "Quince Logistics", "EA1 1AA", "0100 111", source="web"),
]
# a parent and its subsidiary: one office, one phone
PARENT = [
    rec("p1", "REG-2", "Harrow Group", "HA2 2BB", "0100 222", source="registry"),
    rec("p2", None, "Harrow Logistics Services Ltd", "HA2 2BB", "0100 222", source="web"),
]
# one business, written two ways, with the same contact details: still merged
SAME = [
    rec("s1", "REG-3", "Birch Tools", "BI3 3CC", "0100 333", source="registry"),
    rec("s2", None, "Birch Tools Ltd", "BI3 3CC", "0100 333", source="web"),
    rec("s3", None, "Brich Tools", "BI3 3CC", "0100 333", source="web"),  # a typo
]


def load(et, records):
    e = Engine(et)
    e.add_records(records)
    return e


def together(e, a, b):
    return e.entity_of(a) == e.entity_of(b)


def asked(e, a, b):
    return [c for c in e.steward_queue() if c["kind"] == "candidate" and {c["a"], c["b"]} == {a, b}]


# ------------------------------------------------------------------------------ rule merges


def test_a_rule_merge_of_a_parent_and_its_subsidiary_is_asked_about():
    e = load(entity_type(), PARENT)
    assert not together(e, "p1", "p2")
    (item,) = asked(e, "p1", "p2")
    assert item["rule"] == "lookalike-guard"
    q = item["question"]
    assert "share their contact details (postcode 'HA2 2BB', phone '0100 222')" in q
    assert "names disagree (name 'Harrow Group' / 'Harrow Logistics Services Ltd')" in q
    assert "two different organisations at the same address and number" in q
    ev = {x["field"]: x for x in item["evidence"]}
    assert [x["kind"] for x in item["evidence"]] == ["name", "contact", "contact"]
    assert not ev["name"]["agrees"] and ev["postcode"]["agrees"] and ev["phone"]["agrees"]


def test_without_the_guard_the_rule_merges_them():
    assert together(load(entity_type(guard=None), PARENT), "p1", "p2")


def test_one_business_written_two_ways_still_merges():
    e = load(entity_type(), SAME)
    assert together(e, "s1", "s2") and together(e, "s1", "s3")
    assert e.open_candidates() == []


def test_names_are_compared_under_the_guards_normaliser():
    # "Birch Tools Ltd" / "Brich Tools": a typo and a legal form. In the plain normal form one
    # word of four in common and 0.6 of the letters: they disagree, and a person is asked
    plain = {k: v for k, v in GUARD.items() if k != "normalise"}
    e = load(entity_type(guard=plain), SAME)
    assert [(c["a"], c["b"]) for c in e.open_candidates()] == [("s2", "s3")]
    # with legal forms dropped they agree (0.82 of the letters): nobody is asked
    assert load(entity_type(), SAME).open_candidates() == []


def test_a_contact_detail_that_differs_leaves_the_pair_to_the_rules():
    # a franchise: one booking line, branches in two towns. The guard needs every contact
    # detail to agree, so a phone-only rule is not held (whether it should merge is the rule's
    # business, not the guard's)
    branches = [
        rec("f1", "REG-4", "Cobalt Dental Easton", "EA4 4DD", "0100 444"),
        rec("f2", None, "Lumen Smile Studio", "WE5 5EE", "0100 444"),
    ]
    e = load(entity_type(rules=("phone",)), branches)
    assert together(e, "f1", "f2") and e.open_candidates() == []


def test_a_missing_contact_detail_is_not_agreement():
    pair = [
        rec("m1", "REG-5", "Alder Bakery", "EA1 1AA", "0100 555"),
        rec("m2", None, "Quince Logistics", "EA1 1AA", None),
    ]
    e = load(entity_type(rules=("postcode",)), pair)
    assert together(e, "m1", "m2") and e.open_candidates() == []  # the guard did not act


def test_a_shared_key_is_left_to_the_key_rules():
    renamed = [
        rec("r1", "REG-6", "Alder Bakery", "EA1 1AA", "0100 666", source="registry"),
        rec("r2", "REG-6", "Quince Logistics", "EA1 1AA", "0100 666"),
    ]
    e = load(entity_type(), renamed)
    assert together(e, "r1", "r2")  # renamed, key kept: the key guard's question, not this one


def test_the_held_rules_can_be_named():
    et = entity_type(guard={**GUARD, "rules": ["exact-key"]})
    assert et.lookalike_guard.rules == ("exact-key",)
    assert together(load(et, PARENT), "p1", "p2")  # postcode-phone no longer held
    assert not together(load(et, [{**PARENT[1], "registry_id": "REG-2"}, PARENT[0]]), "p1", "p2")


def test_by_default_every_rule_that_does_not_compare_the_key_is_held():
    assert entity_type().lookalike_guard.rules == ("postcode-phone",)


# ------------------------------------------------------------------------------ model merges

needs_splink = pytest.mark.skipif(find_spec("splink") is None, reason="needs concilium[splink]")


@needs_splink
def test_a_business_centre_pair_the_model_would_merge_is_asked_about(tmp_path):
    et = entity_type(tmp_path, rules=(), model=True)
    assert et.lookalike_guard.models is True and et.lookalike_guard.rules == ()
    e = load(et, CENTRE)
    (s,) = scores(e).values()
    assert s >= et.probabilistic.merge_at  # the model alone would merge them
    assert not together(e, "c1", "c2")
    assert [c["rule"] for c in asked(e, "c1", "c2")] == ["lookalike-guard"]


@needs_splink
def test_models_false_lets_the_model_merge(tmp_path):
    guard = {**GUARD, "models": False, "rules": ["exact-key"]}
    e = load(entity_type(tmp_path, rules=(), guard=guard, model=True), CENTRE)
    assert together(e, "c1", "c2")


@needs_splink
def test_the_model_still_merges_one_business_written_two_ways(tmp_path):
    e = load(entity_type(tmp_path, rules=(), model=True), SAME)
    assert together(e, "s1", "s2") and together(e, "s1", "s3")


@needs_splink
def test_rule_and_model_both_held_in_one_definition(tmp_path):
    e = load(entity_type(tmp_path, model=True), CENTRE + PARENT + SAME)
    assert not together(e, "c1", "c2") and not together(e, "p1", "p2")
    assert together(e, "s1", "s3")
    rules = sorted((c["a"], c["b"], c["rule"]) for c in e.open_candidates())
    assert rules == [("c1", "c2", "lookalike-guard"), ("p1", "p2", "lookalike-guard")]


# ---------------------------------------------------------------------------- the measure


def test_names_agree_with_the_key_guards_measure():
    # "Harrow Group" / "Harrow Group Services": two of three words in common: they agree
    near = [PARENT[0], {**PARENT[1], "name": "Harrow Group Services"}]
    assert together(load(entity_type(), near), "p1", "p2")


def test_agree_at_moves_the_line():
    # one word of five in common (0.2): disagreement at 0.5, agreement at 0.2
    loose = entity_type(guard={**GUARD, "agree_at": 0.2})
    assert together(load(loose, PARENT), "p1", "p2")


def test_an_exact_measure_makes_any_other_spelling_a_disagreement():
    # "Birch Tools" / "Birch Tools Ltd" in the plain normal form: close, but not equal
    plain = {k: v for k, v in GUARD.items() if k != "normalise"}
    strict = entity_type(guard={**plain, "measure": {"name": "exact"}})
    e = load(strict, SAME[:2])
    assert not together(e, "s1", "s2") and asked(e, "s1", "s2")


def test_alternatives_agree_when_any_of_them_agrees():
    guard = {"names": ["name"], "contact": ["street|postcode", "phone"]}
    pair = [
        rec("a1", "REG-7", "Alder Bakery", None, "0100 777", street="3 Market Square"),
        rec("a2", None, "Quince Logistics", "EA7 7AA", "0100 777", street="3 Market Square"),
    ]
    e = load(entity_type(rules=("phone",), guard=guard), pair)
    assert not together(e, "a1", "a2")
    (item,) = asked(e, "a1", "a2")
    ev = {x["field"]: x for x in item["evidence"]}
    assert ev["street|postcode"]["agrees"] and ev["street|postcode"]["value_a"] == "3 Market Square"


def test_names_may_be_a_group_of_fields():
    guard = {"names": [["name", "street"]], "contact": ["postcode", "phone"]}
    et = entity_type(guard=guard)
    assert et.lookalike_guard.name_labels == ("name+street",)
    assert not together(load(et, PARENT), "p1", "p2")


# ------------------------------------------------------------- people, modes, portability


@needs_splink
def test_a_person_decides_either_way(tmp_path):
    e = load(entity_type(tmp_path, model=True), CENTRE + PARENT)
    (centre,) = asked(e, "c1", "c2")
    (parent,) = asked(e, "p1", "p2")
    e.resolve(centre["item_id"], decided_by=Person("ann"), question=centre["question"], same=False)
    e.resolve(parent["item_id"], decided_by=Person("ann"), question=parent["question"], same=True)
    assert not together(e, "c1", "c2") and together(e, "p1", "p2")
    assert e.open_candidates() == []


@needs_splink
@pytest.mark.parametrize("seed", [1, 2, 3, 4])
def test_incremental_equals_batch(tmp_path, seed):
    et = entity_type(tmp_path, model=True)
    records = CENTRE + PARENT + SAME
    batch = load(et, records)
    shuffled = records[:]
    random.Random(seed).shuffle(shuffled)
    inc = Engine(et)
    for r in shuffled:
        inc.add_records([r])
    assert inc.snapshot(canonical=True) == batch.snapshot(canonical=True)


@needs_splink
def test_the_guard_sql_transpiles_to_spark(tmp_path):
    log: list[str] = []
    e = Engine(entity_type(tmp_path, model=True), DuckDBBackend(log=log))
    e.add_records(CENTRE + PARENT)
    e.steward_queue()
    assert any("lookalike-guard" in s for s in log)
    for statement in log:
        sqlglot.parse_one(transpile(statement, "spark"), read="spark")


@pytest.mark.parametrize(
    "guard, message",
    [
        ([], "must be a table"),
        ({"contact": ["phone"]}, "needs names"),
        ({"names": ["name"]}, "needs contact"),
        ({**GUARD, "names": ["phone"]}, "either a name or a contact"),
        ({**GUARD, "contact": ["registry_id"]}, "other than the business key"),
        ({**GUARD, "contact": [["postcode"]]}, "alternatives"),
        ({**GUARD, "rules": ["nope"]}, "not a match rule"),
        ({**GUARD, "agree_at": 0}, r"in \(0, 1\]"),
        ({**GUARD, "chars_at": "high"}, "numbers"),
        ({**GUARD, "measure": {"city": "exact"}}, "not a name or contact"),
        ({**GUARD, "measure": {"name": "fuzzy"}}, "one of"),
        ({**GUARD, "models": "yes"}, "true or false"),
        ({**GUARD, "threshold": 0.5}, "unknown settings"),
        ({**GUARD, "names": ["na-me"]}, "plain identifier"),
        ({**GUARD, "rules": []}, "no match rule to hold"),
        ({**GUARD, "normalise": {"city": "name_key"}}, "not a name or contact field"),
        ({**GUARD, "normalise": {"name": "nope"}}, "unknown normaliser"),
        ({**GUARD, "normalise": "name_key"}, "maps fields to normaliser names"),
    ],
)
def test_bad_guards_are_refused(guard, message):
    with pytest.raises(ConfigError, match=message):
        EntityType.from_dict(definition(guard=guard))


def test_the_guard_name_is_reserved():
    d = definition()
    d["match_rules"][0]["name"] = "lookalike-guard"
    with pytest.raises(ConfigError, match="reserved"):
        EntityType.from_dict(d)
