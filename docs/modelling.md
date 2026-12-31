# Modelling several files: `concilium model`

From raw files to a **Data Vault model as code**: a `model.toml` with hubs, links, satellites, a
point-in-time table, data checks and metrics, each with the evidence behind it. Concilium
**suggests** the model from measured facts; a **person** accepts or edits each element. Nothing is
generated from a model nobody accepted. The design, and the phases still to come (the dbt project,
the business vault, MetricFlow metrics), are in [design/modelling.md](design/modelling.md).

```
concilium profile members.csv events.csv loans.csv        # each file, then across the files
concilium model suggest members.csv events.csv loans.csv --questions questions.md --out model.toml
concilium model check model.toml                          # the form, the shapes, the files' headers
```

The worked example is a made-up library in [`examples/library/`](../examples/library/): its
three files, its questions, the draft `model.toml` that `suggest` writes for them, and the
answer key (`answers.json`).

## 1. Questions first

Write the questions the data must answer in `questions.md`, one per line, numbered:

```
Q1: Who are our members?
Q2: How many loans do we make each month?
Q3: How long do loans last on average?
Q4: How much do we charge in late fees, by member?
```

Every element of the model should answer one (MQ05 asks which). Metrics exist only because a
question asks for one: without `--questions`, `suggest` drafts none.

## 2. Profile across the files

`concilium profile FILE FILE...` profiles each file as `concilium profile FILE` does, then across
them, in counts and shares only (no values unless `--examples`):

- each column's **shape and datatype**: date or timestamp, integer, `decimal(p,s)`, email, code,
  name, category, text. A datatype is suggested only if every non-empty value casts to it
  strictly (see [The model file](#the-model-file)); otherwise the column stays `text` and its
  check says how many values would cast;
- a column whose name is not a plain name (`Member No`, `E-mail`) is kept under one
  (`member_no`, `e_mail`), and the source's `columns` table records the file's own name; no
  column is dropped without saying so;
- **unique row ids**: a column, or a pair; when the pair is an id and a time
  (`member_no + updated_at`), the rows are **versions** of a record, and the columns that changed,
  and which changed together, are counted;
- **inclusions**: how many distinct values of a column are found in a column of another file,
  compared in the engine's normal form (lower case, punctuation as spaces), with how many were
  found only in that form; where a column is found in several files, the share found in any.
  Inclusions are measured on every distinct value of the files, not on the sample. Only
  candidate pairs are compared (columns of compatible shapes that look like ids or keys,
  small whole-number ids included), at most 2000 pairs, the likeliest first; the output says
  how many pairs were left out, and of which kinds;
- **pairs found together**: a name and another column whose combination is in two files.

## 3. Suggest a draft

`concilium model suggest FILE... [--questions questions.md] [--name NAME] [--out model.toml]`
applies deterministic rules to that profile (no model call, no network):

| Suggests | When |
|---|---|
| a **transaction link** | a file with a unique row id, a date, numbers, and columns that repeat: rows that are events, never updated; its other columns are the payload |
| a **hub** and its business key | a code or email column, unique per record and mostly filled, found in two or more files; with a rule for rows missing the key (a name and another column found together in both files) |
| a **reference** of a link | a repeating column whose values are found among a hub's key, or a record id of one of the hub's sources (`refers_to`) |
| a hub of its own | a repeating code in a transaction file found in no other file (the thing the events point to) |
| a **satellite** | the descriptive columns of one hub from one source |
| a **point-in-time** table | a hub with two or more satellites, or with versions |
| a **metric** (a draft) | a question asking "how many", "how much", "total" or "average", matched by its words to a measure of a transaction link, its date and grain ("each month") and its hub ("by member") |
| **checks** | each attribute's datatype and whether it is filled on every row today |

Every element has a `why` with the evidence (MQ05's answer). Where the evidence is weak, the
element carries an `ask` instead of a silent choice; for example, on the library:

```toml
[[links]]
name = "loan"
hubs = ["member", "item"]
kind = "transaction"
from = { source = "loans", columns = ["member_ref", "item_code"] }
refers_to = { member_ref = ["members.member_no", "events.attendee_id"] }
payload = { loan_id = "text", loaned_on = "date", days = "integer", late_fee = "decimal(8,2)" }
why = "... member_ref points to member: 284 of 300 rows of loans (95%) found in members.member_no, 16 of 300 rows of loans (5%) found in events.attendee_id, 100% in any of them ..."
ask = "16 rows of loans (5%) point to events.attendee_id, not to members.member_no: are those members too ...?"
```

Metrics are marked `draft = true`: a question's meaning cannot be measured. A question that asks
for a rate (two measures) or matches no one measure is listed for the person instead.

The MCP server offers the same as the `model_suggest` tool (files from `--allow-dir` only; it
returns the TOML and writes nothing).

## 4. Review with a person, then check

The `mdm-model` skill walks through the draft one element at a time: the element, its `why`, its
`ask` if any; the person accepts, edits or drops it. On each element they accept, **the person**
sets `accepted_by = "<their name>"`; an agent never does. Then:

```
concilium model check model.toml [--data DIR] [--rdf model.ttl]
```

1. **The form**: the TOML parses, each table has only known keys of the right types (a
   `ConfigError` names the element and the key).
2. **The model**: it is mapped one to one onto RDF (the `mdl:` vocabulary,
   [ontology/model.ttl](../ontology/model.ttl)) and validated by SHACL shapes
   ([ontology/model-shapes.ttl](../ontology/model-shapes.ttl)): every hub has a business key;
   every link joins two or more hubs that exist; every satellite has exactly one parent that
   exists; every attribute has a datatype; every metric measures a declared column of a
   transaction link or satellite and answers a question in the questions file; every element
   has evidence. Violations are printed in plain words, for example
   `reference 2 of link 'loan': joins a hub that is not in the model ('itme')`, and the command
   exits with 1.
3. **The files**: the headers of the source files (at the paths in the model, relative to the
   model file, or the files of those names in `--data DIR`) are read, no values, and every record
   id, observed_at, key column, link column and attribute the model names must be one of their
   columns. A file that cannot be found is said in a note, and its columns are not checked.
4. It lists the open questions (`ask`, `draft`) and the elements not yet accepted.

`--rdf` writes the RDF form whole or not at all (a temporary file, then a rename).

## 5. Load the files into one store

```
concilium model entities model.toml [--out DIR] [--check]
concilium model load model.toml --db store.duckdb [--rebuild]
```

Each hub is an entity type Concilium reconciles, and each link is one too. `model entities`
writes their definitions next to the model, as `<type>.entity.toml` (or the file a hub's
`entity` names); they are derived from the model, so edit the model and generate them again
(`--check` writes nothing and exits with 1 if a file differs; a test does this for the library).
`model load` reads every source file and loads each type into one store, hubs first, with
`load_batch` (it replaces a type's records and keeps people's decisions), and prints counts per
type: records, entities, open conflicts and candidates, versions, and the references that point
to no entity, by status. No values. The Python form is `concilium.model_store.load(model, db)`.

How the model becomes entity types (`concilium.model_store` has the details):

- **A hub**: its records are the rows of each of its sources, with the record id, the source's
  name and its `observed_at`, the business key (each source's key columns, under the key's
  names), the `when_key_missing` columns and the satellite attributes. It matches on the key in
  the engine's normal form, and on the `when_key_missing` columns for a record with no key. The
  same columns, for two records whose keys differ, make a possible duplicate **for a person**
  (a candidate rule), never a merge. Its attributes are its satellites', with their datatypes
  (the hub's order of sources first, then the most recent); a hub with no satellite shows its
  key. It keeps versions when one of its sources declares `versions`.
- **A link**: each row is its own entity (its record id is the key), its payload are its
  attributes, and each of its columns refers to the hub it points to: by record id when
  `refers_to` names the record ids of that hub's sources, by business key otherwise. Its
  `<link>__references` view says, for each row, which entity it points to or why none.
- A record id used by two sources of one type is refused, before anything is written.

For the library: `member` (from members and events, by email; 73 entities, one possible
duplicate queued), `item` (from the loans, by item code; 108) and `loan` (300, each with two
references that all resolve, 16 of them by attendee id). `concilium export` then writes the
golden satellites, references and id registry of all three.

## The model file

| Section | Keys |
|---|---|
| `[model]` | `name`; `questions` (the questions file, relative to the model file; at most 64 kB); `base` (the absolute IRI the RDF form uses; default `urn:concilium:model:<name>/`) |
| `[[sources]]` | `name`, `file`, `record_id` (a column or a list), `observed_at`, `versions` (for a source with one row per version of a record: the column that orders them, which is `observed_at`; `model suggest` sets it when the record id repeats), `columns` (`plain_name = "the file's column name"`, for columns whose name is not plain) |
| `[[hubs]]` | `name`, `business_key` (columns), `sources` (those whose rows carry the key), `key_columns` (per source, when named otherwise: one column per part of the key, in its order), `when_key_missing`, `entity` |
| `[[links]]` | `name`, `hubs`, `kind` (`relationship` or `transaction`), `from = { source, columns }` (one column per hub, in order), `refers_to` (per column, the `source.column` record ids it holds), `payload` (`column = "datatype"`) |
| `[[satellites]]` | `name`, `parent` (a hub or link), `source`, `attributes` (`column = "datatype"`) |
| `[[business_vault]]` | `pit` (hubs), `bridges` (`{ name, links }`) |
| `[[metrics]]` | `name`, `question`, `measure = { link or satellite, column, agg }`, `time`, `grain`, `by` |
| `[[checks]]` | `target` (`element.attribute`), `datatype`, `required`, `unique`, `values` |

Every element may carry `why`, `answers` (question ids), `ask`, `draft` and `accepted_by`.
Datatypes: `text`, `integer`, `decimal(p,s)` with 1 <= p <= 38 and 0 <= s <= p, `date`,
`timestamp`, `boolean`; the loader and the shapes refuse any other (`bigint`, `double`,
`decimal(5,9)`). A text casts to one only strictly: integers are digits with an optional sign;
decimals have at most p - s digits before the point and s after it, with no exponent; dates are
ISO 8601 `YYYY-MM-DD`; timestamps are ISO 8601 date-times, and one with an offset (`Z`, `+05:00`,
`-08`) is converted to UTC, one without is taken as UTC; `infinity`, `epoch`, `24:00` and zone
names are refused; booleans are `true`/`false`, `t`/`f`, `yes`/`no`, `y`/`n`, `1`/`0`. The rules
are in `concilium.datatypes`.
Aggregations use MetricFlow's names: `count`, `count_distinct`, `sum`, `average`, `min`, `max`,
`median`, `sum_boolean`.

## Competency questions

The modelling layer answers MQ01-MQ05 (listed in
[ontology/competency-questions.md](../ontology/competency-questions.md)) as SPARQL queries over
the model's RDF form (`ontology/queries/mq01.rq` ... `mq05.rq`): the hubs and their keys, the
links and their columns, which satellite holds an attribute, the metrics and the questions they
answer, and each element's evidence and who accepted it. `tests/test_model_suggest.py` checks
them against the library's answer key.
