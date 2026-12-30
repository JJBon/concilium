# Design: from raw data to a reconciled warehouse

Status: **draft for review** (2026-12-30). Nothing here is built yet. It extends the engine described
in [docs/state.md](../state.md) and keeps its rules: a person decides, every value has lineage, the
engine runs on the user's own compute, and only synthetic or openly licensed data is used in the
repository.

## 1. Goal

Concilium should take data it has never seen, **suggest how to model it** (a Data Vault for history,
a star schema for analysis), **suggest how to steward it**, and **reconcile it** between the two.
The person reviews each suggestion; nothing is generated until they accept it.

What Concilium does and does not become:

| Concilium does | Concilium does not |
|---|---|
| suggests a model from profiled files, with a reason for each element | guess silently, or apply a model nobody accepted |
| keeps the model as code (a model file, its RDF form, SHACL shapes) | keep the model inside a UI |
| generates SQL: vault tables, load statements, data checks, dimension and fact views | run a warehouse or a scheduler; DuckDB or Spark runs the SQL |
| reconciles hubs (matching, survivorship, decisions, lineage) | replace a matcher (Splink scores pairs) or a BI tool |
| suggests stewardship: which source to trust, what reaches a person | decide for the person |

The idea follows "MDM as code": the model, the rules and the decisions are files and tables the user
owns, versioned and reviewed like code, on the compute they already have.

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
| MQ04 | Which facts are there, at what grain, with which measures and which dimensions? |
| MQ05 | For each element of the model, which profile fact or question supports it, and who accepted it? |
| MQ06 | Which data checks apply to attribute A, and how many rows broke each at the last load? |
| MQ07 | For dimension D, which reconciled entity and view does each row come from, and for which period? |
| MQ08 | When two entities merge or one splits, which fact rows follow, and through which stable id? |
| MQ09 | For attribute A, which survivorship order was suggested, on what evidence, and how many queue items were expected and seen? |
| MQ10 | Who may steward hub H or attribute A (the person, a delegate, nobody but a rule)? |

An element of the model that answers none of them is left out.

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
        |                                    5 generate SQL: vault DDL + loads, data checks,
        |                                      entity definitions, dimension and fact views
        v                                          |
  6 raw vault (insert-only)  --  data checks as SQL: do the ROWS fit? (counts only)
        |
  7 business vault = Concilium per hub (matching, survivorship, decisions, lineage)
        |
  8 marts: type 2 dimensions from golden records, facts through stable entity ids
        |
  9 proof: PROV-O export of decisions and lineage, competency questions as tests
```

Two kinds of validation, at two sizes:

| Check | On | Size | How |
|---|---|---|---|
| Is the model well formed? | the model's RDF graph | tens to hundreds of statements, whatever the data size | SHACL shapes over the model (step 4) |
| Do the rows fit the model? | the vault tables | every row | SQL generated from the same constraints, run by DuckDB or Spark (step 6) |

SHACL checks under closed-world rules (a missing key is an error), which is what data quality needs;
OWL's open-world reasoning would only call a missing key unknown (pp. 196-197, 324). No OWL reasoning
is needed on the main path. RDF is never used to carry warehouse rows: only the model, and small
exports for audit.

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
name = "loan_member_item"
hubs = ["member", "item"]
from = { source = "loans_system", columns = ["member_ref", "item_code"] }
why = "profile: 99% of loans.member_ref values are found in members.member_no"

[[satellites]]
name = "member_contact"
parent = "member"
source = "members_system"
attributes = { name = "text", phone = "text", joined_on = "date" }
why = "profile: these columns change together, about once a year per member"

[[facts]]
name = "loans"
source = "loans_system"
grain = ["loan_id"]                 # unique per row (profile)
measures = { days = "integer", fee = "decimal(8,2)" }
dimensions = { member = "member_ref", item = "item_code", date = "loaned_on" }

[[dimensions]]
name = "dim_member"
hub = "member"
view = "current"                    # which Concilium view feeds it
history = "type2"                   # a new row when a golden value changes

[[checks]]                          # data checks, compiled to SQL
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
| `mdl:Satellite` | class | descriptive attributes of one hub or link, from one source, with history |
| `mdl:Fact` | class | rows of events or measurements at a declared grain |
| `mdl:Dimension` | class | a hub's golden record, as a table for analysis |
| `mdl:businessKey`, `mdl:grain`, `mdl:measure`, `mdl:history` | properties | the warehouse choices RDF has no standard term for |
| `mdl:evidence`, `mdl:acceptedBy` | properties | MQ05: the profile fact or question behind an element, and who accepted it |

Elements reuse core terms where they exist (`mdm:Source`, `mdm:View`, `prov:` for who and when).
SKOS stays the format for reference vocabularies that drive normalisation.

## 6. Suggestion rules

Deterministic rules on profile statistics; no model call. The agent explains each suggestion in plain
words, and the person accepts, edits or drops it, one at a time (as the `mdm-model` skill does today).

| Suggests | When (all are measured, and each is stated in the `why`) |
|---|---|
| hub and its business key | a column (or a few) that is nearly unique per source, mostly filled, looks like a code, and has values found in two or more sources |
| link | an inclusion dependency: most values of a column in file X are found among a hub's key values in file Y |
| satellite | descriptive columns of one hub from one source; columns that change together go together |
| fact | a file with many rows per key, date columns and numeric measures, and columns that are links |
| grain | the smallest set of columns unique per row in the fact file |
| dimension | one per hub that a fact points to; type 2 history if the profile sees values change over time |
| data checks | datatype and required-ness from the profile (with the share of rows that break them today) |
| stewardship | see section 8 |

When the evidence is weak (for example a link found for only 60% of rows), the suggestion says so and
asks the person, instead of choosing.

## 7. Generation

From an accepted model, Concilium writes plain SQL files (DuckDB dialect; transpiled to Spark with
SQLGlot, as the engine's SQL is today; dbt models later):

- **Raw vault**: hub, link and satellite tables with a hash of the normalised business key, a load
  time and the record source; loads are insert-only, so a changed source row is a new satellite row.
  This also gives the engine a way to take updated records without a full reload.
- **Data checks**: one query per constraint, returning counts of broken rows, never their values:
  `required` → nulls; `datatype` → values that do not cast; `unique` → keys seen twice; allowed values
  → values outside the list; pattern → values that do not match.
- **Entity definitions**: one `entity.toml` per hub, for the engine (today's format).
- **Marts**: dimension views from a hub's view values and their history (`valid_from`, `valid_to`
  from when a golden value changed), and fact views that join links to **stable entity ids**, so a
  merge or a split moves fact rows through the id's aliases (MQ08).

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
answer key for MQ01-MQ10.

| File | Rows | What it holds |
|---|---|---|
| `members.csv` | about 60 | the membership system: member number, name, email, phone, joined date |
| `events.csv` | about 40 | the events system: its own id, name, email (sometimes missing), phone |
| `loans.csv` | about 300 | loans: loan id, member reference, item code, loan date, days, late fee |

Expected suggestions: hub `member` keyed by email (with a missing-key rule on name and phone for
events rows without email), hub `item` keyed by item code, link `loan_member_item`, satellites per
source, fact `loans` at grain `loan_id` with measures `days` and `fee`, dimension `dim_member` with
type 2 history. Planted hazards: two members with the same name and different emails (must not merge),
an email typed in capitals in one system, a member who changed phone (type 2 history), and loans that
point to a member who exists only in the events system (a link found for most, not all, rows).

## 10. Changes to the engine

| Change | Why |
|---|---|
| several entity types and links in one store | hubs and links |
| typed values (dates, numbers) next to the text form | facts, checks, and tolerance matching |
| new versions of a record as new rows | insert-only satellites; no full reload for updates |
| tolerance match kinds (time window, numeric tolerance) | data made of observations |
| the authorisation hook | MQ10 |

## 11. Phases

| Phase | Delivers | Accepted when |
|---|---|---|
| 1 | `concilium model suggest` on several files; the model file; the `mdl:` module; SHACL shapes for the model; the worked example | MQ01-MQ05 answer correctly on the example; a malformed model is refused by the shapes |
| 2 | several types and links in one store; typed values | the example loads into one store; CQ01-CQ16 still pass |
| 3 | generated raw vault and data checks; updates as new rows | checks report counts only; a changed row becomes a new satellite row; MQ06 |
| 4 | generated marts | MQ07, MQ08 on the example, including a merge and a split |
| 5 | stewardship dry run; tolerance match kinds | MQ09; the hook gives MQ10 |

A review after phases 2 and 4.

## 12. Open questions for the maintainer

1. TOML as the edited form and RDF as the canonical export (proposed), or RDF (Turtle) as the edited
   form?
2. Generated SQL only, or dbt models from phase 3?
3. Is a type 2 dimension per hub the default, or opt-in?
4. Should data checks block a load, or only report?
5. Which mapping standard, if any, to emit for interoperability: R2RML (so tools such as Ontop can
   read the vault as a graph), or none for now?

## 13. Related work

The pieces exist separately: Data Vault generated from metadata (AutomateDV, datavault4dbt), ontologies
mapped onto SQL (R2RML, Ontop), matching at scale (Splink), and SHACL for validation. What this design
adds is putting them in one loop with reconciliation and stewardship, and an agent that proposes the
model with its evidence while a person decides.
