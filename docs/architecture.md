# Architecture

How Concilium's parts fit together: the ontology and its shape checks, the RDF it writes, the
MDM engine, the Data Vault model, the generated dbt project and the semantic layer. The diagrams
are Mermaid (GitHub draws them). A dashed box is planned, not built yet. A module name such as
`model_dbt` is a file under `src/concilium/`, and a `.ttl` or `.rq` file is under `ontology/`.

1. [Components](#1-components)
2. [Process flow: from raw files to answers](#2-process-flow-from-raw-files-to-answers)
3. [Inside the MDM engine](#3-inside-the-mdm-engine)
4. [Where the ontology checks](#4-where-the-ontology-checks)
5. [Who may do what](#5-who-may-do-what)
6. [Interactions, one line each](#6-interactions-one-line-each)

## 1. Components

```mermaid
flowchart LR
    classDef planned stroke-dasharray: 5 5,color:#777
    classDef person fill:#fff4d6,stroke:#b38600

    subgraph IN["Inputs"]
        files["Source files<br/>CSV, Parquet, JSON lines"]
        stream["Record stream<br/>JSON lines"]
        qs["questions.md<br/>what the business asks"]
    end

    subgraph CODE["Definitions as code, kept in git"]
        entity["entity.toml<br/>key, match rules,<br/>normalisers, survivorship"]
        model["model.toml<br/>hubs, links, satellites,<br/>checks, metrics"]
        matcher["Pinned matcher<br/>Splink model + sha256"]
    end

    subgraph ONT["Ontology layer: RDF vocabularies and SHACL shapes"]
        core["core.ttl + shapes.ttl<br/>lineage, PROV-O based"]
        mdl["model.ttl + model-shapes.ttl<br/>mdl: the Data Vault model"]
        dbtv["dbt.ttl + dbt-shapes.ttl<br/>dbt: the generated project"]
    end

    subgraph MOD["Modelling"]
        prof["profile, crossprofile<br/>shapes, keys, overlaps"]
        sugg["model_suggest<br/>drafts model.toml"]
        mcheck["model check<br/>model.py to RDF, SHACL"]
        gen["model_dbt<br/>model generate"]
        dcheck["dbt_check<br/>model check --dbt"]
    end

    subgraph MDM["MDM engine"]
        mstore["model_store<br/>hubs and links as entity types"]
        eng["engine<br/>load, match, cluster,<br/>survivorship, views, queue"]
        be["backend<br/>DuckDB, one SQL dialect"]
        lin["rdf<br/>lineage as RDF"]
        stew["steward<br/>questions and decisions"]
        exp["export<br/>golden views, references,<br/>id registry"]
    end

    subgraph WH["Warehouse: generated dbt project"]
        stg["staging<br/>strict cast, normal form"]
        rv["raw vault<br/>datavault4dbt via the DuckDB shim"]
        bv["business vault<br/>control snapshot, PIT,<br/>golden satellites"]
        rec["reconciled<br/>links and ids by<br/>stable entity id"]
        sem["information marts<br/>dim_, fct_ (versioned)"]
        mf["MetricFlow semantic models<br/>and metrics"]
    end

    person(["Person: accepts the model,<br/>decides open items"]):::person

    files --> prof --> sugg
    qs --> sugg
    sugg --> model
    model --> mcheck
    mdl -. shapes .-> mcheck
    person -- accepted_by --> model
    model --> gen --> stg --> rv --> bv
    rv --> rec
    sem --> mf
    bv --> sem
    rec --> sem
    WH -- "manifest.json,<br/>semantic_manifest.json" --> dcheck
    dbtv -. shapes .-> dcheck
    model --> dcheck

    model --> mstore --> entity
    files --> eng
    stream --> eng
    entity --> eng
    matcher --> eng
    eng <--> be
    eng --> lin
    core -. shapes .-> lin
    eng --> stew
    person -- decide --> stew
    eng --> exp --> rec
    exp --> bv
```

The competency questions (SPARQL over these graphs) are in [section 4](#4-where-the-ontology-checks), and the interfaces (CLI, Python API, MCP server) in [section 5](#5-who-may-do-what).

| Part | What it is | Where |
|---|---|---|
| **Ontology** | Three RDF vocabularies: lineage (`core.ttl`, based on PROV-O), the Data Vault model (`model.ttl`, the `mdl:` terms) and the generated dbt project (`dbt.ttl`). Each comes with SHACL shapes that say what a valid graph is. | `ontology/` |
| **RDF** | Concilium writes three things as RDF graphs and validates each against its shapes: the engine's lineage, the model, and the dbt project's manifest and MetricFlow's semantic manifest joined to the model. Only definitions and metadata become RDF, never the rows of a table. | `rdf.py`, `model.py`, `dbt_check.py` |
| **Schema validation** | SHACL (pyshacl) over those graphs, plus enforced dbt contracts and data tests on the tables. The shapes check the schema, and dbt checks the data, reporting counts only. | `ontology.validate`, `*-shapes.ttl` |
| **Competency questions** | Each ontology was built from questions with definite answers, and each question is a SPARQL query that the tests run. | `ontology/queries/` |
| **Modelling** | Profile the files, draft a Data Vault model, check it against the shapes, let a person accept it, generate the dbt project, and check the project against the model. | `crossprofile.py`, `model_suggest.py`, `model.py`, `model_dbt.py`, `dbt_check.py` |
| **MDM engine** | Entity resolution and reconciliation: matching, stable entity ids, survivorship, golden views, lineage and a steward queue. Batch and incremental runs give the same result. | `engine.py`, `cluster.py`, `sql.py`, `backend.py` |
| **Data Vault** | Raw vault (hubs, links, satellites) built by datavault4dbt on DuckDB through a shim shipped with Concilium. The business vault adds the control snapshot, point-in-time tables and, from Concilium's export, a golden satellite per hub keyed by stable entity id. The reconciled layer is the only one that joins stable ids. | generated by `model_dbt.py`, `dbt/datavault4dbt_duckdb_shim` |
| **Semantic layer** | MetricFlow semantic models over the information marts (never a vault table, no view of their own; issue #41): one per dimension, over the latest version of its mart, keyed by stable entity id, with its columns as dimensions, and one per fact, with a foreign entity per role and the measures; a metric per accepted `[[metrics]]` element, computed from a fact; and the time spine. All generated, each node carrying its element's IRI, and checked against the model. A fact's semantic model is MetricFlow's bridge (junction) model, so metrics slice by each hub it joins; a metric at one hub's grain sliced by another hub's dimension through a link needs a declared pre-aggregation (#33). Data Vault bridge tables are not generated yet. | `models/semantic` in the project |
| **Interfaces** | CLI, Python API and an MCP server for agents. Agents read and propose; only a person resolves an open item. | `cli.py`, `mcp_server.py`, `steward.py` |

## 2. Process flow: from raw files to answers

```mermaid
flowchart LR
    classDef planned stroke-dasharray: 5 5,color:#777
    classDef gate fill:#e8f1ff,stroke:#2f6fd6
    classDef person fill:#fff4d6,stroke:#b38600

    A["1. Profile<br/>concilium profile FILE..."] --> B["2. Suggest<br/>concilium model suggest"]
    B --> C{"3. Model check<br/>model.toml as RDF<br/>vs model-shapes.ttl"}:::gate
    C -- violations --> B
    C -- "valid, open questions" --> D(["4. A person reviews<br/>and accepts each element"]):::person
    D --> E["5. Generate<br/>concilium model generate"]
    E --> F["6. Load the store<br/>concilium model load:<br/>match, reconcile, queue"]
    F --> G(["7. A person decides<br/>the open items"]):::person
    G --> H["8. Export<br/>concilium export"]
    H --> I["9. dbt build<br/>staging, raw vault, business vault,<br/>reconciled, marts, semantic layer"]
    E --> I
    I --> J{"10. Project check<br/>concilium model check --dbt:<br/>manifest + semantic manifest<br/>as RDF vs dbt-shapes.ttl"}:::gate
    J -- "a hand edit, a missing test,<br/>column, measure or metric" --> E
    J -- valid --> K["11. Semantic layer<br/>mf query: MetricFlow metrics<br/>by stable entity id"]
    K --> L["Answers to questions.md"]
    G -.->|next build| F
```

`concilium build` runs steps 6, 8, 9 and 10 in that order, and stops at the first that fails.

1. **Profile** reads each file as text and measures, for every column, its shape, how often it is filled, which columns could be keys, and which values two files share (in the engine's normal form and, for codes, the identifier form). It records counts only, never values unless asked.
2. **Suggest** turns the profile and `questions.md` into a draft `model.toml`: hubs from shared keys, links from references between files, satellites for the descriptive columns, checks, and metrics from the questions. Each element carries a `why` with counts, and anything it can't decide becomes an `ask` for the person.
3. **Model check** loads the model, writes it as RDF in the `mdl:` vocabulary, and validates it against `model-shapes.ttl`. Examples: every link joins two hubs; every reference names a hub key or a record id; every metric has one measure from a declared column and answers a question. A violation sends you back to the model.
4. **A person accepts** each element (`accepted_by`). Only accepted elements are generated.
5. **Generate** writes a dbt project for the accepted elements. Every model, column, source and test carries the IRI of the model element it implements.
6. **Load** derives an entity type for each hub and link from the model (`model_store`) and loads the source files into one engine store, which matches, reconciles, gives stable entity ids and queues what it can't decide.
7. **A person decides** the open items, such as possible duplicates and conflicting values. Agents may propose, never decide.
8. **Export** writes the golden views, the resolved references and the id registry to a separate file, so dbt never opens the engine's own store.
9. **dbt build** runs staging (the one strict cast, keys in normal form), the raw vault, the business vault (with the golden satellites from the export), the reconciled layer, which joins stable entity ids from the export, and the information marts. Contracts and data tests run too, then MetricFlow's own checks (`mf validate-configs`).
10. **Project check** reads dbt's `manifest.json` and MetricFlow's `semantic_manifest.json` as RDF (`dbt.ttl`), joins them to the model's RDF, and validates both against `dbt-shapes.ttl`. A model nobody declared, a dropped test, a column of the wrong type, a metric added by hand, a measure of the wrong aggregation or a dimension of the wrong type is refused by name.
11. **Semantic layer**: MetricFlow answers the metric questions (`mf query`) from the semantic models, where each hub is an entity keyed by stable entity id. When a person decides a merge or a split, the next build moves what points to those ids, so the numbers follow the decision with nothing recomputed by hand.

## 3. Inside the MDM engine

```mermaid
flowchart TB
    classDef person fill:#fff4d6,stroke:#b38600
    classDef agent fill:#eef7ee,stroke:#3a8a3a

    R["Records<br/>load_batch, add, ingest"] --> N["Normalise<br/>normalise.py, per field:<br/>text form, id, phone, date..."]
    N --> K["Block<br/>candidate pairs,<br/>max_block_size"]
    K --> M1["Deterministic rules<br/>exact, normalised keys"]
    K --> M2["Matcher evidence<br/>splink_adapter or<br/>caller's pairs"]
    M1 --> GU["Guards<br/>key, look-alike, bridge,<br/>cannot-links"]
    M2 --> GU
    GU --> CL["Cluster<br/>union-find, stable entity ids<br/>cluster.py"]
    CL --> SV["Survivorship<br/>which source wins each value,<br/>by the definition's ranking"]
    SV --> V["Golden views<br/>with history"]
    CL --> Q["Steward queue<br/>possible duplicates,<br/>conflicts, missing references"]
    SV --> Q
    V --> LG["Lineage<br/>PROV-O as RDF, rdf.py"]
    Q --> LG
    AG(["Agent via MCP:<br/>reads, proposes"]):::agent -.-> Q
    P(["Person:<br/>decides"]):::person --> Q
    Q -- decision --> CL
    Q -- decision --> SV
```

All the SQL is written once, in DuckDB's dialect (`sql.py`), and runs through `backend.py`, which locks down the connection: no network, no extension installs, no file writes. Batch and incremental runs use the same SQL over a scope of records, so they agree. A person's decision is a fact the engine keeps, with the question they were shown, and it holds across later runs.

## 4. Where the ontology checks

```mermaid
flowchart LR
    classDef gate fill:#e8f1ff,stroke:#2f6fd6

    subgraph MODEL["Model"]
        mt["model.toml"] --> mg["model graph<br/>mdl: terms"]
    end
    subgraph DBT["dbt project"]
        man["target/manifest.json<br/>+ run_results.json"] --> dg["project graph<br/>dbt: terms,<br/>each node's meta.concilium IRI"]
    end
    subgraph ENG["Engine"]
        st["store"] --> lg["lineage graph<br/>PROV-O"]
    end

    mg --> S1{"model-shapes.ttl"}:::gate
    mg --> S2{"dbt-shapes.ttl"}:::gate
    dg --> S2
    lg --> S3{"shapes.ttl"}:::gate
    mg -. "mq01-08, mq11" .-> Q1["Which hub holds a key?<br/>Which satellite holds an attribute?"]
    lg -. "cq01-18" .-> Q2["Where did this value come from?<br/>Who decided, shown what?"]
```

- **The model is checked before anything is generated:** `model check` validates `model.toml` against `model-shapes.ttl`.
- **The project is checked against the model after dbt parses it:** `model check --dbt` joins the project graph to the model graph and validates both with `dbt-shapes.ttl`. Every element of the model must have its dbt model, columns and tests, and every dbt node must trace back to an element of the model. That's how hand edits in dbt are refused. MetricFlow's semantic manifest is read too, and compared node by node and field by field with what the generator writes from the model (`dbt:ExpectedNode` against `dbt:FoundNode`): a semantic model, entity, dimension, measure or metric that is missing, added or changed in anything MetricFlow reads is named. Each generated file is also compared with the hash `concilium-generated.json` recorded, so a hand edit to the SQL is named too. A project parsed without an export fails the check unless `--vault-only`. `concilium build` then compares the engine's record counts with the warehouse's, and swaps the new warehouse in only when everything passed.
- **Lineage is checked when it's written:** `concilium run --rdf` writes the engine's lineage as RDF and validates it against `shapes.ttl`.
- **Rows are never checked with SHACL.** Rows are checked by dbt's contracts and data tests, which report counts. SHACL checks the schema and the metadata, so its cost doesn't grow with the data.

## 5. Who may do what

```mermaid
flowchart LR
    classDef person fill:#fff4d6,stroke:#b38600
    classDef agent fill:#eef7ee,stroke:#3a8a3a

    AG(["Agent<br/>MCP server"]):::agent -- "read entities, lineage,<br/>open items" --> E["Engine store"]
    AG -- "propose, with a reason<br/>(changes no view)" --> Q["Steward queue"]
    P(["Person<br/>CLI, their app, or the<br/>MCP client's question"]):::person -- "decide" --> Q
    P -- "accept elements" --> MT["model.toml"]
    Q --> E
    E -- "export: only the<br/>documented outputs" --> W["Warehouse file"]
    W --> D["dbt"]
```

- An agent can't decide or accept. When it asks to resolve an item, the MCP server asks the **person** in the client (MCP elicitation), and only their answer is recorded. `--allow-dir` limits which folders `load` and `profile` may read, `--read-only` opens the store read-only without those tools, and `--strict` (recommended beyond the tutorial) records no decision through a tool at all: it hands the person the `concilium decide` command to type (see `docs/mcp.md`).
- The export holds only the golden views, the references and the id registry, never the source records, claims, lineage or decisions.
- `accepted_by` and the person behind a decision are names the caller passes in. The authorisation hook (#8) is what will verify who they are.

## 6. Interactions, one line each

| From | To | What passes | Checked by |
|---|---|---|---|
| Source files | `crossprofile` | rows read as text | counts only, no values unless asked |
| `crossprofile`, `questions.md` | `model_suggest` | profile, questions | — |
| `model_suggest` | `model.toml` | draft elements, each with a `why` and open `ask`s | — |
| `model.toml` | RDF model graph | `mdl:` triples | `model-shapes.ttl` (SHACL) |
| Person | `model.toml` | `accepted_by` on each element | `model check` lists what isn't accepted yet |
| `model.toml` | `model_dbt` | accepted elements | refuses drafts unless `--allow-drafts` |
| `model_dbt` | dbt project | models, contracts, tests, `meta.concilium` IRIs | — |
| `model.toml` | `model_store` | entity types for hubs and links | a test checks the derivation |
| `model_store`, source files | engine | records, one store | engine guards |
| `entity.toml`, matcher | engine | rules, normalisers, survivorship (source ranking; `rank-sources` estimates one from the data), pinned model | model `sha256` |
| Engine | `backend` | canonical SELECTs | locked-down connection |
| Engine | steward queue | open items | — |
| Agent (MCP) | steward queue | proposals with a reason | changes no view |
| Person | steward queue | decisions | kept with the question shown |
| Engine | `rdf` (`concilium run --rdf`) | lineage | `shapes.ttl` (SHACL) |
| Engine | `export` | golden views, references, id registry | only the listed tables |
| `export` | dbt `reconciled`, golden satellites | stable entity ids, golden values and their records | dbt contracts and tests |
| dbt | `dbt_check` | `manifest.json`, `semantic_manifest.json`, `run_results.json` | `dbt-shapes.ttl` (SHACL) with the model graph |
| dbt `semantic` | MetricFlow | semantic models, metrics | `mf validate-configs`, `dbt-shapes.ttl` |
| `concilium build` | store, export, dbt, `dbt_check` | load, export, build, check, in order | stops at the first failure; counts only |
