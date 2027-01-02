"""Golden satellites: the golden history of each stable entity id, with typed values, statuses,
rules, decisions and lineage, in two times (issue #34): valid_from and valid_to are the engine's
(processing time: when Concilium held the row), business_from and business_to the sources'
(business time: when it was true). The business history is in tests/test_business_time.py."""

import warnings
from datetime import datetime

import pytest
from test_several_types import member, member_type

from concilium import DuckDBBackend, Engine, Person


def T(day: int, hour: int = 0) -> datetime:
    return datetime(2026, 3, day, hour)


def typed_members(attributes=None, **over):
    attrs = {
        "name": {"survivorship": ["source_precedence", "most_recent"]},
        "phone": {"survivorship": ["most_recent"]},
        "joined_on": {"survivorship": ["source_precedence"], "datatype": "date"},
        **(attributes or {}),
    }
    return member_type(attributes=attrs, **over)


def current_rows(rows):
    """The rows that were an entity's current row (no business end), over processing time:
    how Concilium's view of the current value changed."""
    return [r for r in rows if r["business_to"] is None]


def rec(no, email, name, phone=None, joined=None, **kw):
    return {**member(no, email, name, phone, **kw), "joined_on": joined}


@pytest.fixture
def m():
    warnings.simplefilter("ignore")
    e = Engine(typed_members())
    e.add_records([rec("1", "ada@example.org", "Ada Birch", "555 0101", "2025-04-01"),
                   rec("3", "cy@example.org", "Cy Alder", "555 0103", "2025-05-02")],
                  now=T(1))  # fmt: skip
    return e


def test_the_layout_is_documented_and_typed(m):
    assert m.golden_tables == {"current": "member__golden_current"}
    assert m.db.columns("member__golden_current") == [
        "entity_id", "valid_from", "valid_to", "business_from", "business_to",
        "name", "name__status", "name__rule", "name__decision_id", "name__records",
        "phone", "phone__status", "phone__rule", "phone__decision_id", "phone__records",
        "joined_on", "joined_on__text", "joined_on__status", "joined_on__rule",
        "joined_on__decision_id", "joined_on__records",
    ]  # fmt: skip
    (row,) = m.golden("current", m.entity_of("1"))
    assert row["valid_from"] == T(1) and row["valid_to"] is None
    # business time: true at the sources since the record was observed, with no end
    assert row["business_from"] == datetime(2026, 1, 1) and row["business_to"] is None
    assert str(row["joined_on"]) == "2025-04-01" and row["joined_on__text"] == "2025-04-01"
    assert (row["name"], row["name__status"], row["name__rule"]) == ("Ada Birch", "settled",
                                                                    "agreement")  # fmt: skip
    assert row["name__records"] == ["1"] and row["name__decision_id"] is None
    assert len(m.golden("current")) == m.stats()["entities"]


def test_a_change_ends_the_row_and_starts_a_new_one(m):
    ada = m.entity_of("1")
    m.add_records([rec("2", "ADA@example.org", "Ada Birch", "555 0199", when="2026-02-01")],
                  now=T(2))  # fmt: skip
    rows = current_rows(m.golden("current", ada, history=True))
    assert [(r["valid_from"], r["valid_to"]) for r in rows] == [(T(1), T(2)), (T(2), None)]
    old, new = rows
    assert (old["phone"], new["phone"]) == ("555 0101", "555 0199")
    assert new["name__records"] == ["1", "2"]  # one more record behind the same name
    assert m.golden("current", ada, as_of=T(1, 12))[0]["phone"] == "555 0101"
    assert m.golden("current", ada, as_of=T(2))[0]["phone"] == "555 0199"
    # an entity the operation did not touch keeps its one row
    assert len(m.golden("current", m.entity_of("3"), history=True)) == 1


def test_nothing_changed_is_no_new_row(m):
    before = m.golden("current", history=True)
    m.reload(now=T(5))
    assert m.golden("current", history=True) == before
    m.add_records([rec("9", "eve@example.org", "Eve Cedar")], now=T(6))
    assert len(m.golden("current", history=True)) == len(before) + 1


def test_a_merge_ends_the_absorbed_entity_and_a_decision_shows(m):
    cy = m.entity_of("3")
    m.add_records([rec("5", "dot@example.org", "Cy Alder", joined="2025-06-01", system="events")],
                  now=T(2))  # fmt: skip
    dot = m.entity_of("5")
    cand = next(c for c in m.open_candidates() if "5" in (c["a"], c["b"]))
    m.resolve(cand["candidate_id"], same=True, decided_by=Person("p1"), question="Same?",
              now=T(3))  # fmt: skip
    assert m.current_id(dot) == cy
    (gone,) = m.golden("current", dot, history=True)
    assert (gone["valid_from"], gone["valid_to"]) == (T(2), T(3))
    (now,) = m.golden("current", dot)  # the old id finds the entity that absorbed it
    assert now["entity_id"] == cy and now["valid_from"] == T(3)
    assert str(now["joined_on"]) == "2025-05-02"  # members before events
    assert now["joined_on__records"] == ["3"]
    # a conflict on the phone? no: one record has none. The name: both say Cy Alder
    assert now["name__records"] == ["3", "5"]


def test_a_person_s_decision_is_pointed_to():
    warnings.simplefilter("ignore")
    e = Engine(typed_members(attributes={"phone": {"survivorship": ["source_precedence"]}},
                             sources={"precedence": []}))  # fmt: skip
    e.add_records([rec("1", "ada@example.org", "Ada", "555 0101"),
                   rec("2", "ada@example.org", "Ada", "555 0102")], now=T(1))  # fmt: skip
    (row,) = e.golden("current")
    assert row["phone"] is None and row["phone__status"] == "conflict"
    c = e.open_conflicts()[0]
    d = e.resolve(c["conflict_id"], value="555 0102", decided_by=Person("p1"),
                  question="Which phone?", now=T(2))  # fmt: skip
    (row,) = e.golden("current")
    assert (row["phone"], row["phone__status"], row["phone__decision_id"]) == ("555 0102",
                                                                              "decided", d)  # fmt: skip
    assert row["phone__records"] == ["2"] and row["valid_from"] == T(2)


def test_a_store_made_before_the_satellites_gets_them(tmp_path):
    warnings.simplefilter("ignore")
    path = tmp_path / "s.duckdb"
    e = Engine(typed_members(), DuckDBBackend(path))
    e.add_records([rec("1", "ada@example.org", "Ada Birch", joined="2025-04-01")], now=T(1))
    times = ("valid_from", "business_from")
    want = [{k: v for k, v in r.items() if k not in times} for r in e.golden("current")]
    e.db.con.execute("DROP TABLE member__golden_current")
    e.db.con.close()
    again = Engine(typed_members(), DuckDBBackend(path))
    got = again.golden("current")
    assert [{k: v for k, v in r.items() if k not in times} for r in got] == want
    assert got[0]["business_from"] is None  # not known until the entity is recomputed


def test_a_rebuilt_definition_keeps_the_history_it_can(tmp_path):
    warnings.simplefilter("ignore")
    path = tmp_path / "s.duckdb"
    e = Engine(typed_members(), DuckDBBackend(path))
    e.add_records([rec("1", "ada@example.org", "Ada Birch", "555 0101")], now=T(1))
    e.add_records([rec("2", "ada@example.org", "Ada Birch", "555 0102", when="2026-02-01")],
                  now=T(2))  # fmt: skip
    e.db.con.close()
    attrs = {"name": {"survivorship": ["most_recent"]},
             "phone": {"survivorship": ["most_recent"], "datatype": "integer"}}  # fmt: skip
    r = Engine(member_type(attributes=attrs), DuckDBBackend(path), definition_changed="rebuild")
    r.reload(now=T(3))
    rows = r.golden("current", history=True)
    # the kept text casts as the reload does, so the reload changes nothing: no new row
    assert [(x["valid_from"], x["valid_to"]) for x in current_rows(rows)] == [(T(1), T(2)),
                                                                             (T(2), None)]  # fmt: skip
    assert "joined_on" not in rows[0] and rows[0]["phone"] is None  # "555 0101" is no integer
    assert rows[0]["phone__text"] == "555 0101"  # and its text is kept
    assert rows[-1]["phone__text"] == "555 0102" and rows[-1]["phone"] is None


@pytest.mark.parametrize("name", ["valid_from", "valid_to", "Valid_From", "VALID_TO", "Entity_Id",
                                  "Record_ID", "business_from", "Business_To"])  # fmt: skip
def test_the_golden_columns_are_reserved_in_any_case(name):
    """Review 3 (p11): an attribute named valid_to was accepted, then every write failed."""
    from concilium.config import ConfigError

    with pytest.raises(ConfigError, match=f"attribute name '{name}' is reserved"):
        member_type(attributes={name: {"survivorship": ["most_recent"]}})


@pytest.mark.parametrize("suffix", ["__text", "__status", "__rule", "__decision_id", "__records"])
def test_the_golden_suffixes_are_refused_in_plain_words(suffix):
    from concilium.config import ConfigError

    with pytest.raises(ConfigError, match=f"<attribute>{suffix}"):
        member_type(attributes={f"name{suffix}": {"survivorship": ["most_recent"]}})


def test_a_rebuilt_datatype_casts_the_history_strictly(tmp_path):
    """Review 3 (p19): the history was rewritten with TRY_CAST, so 12.7 became 13, and a text
    that did not cast was lost."""
    warnings.simplefilter("ignore")
    path = tmp_path / "s.duckdb"
    e = Engine(member_type(), DuckDBBackend(path))
    e.add_records([member("1", "a@x.org", "Ann", "12.7")], now=T(1))
    e.add_records([member("2", "a@x.org", "Ann", "12", when="2026-02-01")], now=T(2))
    e.add_records([member("3", "a@x.org", "Ann", "555 0101", when="2026-02-02")], now=T(3))
    e.db.con.close()
    attrs = {"name": {"survivorship": ["most_recent"]},
             "phone": {"survivorship": ["most_recent"], "datatype": "integer"}}  # fmt: skip
    r = Engine(member_type(attributes=attrs), DuckDBBackend(path), definition_changed="rebuild")
    rows = current_rows(r.golden("current", history=True))
    assert [(x["phone"], x["phone__text"]) for x in rows] == [
        (None, "12.7"),  # not 13
        (12, "12"),
        (None, "555 0101"),  # not lost
    ]


def test_golden_time_never_goes_backwards():
    """Review 3 (p01): a caller's now in the past ended a row before it started; the same now
    twice made an empty row. The satellite takes such a time as 1 microsecond after its latest."""
    from datetime import timedelta, timezone

    warnings.simplefilter("ignore")
    e = Engine(typed_members())
    e.add_records([rec("1", "a@x.org", "Ann", "1")], now=T(5))
    e.add_records([rec("2", "a@x.org", "Ann", "2", when="2026-02-09")], now=T(1))  # backwards
    e.add_records([rec("3", "a@x.org", "Ann", "3", when="2026-02-10")], now=T(1))  # again
    rows = e.golden("current", history=True)
    assert all(r["valid_to"] is None or r["valid_to"] > r["valid_from"] for r in rows)
    rows = current_rows(rows)
    us = timedelta(microseconds=1)
    assert [(r["valid_from"], r["valid_to"], r["phone"]) for r in rows] == [
        (T(5), T(5) + us, "1"),
        (T(5) + us, T(5) + 2 * us, "2"),
        (T(5) + 2 * us, None, "3"),
    ]
    assert all(r["valid_to"] is None or r["valid_to"] > r["valid_from"] for r in rows)
    # a time with an offset is taken in UTC: 12:00+05:00 is 07:00
    e.add_records([rec("4", "a@x.org", "Ann", "4", when="2026-02-11")],
                  now=datetime(2026, 3, 6, 12, tzinfo=timezone(timedelta(hours=5))))  # fmt: skip
    assert e.golden("current")[0]["valid_from"] == datetime(2026, 3, 6, 7)


def test_a_store_made_before_the_satellites_opened_read_only_shows_them(tmp_path):
    """Review 3 (p25): read-only, the satellite was an empty working table, so a reader saw no
    rows rather than the entities' current rows."""
    warnings.simplefilter("ignore")
    path = tmp_path / "s.duckdb"
    e = Engine(typed_members(), DuckDBBackend(path))
    e.add_records([rec("1", "ada@example.org", "Ada Birch", joined="2025-04-01")], now=T(1))
    times = ("valid_from", "business_from")
    want = [{k: v for k, v in r.items() if k not in times} for r in e.golden("current")]
    e.db.con.execute("DROP TABLE member__golden_current")
    e.db.con.close()
    ro = Engine(typed_members(), DuckDBBackend(path, read_only=True))
    got = [{k: v for k, v in r.items() if k not in times} for r in ro.golden("current")]
    assert got == want
    ro.db.con.close()
    assert not DuckDBBackend(path).has_table("member__golden_current")  # nothing was written
