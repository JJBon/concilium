"""References between entity types: a loan names its member by record id, by business key or
by a stable entity id. ``<type>__references`` resolves each to the member's stable entity id
when read, so merges and splits of the members move the loans' references. Unresolved ones are
counted and listed by record id, never by value. Made-up library data."""

import warnings

import pytest
from test_several_types import MEMBERS, loan_type, member, member_type

from concilium import DuckDBBackend, Engine, Person
from concilium.config import ConfigError
from concilium.engine import ReferenceWarning
from concilium.ontology import MDM, validate

REFS = {
    "member_ref": {"type": "member"},  # by record id, the default
    "member_email": {"type": "member", "by": "key"},
    "member_entity": {"type": "member", "by": "entity_id"},
}


def loans_type(**over):
    return loan_type(references=REFS, **over)


def loan(lid, ref=None, email=None, entity=None):
    return {"loan_id": lid, "system": "loans", "loan_id_key": f"L{lid}", "item_code": "BK-1",
            "days": "7", "loaned_on": "2026-02-01", "member_ref": ref, "member_email": email,
            "member_entity": entity}  # fmt: skip


def refs(e):
    return {(r["record_id"], r["field"]): (r["entity_id"], r["resolved_by"], r["status"])
            for r in e.references()}  # fmt: skip


@pytest.fixture
def store():
    warnings.simplefilter("ignore")
    db = DuckDBBackend()
    m = Engine(member_type(), db)
    m.add_records(MEMBERS)
    return db, m


def test_each_way_of_referring_resolves_to_the_stable_id(store):
    db, m = store
    ln = Engine(loans_type(), db)
    ada, cy = m.entity_of("1"), m.entity_of("3")
    ln.add_records([
        loan("1", ref="1", email=" Ada@Example.org ", entity=ada),
        loan("2", ref="4", email="nobody@example.org", entity="ent-0000000000000000"),
        loan("3"),
    ])  # fmt: skip
    got = refs(ln)
    assert got[("1", "member_ref")] == (ada, "record_id", "resolved")
    assert got[("1", "member_email")] == (ada, "key", "resolved")  # in normal form
    assert got[("1", "member_entity")] == (ada, "entity_id", "resolved")
    assert got[("2", "member_ref")] == (cy, "record_id", "resolved")  # 4 joined 3 by name-phone
    assert got[("2", "member_email")] == (None, None, "not_found")
    assert not any(r == "3" for r, _ in got)  # no value, no reference
    assert ln.unresolved_references() == [
        {"record_id": "2", "field": "member_email", "referenced_type": "member",
         "status": "not_found"},
        {"record_id": "2", "field": "member_entity", "referenced_type": "member",
         "status": "not_found"},
    ]  # fmt: skip
    assert "nobody" not in repr(ln.unresolved_references())
    assert ln.stats()["unresolved_references"] == 2
    # the same rows, as a view in the store for other readers (dbt)
    view = db.query("SELECT * FROM loan__references ORDER BY record_id, field")
    assert view == ln.references()


def test_a_reference_waits_for_its_type_and_resolves_when_it_comes():
    warnings.simplefilter("ignore")
    db = DuckDBBackend()
    ln = Engine(loans_type(), db)
    ln.add_records([loan("1", ref="1", email="ada@example.org")])
    assert {s for _, _, s in refs(ln).values()} == {"type_missing"}
    m = Engine(member_type(), db)  # its tables appear: the loans' view is made again
    assert {s for _, _, s in refs(ln).values()} == {"not_found"}
    m.add_records(MEMBERS[:1])
    assert {s for _, _, s in refs(ln).values()} == {"resolved"}
    assert db.query("SELECT DISTINCT status FROM loan__references") == [{"status": "resolved"}]


def test_a_merge_and_a_split_of_the_members_move_the_references(store):
    db, m = store
    ln = Engine(loans_type(), db)
    cy, dot = m.entity_of("3"), m.entity_of("5")
    assert cy != dot  # "Cy Alder" twice, other emails: a possible duplicate
    ln.add_records([loan("1", ref="5", email="dot@example.org", entity=dot)])
    cand = next(c for c in m.open_candidates() if {c["a"], c["b"]} & {"5"})
    m.resolve(cand["candidate_id"], same=True, decided_by=Person("p1"), question="Same?")
    kept = m.entity_of("5")
    assert kept == cy and m.current_id(dot) == cy  # the older id is kept, 5's is an alias
    got = refs(ln)
    assert got[("1", "member_ref")] == (cy, "record_id", "resolved")
    assert got[("1", "member_email")] == (cy, "key", "resolved")
    assert got[("1", "member_entity")] == (cy, "alias", "resolved")
    # the person revises: 5 is not 3 after all; the loan's reference follows record 5
    d = next(x for x in m.decisions() if x["item_id"] == cand["candidate_id"])
    m.revise(d["decision_id"], same=False, decided_by=Person("p1"), question="Not the same?")
    assert m.entity_of("5") != m.entity_of("3")
    assert refs(ln)[("1", "member_ref")] == (m.entity_of("5"), "record_id", "resolved")


def test_a_key_held_apart_in_two_entities_is_ambiguous():
    """Two members share an email, but their names and phones disagree: the key guard keeps
    them apart for a person. A loan naming that email cannot say which one it means."""
    warnings.simplefilter("ignore")
    db = DuckDBBackend()
    m = Engine(member_type(key_guard={"fields": ["name", "phone"]}), db)
    m.add_records([member("6", "eve@example.org", "Eve Cedar", "555 0201"),
                   member("7", "eve@example.org", "Zed Oak", "555 0999")])  # fmt: skip
    assert m.entity_of("6") != m.entity_of("7")
    ln = Engine(loans_type(), db)
    ln.add_records([loan("1", ref="6", email="eve@example.org")])
    assert refs(ln)[("1", "member_email")] == (None, None, "ambiguous")
    assert refs(ln)[("1", "member_ref")][2] == "resolved"
    # the person says they are the same: the key now names one member
    cand = m.open_candidates()[0]
    m.resolve(cand["candidate_id"], same=True, decided_by=Person("p1"), question="Same?")
    assert refs(ln)[("1", "member_email")] == (m.entity_of("6"), "key", "resolved")


def test_a_key_normalised_another_way_is_incomparable_and_said_so(store):
    db, _ = store
    with pytest.warns(ReferenceWarning, match="member_email"):
        ln = Engine(loans_type(normalise={"replace": {"example": "ex"}}), db)
    ln.add_records([loan("1", ref="1", email="ada@example.org")])
    got = refs(ln)
    assert got[("1", "member_email")] == (None, None, "incomparable")
    assert got[("1", "member_ref")][2] == "resolved"


def test_a_reload_of_the_members_keeps_the_references(tmp_path):
    warnings.simplefilter("ignore")
    path = tmp_path / "library.duckdb"
    db = DuckDBBackend(path)
    m = Engine(member_type(), db)
    m.add_records(MEMBERS)
    ln = Engine(loans_type(), db)
    ln.add_records([loan("1", ref="2", email="ada@example.org")])
    before = refs(ln)
    m.reload()
    assert refs(ln) == before
    db.con.close()
    db = DuckDBBackend(path)
    changed = member_type(views=[{"name": "current"}, {"name": "extra"}])
    Engine(changed, db, definition_changed="rebuild").reload()
    assert refs(Engine(loans_type(), db)) == before


def test_the_export_names_the_referenced_entities(store):
    db, m = store
    ln = Engine(loans_type(), db)
    ln.add_records([loan("1", ref="1", email="x@example.org")])
    g = ln.to_rdf()
    conforms, report = validate(g)
    assert conforms, report
    both = g + m.to_rdf()
    conforms, report = validate(both)
    assert conforms, report
    target = next(both.objects(None, MDM.refersTo))
    assert str(target).endswith("member/entity/" + m.entity_of("1"))
    assert (target, MDM.resolvesTo, None) not in both
    assert any(both.subjects(MDM.resolvesTo, target))  # member record 1 resolves to it
    assert set(both.objects(None, MDM.resolution)) == {MDM.byRecordId, MDM.notFound}


@pytest.mark.parametrize(
    "bad",
    [
        {"member_ref": {"type": "Member Type"}},
        {"member_ref": {"type": "member", "by": "name"}},
        {"member_ref": {"by": "key"}},
        {"member_ref": {"type": "member", "via": "x"}},
        {"loaned_on": {"type": "member"}},  # observed_at is bookkeeping
    ],
)
def test_a_reference_is_declared_plainly(bad):
    with pytest.raises(ConfigError):
        loan_type(references=bad)
