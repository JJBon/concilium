# Competency questions

The core ontology is built **questions first**: each question below has a definite answer that
the graph must return, and the union of what they need is the scope of the core (p. 192-194,
298-299). A class or property that no question needs is not added (p. 194, 212). Every term in
[`core.ttl`](core.ttl) names the questions it serves with `mdm:answers`, and a test fails if a
term has none or a question has no query (p. 232, 240).

Each question has a SPARQL query in [`queries/`](queries/) and an expected answer on the small
example graph [`examples/example.ttl`](examples/example.ttl), checked by
`tests/test_competency_questions.py`. The questions double as acceptance tests: a query that
fails shows a gap in the model (p. 192).

The domain is deliberately generic (organisations from three made-up source systems). The core has
no domain content.

| Id | Question | Expected answer on the example graph | Terms it needs |
|---|---|---|---|
| CQ01 | Which source records were merged into entity E, and by which match rule or which person's decision? | For `ex:entity-1`: `rec-1` and `rec-2` by the rule `exact-key`; `rec-3` with `rec-1` by the rule `name-postcode`; `rec-4` with `rec-2` by the rule `exact-key` | SourceRecord, Entity, resolvesTo, MatchDecision, aboutRecord, sameEntity, usedRule, MatchRule |
| CQ02 | For entity E and attribute A, which sources disagree, and what value does each give? | For `ex:entity-1`, `founded_year`: `registry` says 1998, `crm` says 1999 | Conflict, aboutEntity, attribute, hasClaim, Claim, Source, fromSource |
| CQ03 | Why is value V the value of attribute A of entity E in view W: which survivorship rule or steward decision selected it? | `founded_year` = 1998 in `current` was selected by `ex:decision-1`; `name` in `current` by the rule `most-recent` | View, ViewValue, inView, selectedBy, SurvivorshipRule, StewardDecision |
| CQ04 | Which source records does a view value derive from? | `ex:value-1-current-name` derives from `rec-3` | ViewValue, prov:wasDerivedFrom |
| CQ05 | Which decisions did person P make, what did they choose, and what question were they shown? | `ex:steward-1` made `ex:decision-1` (chose 1998; was asked "The registry says 1998 and the CRM says 1999. Which founding year is right?") and `ex:decision-2` (not the same organisation; was asked "Are these two records the same organisation?") | StewardDecision, MatchDecision, decidedBy, chosenValue, sameEntity, questionShown |
| CQ06 | Which conflicts are open, with no person's decision: the steward queue? | `ex:conflict-2` (`ex:entity-2`, `founded_year`, view `current`) | Conflict, resolves |
| CQ07 | Which proposals did a model make, with what reason, and which did a person accept? | `ex:proposal-1` by `ex:model-a` for `ex:conflict-1` (reason given), accepted by `ex:decision-1`; `ex:proposal-2` for `ex:conflict-2`, not accepted | StewardDecision, proposesFor, reason, acceptsProposal, deciderKind |
| CQ08 | Which view values were generated after time T? | After 2026-03-01: `ex:value-1-current-founded`, `ex:value-1-current-name` | ViewValue, prov:generatedAtTime |
| CQ09 | For entity E, how do views W1 and W2 differ for each attribute? | `ex:entity-1`, `name`: `current` = "Alder Bakery Limited", `confirmed_only` = "Alder Bakery" | View, ViewValue, aboutEntity, attribute, inView |
| CQ10 | Which source record corrects which other record? | `rec-4` corrects `rec-2` | corrects |
| CQ11 | Which pairs of records are possible duplicates still awaiting a decision? | `ex:candidate-1` (`rec-5`, `rec-6`) | MatchCandidate, aboutRecord, resolves |
| CQ12 | Which source records carry business key K, and which entity do they resolve to? | Key `REG-001`: `rec-1`, `rec-2`, `rec-4`, all resolving to `ex:entity-1` | businessKey, resolvesTo |
| CQ13 | Was any conflict or candidate resolved by anything other than a person? | No (empty answer): the guard holds | resolves, deciderKind, DeciderKind |
| CQ14 | Which match decisions did a probabilistic match rule make, with which matcher and version, which model (its file's hash, where there is one), what probability and at which threshold? | `ex:match-5` (`rec-10`, `rec-7`) by `org-model`, matcher splink 5.0.0, model hash `0f3c5e5e…`, probability 0.987, threshold 0.95 | ProbabilisticMatchRule, matcher, matcherVersion, modelHash, matchProbability, mergeThreshold, MatchDecision, usedRule |
| CQ15 | Which possible duplicates did a probabilistic match rule raise for a person, with what probability and why? | `ex:candidate-3` (`rec-10`, `rec-9`) by `org-model`, probability 0.71, with the comparison level of name, postcode and phone | MatchCandidate, raisedBy, matchProbability, explanation, ProbabilisticMatchRule |
| CQ16 | Which person decisions were revised, by whom, with what question, and what did the earlier and the later decision say? | `ex:decision-4` by `ex:steward-2` ("Are rec-11 and rec-12 the same organisation after all? ...") says the same entity, superseding `ex:decision-3` by `ex:steward-2`, which said not the same | StewardDecision, supersedes, decidedBy, questionShown, sameEntity |
| CQ17 | For entity E in view W, which attributes have a typed value (a number, a date, a timestamp, a boolean), and what is it next to its text? | `ex:entity-1` in `current`: `founded_year` "1998" is the integer 1998 | ViewValue, typedValue, attribute, inView |
| CQ18 | Which entity (of which type) does source record R refer to through which field, and how was the reference resolved, or why not? | `rec-11` refers through `parent_ref` to `ex:entity-1` (`organisation`) `mdm:byBusinessKey`; `rec-12`'s `parent_ref` is `mdm:notFound` | Reference, fromRecord, referenceField, referencedType, refersTo, resolution, ReferenceResolution |

## Scope left out on purpose

- **Business key as a class.** A key value on the record (`mdm:businessKey`) answers CQ12. A class
  would be needed only if a question asked about key kinds or issuers.
- **Survivorship run activities.** `prov:generatedAtTime` on each view value answers CQ08 without
  modelling every run.
- **Record attribute values in general.** Only the values in a conflict are kept as claims (CQ02);
  the source tables stay in the backend.
- **Rule order per attribute.** It lives in the entity type definition (configuration in git), not
  in the graph, until a question needs it.

- **Model training as an activity.** A probabilistic match rule is a fixed file pinned by its hash
  (CQ14); how it was trained lives in git with the file, not in the graph, until a question asks
  about training runs.
- **Comparison levels as nodes.** The candidate's explanation is one text for the person deciding
  (CQ15). Levels and their weights stay in the model file.

## How to change this

Follow the change process in [CONTRIBUTING.md](../CONTRIBUTING.md): a change starts from a question
the model fails or a new question it must answer, and the question, its query, its expected answer,
the terms and the shapes change in the same pull request (p. 238, 314).

Page numbers refer to the printed pages of J. Talisman, *Ontology Pipeline* (Technics, 2026). The
text here is our own summary of the method, not a quotation.
