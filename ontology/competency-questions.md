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

## The modelling layer (MQ)

The model module ([`model.ttl`](model.ttl), prefix `mdl:`) describes a Data Vault model of several
sources: the RDF form of a `model.toml` (see [docs/modelling.md](../docs/modelling.md) and
[the design](../docs/design/modelling.md)). It is built the same way, questions first: every `mdl:`
term names the MQ questions that need it with `mdm:answers`, and
[`model-shapes.ttl`](model-shapes.ttl) holds the closed-world checks of a model. The expected
answers on the worked example (the made-up library in
[`examples/library/`](../examples/library/)) are in its
[`answers.json`](../examples/library/answers.json), checked by `tests/test_model_suggest.py` on the
model `concilium model suggest` drafts.

| Id | Question | Expected answer on the library example | Terms it needs |
|---|---|---|---|
| MQ01 | Which hubs does the model have, and which business key identifies each? | `member` by `email` (in members and events, with a missing-key rule on name and phone), `item` by `item_code` (in loans) | Hub, businessKey, keyColumn, whenKeyMissing, Column, inSource, normalisedBy, Normaliser |
| MQ02 | Which links join which hubs, and from which columns of which files? | the transaction link `loan` joins `member` through `loans.csv` `member_ref` (which refers to `members.member_no` and `events.attendee_id`) and `item` through `item_code` | Link, TransactionLink, Reference, hasReference, position, hub, column, refersTo, normalisedBy, source, file |
| MQ03 | Which satellite holds attribute A, for which hub or link, from which source? | `phone`: `member_members` (from members) and `member_events` (from events), both of `member` | Satellite, parent, hasAttribute, Attribute, datatype, source |
| MQ04 | Which metrics are defined, from which measures of which link or satellite, and which question does each answer? | `loans_per_month` (count of `loan_id`, Q2), `average_loan_days` (average of `days`, Q3), `late_fees` (sum of `late_fee`, Q4), all drafts on the link `loan`; on the project built from the accepted model, each its MetricFlow metric of the same name, with the measure `loan_loan_id_count`, `loan_days_average`, `loan_late_fee_sum` of the semantic model `loan` (of the fact `loan`, on `fct_loan_v1`), and MetricFlow answers Q2-Q4 as `answers.json` says | Metric, measure, aggregation, timeDimension, timeGrain, groupBy, answers, Question, Bridge; dbt: Metric, usesMeasure, Measure, hasMeasure, SemanticModel, aggregation, expr |
| MQ05 | For each element of the model, which profile fact or question supports it, and who accepted it? | every one of the 25 elements has its evidence (the information marts included); nobody has accepted the draft yet | evidence, answers, acceptedBy, openQuestion, draft |
| MQ06 | Which data tests apply to attribute A, and how many rows broke each at the last load? | on the generated project (`concilium model check --dbt DIR --tests`): `member_members.phone` has `not_null` (0 rows broke it); `loan.late_fee` has `not_null` and the cast count `concilium_casts` (0 each) | Check, target, required, unique, allowedValue, datatype; dbt: Test, testKind, onColumn, implements, status, failures |
| MQ07 | For entity E, which reconciled value held for attribute A on date D, and from which records? | for a member's attribute: the golden satellite `sat_member_golden` (value, `<attribute>__records`, `valid_from`, `valid_to`, by `entity_id`), the dimension of the semantic model `member` (on the mart `dim_member_v1`), and the point-in-time table on business time `pit_member_business` for each source's version on a business date (`pit_member`, on load time, says what the warehouse had loaded then); M0057's name came from [M0057] under its own id until the merge, then from [EV-025, M0057] under the kept id | GoldenSatellite, PointInTime, TimeKind, LoadTime, BusinessTime, observedAt, versionedBy, hub; dbt: Model, Column, role, timeKind, Dimension, hasDimension |
| MQ08 | When two entities merge or one splits, which link rows and metric results follow, and through which stable id? | for `member`: the rows of `loan_entities` through `member_ref__entity_id`, the fact `fct_loan` through `member_entity_id`, the three metrics through the entity `member` of the semantic model `loan` (on `fct_loan_v1`), and `member_ids.current_id`; merging EV-025 and M0057 moves M0057's 4 loans (late_fees: 60 members, 5.75 for them), revising it splits them back (61), M0057 under a new id whose parent is the kept one | Hub, Reference, hub, Fact, factOf, usesDimension, DimensionRole, reference; dbt: Model, Column, version, latestVersion, SemanticModel, Entity, hasEntity, entityType, Metric, usesMeasure |
| MQ09 | For attribute A, which survivorship order was suggested, on what evidence, and how many queue items were expected and seen? | (phase 5) | |
| MQ10 | Who may steward hub H or attribute A? | (phase 5, with the authorisation hook) | |
| MQ11 | Which dbt model, test, semantic model and metric implement each element and constraint of the model, and does every one trace back to an element? | every hub, link, satellite, point-in-time table, attribute, check, source, metric, dimension and fact has its dbt nodes (`hub_member`, `nhl_loan`, `sat_member_members_v0`, ...; with an export the marts `dim_member`, `dim_item`, `fct_loan`, the key crosswalks `member_keys`, `item_keys`, the semantic models `member`, `item`, `loan` on those marts, and the metrics), and no node, semantic ones included, traces to nothing | entityDefinition; dbt: Model, Column, Source, Test, implements, role, dependsOn, hasColumn, dataType, contractEnforced, refTo, SemanticModel, Entity, Dimension, Measure, Metric, overModel, ExportLayers |
| MQ12 | What is one row of link or satellite X? | `loan`: one row per `member` (through `member_ref`), `item` (through `item_code`) and `loaned_on`; `member_members` and `member_events`: one row per `member`, their parent (drafts, each with the sample fact in its `why`; a person accepts them with the element). On the project generated from the accepted model, each is a `concilium_one_row_per` test on the source's staging that fails the build when two current rows share it | oneRowPer, Reference, hub, column, parent, hasAttribute; dbt: Test, testKind, grainColumns, expectedGrainColumns, expectedGrainModel, declaredGrain |
| MQ13 | Which dimensions does fact X use, under which roles? | on the marts `model suggest` drafts: the fact `loan` uses the dimension `member` (golden view `current`) as `member`, through `member_ref`, and `item` as `item`, through `item_code`; a link that joins one hub twice gives each its column as the role | Fact, factOf, usesDimension, DimensionRole, role, dimension, reference, Dimension, dimensionOf, goldenView, Reference, hub, column |
| MQ14 | Which satellite or link does each column of dimension or fact M come from, and is any of it personal? | the dimension `member`'s `name` comes from `member_members` and `member_events` (the golden view reconciles them into one value), `joined_on` from `member_members`, `signed_up_on` from `member_events`; the fact `loan`'s `loan_id`, `loaned_on`, `days` and `late_fee` from the link `loan`; none is personal (`phone`, personal in both satellites, cannot be a column) | projects, Dimension, Fact, dimensionOf, factOf, history, goldenView, hasAttribute, Attribute, personal, source |
| MQ15 | Which dbt model versions implement each information mart, built how, with which relation and columns, until when, and which is the latest? | on the project generated from the accepted library model: `dim_member` version 1 (relation `dim_member_v1`, a view) with `entity_id`, `name`, `joined_on`, `signed_up_on` (no key: the member's email is personal, and is in the key crosswalk `member_keys`); `dim_item` version 1 with `entity_id`, `item_code`; `fct_loan` version 1 with `member_entity_id`, `item_entity_id`, `loan_id`, `loaned_on`, `days`, `late_fee`; each the latest, none deprecated. A change to a mart's columns or types adds version 2 beside version 1, which keeps its columns until its deprecation date (UTC) | Dimension, Fact, materialized; dbt: Model, implements, role, version, latestVersion, deprecationDate, relation, materialized, hasColumn, dataType, contractEnforced, ExpectedNode, FoundNode, expectedIn, foundIn, remedy |
| MQ16 | Which marts and columns does each metric read? | on the project built from the accepted library model: `loans_per_month` counts `fct_loan_v1.loan_id`, `average_loan_days` averages `fct_loan_v1.days`, `late_fees` sums `fct_loan_v1.late_fee`, each in time by `fct_loan_v1.loaned_on`; `late_fees` is grouped by member through `fct_loan_v1.member_entity_id` and `dim_member_v1.entity_id`. Every metric is computed from the information marts (the semantic models are on them); none reads a personal column | Metric, measure, timeDimension, groupBy, Fact, Dimension, dimensionOf; dbt: Metric, usesMeasure, Measure, hasMeasure, aggTimeDimension, SemanticModel, hasEntity, entityType, overModel, readsColumn, Column, relation |
| MQ17 | Which time does each history answer? | on the project built from the accepted library model: `sat_member_golden` (and each hub's golden satellite) keeps both, `business_from` and `business_to` in business time (what was true at the sources on a day) and `valid_from` and `valid_to` in processing time (what Concilium held on a day: for audit); with the dimension `member` as type 2, `dim_member_v2` has `business_from` and `business_to` (business time), the start and the end of the validity window of the semantic model `member`, and `known_from` (processing time), so a metric grouped by a member's name puts each loan under the name true at the loan's date | GoldenSatellite, TimeKind, BusinessTime, ProcessingTime, history; dbt: Model, Column, role, TimeRole, roleName, timeKind, validity, SemanticModel, Dimension, readsColumn |

MQ01-MQ08 and MQ11-MQ17 have queries (`queries/mq01.rq` ... `mq08.rq`, `mq11.rq` ...
`mq17.rq`); MQ12 is answered from the model alone (what one row of a link or satellite is, its
`one_row_per`), and the dbt shapes hold the project to it (issue #40). MQ13 and MQ14 are
answered from the model alone too: the information marts it declares (`[[dimensions]]`,
`[[facts]]`, issue #41), which are projections of the model; `tests/test_marts_suggest.py`
checks them against the library's answer key, on the marts `model suggest` drafts. The
accepted marts are generated as dbt models (`dim_<name>`, `fct_<name>`, one per version), and
MQ15 says which versions implement each; MetricFlow's semantic models are on them, and MQ16
says which marts and columns each metric reads. MQ17 says which time each history answers
(issue #34): business time or processing time. MQ06, MQ07, MQ08, MQ11, MQ15, MQ16 and MQ17 (and
MQ04's MetricFlow part) run on the model's graph joined with its dbt
project's: its manifest and MetricFlow's semantic manifest (`concilium.dbt_check.joined_graph`;
the `dbt:` terms are in `dbt.ttl`, the shapes that check the project in `dbt-shapes.ttl`). MQ07
and MQ08 say where the answer is (models, columns, semantic models); the rows stay in the
warehouse, and `tests/test_semantic_layer.py` runs what they point to. MQ09 and MQ10 get theirs
with phase 5.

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
