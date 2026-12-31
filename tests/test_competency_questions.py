"""Each competency question returns its expected answer on the example graph."""

import pytest
from rdflib import Literal, URIRef
from rdflib.namespace import XSD

from concilium.ontology import query_text

EX = "https://example.org/concilium/"


def ex(name: str) -> URIRef:
    return URIRef(EX + name)


def rows(graph, cq, **bindings):
    result = graph.query(query_text(cq), initBindings=bindings)
    return [tuple(_plain(v) for v in row) for row in result]


def _plain(v):
    if v is None:
        return None
    if isinstance(v, URIRef):
        s = str(v)
        return s[len(EX) :] if s.startswith(EX) else s
    return str(v)


CASES = {
    "CQ01": (
        {"entity": ex("entity-1")},
        [
            ("rec-1", "rec-2", "exact-key"),
            ("rec-1", "rec-3", "name-postcode"),
            ("rec-2", "rec-4", "exact-key"),
        ],
    ),
    "CQ02": (
        {"entity": ex("entity-1"), "attribute": Literal("founded_year")},
        [("crm", "1999"), ("registry", "1998")],
    ),
    "CQ03": (
        {
            "entity": ex("entity-1"),
            "attribute": Literal("founded_year"),
            "viewLabel": Literal("current"),
        },
        [("1998", "decision-1", "decision")],
    ),
    "CQ04": ({"value": ex("value-1-current-name")}, [("rec-3",)]),
    "CQ05": (
        {"person": ex("steward-1")},
        [
            (
                "decision-1",
                "1998",
                "The registry says 1998 and the CRM says 1999. Which founding year is right?",
            ),
            (
                "decision-2",
                "not the same entity",
                "Are these two records the same organisation?",
            ),
        ],
    ),
    "CQ06": ({}, [("conflict-2", "entity-2", "founded_year", "current")]),
    "CQ07": (
        {},
        [
            (
                "proposal-1",
                "model-a",
                "conflict-1",
                "The registry is the authoritative source for founding dates and its record is "
                "confirmed.",
                "decision-1",
            ),
            (
                "proposal-2",
                "model-a",
                "conflict-2",
                "The registry record is older but confirmed.",
                None,
            ),
        ],
    ),
    "CQ08": (
        {"since": Literal("2026-03-01T00:00:00Z", datatype=XSD.dateTime)},
        [("value-1-current-founded",), ("value-1-current-name",)],
    ),
    "CQ09": (
        {
            "entity": ex("entity-1"),
            "view1": Literal("current"),
            "view2": Literal("confirmed_only"),
        },
        [("name", "Alder Bakery Limited", "Alder Bakery")],
    ),
    "CQ10": ({}, [("rec-4", "rec-2")]),
    "CQ11": ({}, [("candidate-1", "rec-5", "rec-6"), ("candidate-3", "rec-10", "rec-9")]),
    "CQ12": (
        {"key": Literal("REG-001")},
        [("rec-1", "entity-1"), ("rec-2", "entity-1"), ("rec-4", "entity-1")],
    ),
    "CQ13": ({}, []),
    "CQ14": (
        {},
        [
            (
                "match-5",
                "rec-10",
                "rec-7",
                "org-model",
                "splink",
                "5.0.0",
                "0f3c5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e",
                "0.987",
                "0.95",
            )
        ],
    ),
    "CQ15": (
        {},
        [
            (
                "candidate-3",
                "rec-10",
                "rec-9",
                "org-model",
                "0.71",
                "name: Jaro-Winkler similarity >= 0.92; postcode: exact match; phone: all other "
                "comparisons",
            )
        ],
    ),
    "CQ16": (
        {},
        [
            (
                "decision-4",
                "steward-2",
                "Are rec-11 and rec-12 the same organisation after all? The CRM confirmed the "
                "web listing is theirs.",
                "same entity",
                "decision-3",
                "steward-2",
                "not the same entity",
            )
        ],
    ),
    "CQ17": (
        {"entity": ex("entity-1"), "viewLabel": Literal("current")},
        [("founded_year", "1998", "1998", str(XSD.integer))],
    ),
    "CQ18": (
        {},
        [
            ("rec-11", "parent_ref", "organisation", "entity-1", "byBusinessKey"),
            ("rec-12", "parent_ref", "organisation", None, "notFound"),
        ],
    ),
}


@pytest.mark.parametrize("cq", sorted(CASES))
def test_competency_question(example_graph, cq):
    bindings, expected = CASES[cq]
    assert rows(example_graph, cq, **bindings) == expected


def test_every_documented_question_has_a_case():
    from test_ontology import documented_questions

    assert documented_questions() == set(CASES)
