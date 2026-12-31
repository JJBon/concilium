"""A correction attaches to the entity of the record it corrects (review B6, probe 5).

``corrects`` names the record a record corrects. The correction is linked to that record (rule
``corrects``) whether or not it repeats the key or any identifying field: a delta that sends
only the corrected phone still corrects it. When both carry a key and the keys differ, the
link is ambiguous and a person is asked (rule ``correction``). A correction of a record that is
not loaded links to nothing until that record arrives, is listed and warned about.
"""

import csv
import itertools
import warnings

import pytest
from conftest import ORG_RECORDS, ORG_TYPE
from test_key_guard import GUARD, definition

from concilium import Engine, EntityType, Person
from concilium.engine import DanglingCorrectionWarning


def current(e: Engine, record_id: str) -> dict:
    return {v["attribute"]: v["value"] for v in e.view("current", e.entity_of(record_id))}


def loaded() -> Engine:
    e = Engine(EntityType.from_toml(ORG_TYPE))
    e.load_batch(ORG_RECORDS)
    return e


DELTA = {"record_id": "r20", "source": "registry", "corrects": "r09", "phone": "0100 999999",
         "status": "confirmed", "updated_at": "2026-01-01"}  # fmt: skip


def test_probe5_a_delta_correction_attaches_to_the_record_it_corrects():
    e = loaded()
    target = e.entity_of("r09")
    assert current(e, "r09")["phone"] == "0100 000005"
    e.add_record(DELTA)
    assert e.entity_of("r20") == e.entity_of("r09") == target
    assert current(e, "r09")["phone"] == "0100 999999"
    (link,) = [p for p in e.snapshot()[e.t.pairs] if "r20" in p[:2]]
    assert link[2] == "corrects"
    assert not e.dangling_corrections()


def test_a_correction_of_a_record_not_loaded_is_listed_and_warned_about():
    e = loaded()
    with pytest.warns(DanglingCorrectionWarning, match="r21 corrects 'nope'"):
        e.add_record({**DELTA, "record_id": "r21", "corrects": "nope", "registry_id": "REG-004"})
    assert [d["record_id"] for d in e.dangling_corrections()] == ["r21"]
    assert e.entity_of("r21") == e.entity_of("r09")  # its key still matches


def test_a_correction_that_arrives_first_attaches_when_its_record_arrives(tmp_path):
    typ = EntityType.from_toml(ORG_TYPE)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DanglingCorrectionWarning)
        e = Engine(typ)
        e.add_record(DELTA)
        assert e.dangling_corrections()
        for r in rows():
            e.add_record(r)
    batch = Engine(typ)
    batch.load_batch(write(tmp_path / "all.csv", typ, [DELTA, *rows()]))
    assert not e.dangling_corrections()
    assert e.entity_of("r20") == e.entity_of("r09")
    assert e.snapshot(canonical=True) == batch.snapshot(canonical=True)


def test_a_correction_carrying_another_key_is_asked_about():
    e = loaded()
    e.add_record({**DELTA, "registry_id": "REG-002"})  # names r09 (REG-004), carries REG-002
    # it merges with neither: its link to r09 and its key links to REG-002 are questions
    assert len({e.entity_of(r) for r in ("r20", "r09", "r05")}) == 3
    items = {(c["a"], c["b"]): c for c in e.open_candidates() if c["rule"] == "correction"}
    assert set(items) == {("r09", "r20"), ("r05", "r20"), ("r06", "r20")}
    q = e._explain(items[("r09", "r20")])["question"]
    assert "says it corrects record r09" in q and "'REG-002', not 'REG-004'" in q
    e.resolve(
        items[("r09", "r20")]["candidate_id"], same=True, decided_by=Person("sam"), question=q
    )
    assert e.entity_of("r20") == e.entity_of("r09") != e.entity_of("r05")
    q2 = e._explain(items[("r05", "r20")])["question"]
    assert "Record r05 (registry, registry_id 'REG-002') matches it" in q2
    for pair in (("r05", "r20"), ("r06", "r20")):
        e.resolve(items[pair]["candidate_id"], same=False, decided_by=Person("sam"), question=q2)
    assert e.entity_of("r20") == e.entity_of("r09") != e.entity_of("r05")
    assert not [c for c in e.open_candidates() if c["rule"] == "correction"]


def test_a_keyless_correction_that_a_rule_links_to_another_key_attaches_to_its_record():
    e = loaded()
    # names r09 (REG-004, Dogwood Tools) but has Birch & Sons' name and postcode (REG-002)
    e.add_record({**DELTA, "name": "Birch & Sons", "postcode": "WE2 2BB"})
    assert e.entity_of("r20") == e.entity_of("r09") != e.entity_of("r05")
    bridges = [c for c in e.open_candidates() if c["rule"] == "keyless-bridge"]
    assert {(c["a"], c["b"]) for c in bridges} >= {("r05", "r20")}


def test_a_correction_needs_no_guard_question():
    d = definition()
    e = Engine(EntityType.from_dict(d))
    e.load_batch(ORG_RECORDS)
    # the same key, every other identifying field corrected: the key guard would hold a rule
    # link like this one, but the record says what it corrects
    e.add_record({**DELTA, "registry_id": "REG-004", "name": "Dogwood Tool Hire",
                  "city": "Weston", "founded_year": "1988"})  # fmt: skip
    assert GUARD["fields"] == ["name", "city", "founded_year"]
    assert e.entity_of("r20") == e.entity_of("r09")
    assert not [c for c in e.open_candidates() if "r20" in (c["a"], c["b"])]


def rows() -> list[dict]:
    with open(ORG_RECORDS, newline="", encoding="utf-8") as f:
        return [{k: (v or None) for k, v in r.items()} for r in csv.DictReader(f)]


def write(path, typ, records):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=typ.input_columns(), extrasaction="ignore")
        w.writeheader()
        w.writerows(records)
    return path


EXTRA = [
    DELTA,
    {**DELTA, "record_id": "r21", "corrects": "r05", "registry_id": "REG-003", "phone": "0"},
    {**DELTA, "record_id": "r22", "corrects": "r20", "phone": "0100 777777",
     "updated_at": "2026-04-01"},  # a correction of a correction
]  # fmt: skip


@pytest.mark.parametrize("order", list(itertools.permutations(range(3))))
def test_incremental_equals_batch_with_corrections_in_any_order(tmp_path, order):
    typ = EntityType.from_toml(ORG_TYPE)
    batch = Engine(typ)
    batch.load_batch(write(tmp_path / "all.csv", typ, [*rows(), *EXTRA]))
    inc = Engine(typ)
    inc.load_batch(ORG_RECORDS)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DanglingCorrectionWarning)
        for i in order:
            inc.add_record(EXTRA[i])
    assert inc.snapshot(canonical=True) == batch.snapshot(canonical=True)
    assert inc.entity_of("r22") == inc.entity_of("r09")
    assert {c["rule"] for c in inc.open_candidates()} >= {"correction"}
