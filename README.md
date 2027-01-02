# Concilium

*Concilium* is Latin for an assembly or council: the place where the sources meet and agree.

**Concilium** is an ontology-driven master data management (MDM) engine for Python: import it, point it at your own tables and run it on your own compute. It profiles your data, drafts a Data Vault model checked against an ontology, generates the dbt project, and reconciles records into stable entities with lineage and a queue for the decisions a person must make. It uses record-linkage libraries such as Splink rather than replacing them. Four independent reviews are in [docs/reviews/](docs/reviews/), with their findings and fixes in PROGRESS.md.

The modelling approach is a **Graph-Governed Data Vault**, built for agents: reconciled master data that an agent can reason over through MCP, where every table follows Data Vault and dimensional conventions and the knowledge graph proves it at every build. The structure is standard Data Vault 2.0 (an insert-only raw vault of hubs, links and satellites, and a business vault on top); the business vault is where records are reconciled. In a traditional vault, master data comes from a separate MDM system and a same-as link maps duplicate keys to one chosen key. Here the MDM runs inside the vault: matching, survivorship, the steward's decisions and their lineage produce stable entity ids that survive merges and splits, and golden satellites keep the history of the reconciled view. Context flows from the ontology to the data: one ontology, accepted by a person, defines what each thing means and how it may be used, and checks every layer from the raw vault to the marts and metrics. Tools for agents to query the graph are on the roadmap (#46). See [docs/design/modelling.md](docs/design/modelling.md), section 1.

**Status:** alpha. The API and file formats may still change; known issues are listed below, and
what is done is in [PROGRESS.md](https://github.com/JJBon/concilium/blob/main/PROGRESS.md).
**Roadmap:** [open issues labelled `roadmap`](https://github.com/JJBon/concilium/issues?q=is%3Aissue+is%3Aopen+label%3Aroadmap).

## What it does

Given source records about the same kind of thing from several systems, the engine:

1. **blocks** records on a business key (and on weaker keys when the business key is missing);
2. **matches** them with declared rules (exact key, normalised comparison), comparing each field
   in the normal form of its **named normaliser** (Unicode, accents, transliteration, legal
   forms and abbreviations from SKOS vocabularies in [`vocab/`](https://github.com/JJBon/concilium/tree/main/vocab/), names, dates, phones,
   identifiers, ISBNs); a field with no named normaliser is compared in the **built-in text
   normal form**: Unicode NFC, lower case, and every run of characters that are not letters,
   marks or digits (of any script: Latin, Greek, Cyrillic, CJK and others) to one space, so
   "Ωμέγα" and "ΩΜΈΓΑ" agree while "Bäcker" and "Böcker" stay two names (accent folding is a
   choice: the `fold_accents` step in a named normaliser); a **key guard** keeps a shared key from merging records whose other
   details strongly disagree, a **look-alike guard** keeps a rule or a model from merging
   records whose names strongly disagree while their address and phone agree (a business
   centre, a parent and its subsidiary), and a record with no key that matches two different
   keys is asked about, not merged;
   optionally, a **probabilistic tier** that takes **match evidence from a matcher** instead of
   scoring pairs itself: a **Splink** model trained once with `concilium splink-train`, kept in
   git and pinned by its hash, which the engine runs through a thin adapter
   (`pip install 'concilium[splink]'`: Splink's own `predict()`, and `predict_between` plus
   `predict_within` for added records), or the pairs table of any other matcher
   (`record_id_l, record_id_r, match_probability`, passed with `pairs=`); above one threshold
   (0.99, unless a validation record on held-out labelled data, in the Splink model file or a
   pinned sidecar from `concilium validate-matcher`, measured a lower one) a pair merges, with
   the matcher, its version, the model's hash, the probability and the threshold in the
   lineage, between the two a person is asked, with the comparison levels as the reason; a
   Splink model's blocking is counted before it runs and refused above the definition's limits;
   a matcher is a reviewed rule, never an agent's judgement;
3. **clusters** matched records into entities, with **stable entity ids** (a merge keeps the
   oldest id, the others become aliases) and a person's "different" enforced as a
   **cannot-link** constraint (see [docs/state.md](https://github.com/JJBon/concilium/blob/main/docs/state.md));
4. applies **survivorship rules per attribute** (a correction supersedes, confirmed beats proposed,
   source precedence, most recent, the value **most sources** give (optionally weighted by
   source trust), and **ranked sources** from a ranking estimated from agreement between sources
   with `concilium rank-sources`, pinned by its hash); a tie is never broken silently: it stays a
   conflict for a person;
5. builds **several views** over one lineage (for example `current` and `confirmed_only`), instead
   of one "golden record"; each view has a **golden satellite** (`<type>__golden_<view>`): one
   row per stable entity id per change, valid from and to, with each value in its declared
   datatype (text, integer, decimal, date, timestamp, boolean) next to its text, and pointers to
   its records and decision; `concilium export` writes them to a separate DuckDB or Parquet file
   for a warehouse (dbt) to read;
6. records **lineage** for every value: which source records and which rule or decision produced it;
7. puts what no rule settles (**conflicts**, possible duplicates) in a **steward queue**,
   grouped and paged; a person's decision holds for the claims they decided on: a new or
   changed value reopens the question (with the earlier decision beside it), and a survivorship
   rule never overturns it silently.

It runs in **batch** (a whole table) and **incrementally** (one new record: only the affected
entity is recomputed), and both give the same result on the same data, up to the naming of
entity ids (which depends on arrival order; see [docs/state.md](https://github.com/JJBon/concilium/blob/main/docs/state.md)); a randomised
differential test checks it. Every public operation is one transaction, under one writer at a
time. Several entity types share one store (each its own tables, ids, queue and definition), and
a field may **refer to another type**, by record id, business key or entity id: the reference is
resolved to the stable entity id and follows merges and splits (`<type>__references`).

The vocabulary for all of this is a small OWL/RDFS ontology in [`ontology/`](https://github.com/JJBon/concilium/tree/main/ontology/), reusing
W3C PROV-O for lineage, with SHACL shapes that check every export. Lineage can be exported as RDF.

## Thesis: MDM as code

- The ontology, entity definitions, match rules, survivorship rules and SHACL shapes are **files in
  git**. A change is a pull request, and **CI runs the benchmark as a regression test**.
- **Agents do the stewardship work; people make the decisions.** An agent may explain a conflict and
  propose an answer, but resolving a conflict needs `decided_by` a person, and the question the
  person was shown is recorded. A model's answer is stored as a proposal only.
- Repeated decisions should become **proposed rule changes** (agent, then rule PR, then review,
  then CI, then merge). What runs in production stays deterministic code.
- Measured by accuracy against known answers, cost per reconciled record, and the time from "a new
  kind of conflict" to "a rule in production".

## Engine, not platform

- **No connectors.** It reads whatever the backend reads (Parquet, CSV, database tables, object
  storage). Bring your own pipelines.
- **No steward console, no hosted service.** The interface is a Python API, a small CLI
  (`concilium`) and an MCP server for agents (`concilium mcp`, with `concilium[mcp]`).
- **Backends:** DuckDB (in-process), the only one that runs. Spark: planned; the SQL is
  transpile-checked only (each SELECT is transpiled to Spark SQL with
  [SQLGlot](https://github.com/tobymao/sqlglot) and parsed back in a test; nothing has run on
  Spark). See [docs/backends.md](https://github.com/JJBon/concilium/blob/main/docs/backends.md).
- **Domain-neutral core.** Domain knowledge (codes, mappings, example data) belongs in
  configuration: entity definitions and SKOS vocabularies. The examples here use small generated
  "organisation" and "product" records.

## Architecture

Concilium has two halves that share one ontology. **Modelling** turns raw files into a checked
Data Vault model and a generated dbt project. The **MDM engine** reconciles the records into
entities with stable ids, golden values, lineage and a queue for people. Every definition is
code (TOML in git), and every definition and generated artefact is checked as an RDF graph
against SHACL shapes. Rows are checked by dbt's contracts and tests, never by SHACL. The full
picture, with every interaction, is in [docs/architecture.md](docs/architecture.md).

```mermaid
flowchart LR
    classDef planned stroke-dasharray: 5 5,color:#777
    classDef person fill:#fff4d6,stroke:#b38600
    classDef gate fill:#e8f1ff,stroke:#2f6fd6

    files["Source files<br/>and streams"]

    subgraph ONT["Ontology: RDF vocabularies + SHACL shapes"]
        core["lineage<br/>core.ttl, PROV-O"]
        mdl["Data Vault model<br/>model.ttl"]
        dbtv["dbt project<br/>dbt.ttl"]
    end

    subgraph MOD["Modelling"]
        sugg["profile + suggest"] --> model["model.toml"]
        model --> mcheck{"model check"}:::gate
    end

    subgraph MDM["MDM engine"]
        eng["match, cluster,<br/>survivorship, views"] --> queue["steward queue"]
        eng --> lin["lineage"]
        eng --> exp["export"]
    end

    subgraph DBT["Generated dbt project"]
        stg["staging"] --> rv["raw vault<br/>datavault4dbt"] --> bv["business vault<br/>PIT, golden satellites"]
        rv --> rec["reconciled<br/>stable entity ids"]
        bv --> sem["semantic layer<br/>MetricFlow"]
        rec --> sem
    end

    person(["Person"]):::person
    agent(["Agent, MCP"])

    files --> sugg
    files --> eng
    person -- accepts --> model
    model -- generate --> stg
    model -- "entity types" --> eng
    exp --> rec
    DBT -- manifest --> dcheck{"model check --dbt"}:::gate
    model --> dcheck
    mdl -.-> mcheck
    dbtv -.-> dcheck
    core -.-> lin
    agent -- "read, propose" --> queue
    person -- decides --> queue
```

```mermaid
flowchart LR
    classDef planned stroke-dasharray: 5 5,color:#777
    classDef gate fill:#e8f1ff,stroke:#2f6fd6
    classDef person fill:#fff4d6,stroke:#b38600

    A["profile"] --> B["model suggest"] --> C{"model check<br/>SHACL"}:::gate
    C --> D(["person accepts"]):::person --> E["model generate"]
    D --> F["model load<br/>reconcile"] --> G(["person decides<br/>open items"]):::person --> H["export"]
    E --> I["dbt build"]
    H --> I
    I --> J{"model check --dbt<br/>SHACL"}:::gate --> K["MetricFlow metrics<br/>by stable entity id"]
```

| Component | Role | Code |
|---|---|---|
| Ontology and RDF | vocabularies for lineage, the model and the dbt project; definitions and metadata become RDF graphs | `ontology/`, `rdf.py`, `model.py`, `dbt_check.py` |
| Schema validation | SHACL shapes over those graphs; SPARQL competency questions; dbt contracts and tests on the data | `ontology/*-shapes.ttl`, `ontology/queries/` |
| Modelling | profile, suggest, check, generate, check the project | `crossprofile.py`, `model_suggest.py`, `model_dbt.py` |
| MDM engine | matching, stable ids, survivorship, golden views, lineage, steward queue | `engine.py`, `cluster.py`, `sql.py`, `backend.py`, `steward.py` |
| Data Vault | raw vault and business vault, by datavault4dbt on DuckDB through a shipped shim | generated project, `dbt/datavault4dbt_duckdb_shim` |
| Semantic layer | MetricFlow semantic models on the information marts and metrics generated from the model, keyed by stable entity id, checked against it; `concilium build` runs load, export, dbt and the check | `models/semantic`, `build.py` |
| Interfaces | CLI, Python API, MCP server (agents propose, people decide) | `cli.py`, `mcp_server.py` |

## Quick start

From PyPI (Python 3.11 or later):

```bash
pip install concilium              # the engine and the concilium command
pip install 'concilium[mcp]'       # optional: the MCP server for agents (concilium mcp)
pip install 'concilium[splink]'    # optional: the Splink adapter (the probabilistic tier)
pip install 'concilium[dbt]'       # optional: dbt, dbt-duckdb, MetricFlow (concilium model generate)
```

Concilium is for Linux, macOS and Windows (a CI job runs the whole suite on Windows). In PowerShell
or cmd, drop the single quotes (`pip install concilium[dbt]`). The dbt extra
downloads one wheel from dbt's GitHub releases while it installs (`dbt-core-experimental-parser`);
where github.com cannot be reached, see "Installing the dbt extra" in
[docs/modelling.md](https://github.com/JJBon/concilium/blob/main/docs/modelling.md).

```python
from concilium import Engine, EntityType, Model, Person

# An entity type: which column is what, the business key, the match rules, and how each
# attribute's value is chosen. Usually a TOML file (EntityType.from_toml); see the example in
# the repository, examples/organisations/entity.toml.
organisation = EntityType.from_dict(
    {
        "entity": {"name": "organisation"},
        "fields": {"record_id": "record_id", "source": "source", "observed_at": "updated_at"},
        "key": {"fields": ["registry_id"]},
        "match_rules": [
            {"name": "exact-key", "kind": "exact", "fields": ["registry_id"]},
            {"name": "normalised-key", "kind": "normalised", "fields": ["registry_id"]},
        ],
        "attributes": {
            "name": {"survivorship": ["most_recent"]},
            "founded_year": {"survivorship": ["source_precedence"]},
        },
    }
)
engine = Engine(organisation)  # in memory; a file: Engine(organisation, DuckDBBackend("s.duckdb"))
engine.add_records(  # made-up records; engine.load_batch("records.csv") reads a file
    [
        {
            "record_id": "r1",
            "source": "registry",
            "registry_id": "REG-001",
            "name": "Alder Bakery",
            "founded_year": "1998",
            "updated_at": "2026-01-10",
        },
        {
            "record_id": "r2",
            "source": "crm",
            "registry_id": "reg 001",
            "name": "ALDER BAKERY LTD",
            "founded_year": "1999",
            "updated_at": "2026-02-01",
        },
    ]
)

# Open conflicts and possible duplicates, each with what the sources say
item = next(i for i in engine.steward_queue() if i["kind"] == "conflict")
# An agent may propose, with a reason. A proposal changes no view.
proposal = engine.propose(
    item["item_id"],
    value="1998",
    proposed_by=Model("my-agent"),
    reason="The registry is the authoritative source for founding dates.",
)
# Only a person resolves, and the question they were shown is kept. Call this from the
# application the person uses, for that person; an agent never calls it (see docs/mcp.md).
engine.resolve(
    item["item_id"],
    value="1998",
    accepts=proposal,
    decided_by=Person("steward-1"),
    question="The registry says 1998 and the CRM says 1999. Which founding year is right?",
)
engine.view("current")  # values, with the rule or decision behind each
engine.lineage("current", engine.entity_of("r1"), "name")  # the records behind a value
engine.to_rdf().serialize("lineage.ttl")  # PROV-O lineage, valid against the SHACL shapes
```

The command line: `concilium run entity.toml records.csv --db state.duckdb --queue` loads a
file in batch and prints the queue; `concilium profile FILE`, `concilium model`,
`concilium ingest`, `concilium decide` and `concilium mcp` are described below and in
[docs/](https://github.com/JJBon/concilium/tree/main/docs).

The tutorial, the example data and the benchmark are in the repository, not in the package:

```bash
git clone https://github.com/JJBon/concilium && cd concilium
uv venv && uv pip install -e '.[dev,splink]'   # splink: the Splink adapter (lesson 5)
pytest
concilium run examples/organisations/entity.toml examples/organisations/records.csv
```

## Agents: the MCP server

`pip install 'concilium[mcp]'` adds `concilium mcp`, an MCP server for one database and one
entity type: an agent such as Claude Code can load and add records, read the queue, explain
items, values and entities, and propose answers with a reason. It **cannot decide**: `resolve`
asks the person through the client's prompt (MCP elicitation), with the options from the
claims, and only their answer is recorded, as the person the server was started for
(`--person`), never a name from a tool call. A client that cannot ask gets the
`concilium decide` command for the person to run. With `--strict` (recommended beyond the
tutorial) no tool records at all: `resolve` returns that command for the person to type. See
[docs/mcp.md](https://github.com/JJBon/concilium/blob/main/docs/mcp.md), with a `.mcp.json` example for the tutorial data.

## BI tools: the PostgreSQL gateway

`concilium serve DBT_DIR` lets Power BI, Excel, Tableau, Metabase, Superset, DBeaver or psql
read a build's metrics as PostgreSQL tables in a schema `metrics`, read-only. It computes
nothing: each query is read into a MetricFlow request, and MetricFlow writes the warehouse
SQL; a query it cannot map exactly (a `COUNT`, a `SUM` of an average, a join) is refused with
a hint. It listens on 127.0.0.1 by default; another address needs TLS and a users file
(`concilium serve --users FILE --add-user NAME`). Power BI and Excel need a certificate the
client trusts (your organisation's CA, or mkcert). See
[docs/gateway.md](https://github.com/JJBon/concilium/blob/main/docs/gateway.md).

## New data and streams

`concilium profile FILE` looks at a raw file before there is a definition for it: per column,
how often it is filled, distinct values, lengths, dates and format patterns (`AA9 9AA`), then a
suggested record id, source, time, business key and match pair, each with its reason. It shows
no values unless asked (`--examples K`) and calls no model; the `mdm-model` skill and lesson 13
use it to write a definition with a person. `concilium ingest --jsonl -` adds JSON lines from a
stream in micro-batches, one transaction each; the engine connects to no broker, so pipe a
consumer into it. See [docs/ingest.md](https://github.com/JJBon/concilium/blob/main/docs/ingest.md).

## Several files: a Data Vault model

`concilium model suggest members.csv events.csv loans.csv --questions questions.md` profiles the
files together (shapes and datatypes, unique row ids and versions, which values of one file are
found in another, in the engine's normal form) and drafts a `model.toml`: hubs and their business
keys, transaction links for files of events, satellites, a point-in-time table, information
marts (a dimension per hub, a fact per link), data checks, and draft metrics for the questions
that ask for a count, sum or average. Every element has a `why` from the measured evidence;
weak evidence becomes an `ask` for the person instead of a choice.
`concilium model check model.toml` maps the model onto RDF (the `mdl:` vocabulary) and checks it
with SHACL shapes (every hub has a key, every link joins hubs that exist, every metric measures a
declared column and answers a question, every element has evidence), then the columns it names
against the source files' headers, in plain words. The person
accepts each element; the `mdm-model` skill goes through them one at a time. The worked example
is a made-up library in `examples/library/`. `concilium model load model.toml --db store.duckdb`
then loads every file into one store, an entity type per hub and link, with definitions derived
from the model (`concilium model entities` writes them). See
[docs/modelling.md](https://github.com/JJBon/concilium/blob/main/docs/modelling.md).

`concilium model generate model.toml --out dbt` (with `pip install 'concilium[dbt]'`) writes a
dbt project of the accepted elements only: staging with missing keys and references resolved
first, then hubs, links, satellites and the point-in-time table with datavault4dbt 2.4.0 and a
small DuckDB shim shipped with Concilium, contracts typed by the same strict cast rule as the
engine, data tests that report counts, `meta.concilium` on every node, and, with an export, a
golden satellite per hub and each link row's stable entity ids, the information marts, and the
MetricFlow semantic models on them and the metrics of the model's `[[metrics]]`, keyed by stable
entity id. It refuses while an
element is an `ask` or a `draft`. `concilium model check model.toml --dbt dbt` reads dbt's
manifest and MetricFlow's semantic manifest as RDF and checks them with SHACL against the model,
so a hand edit that drops a test or a column, adds a metric or changes a measure is refused by
name. `concilium build model.toml --db store.duckdb --dbt dbt` runs the load, the export, `dbt
build` and that check in order; after a person decides a merge, the next build moves the
metrics with it.

## What the numbers mean

- **Generated benchmark** (`bench/run.py`): data from this repository's own generator; the
  rules were written knowing it.
- **Trap set**: a trap set written by a separate agent; not blind (its README lists the
  variants). The second trap set is a second seed from the same generator, not a held-out
  set.
- **Public datasets** (`bench/public.py`: Febrl, Splink's fake_1000, Book): the probabilistic
  numbers come from a Splink-trained model, scored by Splink through the adapter, with the
  engine's thresholds and guards after it; Splink's own reference result is shown beside them.

## Known issues

An alpha: these are known, and tracked for the next releases.

- **One node, tens of thousands of records.** On a synthetic store of organisations (one machine,
  DuckDB in memory), `load_batch` takes about 0.7 s for 5,000 records and 3 s for 80,000, and
  incremental batches of 100 about 3 to 4 ms per record. The queue and explain calls read the
  open candidates, conflicts and decisions into Python on each call. Millions of records, or a
  busy live stream, are not tested.
- **Records are immutable by default.** A source that updates a record in place is taken with a
  full `load_batch` (decisions are kept, and reopened where a value they decided on changed), or,
  with `[intake] versions = true`, as a new version of the record with a later `observed_at`
  (every version is kept in `<type>__record_versions`; the latest is the record). Versions do not
  work with a probabilistic matcher yet, and there is no delete path.
- **The golden satellites keep transaction time**: a row is valid from the operation that made
  it, not from the sources' `observed_at`; batch and incremental runs agree on the current rows,
  not on their history.
- **`Engine.resolve` (the Python API) accepts any text with the normal form of a claimed value**,
  and the view then shows that text. The CLI and the MCP server offer only the claimed values.
- **Intake is lenient in the Python API.** `Engine.add_records` ignores fields the definition does
  not read (so a misspelt column name is not reported; `concilium ingest` names them). A
  timestamp that does not parse is still kept empty, so that record never wins `most_recent`, but
  it is no longer silent: it is counted (`stats()["unparsed_observed_at"]`), listed by record id
  (`Engine.intake_issues()`) and warned about (`IntakeWarning`), never with its text. A value
  that does not cast to its attribute's declared datatype keeps its text and is counted per
  attribute in the same way (`Engine.cast_failures()`).
- **Model, ranking and term-frequency files are read twice**, once to check their SHA-256 and once
  to parse them.
- **The person guard is a convention, not a security boundary**: a process that can write the
  database, or run `concilium decide`, can record a decision (see docs/mcp.md).

## Learn MDM with an agent

New to master data management? [`tutorial/`](https://github.com/JJBon/concilium/tree/main/tutorial/) is a 14-lesson course on a small,
made-up story dataset (40 records about the businesses of a fictional town, from three sources,
with an answer key). Open [Claude Code](https://claude.com/claude-code) in this repository and
say **"teach me MDM"**: the `mdm-tutor` skill teaches one step at a time, you run each command
yourself, and it asks a question after each idea. Other skills in [`.claude/skills/`](https://github.com/JJBon/concilium/tree/main/.claude/skills/)
explore your own (synthetic) data, walk the steward queue with you (the agent suggests, you
decide), and change a rule and measure it. The last lesson goes from a model of three made-up
library files to a data vault: you accept the model, Concilium generates the dbt project, dbt
seeds the sample data and builds it, and one command resets the tutorial to its default.
Without Claude, read
[`tutorial/README.md`](https://github.com/JJBon/concilium/blob/main/tutorial/README.md) and follow the lessons in order.

## A library, not a service

This is a software library for reconciling records. It is **not offered as a hosted service**
and gives no advice about the records it reconciles. Anyone who deploys it is responsible for
their own use, data protection, security, and any regulatory obligations. Each deployment chooses
its own models (if any) under its own data rules.

## Threat model (short)

| Asset | Threat | What the engine does | What the deployer must do |
|---|---|---|---|
| Source records (may be personal data) | Disclosure through logs, exports, issues | Never logs record values; no network calls; examples are synthetic | Protect the database file and exports; never post real data in issues |
| Master views | Silent wrong merge or overwrite | Every value has lineage; conflicts are queued, never merged silently | Review the steward queue |
| Steward decisions | An agent or model resolves a conflict on its own | `resolve` requires `decided_by` a person and the question shown; model output is a proposal only; the MCP server records only the person's answer to the client's prompt, as the person it was started for, and refuses a tool call naming a person | Authenticate the person behind `decided_by`; keep agent credentials apart from people's; never let a client answer prompts by itself; a remote MCP server must take the person from the authenticated session |
| Rules and ontology | A malicious or careless rule change | Rules are files; shapes and tests run in CI | Require review on rule changes; run the benchmark in CI |
| Configuration | SQL injection through entity definitions or model files | Field names are validated as identifiers; model files (Splink's settings, which hold SQL) are pinned by hash and run by Splink on a connection with external access, extension loading and configuration changes off, as every engine connection is; a pairs table is checked row by row | Treat entity definitions, models and matchers as code |
| Models in the loop | Records sent to a third-party model | The engine calls no model | Choose models under your data rules |

## Licence

Apache-2.0. See [LICENSE](https://github.com/JJBon/concilium/blob/main/LICENSE) and [NOTICE](https://github.com/JJBon/concilium/blob/main/NOTICE). Contributions are accepted under the
Developer Certificate of Origin; see [CONTRIBUTING.md](https://github.com/JJBon/concilium/blob/main/CONTRIBUTING.md).
