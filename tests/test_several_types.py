"""Several entity types in one store: each has its own Engine over the same database file and
the same writer lock, with its own stable ids, decisions, queue and definition fingerprint.
Made-up library data: members and loans."""

import re
import warnings

import pytest

from concilium import DefinitionChanged, DuckDBBackend, Engine, EntityType, Person


def member_type(**over) -> EntityType:
    d = {
        "entity": {"name": "member"},
        "fields": {"record_id": "member_no", "source": "system", "observed_at": "updated_at"},
        "key": {"fields": ["email"]},
        "match_rules": [
            {"name": "exact-email", "kind": "normalised", "fields": ["email"]},
            {"name": "name-phone", "kind": "normalised", "fields": ["name", "phone"],
             "when_key_missing": True},
        ],
        "candidate_rules": [{"name": "same-name", "kind": "normalised", "fields": ["name"]}],
        "sources": {"precedence": ["members", "events"]},
        "attributes": {
            "name": {"survivorship": ["source_precedence", "most_recent"]},
            "phone": {"survivorship": ["most_recent"]},
        },
        "views": [{"name": "current"}],
    }  # fmt: skip
    d.update(over)
    return EntityType.from_dict(d)


def loan_type(**over) -> EntityType:
    d = {
        "entity": {"name": "loan"},
        "fields": {"record_id": "loan_id", "source": "system", "observed_at": "loaned_on"},
        "key": {"fields": ["loan_id_key"]},
        "match_rules": [{"name": "exact-key", "kind": "exact", "fields": ["loan_id_key"]}],
        "attributes": {
            "item_code": {"survivorship": ["most_recent"]},
            "days": {"survivorship": ["source_precedence"]},
        },
        "views": [{"name": "current"}],
    }  # fmt: skip
    d.update(over)
    return EntityType.from_dict(d)


def member(no, email, name, phone=None, system="members", when="2026-01-01"):
    return {"member_no": no, "system": system, "email": email, "name": name, "phone": phone,
            "updated_at": when}  # fmt: skip


def loan(lid, key, item, days, when="2026-02-01", system="loans"):
    return {"loan_id": lid, "system": system, "loan_id_key": key, "item_code": item,
            "days": days, "loaned_on": when}  # fmt: skip


MEMBERS = [
    member("1", "ada@example.org", "Ada Birch", "555 0101"),
    member("2", "ADA@example.org", "Ada Birch", "555 0102", system="events", when="2026-01-05"),
    member("3", "cy@example.org", "Cy Alder", "555 0103"),
    member("4", None, "Cy Alder", "555 0103", system="events"),
    member("5", "dot@example.org", "Cy Alder", "555 0109", when="2026-01-07"),
]
# the same record ids as the members: each type keeps its own
LOANS = [
    loan("1", "L1", "BK-1", "14"),
    loan("2", "L1", "BK-1", "21", system="desk", when="2026-02-03"),
    loan("3", "L3", "BK-7", "7"),
]


def run(engines: dict[str, Engine]) -> None:
    """The same operations, interleaved: adds of both types, then a decision on each."""
    m, ln = engines.get("member"), engines.get("loan")
    if m:
        m.add_records(MEMBERS[:2])
    if ln:
        ln.add_records(LOANS[:1])
    if m:
        m.add_records(MEMBERS[2:])
    if ln:
        ln.add_records(LOANS[1:])
    if m:
        cand = m.open_candidates()[0]
        m.resolve(cand["candidate_id"], same=False, decided_by=Person("p1"), question="Same?")
    if ln:
        c = ln.open_conflicts()[0]
        ln.resolve(c["conflict_id"], value="21", decided_by=Person("p1"), question="Which?")


def state(e: Engine) -> dict:
    """The snapshot with table names and decision ids made comparable across stores."""
    snap = e.snapshot()
    order = {d["decision_id"]: f"decision {i}" for i, d in enumerate(e.decisions())}
    out = {}
    for table, rows in snap.items():
        out[table.split("__", 1)[1]] = [tuple(order.get(x, x) for x in r) for r in rows]
    out["entity ids"] = e.db.query(
        f"SELECT entity_id, seq, first_record, origin, parent FROM {e.t.entity_ids} ORDER BY seq"
    )
    out["queue"] = [(i["kind"], i["item_id"]) for i in e.steward_queue()]
    return out


def test_two_types_in_one_file_behave_as_each_in_its_own(tmp_path):
    warnings.simplefilter("ignore")
    db = DuckDBBackend(tmp_path / "library.duckdb")
    shared = {"member": Engine(member_type(), db), "loan": Engine(loan_type(), db)}
    run(shared)
    alone_m = Engine(member_type(), DuckDBBackend(tmp_path / "members.duckdb"))
    alone_l = Engine(loan_type(), DuckDBBackend(tmp_path / "loans.duckdb"))
    run({"member": alone_m})
    run({"loan": alone_l})
    assert state(shared["member"]) == state(alone_m)
    assert state(shared["loan"]) == state(alone_l)
    # the same record id in both types: two records, one in each type's entities
    assert shared["member"].entity_of("1") == alone_m.entity_of("1")
    assert shared["loan"].entity_of("1") == alone_l.entity_of("1")
    assert len(shared["member"].decisions()) == len(shared["loan"].decisions()) == 1
    tables = {r["table_name"] for r in db.query("SELECT table_name FROM information_schema.tables")}
    for t in ("records", "entities", "decisions", "entity_ids", "definition", "values"):
        assert {f"member__{t}", f"loan__{t}"} <= tables
    assert not [t for t in tables if not re.match(r"^(member|loan)__", t)]


def test_a_reload_of_one_type_leaves_the_other_alone(tmp_path):
    warnings.simplefilter("ignore")
    path = tmp_path / "library.duckdb"
    db = DuckDBBackend(path)
    m, ln = Engine(member_type(), db), Engine(loan_type(), db)
    run({"member": m, "loan": ln})
    before = state(ln)
    m.reload()
    assert state(ln) == before
    db.con.close()
    # a changed member definition is refused, or rebuilt, without touching the loans
    changed = member_type(views=[{"name": "current"}, {"name": "extra"}])
    db = DuckDBBackend(path)
    with pytest.raises(DefinitionChanged, match="member"):
        Engine(changed, db)
    ln2 = Engine(loan_type(), db)  # opens: its own definition did not change
    assert state(ln2) == before
    m2 = Engine(changed, db, definition_changed="rebuild")
    m2.reload()
    assert state(Engine(loan_type(), db)) == before
    assert {r["view"] for r in m2.db.query(f"SELECT DISTINCT view FROM {m2.t.values}")} == {
        "current",
        "extra",
    }


def test_two_backends_on_one_file_take_turns(tmp_path):
    """Two engines of different types, each with its own backend (connection) on one file, in
    one process: they share the file's writer lock, and each sees the other's commits."""
    warnings.simplefilter("ignore")
    path = tmp_path / "library.duckdb"
    m = Engine(member_type(), DuckDBBackend(path))
    ln = Engine(loan_type(), DuckDBBackend(path))
    assert m.db._key == ln.db._key  # one lock for the file
    run({"member": m, "loan": ln})
    other = DuckDBBackend(path)
    assert Engine(member_type(), other).stats() == m.stats()
    assert Engine(loan_type(), other).stats() == ln.stats()


def test_an_operation_that_fails_in_one_type_rolls_back_only_that_operation(tmp_path):
    warnings.simplefilter("ignore")
    db = DuckDBBackend(tmp_path / "library.duckdb")
    m, ln = Engine(member_type(), db), Engine(loan_type(), db)
    run({"member": m, "loan": ln})
    before_m, before_l = state(m), state(ln)
    with pytest.raises(ValueError, match="exists"):
        ln.add_records([loan("9", "L9", "BK-9", "3"), LOANS[0]])  # "1" is stored
    assert state(ln) == before_l and state(m) == before_m
    assert not db.query("SELECT table_name FROM information_schema.tables WHERE table_name "
                        "LIKE 'tmp_%'")  # fmt: skip


def test_a_type_name_that_differs_only_in_case_is_refused(tmp_path):
    """Review 3 (p26): 'Member' on a store holding 'member' did not see its tables and replaced
    them with empty ones (DuckDB's names ignore case)."""
    from concilium.config import ConfigError

    warnings.simplefilter("ignore")
    db = DuckDBBackend(tmp_path / "s.duckdb")
    a = Engine(member_type(), db)
    a.add_records(MEMBERS)
    before = a.snapshot()
    for name, make in (("Member", member_type), ("MEMBER", loan_type)):
        with pytest.raises(ConfigError, match=f"entity name '{name}'.*'member'.*only in case"):
            Engine(make(entity={"name": name}), db)
    assert a.snapshot() == before
    assert db.has_table("MEMBER__records") and db.columns("Member__Entities") == [
        "record_id",
        "entity_id",
    ]
    Engine(member_type(), db)  # the same name opens as before


def test_view_and_attribute_names_that_differ_only_in_case_are_refused():
    from concilium.config import ConfigError

    with pytest.raises(ConfigError, match="'current' and 'Current' differ only in case"):
        member_type(views=[{"name": "current"}, {"name": "Current", "only_confirmed": True}])
    with pytest.raises(ConfigError, match="'phone' and 'Phone' differ only in case"):
        member_type(attributes={"phone": {}, "Phone": {}})
