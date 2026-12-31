"""The core ontology parses, and every term traces to a competency question."""

import re

from rdflib import OWL, RDF, URIRef
from rdflib.namespace import SKOS

from concilium.ontology import MDM, core_graph, ontology_dir, shapes_graph

TERM_TYPES = (OWL.Class, OWL.ObjectProperty, OWL.DatatypeProperty, SKOS.ConceptScheme)


def documented_questions() -> set[str]:
    text = (ontology_dir() / "competency-questions.md").read_text(encoding="utf-8")
    return set(re.findall(r"^\| (CQ\d\d) \|", text, flags=re.M))


def mdm_terms():
    g = core_graph()
    for term_type in TERM_TYPES:
        for s in g.subjects(RDF.type, term_type):
            if isinstance(s, URIRef) and str(s).startswith(str(MDM)):
                yield g, s


def test_core_and_shapes_parse():
    assert len(core_graph()) > 100
    assert len(shapes_graph()) > 50


def test_questions_documented_and_queried():
    questions = documented_questions()
    assert len(questions) >= 10
    for cq in questions:
        assert (ontology_dir() / "queries" / f"{cq.lower()}.rq").is_file(), cq


def test_every_term_traces_to_a_question():
    questions = documented_questions()
    untraced, unknown = [], []
    for g, term in mdm_terms():
        answers = {str(o) for o in g.objects(term, MDM.answers)}
        if not answers:
            untraced.append(term)
        unknown += [(term, a) for a in answers - questions]
    assert not untraced, f"terms with no competency question: {untraced}"
    assert not unknown, f"terms citing unknown questions: {unknown}"


def test_every_question_is_needed_by_some_term():
    used = {str(o) for g, t in mdm_terms() for o in g.objects(t, MDM.answers)}
    assert documented_questions() <= used


def test_every_term_has_a_label():
    for g, term in mdm_terms():
        assert g.value(term, URIRef("http://www.w3.org/2000/01/rdf-schema#label")) or g.value(
            term, SKOS.prefLabel
        ), term
