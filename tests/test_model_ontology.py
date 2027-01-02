"""The model module parses, and every mdl: term traces to a modelling competency question."""

import re

from rdflib import OWL, RDF, RDFS, URIRef

from concilium.ontology import (
    MDL,
    MDM,
    model_shapes_graph,
    model_vocabulary_graph,
    ontology_dir,
)

TERM_TYPES = (OWL.Class, OWL.ObjectProperty, OWL.DatatypeProperty)


def model_questions() -> set[str]:
    text = (ontology_dir() / "competency-questions.md").read_text(encoding="utf-8")
    return set(re.findall(r"^\| (MQ\d\d) \|", text, flags=re.M))


def terms():
    g = model_vocabulary_graph()
    for t in TERM_TYPES:
        for s in g.subjects(RDF.type, t):
            if isinstance(s, URIRef) and str(s).startswith(str(MDL)):
                yield g, s


def test_module_and_shapes_parse():
    assert len(model_vocabulary_graph()) > 200
    assert len(model_shapes_graph()) > 100


def test_every_term_has_a_label_a_definition_and_a_question():
    qs = model_questions()
    assert {f"MQ{i:02d}" for i in range(1, 15)} <= qs
    found = list(terms())
    assert len(found) >= 40
    for g, t in found:
        assert g.value(t, RDFS.label), t
        assert g.value(t, RDFS.comment), t
        answers = {str(o) for o in g.objects(t, MDM.answers)}
        assert answers and answers <= qs, (t, answers)


def test_the_design_vocabulary_is_there():
    names = {str(t)[len(str(MDL)) :] for _, t in terms()}
    for term in (
        "Hub",
        "Link",
        "TransactionLink",
        "Satellite",
        "GoldenSatellite",
        "PointInTime",
        "Bridge",
        "Metric",
        "businessKey",
        "measure",
        "aggregation",
        "timeDimension",
        "answers",
        "evidence",
        "acceptedBy",
        "oneRowPer",
        "Dimension",
        "Fact",
        "DimensionRole",
        "dimensionOf",
        "goldenView",
        "history",
        "projects",
        "factOf",
        "usesDimension",
        "role",
        "materialized",
        "TimeKind",
    ):
        assert term in names, term


def test_queries_for_mq01_to_mq08_and_mq11_to_mq17():
    for i in (1, 2, 3, 4, 5, 6, 7, 8, 11, 12, 13, 14, 15, 16, 17):
        q = ontology_dir() / "queries" / f"mq{i:02d}.rq"
        assert q.read_text(encoding="utf-8").startswith(f"# MQ{i:02d} "), q
