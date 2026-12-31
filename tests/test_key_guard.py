"""The key guard: a shared business key alone does not merge records that strongly disagree."""

import copy
import random
import tomllib

import pytest
import sqlglot
from conftest import ORG_TYPE

from concilium import ConfigError, DuckDBBackend, Engine, EntityType, Person
from concilium.backend import transpile

GUARD = {
    "rules": ["exact-key", "normalised-key"],
    "fields": ["name", "city", "founded_year"],
    "agree_at": 0.5,
    "min_compared": 2,
    "max_agreeing": 0,
    "measure": {"founded_year": "exact"},
}


def definition(**guard) -> dict:
    with open(ORG_TYPE, "rb") as f:
        d = tomllib.load(f)
    d["key_guard"] = {**copy.deepcopy(GUARD), **guard}
    return d


def guarded(**guard) -> EntityType:
    return EntityType.from_dict(definition(**guard))


def rec(rid, key, name, city=None, founded=None, source="crm", when="2026-01-01"):
    return {
        "record_id": rid,
        "source": source,
        "registry_id": key,
        "name": name,
        "city": city,
        "founded_year": founded,
        "status": "confirmed",
        "updated_at": when,
    }


REUSED = [
    rec("a1", "REG-100", "Alder Bakery", "Easton", "1998", "registry"),
    rec("a2", "REG-100", "Alder Bakery Ltd", "Easton", "1998", "crm", "2026-02-01"),
    rec("b1", "REG-100", "Quince Logistics", "Northam", "2019", "web", "2026-03-01"),
]


def load(et, records):
    e = Engine(et)
    e.add_records(records)
    return e


def test_reused_key_is_not_merged_and_a_person_is_asked():
    e = load(guarded(), REUSED)
    assert e.entity_of("a1") == e.entity_of("a2")
    assert e.entity_of("b1") != e.entity_of("a1")
    (group,) = [i for i in e.steward_queue() if i["kind"] == "candidate_group"]
    items = group["pairs"]  # both pairs link b1 to one entity: one item, two pairs
    assert {(i["a"], i["b"]) for i in items} == {("a1", "b1"), ("a2", "b1")}
    item = items[0]
    assert item["rule"] == "key-guard"
    assert "REG-100" in item["question"] and "reused" in item["question"]
    assert "'Alder Bakery' / 'Quince Logistics'" in item["question"]
    assert [x["field"] for x in item["evidence"]] == ["name", "city", "founded_year"]
    assert not any(x["agrees"] for x in item["evidence"])


def test_without_the_guard_the_key_merges_everything(org_type):
    e = load(org_type, REUSED)
    assert e.entity_of("b1") == e.entity_of("a1")


def test_renamed_and_moved_with_the_same_founding_year_still_merges():
    e = load(
        guarded(),
        [
            rec("a1", "REG-7", "Alder Bakery", "Easton", "1998"),
            rec("a2", "REG-7", "Hazel Foods", "Weston", "1998", when="2026-05-01"),
        ],
    )
    assert e.entity_of("a1") == e.entity_of("a2")
    assert not e.open_candidates()


def test_too_little_evidence_merges_on_the_key():
    # only the name is present on both: below min_compared, the key decides
    e = load(guarded(), [rec("a1", "REG-7", "Alder Bakery"), rec("a2", "REG-7", "Hazel Foods")])
    assert e.entity_of("a1") == e.entity_of("a2")


def together(et, records, a="a1", b="a2") -> bool:
    e = load(et, records)
    return e.entity_of(a) == e.entity_of(b)


def test_thresholds_come_from_the_definition():
    records = [
        rec("a1", "REG-7", "Alder Bakery", "Easton", "1998"),
        rec("a2", "REG-7", "Hazel Foods", "Easton", "2015"),  # only the city agrees
    ]
    assert together(guarded(), records)
    assert not together(guarded(max_agreeing=1), records)
    # "Alder Bakery" and "Alder Foods": word overlap 1/3, characters 0.5
    near = [
        rec("a1", "REG-7", "Alder Bakery", "Easton", "1998"),
        rec("a2", "REG-7", "Alder Foods", "Northam", "2015"),
    ]
    assert not together(guarded(), near)
    assert together(guarded(agree_at=0.3), near)
    assert together(guarded(chars_at=0.5), near)
    chars = {"name": "chars", "founded_year": "exact"}
    assert not together(guarded(agree_at=0.3, measure=chars), near)


def test_one_typo_is_not_a_disagreement():
    # words differ, but the characters are close: the default measure takes the better one
    e = load(
        guarded(measure={}),
        [
            rec("a1", "REG-7", "Alderly", "Easton", "1998"),
            rec("a2", "REG-7", "Aldelry", "Eastom", "1999"),
        ],
    )
    assert e.entity_of("a1") == e.entity_of("a2")


def test_a_group_of_fields_is_compared_as_one_text():
    d = definition(fields=[["name", "city"], "founded_year"])
    et = EntityType.from_dict(d)
    # name and city entered in each other's field: the words of the group agree
    e = load(
        et,
        [
            rec("a1", "REG-7", "Alder", "Easton", "1998"),
            rec("a2", "REG-7", "Easton", "Alder", "2015"),
        ],
    )
    assert e.entity_of("a1") == e.entity_of("a2")
    assert et.key_guard.labels == ("name+city", "founded_year")


def test_a_person_decides_the_guarded_pair():
    q = "These share a registry id but nothing else. Same organisation?"
    e = load(guarded(), REUSED[:1] + REUSED[2:])
    (item,) = e.open_candidates()
    e.resolve(item["candidate_id"], same=True, decided_by=Person("s1"), question=q)
    assert e.entity_of("a1") == e.entity_of("b1")

    e = load(guarded(), REUSED[:1] + REUSED[2:])
    (item,) = e.open_candidates()
    e.resolve(item["candidate_id"], same=False, decided_by=Person("s1"), question=q)
    assert e.entity_of("a1") != e.entity_of("b1")
    assert not e.open_candidates()


def test_a_person_saying_different_splits_records_other_links_had_joined():
    # a and b share a key but disagree (the guard asks); c agrees with a on the name and with b
    # on the city and the year, so its links join all three. The person's "different" must
    # split them, whatever links remain (review B2: this used to do nothing).
    recs = [
        rec("a", "K1", "Alder Bakery", "Easton", "1998"),
        rec("b", "K1", "Quince Logistics", "Northam", "2019", when="2026-02-01"),
        rec("c", "K1", "Alder Bakery", "Northam", "2019", when="2026-03-01"),
    ]
    e = load(guarded(), recs)
    assert e.entity_of("a") == e.entity_of("b") == e.entity_of("c")
    (item,) = [c for c in e.open_candidates() if (c["a"], c["b"]) == ("a", "b")]
    e.resolve(item["candidate_id"], same=False, decided_by=Person("s1"), question="Same?")
    assert e.entity_of("a") != e.entity_of("b")
    # c is linked to both sides: it joins neither, whatever the rule or record order, and
    # both of its links are questions
    assert len({e.entity_of(r) for r in "abc"}) == 3
    held = {(c["a"], c["b"], c["rule"]) for c in e.open_candidates()}
    assert held == {("a", "c", "cannot-link"), ("b", "c", "cannot-link")}


@pytest.mark.parametrize("seed", [None, "reverse", 1, 2])
def test_incremental_equals_batch_with_the_guard(tmp_path, seed):
    import csv

    et = guarded()
    records = REUSED + [
        rec("a3", None, "Alder Bakery Ltd", "Easton", None, "web", "2026-04-01"),
        rec("c1", "reg-100", "Quince Logistics", "Northam", "2019", "crm", "2026-05-01"),
    ]
    path = tmp_path / "r.csv"
    cols = et.input_columns()
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(records)
    batch = Engine(et)
    batch.load_batch(path)
    order = list(records)
    if seed == "reverse":
        order.reverse()
    elif seed is not None:
        random.Random(seed).shuffle(order)
    inc = Engine(et)
    for r in order:
        inc.add_record(r)
    assert inc.snapshot(canonical=True) == batch.snapshot(canonical=True)
    assert batch.entity_of("c1") == batch.entity_of("b1") != batch.entity_of("a1")


def test_guard_sql_transpiles_to_spark():
    log: list[str] = []
    e = Engine(guarded(), DuckDBBackend(log=log))
    e.add_records(REUSED)
    e.steward_queue()
    assert any("LEVENSHTEIN" in s for s in log)
    for statement in log:
        sqlglot.parse_one(transpile(statement, "spark"), read="spark")


@pytest.mark.parametrize(
    "guard",
    [
        {"rules": ["no-such-rule"]},
        {"fields": []},
        {"fields": ["registry_id"]},
        {"fields": ["name; DROP TABLE x"]},
        {"agree_at": 0},
        {"agree_at": 1.5},
        {"chars_at": 0},
        {"min_compared": 0},
        {"min_compared": 4},
        {"max_agreeing": 2},
        {"measure": {"name": "phonetic"}},
        {"measure": {"phone": "exact"}},
    ],
)
def test_rejects_bad_guards(guard):
    with pytest.raises(ConfigError):
        guarded(**guard)


def test_the_default_guards_the_rules_on_the_key_alone():
    d = definition()
    del d["key_guard"]["rules"]
    assert EntityType.from_dict(d).key_guard.rules == ("exact-key", "normalised-key")


def test_key_guard_is_a_reserved_rule_name():
    d = definition()
    d["candidate_rules"][0]["name"] = "key-guard"
    with pytest.raises(ConfigError):
        EntityType.from_dict(d)
