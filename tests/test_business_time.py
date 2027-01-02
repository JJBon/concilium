"""Business time in the golden history (issue #34): each golden row is true at the sources from
business_from to business_to, next to when Concilium held it (valid_from, valid_to).

The rule: the row true at a business instant b is what survivorship (the same rules, the same
people's decisions) gives over what the sources had said by b, each record as its latest
version observed at or before b. So the rows change only at the sources' observed_at, under
most_recent and source_precedence alike; a person's decision holds at every instant where the
claims are ones the person saw; a record that arrives late changes the business history and
leaves what Concilium held before as it was. Made-up members; the tests stand in for the person
(Person("p1")), as the engine's own tests do."""

import warnings
from datetime import datetime

import pytest
from test_several_types import member, member_type

from concilium import DuckDBBackend, Engine, Person


def D(month: int, day: int = 1) -> datetime:
    return datetime(2026, month, day)


def T(day: int) -> datetime:  # processing time: when the engine ran
    return datetime(2026, 9, day)


def members(phone=("most_recent",), **over):
    return member_type(
        attributes={"name": {"survivorship": ["source_precedence", "most_recent"]},
                    "phone": {"survivorship": list(phone)}}, **over)  # fmt: skip


def held(e: Engine, entity: str) -> list[tuple]:
    """The business history Concilium holds now: (business_from, business_to, phone, status)."""
    rows = [r for r in e.golden("current", entity, history=True) if r["valid_to"] is None]
    rows.sort(key=lambda r: (r["business_from"] is not None, r["business_from"]))
    return [(r["business_from"], r["business_to"], r["phone"], r["phone__status"]) for r in rows]


@pytest.fixture(autouse=True)
def _quiet():
    warnings.simplefilter("ignore")


def test_most_recent_changes_at_the_later_record_s_observed_at():
    e = Engine(members())
    e.add_records([member("1", "ada@example.org", "Ada", "555 0101", when="2026-01-01"),
                   member("2", "ada@example.org", "Ada", "555 0102", when="2026-03-01")],
                  now=T(1))  # fmt: skip
    ada = e.entity_of("1")
    assert held(e, ada) == [(D(1), D(3), "555 0101", "settled"),
                            (D(3), None, "555 0102", "settled")]  # fmt: skip
    # the row true at a business date, and the current row, which has no business end
    assert e.golden("current", ada, business_at=D(2))[0]["phone"] == "555 0101"
    assert e.golden("current", ada, business_at=D(3))[0]["phone"] == "555 0102"
    assert e.golden("current", ada, business_at=datetime(2025, 12, 31)) == []  # nothing said yet
    (now,) = e.golden("current", ada)
    assert now["business_to"] is None and now["phone__records"] == ["2"]
    # both rows were first held at the same processing instant
    assert {r["valid_from"] for r in e.golden("current", ada, history=True)} == {T(1)}


def test_source_precedence_the_preferred_source_wins_from_when_it_spoke():
    """members is preferred over events. An events record says the phone first; the members
    record, later, wins from its own observed_at, not from the start."""
    e = Engine(members(phone=("source_precedence",)))
    e.add_records([member("1", "ada@example.org", "Ada", "555 0201", system="events",
                          when="2026-01-01"),
                   member("2", "ada@example.org", "Ada", "555 0202", when="2026-04-01")],
                  now=T(1))  # fmt: skip
    ada = e.entity_of("1")
    assert held(e, ada) == [(D(1), D(4), "555 0201", "settled"),
                            (D(4), None, "555 0202", "settled")]  # fmt: skip


def test_source_precedence_a_later_lesser_source_changes_only_the_rule():
    """The preferred source spoke first: its value is true from then on. The lesser source's
    later claim changes the value of no instant; the row still changes there, because the
    rule behind the value does (a period ends when anything in the row changes)."""
    e = Engine(members(phone=("source_precedence",)))
    e.add_records([member("1", "ada@example.org", "Ada", "555 0301", when="2026-01-01"),
                   member("2", "ada@example.org", "Ada", "555 0302", system="events",
                          when="2026-04-01")], now=T(1))  # fmt: skip
    rows = [r for r in e.golden("current", e.entity_of("1"), history=True)]
    assert [(r["business_from"], r["phone"], r["phone__rule"]) for r in rows] == [
        (D(1), "555 0301", "agreement"), (D(4), "555 0301", "source_precedence")]  # fmt: skip


def test_a_person_s_decision_holds_at_every_instant_the_claims_were_seen():
    """A conflict from D(3) on, decided by a person at T(2): the decision says what was true,
    so the business history shows it from D(3), when the conflict began, and known from T(2),
    when the person decided. Before D(3), one record: no conflict."""
    e = Engine(members(phone=("source_precedence",), sources={"precedence": []}))
    e.add_records([member("1", "ada@example.org", "Ada", "555 0401", when="2026-01-01"),
                   member("2", "ada@example.org", "Ada", "555 0402", when="2026-03-01")],
                  now=T(1))  # fmt: skip
    ada = e.entity_of("1")
    assert held(e, ada) == [(D(1), D(3), "555 0401", "settled"),
                            (D(3), None, None, "conflict")]  # fmt: skip
    (c,) = e.open_conflicts()
    d = e.resolve(c["conflict_id"], value="555 0401", decided_by=Person("p1"),
                  question="Which phone?", now=T(2))  # fmt: skip
    assert held(e, ada) == [(D(1), D(3), "555 0401", "settled"),
                            (D(3), None, "555 0401", "decided")]  # fmt: skip
    rows = e.golden("current", ada, history=True)
    decided = next(r for r in rows if r["phone__status"] == "decided")
    assert decided["phone__decision_id"] == d and decided["valid_from"] == T(2)
    # the first period did not change: held since T(1), untouched by the decision
    first = next(r for r in rows if r["business_to"] == D(3))
    assert (first["valid_from"], first["valid_to"]) == (T(1), None)
    # what Concilium held at T(1) is as it was: the conflict
    assert e.golden("current", ada, as_of=T(1))[0]["phone__status"] == "conflict"


def test_a_late_record_changes_the_business_history_not_what_was_held():
    """A back-dated record (observed before the others) arrives last: the business history
    gains the earlier period and the period it ends; the rows Concilium held before keep their
    processing times, and at any earlier processing instant the history reads as it did."""
    e = Engine(members())
    e.add_records([member("1", "ada@example.org", "Ada", "555 0501", when="2026-02-01"),
                   member("2", "ada@example.org", "Ada", "555 0502", when="2026-05-01")],
                  now=T(1))  # fmt: skip
    ada = e.entity_of("1")
    before = e.golden("current", ada, history=True)
    as_known = {b: e.golden("current", ada, as_of=T(1), business_at=b) for b in (D(1), D(3))}
    # (no name: so the name's records, in the current row too, stay as they were)
    e.add_records([member("3", "ada@example.org", None, "555 0503", when="2026-03-01")],
                  now=T(2))  # fmt: skip
    assert held(e, ada) == [(D(2), D(3), "555 0501", "settled"),
                            (D(3), D(5), "555 0503", "settled"),
                            (D(5), None, "555 0502", "settled")]  # fmt: skip
    after = e.golden("current", ada, history=True)
    # every row held before is still there, with the same processing start; only the one the
    # late record changed (0501 from D(2) to D(5)) ended, at T(2)
    for r in before:
        again = next(x for x in after if x["business_from"] == r["business_from"]
                     and x["valid_from"] == r["valid_from"])  # fmt: skip
        ended = r["business_to"] == D(5)
        assert {**again, "valid_to": None} == r and again["valid_to"] == (T(2) if ended else None)
    # the current row was not touched: the late record changed the past only
    assert e.golden("current", ada)[0]["valid_from"] == T(1)

    def known(rows):  # a row's end in processing time is set when it ends, the rest not
        return [{k: v for k, v in r.items() if k != "valid_to"} for r in rows]

    for b, rows in as_known.items():
        assert known(e.golden("current", ada, as_of=T(1), business_at=b)) == known(rows)
    assert e.golden("current", ada, business_at=D(4))[0]["phone"] == "555 0503"
    assert e.golden("current", ada, as_of=T(1), business_at=D(4))[0]["phone"] == "555 0501"


def test_a_late_version_of_a_record_changes_its_past():
    e = Engine(members(intake={"versions": True}))
    e.add_records([member("1", "ada@example.org", "Ada", "555 0601", when="2026-01-01")],
                  now=T(1))  # fmt: skip
    e.add_records([member("1", "ada@example.org", "Ada", "555 0603", when="2026-06-01")],
                  now=T(2))  # fmt: skip
    ada = e.entity_of("1")
    current = e.golden("current", ada)
    e.add_records([member("1", "ada@example.org", "Ada", "555 0602", when="2026-03-01")],
                  now=T(3))  # a version between the two, arriving last  # fmt: skip
    assert held(e, ada) == [(D(1), D(3), "555 0601", "settled"),
                            (D(3), D(6), "555 0602", "settled"),
                            (D(6), None, "555 0603", "settled")]  # fmt: skip
    assert e.golden("current", ada) == current


def test_batch_and_arrival_order_give_the_same_business_history():
    recs = [member("1", "ada@example.org", "Ada", "555 0701", when="2026-02-01"),
            member("2", "ada@example.org", "Ada", "555 0702", system="events", when="2026-01-01"),
            member("3", "ada@example.org", "Ada", "555 0703", when="2026-04-01"),
            member("4", "cy@example.org", "Cy", "555 0704", when="2026-03-01")]  # fmt: skip
    batch = Engine(members())
    batch.add_records(recs, now=T(1))
    late = Engine(members())
    for i, r in enumerate(reversed(recs)):
        late.add_records([r], now=T(2 + i))

    def timeline(e):
        return sorted(held(e, e.entity_of(r)) for r in ("1", "4"))

    assert timeline(late) == timeline(batch)
    assert batch.snapshot(canonical=True) == late.snapshot(canonical=True)


def test_the_business_history_is_whole_and_ends_in_the_current_row():
    """For every entity: the periods held now follow one another with no gap or overlap, the
    last has no end, and it is the current row the engine's values give."""
    e = Engine(members(phone=("source_precedence", "most_recent")))
    e.add_records([member(str(i), f"m{i % 4}@example.org", f"M{i % 4}", f"555 08{i:02d}",
                          system="events" if i % 3 else "members",
                          when=f"2026-{1 + i % 6:02d}-{1 + i % 27:02d}") for i in range(24)],
                  now=T(1))  # fmt: skip
    rows = [r for r in e.golden("current", history=True) if r["valid_to"] is None]
    by: dict[str, list] = {}
    for r in rows:
        by.setdefault(r["entity_id"], []).append(r)
    assert len(by) == e.stats()["entities"] == 4
    for eid, rs in by.items():
        rs.sort(key=lambda r: r["business_from"])
        assert all(
            a["business_to"] == b["business_from"] for a, b in zip(rs, rs[1:], strict=False)
        ), eid
        assert rs[-1]["business_to"] is None and all(r["business_to"] for r in rs[:-1])
        phone = next(x for x in e.view("current", eid) if x["attribute"] == "phone")
        assert rs[-1]["phone"] == phone["value"] and rs[-1] == e.golden("current", eid)[0]


def test_a_record_with_no_observed_at_counts_at_every_instant():
    e = Engine(members())
    e.add_records([member("1", "ada@example.org", "Ada", None, when=None),
                   member("2", "ada@example.org", "Ada", "555 0902", when="2026-02-01")],
                  now=T(1))  # fmt: skip
    rows = held(e, e.entity_of("1"))
    assert rows == [(D(2), None, "555 0902", "settled")]
    # an entity none of whose records has a time: one row, true from no known instant
    e.add_records([member("3", "cy@example.org", "Cy", "555 0903", when=None)], now=T(2))
    assert held(e, e.entity_of("3")) == [(None, None, "555 0903", "settled")]


def test_a_store_made_before_business_time_keeps_its_history(tmp_path):
    """A store whose golden satellite has no business times (made before issue #34) opens with
    no DefinitionChanged: its rows are kept, their business times empty; when an entity is
    next recomputed, its business history is held from then, and the rows before end."""
    path = tmp_path / "s.duckdb"
    e = Engine(members(), DuckDBBackend(path))
    e.add_records([member("1", "ada@example.org", "Ada", "555 1001", when="2026-01-01"),
                   member("2", "ada@example.org", "Ada", "555 1002", when="2026-03-01")],
                  now=T(1))  # fmt: skip
    for c in ("business_from", "business_to"):
        e.db.con.execute(f"ALTER TABLE member__golden_current DROP COLUMN {c}")
    e.db.con.execute("DELETE FROM member__golden_current WHERE phone = '555 1001'")
    e.db.con.close()
    again = Engine(members(), DuckDBBackend(path))
    (row,) = again.golden("current", history=True)
    assert row["phone"] == "555 1002" and row["business_from"] is None
    assert row["valid_from"] == T(1)
    again.reload(now=T(2))
    ada = again.entity_of("1")
    assert held(again, ada) == [(D(1), D(3), "555 1001", "settled"),
                                (D(3), None, "555 1002", "settled")]  # fmt: skip
    old = next(r for r in again.golden("current", ada, history=True) if r["valid_to"])
    assert (old["valid_from"], old["valid_to"], old["business_from"]) == (T(1), T(2), None)
    again.db.con.close()
