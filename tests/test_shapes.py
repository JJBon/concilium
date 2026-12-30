"""The shapes accept the good example and reject each kind of bad example."""

import pytest
from rdflib import Literal, URIRef
from rdflib.namespace import RDF

from concilium.ontology import MDM, PROV, validate

EX = "https://example.org/concilium/"


def ex(name: str) -> URIRef:
    return URIRef(EX + name)


def test_good_example_conforms(example_graph):
    conforms, report = validate(example_graph)
    assert conforms, report


def _two_decider_kinds(g):
    g.add((ex("match-1"), MDM.deciderKind, MDM.byPerson))


def _match_by_model(g):
    g.set((ex("match-1"), MDM.deciderKind, MDM.byModel))


def _match_rule_without_rule(g):
    g.remove((ex("match-1"), MDM.usedRule, None))


def _resolved_without_question(g):
    g.remove((ex("decision-1"), MDM.questionShown, None))


def _resolved_by_model(g):
    g.add((ex("proposal-2"), MDM.resolves, ex("conflict-2")))


def _resolved_by_software_agent(g):
    g.set((ex("decision-1"), MDM.decidedBy, ex("model-a")))


def _resolved_kind_rule(g):
    g.set((ex("decision-1"), MDM.deciderKind, MDM.byRule))


def _value_without_lineage(g):
    g.remove((ex("value-1-current-name"), PROV.wasDerivedFrom, None))


def _value_derived_from_non_record(g):
    g.set((ex("value-1-current-name"), PROV.wasDerivedFrom, ex("entity-1")))


def _value_selected_by_proposal(g):
    g.set((ex("value-1-current-founded"), MDM.selectedBy, ex("proposal-1")))


def _proposal_without_reason(g):
    g.remove((ex("proposal-2"), MDM.reason, None))


def _conflict_with_one_claim(g):
    g.remove((ex("conflict-2"), MDM.hasClaim, ex("claim-4")))


def _record_without_source(g):
    g.remove((ex("rec-9"), MDM.fromSource, None))


def _decision_without_kind(g):
    g.add((ex("match-9"), RDF.type, MDM.MatchDecision))
    g.add((ex("match-9"), MDM.aboutRecord, ex("rec-1")))
    g.add((ex("match-9"), MDM.aboutRecord, ex("rec-9")))
    g.add((ex("match-9"), MDM.sameEntity, Literal(True)))


def _model_rule_without_hash(g):  # the rule has none, its decision still names one
    g.remove((ex("rule-org-model"), MDM.modelHash, None))


def _model_rule_without_matcher(g):
    g.remove((ex("rule-org-model"), MDM.matcher, None))


def _model_match_without_matcher_version(g):
    g.remove((ex("match-5"), MDM.matcherVersion, None))


def _model_rule_with_bad_hash(g):
    g.set((ex("rule-org-model"), MDM.modelHash, Literal("not-a-hash")))


def _model_match_without_probability(g):
    g.remove((ex("match-5"), MDM.matchProbability, None))


def _model_match_without_hash(g):
    g.remove((ex("match-5"), MDM.modelHash, None))


def _model_match_with_another_models_hash(g):
    g.set((ex("match-5"), MDM.modelHash, Literal("1" * 64)))


def _model_match_probability_out_of_range(g):
    g.set((ex("match-5"), MDM.matchProbability, Literal(1.5)))


def _model_match_by_model(g):
    g.set((ex("match-5"), MDM.deciderKind, MDM.byModel))


def _model_match_without_threshold(g):
    g.remove((ex("match-5"), MDM.mergeThreshold, None))


def _model_match_above_its_probability(g):
    g.set((ex("match-5"), MDM.mergeThreshold, Literal(0.99)))


def _threshold_on_a_deterministic_match(g):
    g.add((ex("match-1"), MDM.mergeThreshold, Literal(0.99)))


def _probability_on_a_deterministic_match(g):
    g.add((ex("match-1"), MDM.matchProbability, Literal(0.9)))


def _hash_on_a_deterministic_match(g):
    g.add((ex("match-1"), MDM.modelHash, Literal("0f3c" + "5e" * 30)))


def _model_candidate_without_explanation(g):
    g.remove((ex("candidate-3"), MDM.explanation, None))


def _model_candidate_without_probability(g):
    g.remove((ex("candidate-3"), MDM.matchProbability, None))


def _probability_on_a_rule_candidate(g):
    g.add((ex("candidate-1"), MDM.matchProbability, Literal(0.6)))


def _two_decisions_in_force(g):
    g.remove((ex("decision-4"), MDM.supersedes, ex("decision-3")))


def _revision_by_a_model(g):
    g.set((ex("decision-4"), MDM.deciderKind, MDM.byModel))
    g.set((ex("decision-4"), MDM.decidedBy, ex("model-a")))


def _revision_of_a_proposal(g):
    g.set((ex("decision-4"), MDM.supersedes, ex("proposal-2")))


def _revision_of_another_item(g):
    g.set((ex("decision-4"), MDM.supersedes, ex("decision-2")))


def _second_resolution_without_revision(g):
    g.add((ex("decision-2"), MDM.resolves, ex("conflict-1")))


BAD = [
    _model_rule_without_matcher,
    _model_match_without_matcher_version,
    _two_decisions_in_force,
    _revision_by_a_model,
    _revision_of_a_proposal,
    _revision_of_another_item,
    _second_resolution_without_revision,
    _model_rule_without_hash,
    _model_rule_with_bad_hash,
    _model_match_without_probability,
    _model_match_without_hash,
    _model_match_with_another_models_hash,
    _model_match_probability_out_of_range,
    _model_match_by_model,
    _model_match_without_threshold,
    _model_match_above_its_probability,
    _threshold_on_a_deterministic_match,
    _probability_on_a_deterministic_match,
    _hash_on_a_deterministic_match,
    _model_candidate_without_explanation,
    _model_candidate_without_probability,
    _probability_on_a_rule_candidate,
    _two_decider_kinds,
    _match_by_model,
    _match_rule_without_rule,
    _resolved_without_question,
    _resolved_by_model,
    _resolved_by_software_agent,
    _resolved_kind_rule,
    _value_without_lineage,
    _value_derived_from_non_record,
    _value_selected_by_proposal,
    _proposal_without_reason,
    _conflict_with_one_claim,
    _record_without_source,
    _decision_without_kind,
]


def test_a_matcher_without_a_model_hash_conforms(example_graph):
    """A matcher whose pairs are passed in may have no model file: no hash on the rule or on
    its decisions."""
    g = example_graph
    g.remove((ex("rule-org-model"), MDM.modelHash, None))
    g.remove((ex("match-5"), MDM.modelHash, None))
    conforms, report = validate(g)
    assert conforms, report


@pytest.mark.parametrize("mutate", BAD, ids=lambda f: f.__name__.strip("_"))
def test_bad_example_is_rejected(example_graph, mutate):
    mutate(example_graph)
    conforms, report = validate(example_graph)
    assert not conforms, f"{mutate.__name__} should have been rejected"
