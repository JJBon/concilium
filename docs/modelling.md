# Modelling several files: `concilium model`

From raw files to a **Data Vault model as code**: a `model.toml` with hubs, links, satellites, a
point-in-time table, data checks and metrics, each with the evidence behind it. Concilium
**suggests** the model from measured facts; a **person** accepts or edits each element. Nothing is
generated from a model nobody accepted. From the accepted model Concilium generates a dbt project:
the raw vault, the business vault (golden satellites by stable entity id, point-in-time tables),
the reconciled links, and a MetricFlow semantic layer whose metrics answer the model's questions,
all checked against the model through the ontology. The design, and the phases still to come
(rollups across links, #33; bridge tables; the stewardship dry run), are in
[design/modelling.md](design/modelling.md).

```
concilium profile members.csv events.csv loans.csv        # each file, then across the files
concilium model suggest members.csv events.csv loans.csv --questions questions.md --out model.toml
concilium model check model.toml                          # the form, the shapes, the files' headers
concilium model generate model.toml --out dbt             # the dbt project of the accepted model
concilium model check model.toml --dbt dbt --parse        # the dbt project against the model
concilium build model.toml --db store.duckdb --dbt dbt    # load, export, dbt build, check
cd dbt && mf query --metrics late_fees --group-by member  # a metric, by stable entity id
```

The worked example is a made-up library in [`examples/library/`](../examples/library/): its
three files, its questions, the draft `model.toml` that `suggest` writes for them, and the
answer key (`answers.json`). A second one, [`examples/invoices/`](../examples/invoices/), is a
made-up wholesaler: a customer master keyed by a tax id that other systems write with dots,
spaces or neither, invoices with lines (one item on 500 of them), credit notes and accruals that
name an invoice by its number.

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
| a **transaction link** | a file with a unique row id, a date, numbers, and columns that repeat: rows that are events, never updated (or, with no date, lines of something: two columns that point to things); its other columns, and its row id, are the payload |
| a hub of a **transaction file's id** | a transaction file whose row id other files point to (invoices, from their lines, credit notes and accruals): the hub of the thing they name, keyed by that id; a transaction file that names another one by it carries an `ask` about matching the two by amount and date (issue #22, not built), never a link type that does not exist |
| a hub of a transaction's **own id** | a transaction file that points to one hub only (a link joins two or more): its row id keys a hub of its own, with an `ask` whether it is one |
| a **hub** and its business key | a code or email column, unique per record and mostly filled, found in two or more files; with a rule for rows missing the key (a name and another column found together in both files). A key that looks personal (an email, or a name that says phone, address and the like, as for a personal attribute) is drafted `personal = ["<part>"]`, with the reason: it stays in the vault and the key crosswalk, never a column of a mart |
| a **reference** of a link | a repeating column whose values are found among a hub's key, or a record id of one of the hub's sources (`refers_to`) |
| a key's **normal form** | code-shaped values found in another file only once separators are removed (`999.000.013`, `999 000 013`, `999000013`): `normalise = { key = "id" }` on the hub (or on a `refers_to` column and the sources whose record ids it names), the counts in its `why` |
| a hub of its own | a repeating code in a transaction file found in no other file (the thing the events point to); a hub's key is, of the master file's columns, the one other files point to. A repeating column that looks personal (a contact phone) is no hub: it stays in the link's payload, drafted personal, and the link's `why` says so (issue #49) |
| a **satellite** | the descriptive columns of one hub from one source |
| **what one row is** (`one_row_per`) | on a link or satellite: of the file's columns that look like keys (codes, emails, dates, key-named integers; filled on half the rows or more), the smallest set of at most 3 that no two current rows share, among the element's own columns, the one with the most hub references first (a reference is named by its hub, a satellite's key by its parent); with none, the file's row id when it is one of the element's columns. Its `why` gives the count, and that a sample can be unique by chance |
| a **point-in-time** table | a hub with two or more satellites, or with versions |
| **information marts** | a dimension per hub (its satellites' attributes that are not personal, type 1) and a fact per link (its payload but its hub references and personal columns), section 7 |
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
one_row_per = ["member", "item", "loaned_on"]
why = "... member_ref points to member: 284 of 300 rows of loans (95%) found in members.member_no, 16 of 300 rows of loans (5%) found in events.attendee_id, 100% in any of them ..."
ask = "16 rows of loans (5%) point to events.attendee_id, not to members.member_no: are those members too ...?"
```

`one_row_per` is a draft like the rest of the element: the person who accepts the link accepts
it (with its `accepted_by`), or edits it first. On the library, a loan is drafted as one per
member, item and day; if a member may borrow the same item twice a day, that is not what one
row is, and the person says so (`one_row_per = ["loan_id"]`).

A draft passes its own `concilium model check` (open questions aside): a test runs `suggest`
then `check` on the library, the invoices example and seeded variants of both.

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
4. **The generated names**: no two elements may give one name in the generated project: a dbt
   model or seed (a satellite named `member_golden` and the hub `member`'s golden satellite
   `sat_member_golden`), a MetricFlow semantic model, or a MetricFlow measure, entity or
   dimension (MetricFlow refuses a measure name in two semantic models, and one name for two
   kinds of element). Both elements are named, for example
   `metric 'credited_per_month': its MetricFlow measure credit_note_amount_sum has the same name as the MetricFlow measure of metric 'accrued_per_month': rename one of them`.
5. It lists the open questions (`ask`, `draft`) and the elements not yet accepted.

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

- **A hub**: its records are the rows of each of its sources (of a transaction source, one
  whose transaction link joins the hub, such as invoice lines naming an item: one record per
  distinct key, record id `<source>:<key>`, with its latest `observed_at`; an item on 500 lines
  is one record), with the record id, the source's name and its `observed_at`, the business key (each source's key columns, under the key's
  names), the `when_key_missing` columns and the satellite attributes. It matches on the key in
  the engine's normal form (the identifier normal form for a key part with `normalise = "id"`),
  and on the `when_key_missing` columns for a record with no key. The
  same columns, for two records whose keys differ, make a possible duplicate **for a person**
  (a candidate rule), never a merge. Its attributes are its satellites', with their datatypes
  (the hub's order of sources first, then the most recent); a hub with no satellite shows its
  key. It keeps versions when one of its sources declares `versions`.
- **A link**: each row is its own entity (its record id is the key), its payload are its
  attributes, and each of its columns refers to the hub it points to: by record id when
  `refers_to` names the record ids of that hub's sources (compared in the identifier normal form
  when the link's `normalise` says `id` for the column), by business key otherwise (compared as
  the hub compares its key). Its
  `<link>__references` view says, for each row, which entity it points to or why none.
- A record id used by two sources of one type is refused, before anything is written.

For the library: `member` (from members and events, by email; 73 entities, one possible
duplicate queued), `item` (from the loans, by item code; 108) and `loan` (300, each with two
references that all resolve, 16 of them by attendee id). `concilium export` then writes the
golden satellites, references and id registry of all three.

## 6. Generate the dbt project

```
pip install 'concilium[dbt]'                 # dbt-core, dbt-duckdb, dbt-metricflow, pinned
concilium model generate model.toml --out dbt [--allow-drafts] [--data DIR] [--seed]
cd dbt && dbt deps && dbt build            # with --seed: dbt deps && dbt seed && dbt build
```

### Installing the dbt extra

dbt-core 1.12 depends on `dbt-core-experimental-parser` (pinned at 2.0.15), which PyPI has only
as a source package: while pip installs it, it downloads the prebuilt wheel for the machine from
dbt's GitHub releases and checks its sha256. That download is pip's only one outside PyPI, so it
fails where pip works but github.com does not: a proxy or TLS inspection that pip is set up for
and Python's own `urllib` is not, a network that allows only a PyPI mirror, or no network (the
error is "failed to download https://github.com/dbt-labs/dbt/releases/..."). It also fails on a
machine with no prebuilt wheel: there are wheels for Windows x64 (`win_amd64`), Linux (x86_64,
aarch64) and macOS, none for Windows on ARM or 32-bit Python, so on Windows use 64-bit x64
Python. Where the download fails, fetch the wheel by any means you trust, check it, and install
it first:

```
# https://github.com/dbt-labs/dbt/releases/tag/v2.0.15
#   dbt_core_experimental_parser-2.0.15-py3-none-win_amd64.whl
#   sha256 f54b4f75a75a70ae1288197b377567030b2c72713c291543e18175add0bdcf79
#   (Linux x86_64: dbt_core_experimental_parser-2.0.15-py3-none-manylinux_2_28_x86_64.whl,
#    sha256 7a97a11b2c927e69daa7e563f3d60bf2336555c76e7f8fa95c9306ab8a1dae19)
certutil -hashfile dbt_core_experimental_parser-2.0.15-py3-none-win_amd64.whl SHA256
pip install dbt_core_experimental_parser-2.0.15-py3-none-win_amd64.whl
pip install 'concilium[dbt]'
```

(`sha256sum FILE` on Linux, `shasum -a 256 FILE` on macOS.) In PowerShell and cmd, quote the
extra with double quotes or none: `pip install concilium[dbt]`.

On Windows, installing that package can fail while pip builds it in its cache folder (seen
in a field test; the likely cause is a path longer than the 260 characters Windows allows by
default). Install without the cache, or turn on long paths (the Windows setting
`LongPathsEnabled`, which needs an administrator):

```
pip install --no-cache-dir "concilium[dbt]"
```

### The project

`model generate` writes a dbt project (dbt Core on DuckDB, through `dbt-duckdb`) for the
**accepted** elements of the model, in the Data Vault form of
[datavault4dbt](https://github.com/ScalefreeCOM/datavault4dbt) 2.4.0 (Scalefree, Apache-2.0),
which `packages.yml` pins. datavault4dbt has no DuckDB support, so Concilium ships a small
shim for it (`dbt/datavault4dbt_duckdb_shim`, copied into the project): a few macros ported
to DuckDB, and one-line delegates to the PostgreSQL versions for the rest. `dbt deps` fetches
datavault4dbt from dbt Hub, so it needs the network once; nothing else does.

It refuses, and writes nothing, while an element it would generate is an `ask` or a `draft`,
naming each one; `--allow-drafts` writes a first look from the drafts (the project's
`concilium-generated.json` says so). An element nobody accepted is left out, with what depends
on it, and listed; so are Data Vault bridge tables (not generated yet: metrics need none, see
the semantic layer below) and a metric on a link's satellite.
Generating again replaces what it wrote before and removes what it no longer writes; a folder
it did not write is refused. Edit the model, not the project.

What the project holds (`concilium.model_dbt` has the details):

- `models/sources.yml`: each source file, read as text (`read_csv`, all columns as `VARCHAR`)
  from the folder in the `concilium_data` variable (the model file's folder unless `--data`).
  With `--seed`, the files are copied into the project's `seeds/` instead, for `dbt seed` to
  load (every column `VARCHAR` too, `meta.concilium` naming the source), and each source points
  at its seeded table; the staging models depend on the seeds, so a bare `dbt build` loads them
  first. It suits sample data (the tutorial's lesson 14): the project then holds what it builds
  from, and no path to the files is needed. A real system's files stay sources: generate again (with
  `--seed`) after the files change, and `dbt seed` replaces the tables; the vault is
  insert-only, so only the new rows arrive in it.
- `models/staging/`: per source, `prep_<source>` normalises the business keys (the engine's
  normal form, or with `normalise = "id"` the identifier normal form: the macro
  `concilium_ident`, written from the engine's own SQL, which tests/fixtures/ident-cases.csv
  checks against the Python normaliser) and resolves a missing key by the hub's `when_key_missing` columns
  (`key_<hub>`: only a combination that names one key), and each link column through its
  `refers_to` record ids (`ref_<link>__<column>`), **before** datavault4dbt hashes anything;
  rows of a hub's own source that still have no key are held back (`held_<source>`, a count
  in the tests), never staged. Then datavault4dbt's stage (`stg_<source>`): hash keys, hash
  diffs, load date (the load time), record source, and the source's `observed_at` as a
  column of its own.
- **Two times** (issue #34). The load date (`ldts`) is the **load time**, when the warehouse
  received the row, as in Data Vault 2.0 and datavault4dbt: one instant per load, the dbt var
  `load_time` (`YYYY-MM-DD HH:MM:SS` or a day, in UTC; `concilium build` passes its own,
  `--load-time` or the time it starts), else dbt's `run_started_at` (macro
  `concilium_load_time`). A source file holds every version of its records, so the rows of one
  load are one microsecond apart, in the order of the source's `observed_at` (then record id
  and the rest of the row): each version of a record has its own load date, in the order the
  source dated them. The **business time**, when a value was true, is the source's
  `observed_at`, kept as the column `observed_at` in staging and in every satellite of a source
  that has one (in its payload and in its hash diff, so a version dated otherwise is another
  version); a row whose `observed_at` is missing or does not cast stops the build at
  `prep_<source>` (a `not_null` test).
- datavault4dbt's **high-water mark** is on: each hub (per source, `rsrc_static`), link and
  satellite loads the staged rows newer than the latest it holds. Every row of a new load is
  newer, a late or back-dated loan or version too, so none is skipped; a satellite then leaves
  out the versions (hash key and hash diff) it already holds
  (`concilium_new_versions`), since each load stages the whole file again. A load time not
  after the warehouse's latest load would have its rows skipped: `concilium build` refuses it,
  and its check counts every staged hash key or version missing from the vault.
- A warehouse built before this (its load dates were business dates, and its satellites have
  no `observed_at`) cannot take a new load: `concilium build` names its satellites and asks for
  `--full-refresh`, which builds a new warehouse from the source files (the rows no longer in
  the files are not kept: the vault is rebuilt, not migrated). With dbt alone, `dbt build
  --full-refresh`; a satellite loaded over an old one fails its `not_null` test on
  `observed_at`.
- `models/raw_vault/`: a hub per hub (`hub_<hub>`), a link per link (`link_<link>`, or
  `nhl_<link>` for a transaction link, with its payload), and a satellite per satellite
  (`sat_<sat>_v0`, insert-only: a changed source row is a new satellite row on the next load;
  `sat_<sat>` adds the current flag).
- `models/business_vault/`: two point-in-time tables per hub of `[[business_vault]] pit`, over
  its satellites (`meta.concilium_time` says which time each answers for):
  - `pit_<hub>_business`, on **business time** (Concilium's own macro,
    `concilium_pit_business_time`; datavault4dbt's PIT has no business date): for each hash
    key, one row per range of business time (`business_from`, up to `business_to`, the end of all
    times for the last) in which none of its satellites changed, with the hash key and load date
    of each satellite's row true in it (`hk_sat_<sat>`, `ldts_sat_<sat>`, the same pointers as
    datavault4dbt's; the unknown key before a satellite's first version). A satellite row is
    true from its `observed_at` (a source without one: its load time) until the next row's; of
    two rows with one `observed_at`, the one loaded later. A table rebuilt at each build, since
    a late or back-dated row changes the past. Which version each source held on a business
    date D (lesson 14):

    ```sql
    SELECT s.phone FROM pit_member_business p
    JOIN sat_member_members_v0 s
      ON s.hk_member_h = p.hk_sat_member_members AND s.ldts = p.ldts_sat_member_members
    WHERE p.hk_member_h = ... AND p.business_from <= D AND D < p.business_to
    ```
  - `pit_<hub>`, on **load time** (datavault4dbt's, with the control snapshot: one snapshot a
    day at 00:00 UTC, from the first load to the load date, var `load_date` or the load time's
    day): what the warehouse had loaded at each snapshot, for audit; incremental, so a
    snapshot is never rewritten. A load is in the snapshots after it (the next day's on).

  With an export, the **golden satellite** of each hub (`sat_<hub>_golden`):
  Concilium's reconciled values by stable entity id, with their **golden history** in two times
  (below) and the records behind each value (`<attribute>__records`), one current row per
  entity (a test counts the others).
  **Golden history: two times** (issue #34). Each golden row has two pairs of times:

  | Time | Columns | Answers | From |
  |---|---|---|---|
  | **business time** | `business_from`, `business_to` | what was true at the sources on a day (metrics, point-in-time questions) | the sources' `observed_at` |
  | **processing time** | `valid_from`, `valid_to` | what Concilium held on a day (audit) | the time of each load (under `concilium build`, the build's load time, the raw vault's `ldts`) or of a person's decision |

  The row true at a business instant is what survivorship gives over what the sources had said
  by then: each record as its latest version observed at or before it (a record with no
  `observed_at` counts at every instant), the same rules in the same order, and the people's
  decisions in force. So the rows change only at the sources' `observed_at`. Under
  `most_recent` the later record's value is true from its `observed_at`; under
  `source_precedence` a preferred source's value is true from when it spoke, and a lesser
  source's value before that (a lesser source that speaks later changes no value, but the row
  still changes there: its rule is then `source_precedence`, not agreement). A **person's
  decision** says what was true: it holds at every instant where the claims are ones the person
  saw (the same test as now), so a conflict decided today is decided from when it began, and
  `valid_from` says when the decision was known. A period ends when anything in the row changes
  (a value, its status, rule, decision or records). An entity's first row starts at its
  earliest `observed_at` (empty when no record of it has one); before it, no source had said
  anything of it, and no row is true.

  The rows Concilium holds now (`valid_to` empty) are the business history as known now, one
  row per period, with no gap or overlap; the **current row** of an entity is the one of them
  with no `business_to`. A record that **arrives late** (observed before the ones loaded, or an
  earlier version of a record) changes the business history: the rows it changes end in
  processing time (`valid_to` set) and their successors start, and the rows it does not change
  stay as they were held, so what Concilium held on an earlier day reads as it did
  (`Engine.golden(view, as_of=day, business_at=date)`). A store made before keeps its rows,
  with no business times until each entity is next recomputed (a load that touches it, or a
  `concilium build`, which loads in full); it needs no rebuild.
- `models/reconciled/`: with `--vars '{concilium_export: export.duckdb}'` (a Concilium export:
  `concilium model load`, then `concilium export`; `concilium build` does both), each link's
  rows with the stable entity id of each hub they point to, and a transaction link's payload
  (`<link>_entities`: one row per record id, its current version in staging, so a loan the
  source corrected counts once; a `unique` check on the record id tests it here), and each hub's stable ids (`<hub>_ids`: every id Concilium gave, its
  origin, and `current_id`, the id that holds its records now), and each hub's **key
  crosswalk** (`<hub>_keys`, below). This is the only layer that joins stable ids. It, the golden satellites and the semantic layer are off without an export,
  so the vault builds without Concilium.
- `models/semantic/`: MetricFlow's time spine, and `_semantic_models.yml`, MetricFlow's
  semantic models (on the information marts) and metrics (next section). There is no view of
  its own any more: one path, raw vault, reconciled layer, marts, semantic models, metrics.
- `models/marts/`: with an export, the information marts: `dim_<name>` per accepted dimension
  and `fct_<name>` per accepted fact, versioned, with enforced contracts (section 7).
- Contracts: every vault model's columns and types, enforced by dbt. Each attribute's type comes
  from its datatype by the one strict cast rule (`concilium.datatypes`, the same as the
  profiler's and the engine's): a text that is not one fails a `concilium_casts` test, by count.
- Data tests: unique and not-null hash keys, a relationships test from each link and satellite
  to its parents, and each check's tests (`required`, `unique`, `values`), with ghost rows left
  out. Failures are counts; no failing row is stored (`store_failures` is off).
- What one row is: per link and satellite with a `one_row_per`, a `concilium_one_row_per` test
  on its source's staging (`stg_<source>`), named `<kind>_<name>_one_row_per_<names>`
  (`link_loan_one_row_per_member_item_loaned_on`): no two current rows (the latest version of
  each record id) share the hash keys of its hub references (or its parent) and its named
  columns; a satellite's and a relationship link's rows are counted once each (the same
  attributes in two records are one row of the satellite). Rows with a ghost key or a missing
  part are left out. An error, not a warning: a key smaller than one row would count every
  per-row measure more than once. datavault4dbt brings no `dbt_utils`, so the test is the
  project's own macro (`macros/concilium.sql`).
- `meta.concilium` on every model, column, source and test: the IRI of the model element it
  implements (`concilium_role` says how).
- `profiles.yml`: DuckDB with `TimeZone` set to UTC (the warehouse file is
  `$CONCILIUM_WAREHOUSE`, default `warehouse.duckdb`); dbt's usage statistics are off.
- `.gitignore`: the warehouse, the export and dbt's `target/`, `logs/` and `dbt_packages/`,
  which hold the data (the export holds every reconciled value), so a commit of the project
  carries none of it.
- `concilium-generated.json`: what was generated, and each file's content hash (its text with
  LF line ends), so the check names a generated file edited by hand; and each mart's versions,
  with the columns and types of each (section 7).

The library gives 26 models without an export and 36 with one (two golden satellites, two id
models, two key crosswalks, `loan_entities`, and the marts `dim_member`, `dim_item` and
`fct_loan`), 3 semantic models (one per mart) and 3 metrics; on a second
load with one changed member row, that member's satellite gains one row and nothing else
changes. Run dbt from the project folder: the source paths are relative to it.

### The semantic layer: MetricFlow

The semantic models and metrics are generated from the accepted model, never written by hand,
and are on the **information marts** (section 7; issue #41), never on a vault table, whose ghost
records metrics would count, and never on a view of their own: the semantic layer and a
traditional warehouse share one set of tables, so a person who queries `fct_loan_v1` in SQL and
a person who asks MetricFlow read the same rows. Each semantic model reads the latest version of
its mart, pinned (`model: ref('dim_member', v=1)`); a change that adds version 2 moves it to
version 2 at the next generate, and the older version stays for SQL consumers until its
deprecation date.

- **A semantic model per dimension** (`dim_<name>`), named after the dimension: its entity the
  hub (`member`), keyed by the **stable entity id** (`entity_id`; primary for type 1), its
  dimensions the mart's columns (a date or timestamp a time dimension, anything else
  categorical): the reconciled attributes and the business key (`item__item_code`). A key
  part named like the hub (the invoices' hub `invoice`, keyed by `invoice`) is no dimension:
  MetricFlow gives a name one kind, and the entity already groups by it. A personal attribute
  or key part (a phone, an email: `model suggest` drafts those so, with the reason) is no
  column of the mart, so MetricFlow cannot list it; it stays in the vault, the golden satellite
  and the key crosswalk. Since every fact row points to a stable id, a merge or a split
  decided by a person moves what points to it at the next build, with nothing recomputed in
  dbt (MQ08).
- **A type 2 dimension** (`history = "type2"`) is MetricFlow's slowly changing dimension: its
  entity is natural, `business_from` and `business_to` its validity window (MetricFlow 0.214,
  with dbt-metricflow 0.16, takes it; the same at the DuckDB floor), so MetricFlow joins each
  fact row to the version **true at the metric's time** (business time): a loan is under the
  member's name on the loan's date, whenever the store was built. A loan dated before any
  source said anything of its member finds no version and is under no value (grouped by the
  entity itself, `member`, it is counted as usual). `known_from` (processing time: since when
  Concilium holds the row) is a time dimension like any other. `model check --dbt` refuses a
  type 2 dimension a metric is grouped through whose validity window is not business time, by
  name (MQ17 says which time each history answers). MetricFlow allows no other entity beside a validity window, so a type 2
  dimension joins under its hub's name only, not under roles (below); the semantic model has a
  `primary_entity` of its own (`<dimension>_version`) for MetricFlow's names.
- **A semantic model per fact** (`fct_<name>`), named after the fact: a foreign entity per role
  on its role column (`member` on `member_entity_id`), which MetricFlow joins to the
  dimension's entity of that name; its text, date and timestamp columns as dimensions; and a
  measure per column and aggregation the metrics use, in time by the metric's `time`. A fact
  has no key column of its own, so its `primary_entity` is its name (`loan__loaned_on`). A
  hub the link joins twice is used under two roles (the link's columns, MQ13): each is a
  foreign entity of the fact and a `unique` entity (on `entity_id`) of the type 1
  dimension's semantic model, so the fact joins the dimension under each role
  (`payer_ref__city`). A measure is named after its link and column,
  `<link>_<column>_<aggregation>` (`loan_late_fee_sum`), since MetricFlow needs measure names
  unique across semantic models and two links can each have a column `amount`
  (`credit_note_amount_sum`, `accrual_amount_sum`); the same column summed in another time adds
  `_by_<time>`. Measures are only the metrics' inputs: what people query, the metric names,
  stay as the model declares them. (Before issue #35 a measure was `<column>_<aggregation>`,
  and two links with one column name broke the build; a project generated before then is drift
  for `model check --dbt` until it is generated again.)
- **A simple metric per `[[metrics]]` element**: its measure, the question it answers as its
  description, its `grain` as its default grain. Its meaning and name are what the model
  declares; it is computed from the fact of its link that projects its column and its time
  (the first, in the model's order): `model check` refuses a metric that no fact of its link
  projects (`measures late_fee of the link loan, and no fact of loan projects it: metrics are
  computed from the information marts; add late_fee to the columns of a fact of loan, or a
  [[facts]] of it (model suggest drafts one)`), one whose `time` is not a column of that fact,
  and one on a personal column (`measures contact_phone, which is personal: a personal column
  is never in a mart, so no metric measures it`). A metric whose fact is not accepted is left
  out, as anything whose dependency is, and `generate` lists it (`metric 'late_fees': its fact
  'loan' is not generated`); so is a metric with no `time`, since MetricFlow puts every
  measure in time by a column of its semantic model and a mart has no load time (before the
  marts, it was in time by the row's `loaded_at`). A metric on a hub's satellite is refused (by
  `model check` and `generate`): it would measure the golden satellite's current value of
  every entity, not the satellite's rows. A metric on a link is what `model suggest` drafts. A
  metric's `by` hubs are not part of the metric: they are what it can be grouped by, through
  the entities (the check makes sure they join).

Before issue #41 the semantic models were on views of their own (`<hub>_current`,
`<link>_facts`, and `<hub>_rows`, `<link>_rows` without ghost records), with two dimensions the
marts do not have, `reconciled_at` and `loaded_at` (processing times); a project generated
before then is drift for `model check --dbt` until it is generated again, and a query that
grouped by `member__reconciled_at` or `loan__loaded_at` has no such dimension now. Every metric
gives the same numbers as before (`tests/test_semantic_layer.py` compares them, and with the
engine's).

A fact's semantic model is MetricFlow's bridge (junction) model: MetricFlow joins a foreign
entity to a primary one (a left join, at most two hops) and refuses primary to foreign and
foreign to foreign as fan-out ([join logic](https://docs.getdbt.com/docs/build/join-logic)). So
metrics on loans slice by member and by item. What cannot be generated is a metric at one hub's
grain sliced by another hub's dimension through a link, such as members by borrowed item
category: that needs a declared pre-aggregation in the business vault, issue #33
(`[[rollups]]`). Data Vault bridge tables (for performance or BI) are a separate thing, not
generated yet.

Every semantic model, entity, dimension, measure and metric carries `meta.concilium`, its
element's IRI. Ask MetricFlow from the project folder, after a build from an export:

```
cd dbt
mf query --metrics loans_per_month --group-by metric_time__month --order metric_time__month
mf query --metrics late_fees --group-by member,member__name --order -late_fees --limit 5
```

MetricFlow runs on the warehouse file, offline. On the library it answers Q2 to Q4 as
`answers.json` says (`tests/test_semantic_layer.py`): 11 months of loans, 19.78 days on
average, 162.50 in late fees across 61 members. MQ16 says what each metric reads: `late_fees`
sums `fct_loan_v1.late_fee`, in time by `fct_loan_v1.loaned_on`, grouped by member through
`fct_loan_v1.member_entity_id` and `dim_member_v1.entity_id`.

To read the metrics as tables, from the command line, Python, an agent (`list_metrics` and
`metric` in the MCP server) or a BI tool, with the same refusals everywhere, see
[metrics.md](metrics.md): `concilium metrics query dbt --metric late_fees --by member__name
--grain month`. MetricFlow still writes every statement that runs.

### Build: `concilium build`

```
concilium build model.toml --db store.duckdb --dbt dbt [--export FILE] [--load-time TIME]
                [--load-date DAY] [--full-refresh] [--busy-timeout SECONDS]
```

`--load-time` (a day or `YYYY-MM-DD HH:MM:SS`, in UTC; default: now) is this build's one
instant: the engine's time for the load and the raw vault's load date. It must be after the
warehouse's latest load (else the build stops before loading, with both times); a warehouse
from before load times stops it too, named, until `--full-refresh` (see the raw vault above).
`--load-date` is the last daily snapshot of the load-time point-in-time tables (default: the
load time's day).

One build, in order, stopping at the first step that fails with a plain message (exit 1 when
dbt or the check found a problem, 2 on an error, 3 when the store stays busy past
`--busy-timeout`, default 30 s), and printing counts only.

First, before anything is loaded, the model is checked as `concilium model generate` checks it:
it must be well formed, and its elements accepted by a person. A model nobody has accepted
(a draft, as the examples are committed) stops the build with what `generate` says, exit 2:

```
error: model: the model model.toml cannot be built yet (37); nothing was loaded:
  - no hub can be generated
  - source 'customers': not accepted by a person (accepted_by)
  ...
  ... and 29 more (concilium model generate lists each one)
36 elements are not accepted by a person: a person reviews each one and sets accepted_by = "<their name>" on the ones they accept (concilium model check counts them)
```

The build never accepts an element. Then:

1. **load**: the model's files into the store (`concilium model load`): the engine matches and
   reconciles each hub, keeping people's decisions; open items are counted, never decided;
2. **export**: the store's golden satellites, references and stable ids to
   `dbt/concilium-export.duckdb` (or `--export`), which dbt reads, never the store itself;
3. **dbt build** with that export (vault, business vault, reconciled, marts, semantic; a failed data
   test stops the build, named, never with its rows), then `mf validate-configs` (skipped, and
   said, for a model with no metric). When dbt or MetricFlow fails, the message shows their
   first errors: whole while dbt parses the project (they are about its files), and once SQL
   runs, the node and the error's class only (`Runtime Error: Conversion Error`), since a
   database's own message can quote a row's values:

   ```
   error: dbt build: dbt could not build the project; dbt said:
     [WARNING] Found measure with name amount_sum in multiple semantic models with names (['credit_note'])
     [ERROR] Encountered an error: Parsing Error: Semantic Manifest validation failed.
   run dbt build in dbt for its whole output (the warehouse is the last good build's)
   ```
   A grain test that fails names the element and what the model says one row is, by count:

   ```
   error: dbt build: dbt build failed (1: link_fee_one_row_per_loan):
     - link 'fee': the model says one row per loan (one_row_per = ["loan"]), and 12 values of loan have more than one row: the declared grain is smaller than what one row is, or the source repeats rows
   dbt said:
     ...
   ```
4. **check**: `concilium model check --dbt`, semantic layer and marts included (each mart's
   built relation against its contract), and the counts: per source, the record ids in
   staging against the engine's records, per reconciled link, the rows of `<link>_entities`
   against the engine's records of that link, per dimension, its stable entities against the
   engine's entities of its hub, and per fact, its rows against its link's (a mismatch fails
   the build with both counts); and that the load skipped nothing: per source, the hash keys
   its stage holds that its hubs and links do not, and the versions (hash key and hash diff)
   its satellites do not (`satellite 'member_members': 1 version staged from members is not in
   sat_member_members_v0 (the load skipped it)`).

**All or nothing.** Steps 2 to 4 work on a copy, in `dbt/.concilium-build/`: the export goes
there, dbt builds into a copy of the warehouse (the same file name) with its own `target/`, and
only when dbt, MetricFlow and the check pass do they take the place of the warehouse, the export
and `target/`. After a failed build the folder is removed, and what a person (or MetricFlow)
sees is the last good build: its warehouse, export and `target/`, never a half-built one. The
store has loaded the files (step 1); fix the cause and build again.

The project is generated beforehand and its packages fetched once (`dbt deps`). After a person
decides an open item (`concilium decide`), the next build moves what the decision changes: on
the library, deciding that EV-025 and M0057 are one member moves M0057's 4 loans to that member
in `late_fees` (60 members, 5.75 for that one), and revising it splits them again.

### Check the project against the model

```
concilium model check model.toml --dbt dbt [--parse] [--tests]
```

dbt writes `target/manifest.json` when it parses the project. `--dbt` maps it onto RDF (the
`dbt:` vocabulary, `ontology/dbt.ttl`), joins it with the model's (the elements a generation
takes; all of them for a project generated from drafts), and checks it with the shapes in
`ontology/dbt-shapes.ttl`: every hub, link and satellite has its one dbt model with its tests,
every point-in-time table its one model on load time and one on business time (`dbt:timeKind`
`mdl:LoadTime`, `mdl:BusinessTime`, from `meta.concilium_time`; both compared node by node with
what the generator writes: materialization, time kind, columns and tests), every link and satellite depends on its parents, every `one_row_per` has
its `concilium_one_row_per` test, on the columns and the staging model it names and as an error
(removed, changed or made a warning, it is named; a grain test the model does not declare is
drift), every attribute has its
column in the type its datatype gives, every vault model enforces its contract, every check has
its tests, and every dbt node (seeds too) implements an element of the model. It also reads
MetricFlow's `target/semantic_manifest.json` onto RDF (`dbt:SemanticModel`, `dbt:Entity`,
`dbt:Dimension`, `dbt:Measure`, `dbt:Metric`) and checks, when the project was parsed with an
export: every hub has its golden satellite; every dimension and fact its one semantic model,
over the latest version of its mart; a dimension's keyed by the stable entity id (an entity
named after its hub), with a dimension of the right type per column; a fact's with a foreign
entity per role that joins its dimension's; no personal attribute or key part is a dimension or
a measure; every metric its one MetricFlow metric, of the model's aggregation of its column,
read from a column of the mart of a fact of its link, in time by its `time`, at its `grain`,
and joinable to each hub of its `by`; and every semantic node traces back to an element (MQ16
says which marts and columns each metric reads). A hand edit is named:

```
The dbt project in dbt does not match the model 'library' (3):
  - attribute 'phone' of satellite 'member_members': no column of sat_member_members_v0 implements it with the contract type VARCHAR
  - dbt model 'by_hand' (models/raw_vault/by_hand.sql): implements no element of the model (it has no meta.concilium): drift; ...
  - hub 'member': its hub model hub_member has no unique test on its hash key hk_member_h
```

and a grain test removed or changed by hand:

```
  - link 'loan': declares one row per member, item, loaned_on (one_row_per), and the dbt project has no test of it (concilium_one_row_per on stg_loans): removed by hand; edit the model and generate again
  - link 'loan': declares one row per member, item, loaned_on (one_row_per), and its test link_loan_one_row_per_member_item_loaned_on tests one row per hk_member_h on stg_loans; the model generates it on hk_member_h, hk_item_h, loaned_on of stg_loans: edit the model and generate again
```

and the command exits with 1. In the semantic layer, a metric added by hand, a measure whose
aggregation was changed or a dimension of the wrong type are named the same way:

```
  - MetricFlow metric 'fees_by_hand' (models/semantic/_semantic_models.yml): implements no element of the model (it has no meta.concilium): drift; ...
  - attribute 'joined_on' of satellite 'member_members': its dimension joined_on in the semantic model member is categorical: its datatype date needs a time dimension
  - metric 'late_fees': its MetricFlow metric late_fees measures the max of late_fee (loan_late_fee_sum); the model says the sum of late_fee
```

and a measure dropped while a metric uses it is refused by `dbt parse` itself, by name.

The semantic layer must be exactly what the generator writes. The check renders the semantic
models and metrics again from the accepted model and compares each node (semantic model,
entity, dimension, measure, metric, by kind, semantic model and name) with the one dbt parsed,
field by field: what each reads (`model`, `expr`), its type, aggregation, filters, time
dimension and grain, non-additive dimension, `fill_nulls_with`, its `meta`. A node missing,
added or changed is named (`its filter is ... in the project; the model generates none`). Each
generated file is also compared with the hash `concilium-generated.json` recorded (line ends
aside), so a hand edit to the SQL is named too: edit the model and generate again.

`--parse` runs `dbt parse` first, so the manifest is the project's as it is now; it parses with
the export's layers on (`--export FILE`, default `dbt/concilium-export.duckdb`; dbt reads only
its name), so they are checked too, and any node of the project that is disabled is named. A
manifest parsed without an export has them off: the check then fails, saying they were not
checked, unless `--vault-only` asks for the vault alone. `--tests` lists, per attribute, the data tests on it and how many rows
broke each at the last run (from `target/run_results.json`; MQ06). The Python form is
`concilium.dbt_check.check_dbt(model, directory, vault_only=False, warehouse=None)`.

The information marts are checked the same way: each version of each mart (its file,
relation, materialization, contract, latest version and deprecation date), each of its columns
(name, type, position, what it implements) and each of its tests is compared with what the
generator writes in the versions `concilium-generated.json` records; a mart added, removed or
changed by hand is named, and so is a mart whose model has no dbt model at all:

```
  - models/marts/dim_member_v1.sql: not what was generated (edited by hand): edit the model and generate again
  - dbt model 'dim_extra' (models/marts/dim_extra.sql): the model does not generate it (added by hand, or renamed): drift; ...
  - the relationships test on fct_loan_v1.member_entity_id: the model generates it, and it is not in the project's manifest (removed, renamed or disabled): edit the model and generate again
  - version 1 of the information mart dim_member (dim_member_v1): its contract_enforced is false in the project; the model generates true: edit the model and generate again
  - dimension 'item': has no dbt model in the dbt project (an information mart: dim_<name> or fct_<name>): edit the model and generate again
  - dimension 'member': the model gives dim_member the columns entity_id VARCHAR, email VARCHAR, joined_on DATE, ..., and its latest version 1 in the project has ...: generate again (a new version is added beside the old one, which stays until its deprecation date)
```

With the project's warehouse (after a build; `concilium build` always passes it), each built
relation's columns and types are compared with its version's contract:

```
  - the relation dim_item_v1 as built: its columns and types is [["entity_id", "VARCHAR"], ["item_code", "VARCHAR"], ["extra", "INTEGER"]] in the warehouse; the model generates [["entity_id", "VARCHAR"], ["item_code", "VARCHAR"]]: build again (concilium build): the relation is not what the project builds
```

## 7. Information marts

Some consumers query tables directly (SQL users, BI tools that do not read a semantic layer).
For them a model declares **information marts**: dimensions from golden hubs, facts from links.
MetricFlow's semantic models are on the same marts (section 6), so both read one set of tables.
They are projections of the model, never a second source of truth, and never designed by hand
(issue #41; the rules are in [the design](design/modelling.md), section 15). `model suggest`
drafts them, a person accepts them like any other element, `model check` checks them, MQ13 and
MQ14 answer them, and `model generate` writes each accepted one as a dbt model (below, "What is
generated"); MQ15 says which versions implement each.

`model suggest` drafts, on the library (`examples/library/model.toml`; the `why`s shortened):

```toml
[[dimensions]]
name = "member"
hub = "member"                      # one hub of the model
view = "current"                    # its golden view (every hub of a model has one: current)
columns = ["name", "joined_on", "signed_up_on"]   # attributes of the hub's satellites
history = "type1"                   # or "type2": every golden row, not only the current one
why = "the hub member's reconciled attributes, one column per name as its golden view current reconciles them: name (from member_members and member_events), joined_on (from member_members), signed_up_on (from member_events); 1 personal attribute left out (phone): ...; history type 1 (the current golden row of each entity), the default: type 2 (every golden row) is opt-in (are these the columns consumers need?)"

[[dimensions]]
name = "item"
hub = "item"
view = "current"
columns = []                        # a hub with no satellite: its stable entity ids only
history = "type1"
why = "the hub item has no satellite: its dimension holds its stable entity ids only; used by the fact loan; ..."

[[facts]]
name = "loan"
link = "loan"                       # a link or a transaction link
columns = ["loan_id", "loaned_on", "days", "late_fee"]   # its payload (or its satellites')
why = "the transaction link loan at its grain: one row per member, item and loaned_on (the link's one_row_per); its columns loan_id, loaned_on, days and late_fee; it uses the dimension member as member (through member_ref) and item as item (through item_code) (are these the columns consumers need?)"
```

The rules of the draft:

- **A dimension per hub**, named after it, on its golden view `current`, with `history =
  "type1"` (type 2 is the person's choice). Its columns are its satellites' attributes, in their
  order, each name once (the golden view reconciles an attribute by name, whatever satellite it
  came from). A name that any of them marks `personal` is left out, and the `why` says how many
  were; a hub with no satellite gets `columns = []`, its stable entity ids only.
- **A fact per link** (and transaction link), named after it. Its columns are its payload
  columns and its satellites' attributes (`satellite.attribute` where a name is in more than
  one), but the link's references to its hubs, which the fact uses through their dimensions,
  and personal ones. On the invoices, `invoice_no` is both the invoices' row id and the link
  `invoice_customer`'s reference to the hub `invoice`, so the fact `invoice_customer` has
  `issued_on`, `due_on` and `total`, and its `why` says `invoice_no` is left out. The `why`
  names the grain (the link's `one_row_per`) and the roles it uses each dimension under.
- Nothing is accepted and there is no `ask`: as for `one_row_per`, the question for the person
  is in the `why` (are these the columns consumers need?). The draft passes the shapes below: a
  test runs `suggest` then `check` on both examples and seeded variants.

- **A dimension** is one golden view of one hub: one row per entity (by stable entity id), and
  its columns are attributes of the hub's satellites as the golden view reconciles them, one
  value per name whatever satellite it came from (`name` above is from both `member_members`
  and `member_events`; MQ14 says which). So a dimension's columns are attribute names alone,
  never `satellite.attribute`. `history = "type2"` keeps each period of the entity's business
  history, keyed by entity and `business_from` (the golden history's business time, section 6).
  Every golden satellite keeps that history, so any hub can have a type 2 dimension.
- **A fact** is one link at the link's grain: one row of the fact is one row of the link (its
  `one_row_per`, MQ12), so a fact declares no `one_row_per` of its own. Its columns are the
  link's payload columns or its satellites' attributes (`satellite.attribute` where a name is in
  more than one). It uses a dimension for every hub its link joins, under a **role**: the hub's
  name, or the link's `from` column when the link joins the hub more than once (a `transfer`
  from `payer_tax_id` to `payee_tax_id`, both customers, uses the dimension customer as
  `payer_tax_id` and as `payee_tax_id`).

The loader refuses what is not a projection (`'days * 2' is not a column name: a mart only
projects the model's columns ...`), a dimension column named by satellite, a column twice, a
`history` other than `type1` or `type2`, and a `one_row_per` on a mart. The model shapes
refuse, by name:

| Rule | Refused with |
|---|---|
| projection only | `dimension 'member': projects late_fee, which is not an attribute of a satellite of the hub member ...`; `fact 'loan': projects name, which is not a payload column of the link loan or an attribute of one of its satellites ...` |
| no personal attribute | `dimension 'member': projects phone, which member_members marks personal: a personal attribute is never a column of a mart ...` (a dimension or a fact) |
| every hub a fact uses has a dimension | `role 'item' of fact 'loan': uses the hub item, which has no dimension in the model: every hub a fact's link joins needs one ...` |
| conformed: one dimension per hub and golden view | `dimension 'member': is one of two dimensions of the hub member on the golden view current (the other is member_again) ...`, and the fact that could use either |
| a golden view the hub has | `dimension 'member': projects the golden view confirmed_only, which Concilium does not keep of the hub member ...` |
| distinct roles | `fact 'loan': uses two of its link's hubs under one role member ...` |
| a dimension of a hub, a fact of a link | `dimension 'item': is a dimension of something that is not a hub of the model ...`; `fact 'loan': is a fact of something that is not a link of the model ...` |
| the grain is the link's | a fact with its own `one_row_per` (loader), or `mdl:oneRowPer` on a fact (`declares what one row is ..., and only a link or a satellite can`) |

In the RDF form a dimension is an `mdl:Dimension` (`mdl:dimensionOf` its hub, `mdl:goldenView`,
`mdl:history`, `mdl:materialized`, `mdl:projects` each satellite attribute it shows) and a fact an `mdl:Fact`
(`mdl:factOf` its link, `mdl:projects`, and per hub its link joins an `mdl:usesDimension`
`mdl:DimensionRole` with `mdl:role`, `mdl:reference` and `mdl:dimension`). Each hub has its
golden views (`mdl:goldenView`, an `mdm:View`). Marts are elements like the others: each has
its `why`, and a person accepts it (`accepted_by`).

### What is generated

With an export (the marts read the golden satellites and the reconciled links, so they are off
without one, as those are), `model generate` writes, in `models/marts/`:

- **`dim_<name>`** per accepted dimension: one row per stable entity id, its current golden row
  (type 1); with `history = "type2"`, each period of each entity's business history as
  Concilium holds it now, with `business_from` and `business_to` (business time: when it was
  true at the sources) and `known_from` (processing time: since when Concilium holds it; every
  row of the dimension is held now, so there is no `known_to`: what Concilium held before is in
  `sat_<hub>_golden`, with its `valid_to`). Its columns, in order: `entity_id`,
  (`business_from`, `business_to`, `known_from`,) the hub's business key, one column per part, named as
  in `business_key`, then the columns the model projects, from `sat_<hub>_golden`. A dimension
  with `columns = []` still has `entity_id` and the business key.
- **`fct_<name>`** per accepted fact: one row per row of its link (a transaction link: each
  record, from `<link>_entities`; a relationship link: each hash key, with the stable ids of its
  latest record), the stable entity id of each hub the link joins, named by its role
  (`member_entity_id`, `item_entity_id`; a link joining a hub twice gives two, by the role of
  each), then the columns the model projects (a satellite's from its current row). Nothing is
  computed: a column is a vault column, renamed at most.

Each is a **view** by default; `materialized = "table"` on the dimension or fact builds a table
instead, rebuilt in full at each build. `materialized = "incremental"` is refused by the loader:
an incremental mart needs the engine's change set (the entities a merge, split or decision
changed, issue #32), since a load date misses them.

**The key crosswalk**, `models/reconciled/<hub>_keys` for every hub (with an export, like the
rest of the reconciled layer), is where a consumer finds every key a source gives an entity:
one row per record of the hub (each source's record in its current version; a transaction
source's records are its distinct keys, `loans:B-0001`, as the engine reads them), with

| Column | What |
|---|---|
| `entity_id` | the stable entity id that holds the record now: a merge or a split moves it at the next build (from the export's `<hub>__entities`) |
| `source` | the record's source |
| `record_id` | its record id (unique with `source`: a `concilium_unique_rows` test) |
| the key's parts | as the source gives them, trimmed; none for a record keyed by `when_key_missing` |
| `observed_at` | when the source said so (its `observed_at`) |

A personal key part is marked `concilium_personal: true` in its column's meta, and the model's
meta says so too: the crosswalk holds it, as the vault does, for the consumers allowed to see
it. It is not a mart (no `dim_` or `fct_` name, no versions); `model check --dbt` compares it
node by node like a mart (the model, each column, each test).

**The business key a dimension shows** is chosen by survivorship, like any golden value, with
the rules the hub's golden attributes use (`source_precedence` over the hub's `sources` in
their order, then `most_recent`, each only while the candidates still differ). A hub with no
satellite (`item`) keeps its key as its golden attribute, so its dimension shows that value. A
hub with satellites does not (its key is not one of its attributes, and making it one would
change the entity's definition, and so every store already loaded), so the project has
`models/reconciled/<hub>_business_key`, one row per stable entity id, chosen from the key
crosswalk: the records' keys are compared in the hub's normal form, and the key of the
representative record (the latest, then the greatest record id) is kept, as the engine keeps a
golden value's text. A record keyed by `when_key_missing` claims no key. Keys that still differ
after both rules give none, as a golden value in conflict does. A **personal key** (a hub's
`personal` names its parts) is never shown: the dimension has the stable entity id and the
key's other parts, if any. On the library the member key, an email, is personal (`model
suggest` drafts it so), so `dim_member` shows `entity_id` and the member's attributes only, and
there is no `member_business_key`; the emails are in `member_keys`. Were the key not personal,
each member would show its latest record's email, since a member's records agree on it in the
normal form (after a person merges two records with different emails, `members` wins): Olga
Fernlow's would be `OLGA.FERNLOW@EXAMPLE.NET`, from her events record, later than her members
one, as her golden `name` is chosen.

**How a fact references a dimension**: by the stable entity id, `<role>_entity_id` =
`dim_<dimension>.entity_id`, a `relationships` test each (conformed dimensions: a hub's one
dimension, under as many roles as the link gives it). For a type 2 dimension the fact carries
the entity id only: join it to the dimension row true at a time of your choice
(`business_from <= t AND (business_to IS NULL OR t < business_to)`, or `business_to IS NULL`
for now), as MetricFlow does with the metric's time. The model declares no event date per
fact, so the mart builds no as-of join of its own.

**Contracts and tests.** Every mart enforces its contract: its columns, in order, and their
types from the model's datatypes (the same rule as the vault's), so dbt refuses a build whose
SQL gives another column or type. `meta.concilium` on the mart and every column names the
element it implements (the dimension or fact, the hub's key part, the satellite or link
attribute, the role). The tests: `entity_id` unique and not null (type 2: `entity_id` not
null, and unique with `business_from`, `concilium_unique_rows`; `business_from` is empty only
for an entity no source gave a time); each role column a
`relationships` test to its dimension; and a fact inherits its link's `one_row_per` as
uniqueness of its columns (`concilium_unique_rows`, rows with a part missing aside) when it
projects all of them. Failures are counts.

**Versions.** Every mart is a versioned dbt model from version 1: the relation a consumer
queries is `<model>_v<n>` (`dim_member_v1`), and `ref('dim_member')` is the latest.
`concilium-generated.json` records each version's contract (its columns and types). When the
model changes a mart's columns or types, `model generate` adds version `n + 1` beside the
others; the one it replaces is kept as it was, with a `deprecation_date` 90 days from the
generation (`--deprecation-days N`), in UTC with its offset (`2027-04-01T12:00:00+00:00`). An
older version keeps its columns and types: a column whose type changed is cast back to the
recorded one, so a version never changes in place. The next `model generate` after its
deprecation date removes it, and `--retire dim_member_v1` removes it now; the latest version is
never retired. A version that needs a column the model no longer gives (or now marks personal)
stops `model generate`, naming the version, its date and `--retire`. A change of
materialization is no new version (the contract is the same).

A type 2 dimension generated before business time (issue #34) has `valid_from` and `valid_to`
(processing time); the next `model generate` adds a version with `business_from`,
`business_to` and `known_from`, and MetricFlow moves to it. The older version keeps its columns
and its meaning: each current golden row Concilium held, over processing time. No column name
changes meaning between versions, so a consumer of `dim_member_v1.valid_from` reads what it
read before.

**After a merge or a split**, the next build rebuilds the marts from the golden satellites and
the reconciled links, so they show the history as restated: a fact's rows move to the kept
entity after a merge and back after a split (as `late_fees` does).

## The model file

| Section | Keys |
|---|---|
| `[model]` | `name`; `questions` (the questions file, relative to the model file; at most 64 kB); `base` (the absolute IRI the RDF form uses; default `urn:concilium:model:<name>/`) |
| `[[sources]]` | `name`, `file`, `record_id` (a column or a list), `observed_at`, `versions` (for a source with one row per version of a record: the column that orders them, which is `observed_at`; `model suggest` sets it when the record id repeats), `columns` (`plain_name = "the file's column name"`, for columns whose name is not plain), `normalise` (`record_id_column = "id"`: references to its record ids compare them in the identifier normal form) |
| `[[hubs]]` | `name`, `business_key` (columns), `sources` (those whose rows carry the key), `key_columns` (per source, when named otherwise: one column per part of the key, in its order), `when_key_missing`, `entity`, `normalise` (`key_part = "id"`: the key is compared in the identifier normal form, letters and digits only, upper case; the engine's text normal form otherwise), `personal` (parts of the business key about a person, an email or a phone: they stay in the vault and the key crosswalk `<hub>_keys`, marked personal, and are never a column of a mart) |
| `[[links]]` | `name`, `hubs`, `kind` (`relationship` or `transaction`), `from = { source, columns }` (one column per hub, in order), `refers_to` (per column, the `source.column` record ids it holds), `normalise` (per `refers_to` column, `"id"`: as the sources of those record ids say; a column that holds a hub's key is compared as the hub's key is), `payload` (`column = "datatype"`), `personal` (payload columns that are never a dimension), `one_row_per` (what one row is: hubs it joins, a `from` column for a hub it joins twice, and payload columns; not the metric's time `grain`) |
| `[[satellites]]` | `name`, `parent` (a hub or link), `source`, `attributes` (`column = "datatype"`), `personal` (attributes about a person, a phone or an email: never a dimension of the semantic layer), `one_row_per` (its parent and attributes: a multi-active satellite names the attribute that tells its rows apart) |
| `[[business_vault]]` | `pit` (hubs), `bridges` (`{ name, links }`) |
| `[[dimensions]]` | `name`, `hub`, `view` (its golden view: `current`, the default and the one every hub has), `columns` (attributes of the hub's satellites, by name; `[]` for its stable ids only), `history` (`type1`, the default, or `type2`), `materialized` (`view`, the default, or `table`); no expression, no personal attribute (section 7) |
| `[[facts]]` | `name`, `link`, `columns` (the link's payload columns or its satellites' attributes, `satellite.attribute` where a name is in more than one), `materialized` (`view`, the default, or `table`); its grain is its link's, and it uses a dimension for every hub its link joins (section 7) |
| `[[metrics]]` | `name`, `question`, `measure = { link or satellite, column, agg }`, `time`, `grain`, `by` |
| `[[checks]]` | `target` (`element.attribute`), `datatype`, `required`, `unique`, `values` |

Every element may carry `why`, `answers` (question ids), `ask`, `draft` and `accepted_by`.
Hub, link, attribute and metric names are lower-case letters, digits and single underscores,
starting with a letter and ending with a letter or a digit: MetricFlow takes no other, and the
semantic layer is named after them (`model suggest` drafts such names from any header).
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
answer, and each element's evidence and who accepted it. MQ12 (`mq12.rq`) says what one row
of a link or satellite is, from the model alone: each part of its `one_row_per`, a hub
reference (and its column), its parent, or one of its columns. `tests/test_model_suggest.py`
checks them against the library's answer key. MQ06 (the data tests on each attribute, and how many rows broke
each) and MQ11 (the dbt nodes that implement each element, and any node that traces back to
none) run on the model's graph joined with its dbt project's (`concilium.dbt_check.joined_graph`;
`ontology/queries/mq06.rq`, `mq11.rq`); `tests/test_model_dbt.py` checks them on the library.
On the project parsed with an export, MQ04 also names each metric's MetricFlow metric, measure
and semantic model; MQ07 (`mq07.rq`) says where a hub attribute's reconciled value is on a date
and from which records (the golden satellite's value, records and validity columns, its
dimension, and the point-in-time table on business time for each source's version on a
business date); MQ08
(`mq08.rq`) says, for a hub, which link rows and metrics follow a merge or a split and through
which stable id (`<hub>_ids.current_id`, `<link>_entities.<column>__entity_id`, the fact's role
column `fct_<fact>.<role>_entity_id` and its semantic model's entity); MQ11 covers the semantic
models and metrics; MQ16 (`mq16.rq`) says which marts and columns each metric reads (its
measure's and its time's column in the fact's mart, and for each hub of its `by` the fact's
role column and the dimension's entity id). The rows themselves stay
in the warehouse: `tests/test_semantic_layer.py` runs the SQL and `mf query` the queries point
to, through a merge and a split.
MQ13 (`mq13.rq`) says which dimensions a fact uses, under which roles and through which column
of its link, and MQ14 (`mq14.rq`) which satellite or link each column of a dimension or fact
comes from and whether any of it is personal, both from the model alone (section 7;
`tests/test_marts.py` and `tests/test_marts_suggest.py` check them against the library's answer
key, on the marts `model suggest` drafts).
