"""The lineage export uses the core ontology and passes the core shapes."""

from rdflib import Literal, URIRef

from concilium import Model, Person
from concilium.ontology import MDM, query_text, validate


def test_export_conforms(engine):
    conforms, report = validate(engine.to_rdf())
    assert conforms, report


def test_export_conforms_after_decisions(engine):
    c = next(x for x in engine.open_conflicts() if x["view"] == "current")
    proposal_value = engine.claims(c["conflict_id"])[0]["value"]
    pid = engine.propose(
        c["conflict_id"],
        value=proposal_value,
        proposed_by=Model("model-a"),
        reason="The registry is authoritative.",
    )
    engine.resolve(
        c["conflict_id"],
        value=proposal_value,
        decided_by=Person("steward-1"),
        question="Which founding year is right?",
        accepts=pid,
    )
    cand = engine.open_candidates()[0]
    engine.resolve(
        cand["candidate_id"],
        same=False,
        decided_by=Person("steward-1"),
        question="Are these the same organisation?",
    )
    g = engine.to_rdf()
    conforms, report = validate(g)
    assert conforms, report
    # CQ13: nothing was resolved by anything but a person
    assert list(g.query(query_text("CQ13"))) == []
    # CQ07: the proposal is there, accepted by the person's decision
    rows = list(g.query(query_text("CQ07")))
    assert len(rows) == 1 and rows[0].acceptedBy is not None


def test_cq06_on_export_matches_the_queue(engine):
    g = engine.to_rdf()
    exported = {str(r.conflict).rsplit("/", 1)[1] for r in g.query(query_text("CQ06"))}
    assert exported == {c["conflict_id"] for c in engine.open_conflicts()}


def test_cq01_on_export(engine):
    g = engine.to_rdf()
    entity = URIRef("urn:concilium:organisation/entity/" + engine.entity_of("r01"))
    rows = {
        (str(r.a)[-3:], str(r.b)[-3:], str(r.how))
        for r in g.query(query_text("CQ01"), initBindings={"entity": entity})
    }
    assert ("r02", "r03", "name-postcode") in rows
    assert ("r01", "r04", "exact-key") in rows


def test_cq02_on_export(engine):
    g = engine.to_rdf()
    entity = URIRef("urn:concilium:organisation/entity/" + engine.entity_of("r01"))
    rows = {
        (str(r.source), str(r.value))
        for r in g.query(
            query_text("CQ02"),
            initBindings={"entity": entity, "attribute": Literal("founded_year")},
        )
    }
    assert rows == {("registry", "1998"), ("crm", "1999")}


def test_tampered_export_is_rejected(engine):
    g = engine.to_rdf()
    v = next(g.subjects(MDM.attribute, Literal("name")))
    g.remove((v, URIRef("http://www.w3.org/ns/prov#wasDerivedFrom"), None))
    conforms, _ = validate(g)
    assert not conforms
