"""The maintainer's step 3 decisions 2 to 4 on match evidence.

2. After a Splink version change, adding records stays refused; the error names both versions
   and gives the command for a full reload (``concilium reload``), which works.
3. A Splink model's blocking is counted before predicting, with Splink's own block counts, and
   refused above ``[blocking] max_block_size`` (one block) or ``max_comparisons`` (in all), in
   batch and incremental runs.
4. Pairs below ``ask_at`` are kept only with ``keep_below_ask = true``, for explanations; they
   change nothing else.
"""

import dataclasses
from importlib.util import find_spec

import pytest
from test_pairs import PAIRS, ext
from test_probabilistic import RECORDS, definition, rec, together, write_model

from concilium import ConfigError, DuckDBBackend, Engine, EntityType
from concilium.cli import main
from concilium.engine import MatcherChanged
from concilium.matching import BlockingTooLarge

needs_splink = pytest.mark.skipif(find_spec("splink") is None, reason="needs concilium[splink]")


def splink_type(tmp_path, blocking=None, **extra) -> EntityType:
    path, digest = write_model(tmp_path)
    d = definition(path, digest, **extra)
    if blocking:
        d["blocking"] = blocking
    return EntityType.from_dict(d, base_dir=tmp_path)


TOML = """
[entity]
name = "organisation"

[fields]
record_id = "record_id"
source = "source"
observed_at = "updated_at"

[key]
fields = ["registry_id"]

[[match_rules]]
name = "same-key"
kind = "normalised"
fields = ["registry_id"]

[attributes.name]
survivorship = ["most_recent"]

[[views]]
name = "current"

[probabilistic]
name = "org-model"
model = "model.json"
model_sha256 = "{digest}"
"""


# ------------------------------------------------------------- 2: a Splink version change


@needs_splink
def test_a_splink_version_change_names_both_versions_and_the_reload_command(tmp_path, monkeypatch):
    from concilium import splink_adapter

    _, digest = write_model(tmp_path)
    toml = tmp_path / "entity.toml"
    toml.write_text(TOML.format(digest=digest), encoding="utf-8")
    db = tmp_path / "store.duckdb"
    et = EntityType.from_toml(toml)
    first = Engine(et, DuckDBBackend(db))
    first.add_records(RECORDS[:6])
    first.db.con.close()

    monkeypatch.setattr(splink_adapter.SplinkMatcher, "version", "9.0.0")
    later = Engine(EntityType.from_toml(toml), DuckDBBackend(db))
    with pytest.raises(MatcherChanged) as caught:
        later.add_records(RECORDS[6:])
    msg = str(caught.value)
    assert f"scored by Splink {splink_adapter.VERSION}" in msg
    assert "the installed Splink is 9.0.0" in msg
    assert f"concilium reload {toml} --db {db}" in msg
    assert later.stats()["records"] == 6  # refused: nothing added
    later.db.con.close()

    # the command in the message works, keeps the state, and lets records be added again
    assert main(["reload", str(toml), "--db", str(db)]) == 0
    again = Engine(EntityType.from_toml(toml), DuckDBBackend(db))
    versions = again.db.query(f"SELECT DISTINCT matcher_version FROM {again.t.evidence}")
    assert versions == [{"matcher_version": "9.0.0"}]
    again.add_records(RECORDS[6:])
    assert again.stats()["records"] == 8


@needs_splink
def test_reload_gives_the_state_a_batch_gives(tmp_path):
    et = splink_type(tmp_path)
    e = Engine(et)
    e.add_records(RECORDS)
    before = e.snapshot(canonical=True)
    e.reload()
    assert e.snapshot(canonical=True) == before


def test_reload_keeps_statuses_corrections_and_decisions():
    from conftest import ORG_RECORDS, ORG_TYPE

    from concilium import Person

    et = EntityType.from_toml(ORG_TYPE)
    e = Engine(et)
    e.load_batch(ORG_RECORDS)
    item = e.steward_queue()[0]
    e.resolve(
        item["item_id"],
        value=item["claims"][0]["value"],
        decided_by=Person("p1"),
        question="Which?",
    )
    before = e.snapshot(canonical=True)
    e.reload()
    assert e.snapshot(canonical=True) == before


def test_another_matchers_version_change_says_to_reload_with_its_pairs():
    e = Engine(ext())
    e.add_records(RECORDS[:4], pairs=PAIRS[:2])
    later = Engine(ext(matcher_version="2.2"), e.db)
    with pytest.raises(MatcherChanged, match="run load_batch again with the new matcher's pairs"):
        later.add_records(RECORDS[4:6], pairs=[PAIRS[2]])


def test_in_memory_the_message_says_to_reload_in_python():
    e = Engine(ext())
    assert e.reload_command() == "Engine.reload(), in Python (the database is in memory)"


# ------------------------------------------------------- 3: Splink's blocking is capped


@needs_splink
def test_a_block_above_max_block_size_is_refused_in_batch(tmp_path):
    third = rec("a3", "Alder Bakery Ltd", "EA1 1AA", "Westham")  # a third record in EA1 1AA
    et = splink_type(tmp_path, {"max_block_size": 2})
    e = Engine(et)
    with pytest.raises(BlockingTooLarge) as caught:
        e.add_records([*RECORDS, third])
    msg = str(caught.value)
    assert 'l."postcode" = r."postcode"' in msg and "3 records in one block" in msg
    assert "max_block_size = 2" in msg and "nothing was scored or stored" in msg
    assert e.stats()["records"] == 0
    e.add_records(RECORDS)  # every block has two records: allowed
    assert e._matcher().last_check["rules"][0] == {
        "blocking_rule": 'l."postcode" = r."postcode"',
        "largest_block": 2,
        "comparisons": 4,
    }


@needs_splink
def test_a_block_that_grows_too_big_is_refused_incrementally(tmp_path):
    et = splink_type(tmp_path, {"max_block_size": 2})
    e = Engine(et)
    e.add_records(RECORDS)
    third = rec("a3", "Alder Bakery Ltd", "EA1 1AA", "Westham")
    with pytest.raises(BlockingTooLarge, match="3 records in one block"):
        e.add_record(third)
    assert e.stats()["records"] == 8
    e.add_record(rec("x1", "Fir Garage", "FI5 5FF", "Fairport"))  # a block of its own: fine
    assert e.stats()["records"] == 9


@needs_splink
def test_more_comparisons_than_max_comparisons_are_refused(tmp_path):
    # postcode: four blocks of two (4 comparisons); city: Easton and Dunmore (2)
    e = Engine(splink_type(tmp_path, {"max_comparisons": 5}))
    with pytest.raises(BlockingTooLarge, match="up to 6 comparisons") as caught:
        e.add_records(RECORDS)
    assert "max_comparisons = 5" in str(caught.value) and "per rule: 4, 2" in str(caught.value)
    assert e.stats()["records"] == 0
    e = Engine(splink_type(tmp_path, {"max_comparisons": 6}))
    e.add_records(RECORDS)
    assert e._matcher().last_check["comparisons"] == 6


@needs_splink
def test_incremental_counts_only_what_the_added_records_are_compared_with(tmp_path):
    db = DuckDBBackend()
    Engine(splink_type(tmp_path, {"max_comparisons": 4}), db).add_records(RECORDS[:6])
    small = Engine(splink_type(tmp_path, {"max_comparisons": 1}), db)
    # d1 and d2 share a postcode and a city with each other only: 2 comparisons
    with pytest.raises(BlockingTooLarge, match="up to 2 comparisons"):
        small.add_records(RECORDS[6:])
    e = Engine(splink_type(tmp_path, {"max_comparisons": 2}), db)
    e.add_records(RECORDS[6:])
    assert e._matcher().last_check["comparisons"] == 2
    # a record in an existing block: compared with the two records there, block of three
    e.add_record(rec("a3", "Alder Bakery Ltd", "EA1 1AA", "Westham"))
    check = e._matcher().last_check["rules"][0]
    assert (check["largest_block"], check["comparisons"]) == (3, 2)
    # one record that shares no block: nothing to compare (the added records among themselves
    # are counted only when there are several)
    e.add_record(rec("z9", "Zephyr Works", "ZZ9 9ZZ", "Nowhere"))
    assert e._matcher().last_check["comparisons"] == 0


@needs_splink
def test_the_count_is_never_below_splinks_own_exact_count(tmp_path):
    from splink.blocking_analysis import count_comparisons_from_blocking_rules

    e = Engine(splink_type(tmp_path))
    e.add_records(RECORDS)
    m = e._matcher()
    m._sync(e)
    bound = m.scorer.check_blocking("mdm_records", max_block_size=200, max_comparisons=10**9)
    exact = count_comparisons_from_blocking_rules(
        m.scorer.db.register("mdm_records"),
        blocking_rules=m.scorer.settings["blocking_rules_to_generate_predictions"],
        link_type="dedupe_only",
        unique_id_column_name="record_id",
        record_sample_proportion=1.0,
    )
    # a1-a2 and d1-d2 share both a postcode and a city: Splink scores them once
    assert exact[-1]["cumulative_comparison_count"] == 4
    assert bound["comparisons"] == 6


@pytest.mark.parametrize(
    "blocking, message",
    [
        ({"max_comparisons": 0}, "max_comparisons is a whole number"),
        ({"max_comparisons": True}, "max_comparisons is a whole number"),
        ({"colour": 1}, "max_block_size and max_comparisons"),
    ],
)
def test_bad_blocking_settings_are_refused(blocking, message):
    d = definition()
    d["blocking"] = blocking
    with pytest.raises(ConfigError, match=message):
        EntityType.from_dict(d)


def test_the_defaults():
    et = EntityType.from_dict(definition())
    assert (et.max_block_size, et.max_comparisons) == (200, 10_000_000)


# ------------------------------------------------------- 4: pairs below ask_at, optional


def stored(e):
    return {(r["a"], r["b"]) for r in e.db.query(f"SELECT a, b FROM {e.t.evidence}")}


def test_pairs_below_ask_at_are_not_kept_by_default():
    e = Engine(ext())
    e.add_records(RECORDS, pairs=PAIRS)
    assert ("d1", "d2") not in stored(e)
    assert e.match_evidence("d1", "d2") is None


def test_keep_below_ask_keeps_them_for_explanations_and_changes_nothing_else():
    off = Engine(ext())
    off.add_records(RECORDS, pairs=PAIRS)
    on = Engine(ext(keep_below_ask=True))
    on.add_records(RECORDS, pairs=PAIRS)
    assert ("d1", "d2") in stored(on)
    assert on.snapshot(canonical=True) == off.snapshot(canonical=True)
    assert on.steward_queue() == off.steward_queue()
    ev = on.match_evidence("d2", "d1")
    assert (ev["probability"], ev["outcome"], ev["ask_at"]) == (0.453, "nothing", 0.5)
    assert on.match_evidence("a1", "a2")["outcome"] == "merge"
    assert on.match_evidence("b1", "b2")["outcome"] == "ask"
    assert not together(on, "d1", "d2")


def test_keep_below_ask_incremental_equals_batch():
    batch = Engine(ext(keep_below_ask=True))
    batch.add_records(RECORDS, pairs=PAIRS)
    inc = Engine(ext(keep_below_ask=True))
    inc.add_records(RECORDS[:4], pairs=PAIRS[:2])
    inc.add_records(RECORDS[4:6], pairs=[PAIRS[2]])
    inc.add_records(RECORDS[6:], pairs=[PAIRS[3]])
    assert inc.snapshot(canonical=True) == batch.snapshot(canonical=True)
    assert stored(inc) == stored(batch)


def test_keep_below_ask_must_be_a_boolean():
    with pytest.raises(ConfigError, match="keep_below_ask is true or false"):
        ext(keep_below_ask="yes")


@needs_splink
def test_keep_below_ask_with_a_splink_model(tmp_path):
    off = Engine(splink_type(tmp_path))
    off.add_records(RECORDS)
    on = Engine(splink_type(tmp_path, keep_below_ask=True))
    on.add_records(RECORDS)
    assert ("d1", "d2") in stored(on) and ("d1", "d2") not in stored(off)
    assert on.snapshot(canonical=True) == off.snapshot(canonical=True)
    assert round(on.match_evidence("d1", "d2")["probability"], 3) == 0.453


def test_the_definition_path_is_kept_from_toml():
    from conftest import ORG_TYPE

    et = EntityType.from_toml(ORG_TYPE)
    assert et.definition_path == str(ORG_TYPE)
    assert dataclasses.replace(et, definition_path=None) == et  # not part of equality
