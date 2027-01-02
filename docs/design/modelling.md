# Design: from raw data to a reconciled vault and governed metrics

Status: **draft for review** (2026-12-30). Nothing here is built yet. It extends the engine described
in [docs/state.md](../state.md) and keeps its rules: a person decides, every value has lineage, the
engine runs on the user's own compute, and only synthetic or openly licensed data is used in the
repository.

## 1. Goal

Concilium should take data it has never seen, **suggest how to model it** as a Data Vault, **suggest
how to steward it**, **reconcile it**, and offer it through a **semantic layer of governed metrics**.
The person reviews each suggestion; nothing is generated until they accept it. No star schema is
designed by hand: metrics are defined on a thin business vault over the raw vault, and tables for
consumers outside the semantic layer are generated from the model (section 15).

| Concilium does | Concilium does not |
|---|---|
| suggests a model from profiled files, with a reason for each element | guess silently, or apply a model nobody accepted |
| keeps the model as code (a model file, its RDF form, SHACL shapes) | keep the model inside a UI |
| generates a **dbt** project: the raw vault, the business vault, data tests, and MetricFlow semantic models and metrics, all checked back against the ontology | run a warehouse or a scheduler; dbt runs the models on DuckDB (Spark later) |
| reconciles hubs (matching, survivorship, decisions, lineage) | replace a matcher (Splink scores pairs) or a BI tool |
| suggests stewardship: which source to trust, what reaches a person | decide for the person |

The idea follows "MDM as code": the model, the rules and the decisions are files and tables the user
owns, versioned and reviewed like code, on the compute they already have.

### Name: the Graph-Governed Data Vault

Decided 2027-01-01. The approach is called a **Graph-Governed Data Vault**, always written out (no
acronym). It is built for agents: through MCP, an agent reasons over the knowledge graph (the model,
the lineage, the generated dbt and MetricFlow layer) rather than reading SQL, and relies on the graph's
fixed rules, the Data Vault and dimensional conventions that the shapes check at every build. Context
flows from the ontology to the data. The structure is standard Data Vault 2.0; its business vault is
where records are reconciled. The tools for agents to query the graph are issue #46.

| | Traditional Data Vault 2.0 | Graph-Governed Data Vault (Concilium) |
|---|---|---|
| Raw vault | insert-only hubs, links, satellites; a hub is the distinct list of business keys, loaded as the sources have them | the same (datavault4dbt) |
| Master data | a separate MDM system, loaded into the vault as one more source (Linstedt and Olschimke, *Building a Scalable Data Warehouse with Data Vault 2.0*, ch. 9) | the MDM runs inside the vault: matching (rules, Splink), clustering, survivorship, the steward queue, decisions with lineage |
| Duplicates | a same-as link maps each duplicate key to a master key chosen for reporting; dimensions are built from it (ibid.) | a stable entity id, not one of the keys, which survives merges, splits and revised decisions; the id crosswalk and `<link>_entities` play the same-as link's part |
| Survivorship | a business rule in computed satellites, not prescribed | declared rules, with conflicts to a person; golden satellites keep the reconciled view's history |
| Marts | information marts from the business vault, by hand or by a tool | generated from the accepted model (section 15) |
| Checks | data tests | one ontology, accepted by a person, checks the model and every generated dbt and MetricFlow artifact (section 7) |

| Agents | not addressed | read the knowledge graph through MCP, and get no answer from a graph that fails its shapes (#46) |

So the structure stays Data Vault 2.0; what differs is that the business vault is a governed
reconciliation layer, and that the graph is the contract agents read. "Data Vault" is used here as the name of the public modelling method (released
in 2000 as a public-domain method); Concilium is not affiliated with its author or the Data Vault
Alliance.

## 2. Competency questions

Following the method of writing questions before the model and tracing every element to one (Ontology
Pipeline, pp. 192-194, 298-299), the modelling layer must answer these, with a known answer in the
worked example (section 9). They extend CQ01-CQ16 in
[ontology/competency-questions.md](../../ontology/competency-questions.md).

| | Question |
|---|---|
| MQ01 | Which hubs does the model have, and which business key identifies each? |
| MQ02 | Which links join which hubs, and from which columns of which files? |
| MQ03 | Which satellite holds attribute A, for which hub or link, from which source? |
| MQ04 | Which metrics are defined, from which measures of which link or satellite, and which question does each answer? |
| MQ05 | For each element of the model, which profile fact or question supports it, and who accepted it? |
| MQ06 | Which data tests apply to attribute A, and how many rows broke each at the last load? |
| MQ07 | For entity E, which reconciled value held for attribute A on date D, and from which records? |
| MQ08 | When two entities merge or one splits, which link rows and metric results follow, and through which stable id? |
| MQ09 | For attribute A, which survivorship order was suggested, on what evidence, and how many queue items were expected and seen? |
| MQ10 | Who may steward hub H or attribute A (the person, a delegate, nobody but a rule)? |
| MQ11 | Which dbt model, test, semantic model and metric implement each element and constraint of the model, and does every one of them trace back to an element? |

An element of the model that answers none of them is left out. Metrics, in particular, exist because
a question asks for them.

## 3. The pipeline

```
 raw files / stream
        |
  1 profile (per file, then across files)
        |
  2 suggest  ------------------------------>  model file (TOML)  <-- the person accepts, edits
        |                                          |
        |                                    3 model as RDF  --  4 SHACL: is the MODEL well formed?
        |                                          |
        |                                    5 generate the dbt project: staging, raw vault,
        |                                      business vault, tests, semantic models, metrics,
        |                                      and one entity definition per hub
        |                                          |
        |                                    5b dbt parse / mf validate-configs -> manifests as RDF
        |                                       -> SHACL: does the dbt project match the MODEL?
        v                                          |
  6 raw vault (dbt + datavault4dbt, insert-only)  --  dbt tests: do the ROWS fit? (counts only)
        |
  7 business vault: Concilium reconciles each hub (golden satellites, stable ids, decisions,
    lineage); dbt builds point-in-time and bridge tables over them
        |
  8 semantic layer: MetricFlow semantic models and metrics over the information marts
        |
  9 proof: PROV-O export of decisions and lineage, competency questions as tests
```

Three kinds of validation:

| Check | On | Size | How |
|---|---|---|---|
| Is the model well formed? | the model's RDF graph | tens to hundreds of statements, whatever the data size | SHACL shapes over the model (step 4) |
| Does the dbt project match the model? | dbt's `manifest.json` and MetricFlow's `semantic_manifest.json`, mapped to RDF | one node per model, column, test, semantic model and metric | SHACL shapes over those graphs joined with the model graph (step 5b) |
| Do the rows fit the model? | the vault tables | every row | dbt tests generated from the same constraints, run by dbt (step 6) |

SHACL checks under closed-world rules (a missing key is an error), which is what data quality needs;
OWL's open-world reasoning would only call a missing key unknown (pp. 196-197, 324). No OWL reasoning
is needed on the main path. RDF never carries warehouse rows: only the model, the manifests, and
small exports for audit.

## 4. The model file

People and agents edit TOML (like `entity.toml`); the engine maps it one to one onto RDF for the
shapes and the export. One file per subject area, `model.toml`:

```toml
[model]
name = "library"
questions = "questions.md"          # MQ05: what each element answers

[[sources]]
name = "members_system"
file = "members.csv"
record_id = "member_no"
observed_at = "updated_at"

[[hubs]]
name = "member"
business_key = ["email"]            # the key the outside world shares
why = "profile: email is filled on 97% of rows, unique per source, and found in 2 sources"
entity = "member.entity.toml"       # generated; Concilium reconciles this hub

[[links]]
name = "loan"
hubs = ["member", "item"]
kind = "transaction"                # an event that is never updated (a non-historized link)
from = { source = "loans_system", columns = ["member_ref", "item_code"] }
payload = { loan_id = "text", loaned_on = "date", days = "integer", fee = "decimal(8,2)" }
why = "profile: 99% of loans.member_ref values are found in members.member_no; loan_id is unique"

[[satellites]]
name = "member_contact"
parent = "member"
source = "members_system"
attributes = { name = "text", phone = "text", joined_on = "date" }
why = "profile: these columns change together, about once a year per member"

[[business_vault]]
pit = ["member"]                    # point-in-time over the member satellites and its golden record
bridges = []                        # Data Vault bridge tables (pre-joined paths for BI); not generated yet

[[metrics]]
name = "loans_per_month"
question = "Q2"                     # from questions.md: "How many loans do we make each month?"
measure = { link = "loan", column = "loan_id", agg = "count" }
time = "loaned_on"
why = "Q2 asks for it; loan_id is unique per loan"

[[checks]]                          # data tests, generated for dbt
target = "member_contact.joined_on"
datatype = "date"
required = false
```

Each `why` is kept: it is MQ05's answer and the reason the person saw when accepting.

## 5. Vocabulary

A small module next to the core, `https://w3id.org/concilium/model#` (prefix `mdl:`), with labels
and definitions for each term:

| Term | Kind | Meaning |
|---|---|---|
| `mdl:Hub` | class | a business concept identified by a business key; reconciled by Concilium |
| `mdl:Link` | class | a relationship between hubs, from columns of a source |
| `mdl:TransactionLink` | class | a link for events that are never updated, carrying their measures |
| `mdl:Satellite` | class | descriptive attributes of one hub or link, from one source, with history |
| `mdl:GoldenSatellite` | class | a hub's reconciled values from one Concilium view, keyed by stable entity id |
| `mdl:PointInTime`, `mdl:Bridge` | classes | business vault helpers: the version as of a date; a pre-joined path |
| `mdl:Metric` | class | a governed metric, defined in MetricFlow, answering a competency question |
| `mdl:businessKey`, `mdl:measure`, `mdl:aggregation`, `mdl:timeDimension` | properties | warehouse and metric choices RDF has no standard term for |
| `mdl:answers`, `mdl:evidence`, `mdl:acceptedBy` | properties | MQ04 and MQ05: the question, the profile fact, and who accepted it |

Elements reuse core terms where they exist (`mdm:Source`, `mdm:View`, `prov:` for who and when).
SKOS stays the format for reference vocabularies that drive normalisation.

## 6. Suggestion rules

Deterministic rules on profile statistics; no model call. The agent explains each suggestion in plain
words, and the person accepts, edits or drops it, one at a time (as the `mdm-model` skill does today).

| Suggests | When (all are measured, and each is stated in the `why`) |
|---|---|
| hub and its business key | a column (or a few) that is nearly unique per source, mostly filled, looks like a code, and has values found in two or more sources |
| link | an inclusion dependency: most values of a column in file X are found among a hub's key values in file Y |
| transaction link | a file with many rows per key, a unique row id, a date, numeric columns, and columns that are links |
| satellite | descriptive columns of one hub from one source; columns that change together go together |
| point-in-time table | a hub with more than one satellite, or values that change over time |
| bridge | a Data Vault bridge table: a pre-joined path across hubs and links, for performance and BI (a metric across a link at another hub's grain needs a rollup instead, #33) |
| information marts (#41) | a dimension per hub (its golden view `current`, type 1, its satellites' attributes that are not personal) and a fact per link (its payload and satellites' attributes, but its hub references and personal ones), each with a `why` that asks whether those are the columns consumers need (section 15) |
| metric | a question in `questions.md` that asks for a count, sum, average or rate, matched to a measure; the agent drafts it and the person accepts it, since a question's meaning cannot be measured |
| data tests | datatype and required-ness from the profile (with the share of rows that break them today) |
| stewardship | see section 8 |

When the evidence is weak (for example a link found for only 60% of rows), the suggestion says so and
asks the person, instead of choosing.

## 7. Generation: a dbt project, checked against the ontology

From an accepted model, Concilium writes a **dbt Core** project on **`dbt-duckdb`**. Nothing in it is
written by hand at first, and every file names the model element it comes from
(`meta: {concilium: <element IRI>}` on each model, column, test, semantic model and metric).

### Packages

| Package | Licence | Used for |
|---|---|---|
| dbt Core (Python, 1.x) with `dbt-duckdb` | Apache-2.0 | running the project on DuckDB |
| **datavault4dbt** (Scalefree) | Apache-2.0 | staging (hashing), hubs, links, non-historized links, satellites, point-in-time tables |
| a small **DuckDB shim** for datavault4dbt, shipped with Concilium | Apache-2.0 | `duckdb__` versions of the package's dispatched macros; datavault4dbt lists PostgreSQL but not DuckDB. A public fork (davidraoulmaas/datavault4dbt, Apache-2.0, November 2025, based on datavault4dbt's main branch of early November 2025, a late 1.x, no tests) shows the size of the work: its DuckDB table macros are the PostgreSQL ones unchanged (except the control snapshot), and the real changes are in about 14 supporting macros (hashing, default datatypes, timestamps, ghost records). The shim targets datavault4dbt 2.x (the spike used 2.0.0; dbt Hub has up to 2.4.0): table macros delegate to the PostgreSQL versions, supporting macros get DuckDB versions, using the fork as a reference with its notice kept; offered upstream once tested |
| **MetricFlow** (`dbt-metricflow` 0.16, with `metricflow` 0.214; MetricFlow is Apache-2.0 from 0.209) | Apache-2.0 | semantic models and metrics, `mf validate-configs`, `mf query`; runs locally on `dbt-duckdb` (checked by the maintainer) |
| `dbt-utils` (if needed) | Apache-2.0 | generic helpers |

AutomateDV was the other candidate: it is developed on Snowflake first and does not list DuckDB.
dbt v2 (the Fusion engine) ships its own DuckDB adapter, in beta; the project stays on the Python dbt
Core and `dbt-duckdb` until the packages above are known to work on v2. Versions are pinned in
`packages.yml` and the generated `requirements.txt`.

### What is generated

| dbt artifact | From | Notes |
|---|---|---|
| `sources.yml` | `[[sources]]` | raw files or tables, with the record source and load time |
| staging models | sources | datavault4dbt's stage: hash keys of the **normalised** business key (the engine's normal form), hash diffs, load time, record source |
| raw vault models (`hub_*`, `link_*`, `nhl_*`, `sat_*`) | hubs, links, satellites | datavault4dbt macros, insert-only; a changed source row is a new satellite row, which also gives the engine updates without a full reload |
| model **contracts** (`contract: {enforced: true}`) | attribute datatypes | dbt refuses to build a model whose columns or types differ from the contract |
| data **tests** | `[[checks]]` and the SHACL constraints | `required` -> `not_null`; `unique` -> `unique`; allowed values -> `accepted_values`; a link -> `relationships`; datatype and pattern -> a small generic test shipped with the project; Concilium records counts of broken rows only, never their values |
| golden satellites (`sat_*_golden`) | Concilium per hub | Concilium reads the raw vault, reconciles, and writes view values, decisions and aliases into the same DuckDB file; dbt declares them as sources |
| point-in-time and bridge models | `[[business_vault]]` | datavault4dbt's PIT over the hub's satellites and its golden satellite; bridge tables for BI later; a link's semantic model is already MetricFlow's bridge (junction) model, and a metric at one hub's grain sliced by another hub's dimension needs a declared rollup (#33) |
| semantic models and metrics (YAML) | `[[dimensions]]`, `[[facts]]`, `[[metrics]]` | a semantic model per dimension and fact, over the latest version of its mart (section 15): an entity per hub, keyed by **stable entity id** (merges and splits follow the aliases: MQ08), a foreign entity per role of a fact; measures from a fact's columns; dimensions from the mart's columns (MQ07), never a personal one; MQ16 says which marts and columns each metric reads |
| `entity.toml` per hub | hubs | today's engine format |

### Rules learned in the phase 0 spike

The spike (datavault4dbt 2.0.0 on dbt-duckdb 1.12, MetricFlow 0.214) passed; the shim is 5 ported
macros of about 40 lines, plus generated one-line delegates to the PostgreSQL versions for the other
46. Phase 3 ran it again on datavault4dbt 2.4.0, which the generated project pins: one port
(the control snapshot's series alias) changed, and the same counts came out. Generation must also:

- put semantic models on tables without ghost records, never straight on vault tables: datavault4dbt's
  ghost records reach hubs, links, satellites and PITs and would be counted by metrics (the
  semantic views did this first; since issue #41 the information marts do);
- resolve missing business keys **before** staging (Concilium's missing-key rules and references):
  rows without a key all hash to the "unknown" key and produce duplicate satellite rows, and
  references that cannot be resolved show up as one all-zero member in metrics;
- end the control snapshot at the load time, since an incremental PIT never recomputes snapshot rows
  it already has;
- set the DuckDB session time zone (`TimeZone: UTC` in the profile), since load times carry a time
  zone and snapshot times do not;
- add MetricFlow's time spine model, and always pass `--order` to `mf query`.

A build is `dbt build --select vault`, then `concilium reconcile` (each hub), then `dbt build
--select business_vault semantic`. `concilium build` runs the three in order and stops at the first
failure.

### Validated through the ontology

Generation alone is not enough: people will edit the dbt project, and dbt will change. So the dbt
project is checked against the model **every time**, locally and in CI (`concilium model check`):

1. **Only a valid model is generated.** The model's RDF graph must pass the model shapes (step 4)
   before any dbt file is written.
2. **The dbt project is read back as RDF.** `dbt parse` writes `target/manifest.json` and MetricFlow
   writes `target/semantic_manifest.json`; Concilium maps their models, columns, tests, contracts,
   `ref()` edges, semantic models, entities, measures and metrics onto RDF (a small `dbt:` vocabulary)
   and joins them with the model graph through the `meta.concilium` IRIs. `mf validate-configs` runs
   first, so MetricFlow's own checks pass before the ontology's.
3. **SHACL shapes check that the two agree**, for example:
   - every hub has exactly one hub model, with `unique` and `not_null` tests on its hash key;
   - every link model depends on the hub models it joins, and has a `relationships` test to each;
   - every satellite model depends on its parent hub or link model, and is incremental;
   - every attribute's column exists with the contract datatype the model declares;
   - every dimension's semantic model is over the latest version of its mart, its entity the hub,
     keyed by the stable entity id, and every fact's joins each of its roles to it;
   - every measure comes from a column the model declares as a measure, and every join a metric uses
     follows a declared link or bridge;
   - every metric answers a competency question (MQ04);
   - every constraint has a dbt test, and no dbt model, test, semantic model or metric lacks a
     `meta.concilium` element (MQ11): one with no model behind it is drift, refused by name.
4. **A failure names what drifted** (the model element, the dbt file, the missing test, column or
   metric), and changes nothing. The person either updates the model and regenerates, or accepts the
   dbt edit into the model; both go through review like code.

The same shapes run on every pull request, so a hand edit to the dbt project cannot leave the
ontology behind.

## 8. Stewardship suggestions

Before any data is loaded for real, a dry run on the profiled files gives, per attribute:

- how often the sources agree (the engine's `rank-sources`), and a suggested survivorship order with
  that evidence;
- which disagreements a rule would settle and which would reach a person, and roughly how many queue
  items to expect (MQ09); after the load, the expected and the seen counts are kept side by side;
- who may decide (MQ10), through the authorisation hook planned for after 0.1.0a1: the person, a
  delegate with a scope and an expiry, an agent that may only suggest.

The person can accept a suggested order, change it, or leave an attribute to be decided case by case.

## 9. Worked example (made-up data)

A made-up community library with three systems. The repository ships these files, invented, with an
answer key for MQ01-MQ11.

| File | Rows | What it holds |
|---|---|---|
| `members.csv` | about 60 | the membership system: member number, name, email, phone, joined date |
| `events.csv` | about 40 | the events system: its own id, name, email (sometimes missing), phone |
| `loans.csv` | about 300 | loans: loan id, member reference, item code, loan date, days, late fee |

Questions (`questions.md`): who are our members (Q1), how many loans each month (Q2), how long loans
last on average (Q3), how much is charged in late fees, by member (Q4).

Expected suggestions: hub `member` keyed by email (with a missing-key rule on name and phone for
events rows without email), hub `item` keyed by item code, transaction link `loan` with its measures,
satellites per source, a point-in-time table for `member`, and metrics `loans_per_month`,
`average_loan_days` and `late_fees` answering Q2-Q4. Planted hazards: two members with the same name
and different emails (must not merge), an email typed in capitals in one system, a member who changed
phone (the PIT shows the old phone before the change), and loans that point to a member who exists
only in the events system (a link found for most, not all, rows). A merge decided by a person after
the first build must move that member's loans in `late_fees` (MQ08).

## 10. Changes to the engine

| Change | Why |
|---|---|
| several entity types and links in one store | hubs and links |
| typed values (dates, numbers) next to the text form | measures, tests, and tolerance matching |
| reading hub input from the raw vault, and writing golden satellites | the business vault |
| new versions of a record as new rows | insert-only satellites; no full reload for updates |
| tolerance match kinds (time window, numeric tolerance) | data made of observations |
| the authorisation hook | MQ10 |

## 11. Phases

| Phase | Delivers | Accepted when |
|---|---|---|
| 0 (spike, about half a day) | datavault4dbt 2.0.0 on `dbt-duckdb` with a first shim (table macros delegating to PostgreSQL, supporting macros ported with the fork as reference); MetricFlow on the same project | stage, hub, link, non-historized link, satellite and PIT build and pass their tests on the example; `mf validate-configs` and one `mf query` pass |
| 1 | `concilium model suggest` on several files; the model file; the `mdl:` module; SHACL shapes for the model; the worked example | MQ01-MQ05 answer correctly on the example; a malformed model is refused by the shapes |
| 2 | several types and links in one store; typed values; golden satellites | the example loads into one store; CQ01-CQ16 still pass |
| 3 | the generated dbt project for staging, the raw vault and its tests; `concilium model check` | `dbt build` passes on the example; a hand edit that drops a test or a column is refused by name; tests report counts only; a changed row becomes a new satellite row; MQ06, MQ11 for the vault |
| 4 | the business vault (golden satellites, PIT, bridges) and the semantic layer; `concilium build` | MQ04, MQ07, MQ08 on the example, including a merge and a split; MQ11 for semantic models and metrics |
| 5 | stewardship dry run; tolerance match kinds | MQ09; the hook gives MQ10 |

A review after phases 2 and 4. If phase 0 shows the shim is too large, the fallback is Concilium's own
small vault macros, with the same shapes.

### Deviations from this design, and what is deferred

Recorded after the fourth review of phase 4:

- **`ldts` was the business date, with the high-water mark off, until issue #34.** After the
  fourth review of phase 4 the generated staging set datavault4dbt's load date to the source's
  `observed_at` and turned the high-water mark off (it dropped a back-dated row). Since #34 the
  load date is the load time (the convention, one instant per load, one microsecond apart per
  row in the source's `observed_at` order), `observed_at` is a column of every satellite (in its
  hash diff), the high-water mark is on, and a satellite leaves out the versions it already
  holds. A point-in-time table per hub answers each time: datavault4dbt's on load time
  (`pit_<hub>`: what the warehouse had loaded), Concilium's on business time
  (`pit_<hub>_business`: ranges of `observed_at`). `concilium build` refuses a load time not
  after the warehouse's latest and a warehouse of the old convention (`--full-refresh`), and
  counts every staged hash key or version missing from the vault.
- **A transaction link's reconciled rows are its current rows.** `<link>_entities` holds one row
  per record id, its latest version in staging, so a corrected transaction counts once; the
  `unique` check on the record id tests it there, not on the non-historized link, which keeps
  every version.
- **Hub dimensions are Type 1 by default.** A dimension's semantic model shows the current
  reconciled value (`dim_<name>`); a metric grouped by a hub's attribute groups by today's value,
  not the value when the transaction happened. A type 2 dimension is MetricFlow's slowly
  changing one, in business time (`business_from`, `business_to`, #34): a fact joins the
  version true at its date.
- **No metric on a hub's satellite.** It would measure the golden satellite's current value per
  entity, in time by reconciliation, not the satellite's rows: refused by the model shapes.
- **Bridges** are not generated yet: a fact's semantic model is MetricFlow's junction model;
  a metric across a link at another hub's grain needs a rollup (#33).
- **The engine reads the source files**, not the raw vault (section 10 planned reading hub input
  from the raw vault); the counts compared at each build tie the two together.
- **Personal attributes** (`personal = [...]` on a satellite or link) are never dimensions.

## 12. Open questions for the maintainer

Decided: dbt Core on `dbt-duckdb`; datavault4dbt for the vault, with a DuckDB shim; MetricFlow for the
semantic layer; no hand-designed star schema, only information marts generated from the model
(section 15); every dbt output checked against the ontology (section 7).

1. TOML as the edited form and RDF as the canonical export (proposed), or RDF (Turtle) as the edited
   form?
2. Should failed data tests block a build, or only report?
3. Which mapping standard, if any, to emit for interoperability: R2RML (so tools such as Ontop can
   read the vault as a graph), or none for now?
4. Offer the DuckDB shim to datavault4dbt upstream, or keep it in Concilium?

## 13. Interoperability: Apache Ossie

Apache Ossie (incubating; formerly Open Semantic Interchange, Apache-2.0, draft 0.3.0.dev0, "schema
is mutable") is a vendor-neutral format for exchanging semantic models between BI tools, catalogs
and agents; MetricFlow is its reference implementation. Read on 2026-12-31 from its repository.

| Ossie | Concilium's model |
|---|---|
| core semantic model: datasets, keys, fields, relationships with cardinality, metrics in portable SQL | the semantic layer (MetricFlow) of section 7 |
| ontology layer: entity types and value types, relationships with roles and verbalisations, `identify_by` (the preferred identifier), `requires` and `derived_by` expressions, optional IRIs to RDF/OWL terms, annotations for OWL/RDF imports | hubs (entity types with a business key), links (relationships), satellite attributes (relationships to value types), checks (constraints) |
| mapping documents: one semantic model onto one ontology | `[[sources]]` and the `from` of each element |
| not covered: SHACL, provenance or lineage, entity resolution, master data, reconciliation of records, stewardship, Data Vault | the core of Concilium |

The two fit together. Ossie gives **conceptual** interoperability: different models agree that a
dataset holds `Customer`, identified by a given key. Concilium gives **instance-level**
reconciliation: which rows are the same customer when sources disagree, which value wins, who
decided, with lineage. Plan:

1. **Export** (after phase 4): write an Ossie ontology, semantic model and mapping document from an
   accepted Concilium model, next to the MetricFlow YAML, with `iri`s pointing at the `mdl:` and
   user terms; checked by the same ontology shapes as every generated file (MQ11).
2. **Import** (later): read an Ossie ontology as a starting model for `concilium model suggest`
   (entity types with `identify_by` become hub candidates; `requires` expressions become checks).
3. **Wait for 0.3.0** before depending on the format; keep TOML as the edited form until then
   (open question 1).
4. **Possible contribution** to Ossie's ontology work: a published RDF/SHACL rendering of Ossie
   documents, and provenance for metrics and mapped values (PROV-O), which the specification does not
   cover.

## 14. Related work

The pieces exist separately: Data Vault as dbt packages (datavault4dbt, AutomateDV), semantic layers
(MetricFlow) and their exchange format (Apache Ossie), ontologies mapped onto SQL (R2RML, Ontop), matching at scale (Splink), and SHACL for
validation. What this design adds is one loop: an agent proposes the model with its evidence, a person
decides, the ontology checks the model and every generated dbt artifact, and Concilium reconciles the
hubs between the raw vault and the metrics.

## 15. Information marts (#41)

Decided 2026-12-31. The semantic layer stays the contract, but open-source MetricFlow only generates
SQL, and dbt's saved-query exports run only on the dbt platform, so consumers that query tables
directly (SQL users, BI tools that don't read a semantic layer) have nothing shaped for them. A star
schema designed and maintained by hand would fix a shape that consumers then build on, and which the
model could no longer change without breaking them. Concilium generates information marts instead,
under rules that keep them reversible:

- **Projections of the model, never a second source of truth.** Dimensions come from a golden hub and
  its satellites (one golden view); facts come from links or non-historized links, at the link's
  grain, so there is no grain shift. This is the usual Data Vault 2.0 information mart. Marts hold no
  calculations: measures stay in the semantic layer, which moves onto the marts.
- **Checked like every other node:** `meta.concilium` IRIs, enforced dbt model contracts generated from
  the ontology, and the built columns compared with what the ontology expects.
- **Versions, not changes in place:** a model change adds a new dbt model version beside the old one,
  which gets a deprecation date.
- **Conformed dimensions, with roles:** facts that reference the same hub use the same dimension, under
  a named role where one fact references it twice.
- **Type 1 by default, Type 2 opt-in.** A type 2 dimension is the golden history in business time
  (see below). After a split, history is restated: a split corrects an error.
- **What one row is, declared and tested** (`one_row_per`, #40), so a key smaller than the real grain
  fails the build.
- **Drafted, then accepted:** `model suggest` drafts a dimension per hub and a fact per link
  (section 6), and a person accepts each one; nobody designs a star schema by hand.

**How they are updated,** each step only when the previous one is too slow: views (nothing to
update); tables rebuilt in full inside the all-or-nothing build; then incremental tables keyed on the
entity, not on time. A load date misses a steward's merge, split or revised decision, which changes
a dimension row and the entity a fact points to without any new satellite row, and it misses late rows
while `ldts` is the business date (#34). The engine therefore writes a change set at each build (the
entities whose records, membership or decisions changed), and the marts delete and reinsert those
entities' rows. An incremental result must equal a full rebuild row for row in tests. Incremental marts
wait for #32.

**The semantic layer on the marts** (piece 4, done 2027-01-01). There is one path: raw vault,
reconciled layer, marts, MetricFlow semantic models, metrics. The semantic views
(`<hub>_current`, `<link>_facts`, the `_rows` views without ghost records) are gone, and each
dimension and fact has one semantic model over the latest version of its mart, pinned
(`ref('dim_member', v=1)`). A dimension's entity is its hub, keyed by the stable entity id; a
fact's foreign entities are its roles, on `<role>_entity_id`, and a hub used under two roles is
a `unique` entity of each role in the dimension's semantic model, so MetricFlow joins it either
way. The metrics keep their names and numbers (a test compares them with the numbers before
and with the engine's) and are computed from the fact of their link that projects their column
and their time; a model whose metric no fact projects is refused. The RDF records which
semantic model implements which mart and which columns each entity, dimension and measure
reads (`dbt:readsColumn`, MQ16).

**Two times in the golden history** (#34, scope rev 2, 2027-01-01). Piece 4 found that a metric
grouped by a type 2 dimension's attributes joined on processing time, so every event dated
before the first build fell into one empty group. The golden history now keeps two times:
**business time** (`business_from`, `business_to`: what was true at the sources on a day, for
metrics and point-in-time questions) and **processing time** (`valid_from`, `valid_to`: what
Concilium held on a day, for audit). The rule, chosen as the simplest that stays consistent:
the row true at a business instant is what survivorship (the same rules, the same decisions)
gives over what the sources had said by then, each record as its latest version observed at or
before it. It needs no rule per survivorship kind (`most_recent`, `source_precedence`,
`most_sources` all follow), batch and incremental runs agree, and a person's decision, which
says what was true, holds wherever the claims are the ones the person saw. The engine runs its
survivorship once over every (entity, instant) pair, with ids keyed by the instant, so the
rules and decisions SQL is the one it runs for now. The golden satellite is bitemporal: the
rows held now are the business history as known now, and a late record ends the rows it
changes and starts their successors, never rewriting a row held before. Column names keep
their meaning everywhere (`valid_*` is processing time in the store, the export, the business
vault and the type 2 marts made before; `business_*` is business time); a type 2 dimension's
new version has `business_from`, `business_to` (MetricFlow's validity window) and `known_from`
(no `known_to`: every row of it is held now). The ontology names both kinds (`mdl:TimeKind`,
`mdl:BusinessTime`, `mdl:ProcessingTime`; each time column's kind by its role, `dbt:TimeRole`),
`model check --dbt` refuses a validity window not in business time, and MQ17 says which time
each history answers. Costs: the engine's survivorship runs once more per instant of each
entity in scope (the benchmark's batch load about 25% longer, an incremental record about 45%);
entity membership is as known now, not as of each instant (identity is not bitemporal).
