# Progress

A short log of what is done and what is next. Newest first.

## Next, after 0.3.0a1

1. **An authorisation hook.** `authorize(person, action, resource)`, called before every read,
   suggestion and decision (CLI, Python and the MCP server), so the application decides who may
   do what: the person, a delegate the person granted (with a scope and an expiry), an agent
   (read and suggest, never decide). The engine stays neutral; the application plugs in its
   policy engine (Cedar, Amazon Verified Permissions, a Ranger PDP or its own code). A refusal
   changes nothing and says which action was refused. Each decision records the grant it was
   made under, and the RDF export shows a delegate with `prov:actedOnBehalfOf`. Default: allow,
   as today, so nothing changes for one person on one machine.
2. **Cumulative, derived and ratio metrics in the model (#64)**: rolling windows, running totals,
   period-over-period and ratios, defined once and computed by MetricFlow, so every reader gets
   the same number.
3. **A split's absorbed entity id (#32)**: after a split it still resolves to the kept entity;
   incremental marts wait for this.

## 2027-01-02: the PostgreSQL gateway for BI tools (#57, #63)

- **`concilium serve DBT_DIR`**: a built project's metrics over the PostgreSQL protocol, read-only,
  as one table per metric in the schema `metrics`, for Power BI, Excel, Superset, Metabase,
  DBeaver and psql. It reads a tool's SQL with SQLGlot into a metric query and MetricFlow writes
  every statement that runs; what can't be one (`COUNT(*)`, a sum of an average, joins, window
  functions, undeclared or personal columns, writes) is refused with a PostgreSQL error code
  and a hint, and nothing runs.
- **Protocol**: TLS (a certificate you give, or a self-signed one for tests), SCRAM-SHA-256 or
  cleartext sign-in from a users file of salted hashes (`--add-user`), simple and extended query
  protocol, text and binary results, cancel, a connection limit. It listens on 127.0.0.1 by
  default; another address needs TLS and a users file. Power BI and Excel check the certificate
  when encryption is on: use one Windows trusts. [docs/gateway.md](docs/gateway.md).
- **Checked by hand on the library example**: Npgsql 4.0.10 on Windows (the driver of Power BI
  and Excel), psql 16, pgjdbc 42.7.5, Npgsql 8.0.6 and Superset 6.1 (bar, big number, monthly
  line, a time range; its own rolling mean, running total and time comparison work on the
  returned rows) give the numbers `mf query` gives. Excel and Power BI themselves are not yet
  checked.

## Reading metrics: the core of the gateway and the agents' metric tools (#57 layer 1, #46)

- **`concilium.metrics.MetricService`**: a built project's metrics as tables, one per metric (its
  entities, dimensions and `metric_time` at each grain, typed by binding MetricFlow's SQL;
  whether it adds up), and a metric query (metrics, group-by columns with a grain, filters,
  order, limit) answered by MetricFlow on the warehouse, attached read-only with external
  access off. **MetricFlow writes every statement that runs**: a compile-only SQL client hands
  MetricFlow's renderer for the engine the query, and nothing here writes metric SQL.
- **The same refusals everywhere**, by name and with nothing run: an undeclared metric or column
  (with close names), a personal attribute (checked against the model by IRI and name), a filter
  that is more than comparisons of declared columns with values, what MetricFlow refuses, and
  everything while `model check --dbt` fails (the model given, or the one beside the project).
- **Builds:** each answer names its build (the generated manifest's hash, dbt's build time);
  `reload()` switches to a newer build once `concilium build` has swapped it in, and a query
  already running finishes on the old one. Several threads may query at once (measured: 17 ms
  a lone query with the warehouse opened for it, 1.6 ms held open, 0.9 ms a query from six
  threads).
- **`concilium metrics list|query`** and the MCP tools **`list_metrics`** and **`metric`**
  (`concilium mcp --dbt DIR`), read-only, on the same core; the PostgreSQL front end (layer 2)
  builds on it. Tests: every library metric equals `mf query` and the engine's numbers.
  [docs/metrics.md](docs/metrics.md).

## 0.3.0a1 (2027-01-02): information marts, metrics on them, and bitemporal history

An alpha: the API and file formats may still change. Python 3.11-3.13, Linux, macOS and Windows.

- **Information marts (#41):** `model suggest` drafts a dimension per hub and a fact per link;
  `model generate` writes each accepted one as a versioned dbt model with an enforced contract
  (`dim_<name>`, `fct_<name>`; a view, or a table with `materialized = "table"`): a dimension is a
  golden hub and its satellites by stable entity id (Type 1 or Type 2), a fact a link with one
  `<role>_entity_id` per dimension. A changed contract adds a version beside the old one, which
  is deprecated (`--deprecation-days`, `--retire`). No calculations in a mart: the engine computes.
- **Personal business keys and the key crosswalk:** `personal = [...]` on a hub keeps a key out of
  every mart; `<hub>_keys` maps each source record to its current entity id. `model suggest`
  drafts personal-looking keys as personal and no longer drafts a hub on a repeating phone (#49).
- **One path to the metrics:** MetricFlow's semantic models are on the marts; the semantic views
  are gone. Every metric gives the numbers it gave before, and the engine's own.
- **What one row is (#40):** `one_row_per` on links and satellites, tested in dbt.
- **Bitemporal history (#34):** the raw vault's load date is the load time (the high-water mark is
  back on, and `concilium build` checks that no row was skipped); a point-in-time table on load
  time and one on business time; the golden history keeps business time (`business_from`,
  `business_to`: true at the sources) beside processing time (`valid_from`, `valid_to`: held by
  Concilium); Type 2 marts and MetricFlow's validity use business time, so a metric by a Type 2
  dimension's attributes puts each event under the version true at its date.
- **Checks:** `model check --dbt` and `concilium build` compare marts, key crosswalks,
  point-in-time tables, semantic models and metrics with the model, node by node, and the built
  relations and counts with the engine's.
- **Breaking:**
  - A warehouse built by 0.2.0a1 needs one `concilium build --full-refresh` (its load dates were
    business dates); a dbt project generated by 0.2.0a1 is drift until generated again.
  - The semantic views (`<hub>_current`, `<link>_facts`, `<hub>_rows`, `<link>_rows`) and the
    `reconciled_at` / `loaded_at` dimensions are gone: query the marts' semantic models.
  - `business_from` and `business_to` are reserved attribute names.
- **Not yet:** incremental marts wait for the engine's change set (#32); tools for agents to
  query the graph are #46 (the metric tools are in since #63).

## 2027-01-01: the raw vault on load time, a point-in-time table on business time (#34, track A)

The raw vault's load date (`ldts`) is now the **load time**, as in Data Vault 2.0 and
datavault4dbt: one instant per load (the dbt var `load_time`, macro `concilium_load_time`;
`concilium build` passes its `--load-time`, default the time it starts, which is also the
engine's time for the load), one microsecond apart per row in the order of the source's
`observed_at`, so each version of a record keeps its own load date in the order the source
dated it. `observed_at` is a column of staging and of every satellite of a source that has one,
in its payload and its hash diff. datavault4dbt's high-water mark is back on (no more
`disable_hwm`; per source on a hub, `rsrc_static`): every row of a new load is newer than what
is loaded, a back-dated loan or version too; a satellite leaves out the versions it already
holds (`concilium_new_versions`), since each load stages the whole file again.

- **Two point-in-time tables per hub.** `pit_<hub>` stays datavault4dbt's, now on load time
  (what the warehouse had loaded at each daily snapshot, for audit). `pit_<hub>_business` is
  Concilium's own (`concilium_pit_business_time`; datavault4dbt's PIT has no business date): per
  hash key, ranges of business time (`business_from`, `business_to`) in which no satellite changed,
  with the same pointers (`hk_sat_<sat>`, `ldts_sat_<sat>`); a table rebuilt at each build.
  Lesson 14 asks M0007's phone as of 1 and 15 June 2026 from it and gets the same two phones.
- **Checks.** `concilium build` refuses a load time not after the warehouse's latest load (the
  high-water mark would skip its rows) and a warehouse built before this (its satellites have
  no `observed_at`), by name, before anything is loaded; `--full-refresh` builds a new
  warehouse from the files. After dbt, its counts include that the load skipped nothing: every
  hash key a source staged is in its hubs and links, every version in its satellites
  (`build.vault_gaps`). A test loads a back-dated member version and a back-dated loan in a
  second load: both arrive at the second load's time with their `observed_at`, the business-time
  table changes, every earlier vault row is unchanged, and a third load adds nothing.
- **Ontology.** `mdl:TimeKind` with `mdl:LoadTime` and `mdl:BusinessTime` (`model.ttl`);
  `dbt:timeKind` from `meta.concilium_time` (`dbt.ttl`); the dbt shapes want one point-in-time
  model of each time kind per `[[business_vault]] pit`, and `model check --dbt` compares both
  node by node (materialization, time kind, columns, tests). MQ07 names the business-time one.
- **Release notes.** A warehouse built by an earlier version needs one full refresh
  (`concilium build --full-refresh`, or `dbt build --full-refresh`): its load dates were
  business dates. The library now gives 26 models without an export, 36 with one.

## 2027-01-01: golden history in business time (#34, track B)

The golden history keeps two times. **Business time** (`business_from`, `business_to`): when a
golden row was true at the sources, for metrics and point-in-time questions. **Processing
time** (`valid_from`, `valid_to`, as before): when Concilium held it, for audit. The row true at
a business instant is what survivorship (the same rules, the people's decisions in force) gives
over what the sources had said by then, each record as its latest version observed at or
before it; so `most_recent`, `source_precedence` and the others need no rule of their own, a
decision holds from when its conflict began (`valid_from` says when it was known), and batch
and incremental runs agree. The engine runs its survivorship once over every (entity, instant)
pair (the benchmark's batch load about 25% longer, an incremental record about 45%). The rows
held now are the business history as known now; the current row is the held one with no
`business_to` (`Engine.golden(view, business_at=, as_of=)`). A late record, or a late version
(which now recomputes its entity), ends the rows it changes and starts their successors; the
rows held before stay as they were. A store made before opens as it is (no
`DefinitionChanged`): its rows have no business times until each entity is recomputed.
`business_from` and `business_to` are reserved attribute names.

A type 2 dimension's mart gets a new version: each period of the business history held now,
with `business_from`, `business_to` and `known_from` (processing time: since when Concilium
holds the row); the version before keeps `valid_from` and `valid_to` and its meaning. Type 1
is unchanged (its current row). MetricFlow's validity window is business time, so a metric
grouped by a type 2 dimension's attributes puts each event under the version true at its date:
a test renames three members midway and compares every metric, in total, by member and by
name, with the engine's numbers from the export alone (also at the dbt floor). The ontology
names both kinds (`mdl:TimeKind`, `mdl:BusinessTime`, `mdl:ProcessingTime`; each time column's
kind by its role, `dbt:TimeRole`); the golden satellite must keep both, `model check --dbt`
refuses a type 2 dimension a metric is grouped through whose validity window is not business
time, and MQ17 says which time each history answers. The check on a fact's relationships test
now looks at its dimension's latest version only (a second version of a dimension was refused).

## 2027-01-01: the semantic layer on the marts (#41, piece 4)

One path now: raw vault, reconciled layer, information marts, MetricFlow semantic models,
metrics. The semantic views (`<hub>_current`, `<link>_facts` and the `_rows` views without
ghost records) are gone; `models/semantic` holds MetricFlow's time spine and
`_semantic_models.yml`. Each dimension is a semantic model named after it over the latest
version of its mart, pinned (`model: ref('dim_member', v=1)`): its entity the hub, keyed by
`entity_id`, its columns as dimensions (the business key too, unless it is named like the hub:
the entity groups by it). A type 2 dimension is MetricFlow's slowly changing dimension
(`valid_from`/`valid_to` as `validity_params`, a natural entity), which joins facts on
processing time. Each fact is a semantic model with a foreign entity per role on
`<role>_entity_id`, its text and dates as dimensions and the measures; a hub joined twice is a
`unique` entity of each role in a type 1 dimension's semantic model, so MetricFlow groups by
either role (`returned_to__name`). The metrics keep their names and numbers: a test compares
every metric, in total and by month, member, item and member name, with the numbers before
the marts (`tests/fixtures/library-metrics-before-marts.json`) and with the engine's.

A metric is computed from the first fact of its link that projects its column and its time:
`model check` refuses a metric no fact projects, one whose time is not in that fact, and one
on a personal column (so a model with metrics and no marts is refused, with what to add). A
metric whose fact is not accepted is left out, and one with no `time` is left out with why (a
mart has no load time). `model check --dbt` compares the semantic models node by node: one per
dimension and fact, over the latest version, each role joined, no personal attribute or key
part as a dimension or a measure, each metric's measure in its fact's semantic model and
reading a column of its mart. The RDF records which column each entity, dimension and measure
reads (`dbt:readsColumn`); MQ16 says which marts and columns each metric reads. The dimensions
`reconciled_at` and `loaded_at` are gone (a query grouping by them needs another), and a
project generated before is drift until generated again. The library gives 35 models with an
export (lesson 14 updated).

## 2027-01-01: information marts generated (#41, piece 3)

`model generate` now writes each accepted mart as a dbt model in `models/marts/` (with an
export, like the golden satellites): `dim_<name>`, one row per stable entity id (type 1: its
current golden row; type 2: every golden row, with `valid_from`, `valid_to`), with the hub's
business key and the projected columns; `fct_<name>`, one row per link row, with the stable
entity id of each hub it joins named by role (`member_entity_id`) and the projected columns.
Views by default, `materialized = "table"` to rebuild a table at each build; `incremental` is
refused until the change set (#32). Each mart enforces its contract (columns and types from the
ontology) and carries `meta.concilium` on every column; its tests are the key (unique, not
null; type 2 with `valid_from`), a `relationships` test from each role to its dimension, and
the link's `one_row_per` as uniqueness when the fact projects it.

The business key a dimension shows is chosen by the hub's own survivorship
(`source_precedence`, then `most_recent`, compared in the hub's normal form): a hub with no
satellite keeps it as its golden value; a hub with satellites gets
`models/reconciled/<hub>_business_key`, from its sources and the export's `<hub>__entities`
(new in the export's sources), since making the key a golden attribute would change every
loaded store's entity definition. Facts reference a type 2 dimension by entity id only: the
consumer joins as of a time, since the dimension's dates are processing time.

Every mart is a versioned dbt model (`dim_member_v1`); `concilium-generated.json` records each
version's contract. A change to a mart's columns or types adds version n + 1 beside the old
one, which keeps its columns (cast back to the recorded type) and gets a deprecation date 90
days on (`--deprecation-days`), in UTC with its offset; the next generate after it removes it,
`--retire` removes it earlier. `model check --dbt` compares each version, column and test with
what the generator writes (hand edits, extra or missing marts, removed tests or contracts are
named), and with the warehouse each built relation with its contract (`concilium build` always
does). The build also compares each dimension's entities with the engine's and each fact's rows
with its link's. The marts count as generated elements: a draft nobody accepted says 36
elements not accepted, as `model check` does. MQ15 says which versions implement each mart.
The library now gives 41 models with an export (lesson 14 updated). MetricFlow stays on the
semantic views (piece 4 moves it).

A hub's business key can be personal (`personal = ["email"]` on the hub, as on satellites and
links; `mdl:personal` on its key part): a dimension then shows the stable entity id, never the
key. `model suggest` drafts a key personal when it looks so (an email, or a name that says
phone, address and the like), with the reason, so the library's member key is personal in the
committed draft and `dim_member` has no email. Every hub has a **key crosswalk**,
`models/reconciled/<hub>_keys`: one row per source record (entity_id now, after merges and
splits; source; record id; the key as the source gives it; observed_at), a personal key
marked `concilium_personal` in its meta, unique on source and record id, checked node by node
like a mart; `<hub>_business_key` now chooses the survivor from it. A repeating column that
looks personal (a contact phone in transfers) is no longer drafted as a hub of its own: it
stays in the link's payload, drafted personal (issue #49).

## 0.2.0a1 (2027-01-01): the first release on PyPI

The first real release (PyPI had only a name placeholder, 0.0.1a0; 0.1.0a1 was prepared but never
published). An alpha: the API and file formats may still change. Python 3.11-3.13, Linux, macOS
and Windows.

- **The engine:** blocking, declared match rules with named normalisers, key and look-alike
  guards, an optional probabilistic tier through Splink, clusters into stable entity ids,
  survivorship, golden views, conflicts and possible duplicates for a person, decisions with
  lineage (PROV-O), batch and incremental loads, and an MCP server for agents.
- **Modelling, the Graph-Governed Data Vault:** `profile`, `model suggest` (hubs, links,
  satellites, `one_row_per`, metrics, and drafted dimensions and facts), the model as RDF checked
  by SHACL shapes, `model generate` (a dbt project: datavault4dbt on DuckDB through a shipped
  shim, the business vault, MetricFlow semantic models), `model check --dbt` (the manifest read
  back and compared with the model), and `concilium build`. A person accepts every element
  before anything is generated.
- **Not yet:** information marts are drafted and checked but not generated (#41); incremental
  marts wait for #32; tools for agents to query the graph are #46.

## 2027-01-01: `model suggest` drafts information marts (#41, piece 2)

`model suggest` now drafts a dimension per hub and a fact per link; a person accepts them like
the other elements. A dimension is the hub's golden view `current`, `history = "type1"` (type 2
is opt-in), with its satellites' attributes in their order, one column per name; a name any of
them marks personal is left out, and the `why` says how many (the library's `member`: `name`,
`joined_on`, `signed_up_on`, with `phone` left out). A hub with no satellite gets `columns =
[]`. A fact has its link's payload and its satellites' attributes, but the link's references
to its hubs (used through their dimensions' roles) and personal columns; its `why` names the
grain (the link's `one_row_per`) and the roles. Nothing is accepted and there is no `ask`: as
for `one_row_per`, the question for the person (are these the columns consumers need?) is in
the `why`. The drafts pass the model shapes on both examples and their seeded variants.

The committed examples are the new drafts: the library has 25 elements (2 dimensions, 1 fact),
the invoices 36 (3 dimensions, 4 facts; `invoice_customer` leaves out `invoice_no`, its row id
and its reference to the hub `invoice`). MQ13 and MQ14 are answered on the committed library
draft, and `tests/fixtures/library-marts.toml` is gone; the invoices fixture stays for its
type 2 dimension. Nothing is generated for the marts yet: `model generate` and lesson 14 list
them as left out, and `concilium build` on an accepted copy builds the same project. A draft
nobody accepted still stops the build with the same count of elements not accepted (marts are
listed as not generated, so the invoices say 37 reasons and 29 elements).

## 2027-01-01: information marts in the model file (#41, piece 1)

A model can now declare information marts: `[[dimensions]]` (one golden view of one hub, its
satellites' attributes by name, `history = "type1"` or `"type2"`) and `[[facts]]` (one link, its
payload or its satellites' attributes, at the link's grain). They are elements like the others,
with a `why` and a person's `accepted_by`. The RDF form has `mdl:Dimension`, `mdl:Fact` and
`mdl:DimensionRole` (`mdl:dimensionOf`, `mdl:goldenView`, `mdl:history`, `mdl:projects`,
`mdl:factOf`, `mdl:usesDimension`, `mdl:role`, `mdl:dimension`, `mdl:reference`), and each hub
its golden views (`current`, an `mdm:View`). The loader refuses anything that is not a column
name (no expression), a dimension column named by satellite (the golden view reconciles one
value per name), and a `one_row_per` on a mart; the shapes refuse, by name, a column the hub's
satellites or the link do not have, a personal attribute, a hub a fact uses with no dimension,
two dimensions of one hub on one golden view (conformed), a golden view the hub does not have,
and two roles that are one. A role is the hub's name, or the link's `from` column for a hub it
joins more than once. MQ13 (which dimensions a fact uses, under which roles) and MQ14 (where
each column comes from, and whether it is personal) answer them from the model alone. Nothing
is generated yet: `model generate` lists the marts as left out and writes the same project.
The committed examples are unchanged (`model suggest` drafts no marts yet); the example marts
are test fixtures (`tests/fixtures/library-marts.toml`, `invoices-marts.toml`).

## 2027-01-01: what one row is, declared and tested (#40)

A link or satellite can now say what one row of it is: `one_row_per = ["loan", "period_end"]`,
the hubs it joins (or a `from` column, for a hub it joins twice), its parent, and its own
columns. It is not a metric's time `grain`. The loader refuses a name the element does not
have; the RDF form says it with `mdl:oneRowPer`, and a shape refuses one on an element that
cannot have it or naming another element's column. `model suggest` drafts it from the profile:
the smallest set of key-like columns no two current rows share, its hub references first, with
the count in the `why` and that a sample can be unique by chance; a person accepts it with the
element. `model generate` writes a `concilium_one_row_per` test per grain on the source's
staging (datavault4dbt brings no `dbt_utils`, so it is the project's own macro), and
`model check --dbt` refuses it removed, on other columns, or made a warning, by name. A build
whose data repeat a declared grain fails naming the element and the grain, by count
(`link 'fee': the model says one row per loan ..., and 12 values of loan have more than one
row`). MQ12 ("what is one row of X?") is answered from the model alone. The committed drafts of
the library and the invoices carry their drafted grains; accepted as drafted, both build.

## 2026-12-31: `concilium build` on a model nobody accepted (#36)

A field test ran `concilium build` on a committed example, a draft, and was told that the
project was not generated. The build now checks the model first, as `model generate` does, and
stops before loading anything with the same explanation: how many elements are not accepted,
the first few, and that a person reviews them and sets `accepted_by` (exit 2, as for an invalid
model). It never accepts an element. `model generate` ends its list with the same line.

## 2026-12-31: two links with one column name (#35)

A field test on Windows summed a column `amount` on two links: both measures were named
`amount_sum`, dbt refused the project ("Found measure with name amount_sum in multiple semantic
models", then "Parsing Error"), and `concilium build` said only "run dbt build ... to see why".

- **Measure names are qualified** by their link (or hub): `<link>_<column>_<aggregation>`, such
  as `credit_note_amount_sum` and `accrual_amount_sum`; the library's `late_fee_sum` is now
  `loan_late_fee_sum`. Metric names, what people query, are unchanged. The check
  (`model check --dbt`) renders the same names, so a project generated before this is drift
  until it is generated again.
- **The model check refuses two elements that would give one generated name**, naming both: a
  dbt model or seed, a MetricFlow semantic model, or a MetricFlow measure, entity or dimension.
- **A failed build shows what dbt or MetricFlow said**: their first errors, whole while dbt
  parses the project, and by node and error class once SQL runs (a database's own message can
  quote a row's values, so it is left out).

## 2026-12-31: Windows (#19, #20)

A field test on Windows had 13 failures and 9 errors, a traceback when another program held the
store, and a dbt extra that did not install cleanly. CI gains two Windows jobs (the whole suite;
the dbt tests and lesson 14), not yet required.

- **A store another program holds** stops every command with one line, naming the file (and the
  program, where DuckDB says) and what to do, exit 3. On Windows DuckDB passes on the system's
  own message, in its language, so the file itself is tried too.
- **UTF-8 everywhere**: output to a pipe or a file is UTF-8 (a Cyrillic name stopped the command
  with a UnicodeEncodeError on a cp1252 pipe), and every text file is opened as UTF-8; dbt is
  found as `Scripts\dbt.exe` and runs in Python's UTF-8 mode.
- **LF everywhere**: every file Concilium writes, and checkouts (`.gitattributes`), so the
  sha256 that pins a Splink model or a ranking is the same on every system.
- **Paths**: a file on another drive (CI's runner: D: and C:), forward slashes in the paths
  Concilium writes into files and commands, and a valid TOML line for a Windows path.
- **Files in use**: an export another program has open, and `tour.py reset`, say which file is
  in use instead of a traceback.
- **The dbt extra**: dbt-core 1.12 needs `dbt-core-experimental-parser`, a source package that
  downloads its wheel from GitHub while it installs; pinned, and docs/modelling.md says how to
  install it by hand where that download fails.
- Tests that need what Windows lacks: named pipes (that check runs where they exist) and
  symbolic links (skipped, with the reason, on an account that may not make them).

## 2026-12-30: tutorial lesson 14, from the model to a data vault with dbt (#12)

The tutorial's last lesson, on the library example, with nothing written by hand: the learner
copies the example (`tour.py library`), sees `model check` list the open questions and
`model generate` refuse and name what blocks, reviews the elements (`tour.py review`, which
records nothing) and accepts them (`tour.py accept`, the learner's step, like `concilium
decide`), generates the project with `--seed`, and runs `dbt deps`, `dbt seed` and
`dbt build`. Each planted hazard is shown in the warehouse with a read-only query (`tour.py
sql`), a second load adds one satellite row, the store's export gives the 16 attendee loans
their members' stable ids, the learner's decision on the possible duplicate moves 4 loans in
the reconciled layer and not in the hubs, and the ontology check names a dropped test until the
project is generated again. `tour.py reset .mdm-tutor/` removes every lesson's state.

- **`concilium model generate --seed`**: the source files copied into `seeds/` for `dbt seed`
  (every column text, `meta.concilium` on each seed), the sources pointing at the seeded
  tables; same vault counts as without it. `model check --dbt` maps seeds and names an unknown
  one as drift.
- `tests/test_tutorial.py` runs lesson 14's commands with dbt installed (its `dbt deps` uses
  the cached datavault4dbt) and skips them, with a reason, without it.

## 2026-12-31: modelling phase 4, the business vault and the semantic layer (#6)

From docs/design/modelling.md, phase 4. Details in docs/modelling.md, section 6.

- **Golden satellites** in the business vault (`sat_<hub>_golden`, from the export): Concilium's
  reconciled values by stable entity id, when Concilium held each, and the records behind each
  value; a test counts any entity with more than one current row. The reconciled layer gains
  `<hub>_ids` (every stable id, its origin and the id that holds its records now) and a
  transaction link's payload; it stays the only layer that joins stable ids.
- **The semantic layer**, generated from the accepted model: a MetricFlow semantic model per hub
  (entity: the hub, keyed by stable entity id; dimensions: its current golden values) and per
  reconciled link (foreign entities to the hubs; measures), and a metric per accepted
  `[[metrics]]` element, all with `meta.concilium`. A link's semantic model is MetricFlow's
  bridge (junction) model: metrics on loans slice by member and by item. A metric at one hub's
  grain sliced by another hub's dimension through a link (members by borrowed item category)
  needs a declared pre-aggregation: issue #33, `[[rollups]]`. Data Vault bridge tables are not
  generated yet.
- **The check reads MetricFlow's semantic manifest** as RDF (`dbt.ttl` extended) and checks it
  with SHACL: a metric added by hand, a measure of another aggregation or a dimension of the
  wrong type is refused by name. MQ07 and MQ08 have their queries; MQ04 and MQ11 cover the
  semantic layer.
- **`concilium build`**: load, export, `dbt build` (then `mf validate-configs`) and the check,
  in order, stopping at the first failure, counts only.
- On the library, MetricFlow answers Q2-Q4 as the answer key says; a merge of EV-025 and M0057
  decided by the test (as a person) moves M0057's 4 loans in `late_fees` at the next build, and
  revising it splits them again (`tests/test_semantic_layer.py`). Lesson 14 shows the build and
  the metric.

Next: rollups across links (#33), bridge tables, and phase 5.

### The fourth review of phase 4, and its fixes

The review is [docs/reviews/2026-12-31-fourth-review.md](docs/reviews/2026-12-31-fourth-review.md): 5 must-fix, 9 should-fix, 8 minor findings, each with a probe; each fix has a test
(`tests/test_semantic_layer.py`, `test_model_shapes.py`, `test_model_regressions.py`,
`test_store_busy.py`).

- **M1, M2, M3, S5, S8: the project is held to exactly what the generator writes.** The check
  renders the semantic models and metrics again from the accepted model and compares every node
  and every field MetricFlow reads (the relation, `expr`, types, aggregation, filters, time
  dimension and grain, non-additive dimension, `fill_nulls_with`, meta) with the parsed one, as
  RDF (`dbt:ExpectedNode`, `dbt:FoundNode`, `dbtsh:GeneratedSemanticShape`): a missing, added
  or changed node is named. With an export, any disabled node of the project is named; without
  one, the check fails unless `--vault-only`.
- **S2:** `concilium-generated.json` records each generated file's hash (LF line ends), so a hand
  edit to any generated file, the SQL included, is named.
- **M4:** a metric on a hub's satellite is refused by the model shapes (and so by generate);
  measures are keyed by their attribute's IRI.
- **M5 (option B):** `ldts` stays the business date (`observed_at`); datavault4dbt's high-water
  mark is off on every hub, link and `_v0` satellite, so a back-dated loan is loaded;
  `<link>_entities` holds one row per record id (its current version), where the `unique` check
  now is; `concilium build` compares the engine's counts per source and per link with the
  warehouse's. The convention (`ldts` the load time, with a business-time layer) is issue #34.
- **S1:** the build is all or nothing: it builds into a copy of the warehouse and swaps it, the
  export and `target/` in only when everything passed.
- **S3:** a model with no metric builds (no MetricFlow check, said). **S4:** names MetricFlow
  refuses are refused by the model shapes, and `model suggest` drafts names it takes. **S6:**
  `personal = [...]` on a satellite or link keeps an attribute out of the semantic layer;
  `model suggest` drafts contact and identity columns so, with the reason; a hub with no
  satellite shows no key as a dimension; the project has a `.gitignore` for the data. **S7:**
  the control snapshot builds on DuckDB 1.1, and CI runs dbt at that floor. The semantic views
  test one row per stable id and per record id.
- Minor: m1 (`--load-date` checked first; dbt's exit 2 is exit 2; a timeout says so), m2 (the
  build's load errors leave the record id out), m3 (`build --busy-timeout`), m4 (MetricFlow's
  exit code), m5 and m6 (deviations recorded in design section 11; MQ07's times are processing
  times), m8 (a count over no rows is 0). Not done: m7, reference IRIs are positional (from
  phase 1; changing them changes MQ02 and MQ08's answers, a change of its own).

## 2026-12-30: modelling phase 3, the generated dbt project (#5)

From docs/design/modelling.md, phase 3. Details in docs/modelling.md, section 6.

- **`concilium model generate model.toml --out DIR`** (and `concilium.model_dbt.generate`)
  writes a dbt project of the accepted elements: sources, staging with missing keys resolved by
  `when_key_missing` and link columns by `refers_to` before hashing, datavault4dbt 2.4.0 hubs,
  links, satellites and the point-in-time table, enforced contracts, data tests that report
  counts, `meta.concilium` on every node, UTC, the time spine and ghost-free views for the
  semantic layer, and the stable entity ids of each link row from an export. It refuses while an
  `ask` or a `draft` remains (`--allow-drafts` for a first look) and names what blocks.
- **The DuckDB shim** for datavault4dbt (`dbt/`, the `[dbt]` extra) now targets 2.4.0: the
  phase 0 spike ran again and one port changed.
- **One strict cast**: `datatypes.strict_sql` is the engine's `sql.typed` and the generated
  project's cast test, checked against one table of 77 cases; contract types follow
  `datatypes.sql_type`.
- **`concilium model check model.toml --dbt DIR`** reads dbt's manifest as RDF (`ontology/dbt.ttl`)
  and checks it with SHACL against the model (`ontology/dbt-shapes.ttl`): a hand edit that drops
  a test or a column, or adds a model, is refused by name. MQ06 and MQ11 have their queries.
- On the library, `dbt build` passes, a changed row becomes one new satellite row on the second
  load, and the S11 store's export gives every loan its member and item entity ids
  (`tests/test_model_dbt.py`, which needs dbt and skips without it).

Next: phase 4, the semantic layer (MetricFlow metrics from the model's) and the golden
satellites in the business vault.

## 2026-12-30: the library loads into one store (review 3, S11)

Phase 2's last acceptance item. `concilium model entities` derives an entity type from each hub
and link of a model and writes `<type>.entity.toml` (`--check` compares); `concilium model load`
(or `concilium.model_store.load`) loads every source file into one store. The library's
`member`, `item` and `loan` definitions are in `examples/library/`, and
`tests/test_library_store.py` checks the store against `answers.json`: the planted hazards, no
unresolved loan reference, a golden satellite per view, and an export of only the allowed
tables. A source can now say it keeps versions (`versions = "<observed_at column>"`,
`mdl:versionedBy`), and `model suggest` sets it when a record id repeats.

## 2026-12-30: modelling phase 2, fixes from review 3

The third review (phases 1 and 2) found these with probes on made-up data; each probe is now a
regression test. Details in docs/state.md.

- **The export** leaves out `<type>__record_versions` (every version of every record): it holds
  only the golden satellites, references and id registry, checked against a list of tables and
  columns. `concilium export` waits for a store another process holds (`--busy-timeout`), then
  stops with a plain error; `Engine.export` exports through a running engine. A Parquet export
  is one directory, swapped in whole.
- **Timestamps** are ISO 8601 and kept in UTC: an offset is converted, no offset is UTC, and
  `infinity`, `epoch`, `24:00` and other forms do not parse. Versions are ordered on the instant.
- **Names**: `valid_from`, `valid_to` and `entity_id` are reserved for attributes in any case,
  and type, view and attribute names that differ only in case are refused (DuckDB's names
  ignore case, so they would share tables).
- **Golden history** rebuilt for a new datatype keeps the text and casts it strictly, and the
  satellites' time never goes backwards (a `now` in the past is taken as just after the latest
  change).
- **Ingest with versions** refuses one unorderable line, not the batch, and counts replays
  apart.
- Read-only opens of old stores export RDF and show the golden rows; unknown attribute and view
  names are plain errors.

## 2026-12-30: modelling phase 2, the engine side

From docs/design/modelling.md, phase 2: what the engine needs before a warehouse is generated
from it (phase 3). Details in docs/state.md.

- **Several entity types in one store**, each with its own engine over the same file and writer
  lock: tests show each type's ids, decisions, queue and fingerprint are its own, a failed
  operation rolls back only itself, and two engines on one file share the lock. No engine
  change was needed.
- **References between types** (`[references.<field>]`, by record id, business key or entity
  id): resolved to the stable entity id in `<type>__references`, through merges, splits and
  aliases; unresolved ones counted and listed by record id; RDF `mdm:Reference` (CQ18).
- **Typed values**: `datatype` per attribute (text, integer, decimal(p,s), date, timestamp,
  boolean); the text claim is unchanged and the typed form sits next to it; values that do not
  cast are counted per attribute, never shown; RDF `mdm:typedValue` (CQ17). An `observed_at`
  that does not parse is counted, listed by record id and warned about.
- **Golden satellites** `<type>__golden_<view>`: one row per stable entity id per change,
  valid from and to, typed values, statuses, rules, decision ids and records. `concilium export`
  writes them, the references and the id registry to a separate DuckDB or Parquet file, so dbt
  never opens the engine's file (DuckDB lets no other process open a file one has open for
  writing).
- **Versions of a record**, behind `[intake] versions = true`: a later `observed_at` makes a new
  version that replaces the record; every version is kept; decisions reopen where a decided
  value changed. The default (immutable records) is unchanged. The differential test covers
  references, golden rows (current) and versions in any order.

## 2026-12-30: modelling, phase 1 (suggest a Data Vault model for several files)

Phase 1 of [docs/design/modelling.md](docs/design/modelling.md); user guide in
[docs/modelling.md](docs/modelling.md).

- **Worked example**: a made-up library in `examples/library/` (members, events, loans; written
  by a seeded `generate.py`), its questions (Q1-Q4) and an answer key for MQ01-MQ05 with the
  planted hazards: two members named alike, an email in capitals, phone changes as new versions,
  attendees without email, a household phone, loans by attendee id for people only in the events
  system, and a possible duplicate that borrowed under its attendee id. A second, made-up
  invoices example (`examples/invoices/`, from a field test's shape: issues #16, #17, #18) has a
  tax id written three ways, an item on 500 invoice lines, and credit notes and accruals that
  name an invoice: keys compared in the identifier normal form (`normalise = "id"`), hubs fed by
  transaction files with one record per key, and a draft that passes its own check.
- **Cross-file profiling**: `concilium profile FILE FILE...` adds shapes and datatypes, unique
  row ids (pairs too, and versions with the columns that changed), inclusion dependencies in the
  engine's normal form, and name pairs found in two files. Counts only.
- **`concilium model suggest`** (CLI, `concilium.model_suggest.suggest_model`, MCP
  `model_suggest`): a draft `model.toml` with a `why` from measured evidence on every element,
  an `ask` where the evidence is weak, and draft metrics only for questions asking for a count,
  sum or average. On the library it drafts the design's model: hubs `member` (by email, with a
  name + phone rule for a missing key) and `item`, the transaction link `loan` (asking about the
  16 loans by attendee id), two satellites, a point-in-time table for `member`, and
  `loans_per_month`, `average_loan_days` and `late_fees` for Q2-Q4.
- **The model file and its RDF form**: `concilium.model` loads and checks the form
  (`ConfigError`), maps it one to one onto the new `mdl:` module (`ontology/model.ttl`, every term
  traced to MQ01-MQ11), and `concilium model check` validates it with `ontology/model-shapes.ttl`,
  in plain words.
- **MQ01-MQ05** as SPARQL (`ontology/queries/mq0*.rq`), tested against the answer key.
- **The `mdm-model` skill** goes through a multi-file draft one element at a time; the person
  sets `accepted_by`, never the agent.
- **Fixes from the third review** (each probe a regression test in
  `tests/test_model_regressions.py`): cross-file profiling compares only candidate pairs of
  columns, at most 2000, and says what it left out (3 files of 40 columns: 80 s before, about
  2.7 s now); inclusions are measured on every distinct value, not the sample, and a weak
  reference keeps an `ask`; columns named like `Member No` are kept under a plain name
  (`[[sources]] columns`); small whole-number ids are compared; datatypes are only `text`,
  `integer`, `decimal(p,s)`, `date`, `timestamp`, `boolean`, suggested only when every value casts
  strictly (`concilium.datatypes`: ISO 8601, offsets to UTC), and refused otherwise by the loader
  and the shapes; `model check` reads the source files' headers (`--data DIR`); MQ01 pairs each
  part of a composite key with its own columns; `[model] base` must be an absolute IRI; `--rdf`
  is written whole or not at all; a file named twice is refused; the questions file is read once,
  bounded, as opened.

## 2026-12-30: fixes from the second review, before 0.1.0a1

An independent review of the release candidate found these with probes (synthetic data); each
fix has a regression test built from its probe.

- **Text in any script.** The built-in normal form kept only ASCII letters and digits, so
  `Bäcker` and `Böcker` merged, accented values hid conflicts, and Greek or Cyrillic values
  vanished from views. It now keeps letters, marks and digits of every script (NFC, lower case);
  folding accents is a normaliser step to opt into. Replacement words may be in any script.
- **The definition a store was built with.** Records were inserted by position, so a reordered
  definition wrote values into the wrong columns. Inserts go by name, and the store keeps a
  fingerprint of the definition: a changed one is refused (`DefinitionChanged`, naming what
  changed) by `ingest`, `decide` and the MCP server, and rebuilt by `concilium run` and
  `reload`.
- **Decisions and changed values.** A decision now holds for the claims it was made on (record
  and value): a reload that changes a value the person saw reopens the question, a survivorship
  rule never overturns it, and a decision whose value no source still claims lapses.
- **`--allow-dir` and glob characters.** DuckDB's readers take `*`, `?`, `[...]` and `{...}` as
  patterns; a path with any of them is refused, and the real file is checked again right before
  it is read.
- **The agent's text in the question.** Record values, odd ids, a matcher's explanation and a
  proposal's reason are quoted, escaped and capped, and a proposal is labelled the agent's
  suggestion, not checked.
- **Column names** are quoted everywhere: a CSV with columns named `order`, `group` or `select`
  loads and profiles.
- **Docs and metadata** for the alpha: a quick start that runs after `pip install concilium`
  (tested), one licence declaration, 13 lessons, the CLI and MCP server in scope.
- **Ingest** compares record ids as the engine stores them (a replay with trailing tabs skips
  the stored ones), skips a byte-order mark, and names a batch rolled back by an interrupt.
- **Item ids** are the MD5 of length-prefixed parts: two candidate pairs whose ids contain `|`
  no longer share an id.
- **No record value in warnings**: the oversized-block warning gives the block's id and size.
- **A bookkeeping column used as a value** (an attribute named like `status`) is a clear
  `ConfigError`, not a binder error.
- **File bounds over MCP**: at most 5 million rows (from the Parquet metadata before any value
  is read), and no value longer than 10,000 characters in a file `load` reads; `profile` reads
  the first 1,000 characters of a value. A 2 kB Parquet file of 400 values of 1 MB took 3.9 GB
  and 55 s to profile; now 0.1 s and 183 MB.
- **Batch and incremental agree again**: a correction kept apart (another key) superseded the
  record it named in batch runs only; a block that grew too big left a keyless record apart in
  incremental runs only. A randomised differential test (40 seeds in the suite; 0 of 400 seeds
  differ, against 4 of 120 before) checks it.
- **The correction joins are hash joins**: `COALESCE(... = corrects ..., FALSE)` as a join
  condition compared every pair. On the scale probe, `load_batch` of 80,000 records went from
  72.7 s to 3.2 s, and incremental batches from 181 to 4 ms per record.
- **CI**: a job builds the wheel, installs it in a clean environment and runs a smoke test from
  outside the repository; a job runs the suite on the lowest versions pyproject allows (duckdb
  1.1, sqlglot 25, rdflib 7.0, pyshacl 0.26: they pass, the floors stay).
- **Known issues** are listed in the README.

## 2026-12-30: from a raw file to a definition; records from a stream

- **`concilium profile FILE`** (CSV, Parquet, JSON lines; `concilium.profile.profile_file`):
  per column the fill rate, distinct values and their ratio, lengths, the share that parses as
  dates, and the top format patterns (`AA9 9AA`); then suggestions, each with its reason: the
  record id, the source, `observed_at`, business keys (a code, nearly unique within each
  source, the same value under two or more sources, as typed or ignoring case and
  punctuation), match pairs (a name-like column with a short one whose normalised combination
  appears under two or more sources; it warns when a combination repeats within one source, a
  look-alike), names and status-like columns. Deterministic, no model, no network: the file is
  read by a short-lived reader and copied as text into a database with external access off,
  where every statistic is SQL. Above `--sample` rows (default 100,000) a repeatable reservoir
  sample, said in the output. No values unless `--examples K`; `--json` for agents.
- **MCP tool `profile`**: the same, on files in the `--allow-dir` directories only (the same
  check as `load`), not offered with `--read-only`, at most 5 example values per column. The
  argument guard needed no change: it reads each tool's declared arguments from `tools/list`,
  so `profile` is covered and an undeclared argument is refused; the contract test now names
  `profile`'s arguments.
- **`concilium ingest --entity E --db D --jsonl -|FILE`** ([docs/ingest.md](docs/ingest.md)):
  JSON lines in micro-batches (`--batch-size`, default 100; `--max-wait`, default 2 s from a
  batch's first record), each through `Engine.add_records` in one transaction, one output line
  per batch (records added, entities touched, the queue and its change). Bad lines (not JSON,
  not an object of plain values, no record id or source, a record id stored already or seen
  earlier) are reported on standard error with the line number and the reason, never the
  content; `--on-error stop` (default: the lines before it are added, the message says where to
  resume) or `skip`. The database is opened per batch and closed after, so `concilium decide`
  can run between batches; a busy writer is waited for up to `--busy-timeout` (30 s), then
  exit 3 with the lines not added. No connectors: pipe a consumer in (`kcat ... | concilium
  ingest ... --jsonl -`). A matcher whose pairs are passed in is refused (ingest takes no
  pairs). Micro-batches give the same state as one batch load (tested).
- **`mdm-model` skill**: a new dataset to a definition: check the data is allowed, agree 3 to 5
  questions (written to `questions.md`; they set the scope: Ontology Pipeline, pp. 192-194,
  298-299), profile, draft `entity.toml` with a reason on every line, confirm each line with
  the person, run and score, hand over to `mdm-rules` and `mdm-steward`. The agent never
  resolves a queue item or runs `concilium decide`. `mdm-explore` and `CLAUDE.md` point to it.
- **The entity template** listed four survivorship rules of six and said nothing about the
  guards: it now lists every survivorship rule, match kind, normaliser step and guard measure
  `config.py` accepts, the key and look-alike guards, keyless bridges and blocking, and a test
  fails when it drifts from `config.py` again.
- **Lesson 13, "Model a new dataset"**, on a second synthetic dataset,
  `tutorial/data/products/`: 44 made-up records of 17 products in three made-up systems, with
  questions, a definition with a reason on every line, an answer key and four new records for
  `ingest`. Hazards: a part number typed three ways, missing part numbers, a brand with `&` and
  `and`, pack sizes `500 ml` and `500ML`, a look-alike that must not merge, a promotion price, a
  one-against-one weight, a miss. Precision 1.000, recall 0.974; 0.927 without the brand in the
  missing-key rule. The lesson test runs `cat FILE | concilium ingest ...` with the file on
  standard input.
- Checks: tests 672 to 708 (MCP SDK 2.4.1 and Splink installed, none skipped), ruff check and
  format, the tutorial tests. No matching change, so no benchmark rerun.

## 2026-12-29: no agent records a person's answer; strict MCP mode; the MCP SDK isolated

- **The tour no longer records decisions.** `tutorial/tour.py decide` (with `--by`) recorded a
  decision under whatever name the agent passed. It now records nothing: it checks the choice
  against the question's options and prints the `concilium decide` command, which the person
  types themselves (in Claude Code after `!`, adding `--yes`). With `--add` the command reads
  the definition with the overlay laid over it, written next to the state file
  (`.mdm-tutor/guard.entity.toml`). `--by` and `--question` are refused with a message.
  `propose` stays (a model's suggestion). `concilium decide --accepts <proposal>` is new.
  - Lessons 8, 9 and 11 tell the learner to type the command; the lesson test stands in for
    the person (`<!-- person: ... -->` blocks: it runs each printed command with
    `--yes --person "Test Person"`). The `mdm-tutor` and `mdm-steward` skills and `CLAUDE.md`
    say the agent never runs `concilium decide` or anything that records a decision, even when
    asked; the steward API notes mark `resolve` as the application's, never the agent's.
  - Every other path where an agent could record a person's decision is listed in
    [docs/mcp.md](docs/mcp.md) ("Every path to a decision").
- **Strict mode**: `concilium mcp --strict` (or `CONCILIUM_STRICT=1`). `resolve` and `revise`
  never record, even when the client supports elicitation: they return the question, the
  options and the `concilium decide` command (with `--accepts` for the agent's proposal) for
  the person to type. Same tools and arguments; `stats` reports `strict`. docs/mcp.md says why
  (elicitation trusts the client; a client or an `Elicitation` hook could answer unseen) and
  recommends it beyond the tutorial; the tutorial's `.mcp.json` example stays non-strict.
  `concilium decide` already showed the question and the choice and asked for confirmation in a
  terminal unless `--yes`. Tests: strict with an elicitation-capable client in both protocol
  eras records nothing and returns the command; the person's command records them (with
  `--accepts`); over stdio with `--strict` and with `CONCILIUM_STRICT=1`.
- **The MCP SDK, isolated** (docs/mcp.md, "Maintenance"). The private
  `_tool_manager.get_tool` is gone: the argument guard reads each tool's arguments from the
  public `MCPServer.list_tools()`. The provisional middleware API (`MCPServer.middleware`,
  `ctx.method`, `ctx.params`) is used in two small functions only, and the guard now fails
  closed (a `tools/call` it cannot read is refused; before, a non-`dict` mapping would have
  passed unchecked). A contract test fails loudly if any of it changes. The pin stays
  `mcp>=2.4,<3`; CI's required `mcp` job installs the version last tested (`mcp==2.4.1`), and a
  new job, `mcp-latest`, not required (`continue-on-error`, not in `ci-passed`), runs the MCP
  tests on the newest `mcp` below 3.
- Checks: tests 648 to 672 (with Splink and the MCP SDK 2.4.1, none skipped), ruff check and
  format, the tutorial tests. A stdio smoke test of `concilium mcp --strict` with the SDK's
  client (which could answer prompts): `resolve` showed no prompt and recorded nothing; the
  returned command, run as a subprocess with `--yes --person "Pat Person"`, recorded the
  decision as Pat Person, with the question `resolve` returned. No matching change, so no
  benchmark rerun.

## 2026-12-29: the maintainer's step 3 decisions, and the MCP server

- **Part A, the maintainer's decisions on step 3** (state: `docs/state.md`, "Match evidence" and
  "Bounds"):
  1. A matcher whose pairs are passed in can carry a **validation record**: a sidecar file
     pinned by hash (`[probabilistic] validation`, `validation_sha256`), written by
     `concilium validate-matcher` from the matcher's pairs on a held-out labelled set and the
     set's true clusters (precision, recall, the set's and the pairs' hashes, the overlap with
     the training records). Without one `merge_at` is 0.99 and a lower one warns.
  2. After a **Splink version change** adding records stays refused; the message names both
     versions and the full reload to run, `concilium reload DEF --db DB` (new,
     `Engine.reload()`).
  3. **Splink's blocking is capped**: before Splink predicts, in batch and incremental runs,
     each blocking rule is counted with Splink's `n_largest_blocks` and the operation refused
     above `[blocking] max_block_size` or the new `max_comparisons` (default 10 million). The
     Febrl Splink definitions raise `max_block_size` to 300 (Febrl 4's surname block has 256
     records).
  4. `[probabilistic] keep_below_ask = true` keeps every pair the matcher gives, for
     explanations (`Engine.match_evidence`); off by default, and the result is the same.
  5. **CI** in required jobs: `core` (`.[dev]`, the Splink tests skip), `splink`
     (`.[dev,splink]`, `CONCILIUM_REQUIRE=splink` makes a skip fail) and `ci-passed`. Checked
     in a temporary venv without Splink: 474 passed, 105 skipped, `bench/run.py --check` passes.
- **Part B, the MCP server** (`concilium[mcp]`, `concilium mcp`, [docs/mcp.md](docs/mcp.md)),
  on the official SDK (`mcp` 2.4, `MCPServer`): tools `load`, `add_records`, `stats`, `queue`,
  `explain_item`, `entity`, `why_value`, `propose`, `resolve`, `revise`, `decisions`; two small
  resources. The database, entity type, person and readable directories are fixed at start;
  `--read-only` offers no writing tool.
  - Only the person decides: `resolve` and `revise` ask through MCP elicitation (both protocol
    eras), with the options from the claims, and record only an accepted answer, as the
    configured person, with the question exactly as shown. A call naming a person, or any
    argument a tool does not declare, is refused.
  - A client without elicitation gets the new `concilium decide` command, which a person runs
    as themselves (`--person` or `CONCILIUM_PERSON`); the server opens the database only during
    a call, so it works while the server runs. `src/concilium/steward.py` builds the questions
    and options for both.
  - A third CI job, `mcp` (`.[dev,mcp]`, `CONCILIUM_REQUIRE=mcp`), is in `ci-passed`.
  - The `mdm-steward` and `mdm-explore` skills use the tools when connected; the `.mcp.json`
    example is `docs/examples/mcp.json`, not at the root (see docs/mcp.md).
- Results unchanged: the trap set (both sets, three orders, all three definitions) and every
  Febrl row equal step 3. Febrl 3 incremental with a model: 189 to 211 ms per record (the block
  count, about 19 ms; counting the added records among themselves is skipped for one record).
  Tests 545 to 648 (with Splink and the MCP SDK, none skipped).

## 2026-12-29: renamed from medmdm to Concilium

- The project was renamed from medmdm (med-mdm) to **Concilium** on 2026-12-29; older entries
  below, `bench/results/` and `docs/reviews/` use the old name.
- Package `concilium` (`src/concilium/`, version 0.1.0.dev0), console script `concilium`, extras
  `concilium[splink]` and `concilium[dev]`. Ontology and vocabulary IRIs under
  `https://w3id.org/concilium/` (core `https://w3id.org/concilium/core#`; the `mdm:` prefix
  stays), RDF export base `urn:concilium:`, logger `concilium`.
- Formats: `concilium-splink/1` (section `concilium` of a model file),
  `concilium-term-frequencies/1`, `concilium-source-ranking/1`. A model file with the old
  `medmdm` section is refused with a message to train it again.
- The five models were trained again with `bench/train_models.py`: same m, u and settings; the
  organisation models' normaliser hashes change because the vocabulary files' IRIs did. New pins
  in the definitions.
- Public data: `~/.cache/concilium-data` (`$CONCILIUM_DATA`) is the default; data fetched into
  `~/.cache/med-mdm-data` (or `$MEDMDM_DATA`) is read where it is until the new folder exists.
- Results unchanged: tests, `bench/run.py --check`, Febrl 3 and the trap set give the same
  scores as before the rename.

## 2026-12-29: re-scope step 3, matching delegated; the maintainer's decisions

Report: [bench/results/2026-12-29-step-3.md](bench/results/2026-12-29-step-3.md) (public:
`2026-12-29-step-3-public.md`). How the state works: `docs/state.md` ("Match evidence").

- **Part A, the maintainer's decisions** (one commit each):
  1. `keyless.bridges` stays `"ask"`; the public benchmark reports fake_1000 with `"ask"` and
     `"merge"` as separate rows, never mixed into one "best".
  2. `[blocking] max_block_size` defaults to 200.
  3. A record linked to both sides of a cannot-link joins neither, in any arrival order; a
     person is asked which side (differential test over orders).
  4. `Engine.revise(decision_id, ..., decided_by=, question=)`: a person's later decision
     supersedes an earlier one; both stay in history, `mdm:supersedes` in the lineage and RDF
     (CQ16, shapes). A model cannot revise.
  5. Review B6 / probe 5: a correction naming another entity's record attaches to that record's
     entity, or is asked about when two could own it. Probe 5 before: the correction formed its
     own entity; after: it is in the corrected record's entity with the corrected phone.
- **Part B, step 3: the engine takes match evidence** instead of scoring pairs: a Splink model
  run by Splink through `medmdm.splink_adapter` (extra `medmdm[splink]`), or any matcher's pairs
  table (`pairs=`, `medmdm run --pairs`). Lineage records the matcher, its version, the model
  hash, the probability and the threshold. Removed: `probabilistic.py` (1,228 lines; 487 of
  scoring SQL, data format, converter and TF rebuild gone, the rest moved), the
  `__term_frequencies` table, `convert-model`, `term-frequencies` and 10 tests. Model files are
  Splink's settings plus the engine's `medmdm` section; the five models were trained again
  (same m, u and conditions; new pins).
- Results: every public matching row identical to revision 4 (fake_1000 `~merge` rows equal
  revision 3); Book and the generated benchmark identical; trap set identical to the run after
  A5, which lowered recall by 3 pairs (foreign corrections are now asked, as decided). Splink
  batch 3 to 8 times faster, Febrl 3 incremental with a model 1,836 to 189 ms per record. Tests
  481 to 543.
- Open for the maintainer: validation records for external matchers; refuse or warn on a Splink
  version change; Splink's blocking is not capped by `max_block_size`; evidence kept only at or
  above `ask_at`; CI now installs Splink.

## 2026-12-29: re-scope (revision 4), fixes after the critical review

The maintainer approved re-scoping after an independent critical review
([docs/reviews/2026-12-29-critical-review.md](docs/reviews/2026-12-29-critical-review.md),
of f9b71a5). Report with every probe and benchmark, before and after:
`bench/results/2026-12-29-revision-4.md`. How the state works now: `docs/state.md`.

- **Step 1, done: the review's blocking findings.** One commit each, each probe a regression
  test that fails before its fix:
  1. Stable entity ids (`cluster.py`): issued once, a merge keeps the oldest id and the others
     become aliases, the larger part of a split keeps it; old ids still resolve. Batch equals
     incremental up to renaming (`snapshot(canonical=True)`). Clustering is one union-find pass
     (the 1,800-record chain no longer aborts).
  2. Decisions keyed to entity, view, attribute and the claims seen: an agreeing new record
     keeps the decision, a different value reopens it with the earlier decision as context.
  3. Cannot-link: a person's "different" is a clustering constraint; a link that would break it
     becomes a `cannot-link` question. The weak key-guard test now fails if "different" does
     nothing.
  4. One transaction and the writer lock per public operation (`WriterBusy`), TEMP working
     tables, every table prefixed by the entity type's name.
  5. Model files are data (`medmdm-model/2`, no SQL; `medmdm convert-model`); every DuckDB
     connection has external access, extension autoload/autoinstall and configuration changes
     off; inputs are read by a separate connection.
  6. `[blocking] max_block_size` (default 1000; oversized blocks skipped, recorded, counted,
     warned about); the steward queue grouped by linked entities and paged; `keyless.bridges`
     defaults to `"ask"`.
- **Step 2, done: honest documentation.** The README no longer compares the project to an
  in-process database; Spark is "planned; SQL is transpile-checked only"; the probabilistic
  numbers are said to come from a Splink-trained model. The trap set is "a trap set written by a
  separate agent; not blind (its README lists the variants)", and the second set "a second seed
  from the same generator", not held-out: earlier entries below that say "blind" or "held-out
  seed 4242" mean that.
- Results: traps (three definitions, both seeds, three orders), Febrl 1 to 4, Book and the
  generated benchmark identical. fake_1000 recall drops (`fake_1000-splink-tf@0.5` 0.898 to
  0.821) only because of the `"ask"` default (its key, e-mail, has typos); with `"merge"` the
  old numbers come back exactly; the merges are now queue items. Incremental adds slower: 80 to
  about 100-120 ms per record. Tests 422 to 481.
- **Step 3, done 2026-12-29 (entry above): delegate matching to Splink** (score with Splink, or take any
  matcher's pairwise scores as input). It will remove:
  - the scoring SQL in `src/medmdm/probabilistic.py` (`_projection`, `_pairs`, `_case`,
    `_factor`, `scored`, `within`, `touching`, `blocked_with`) and the level builder and
    converter of the data format (`level_sql`, `blocking_sql`, `from_splink`, `to_splink`),
    if the model stays Splink's own settings, read by Splink on a connection with external
    access off;
  - the term-frequency re-implementation (`load_term_frequencies`, `count_values`,
    `write_term_frequencies`, `rebuild_term_frequencies`, the `__term_frequencies` table,
    `medmdm term-frequencies`), replaced by Splink's own lookups;
  - their tests: most of `tests/test_probabilistic.py` and `tests/test_term_frequencies.py`,
    and the scoring parts of `tests/test_model_format.py`; the engine-equals-Splink checks
    become unnecessary.
  It keeps: training (`splink-train`), pinning by hash, thresholds and their validation, the
  guards and bridges on model merges, and the lineage of a merge (hash, probability,
  threshold).
- Not fixed: a correction naming a record of another entity without the key (review B6, probe
  5; fixed since, A5); about 40 SQL round trips per incremental add; revising a person's
  "different" (fixed since, `revise`).
- Maintainer decisions taken while building it (open to change): an absorbed id is not revived on an
  unmerge; a "same" that contradicts a "different" can only be answered "different"; greedy edge
  order decides which side a third record joins; ids depend on arrival order.

## 2026-12-29: the look-alike guard, validated thresholds, both training kinds

- Done (report: `bench/results/2026-12-29-lookalike-guard.md`, the maintainer's decisions of the day):
  - `[lookalike_guard]`: names that disagree (the key guard's measure, 0.5 words / 0.8
    characters) while every contact entry agrees (postcode and phone) hold rule and model
    merges and ask a person, with the question and the evidence; batch equals incremental,
    Spark-transpilable; on in the three organisation definitions;
  - the organisation model definitions use the model only `when_key_missing`, recommended
    for any entity type with a business key;
  - every model merges at 0.99 by default; lower only if its file records a labelled
    validation (`splink-train --validate FILE`: held-out set name and hash, precision and
    recall at the threshold, refused on the training records); an explicit lower threshold
    warns (`UnvalidatedThreshold` and the log), and each model merge records its threshold
    (`mdm_match_pairs.merge_at`, `mdm:mergeThreshold`, CQ14, a SHACL shape);
  - term-frequency adjustments on whenever a table exists (the model file records it), off
    without one or with `term_frequencies = false`;
  - `bench/public.py`: unsupervised (EM) and labelled rows, labelled trained on Febrl 2 and
    scored on Febrl 1, 3, 4, and on fake_1000 half A, scored on half B;
  - tutorial lesson 5: the fish bar (0.962) is now asked; answer key, glossary (validation).
- Results: traps (tuned and held-out the same) default 0.932 unchanged, model 0.922 to 0.926
  (P 1.000), hard-negative model 0.894 to 0.941 (P 1.000, R 0.939 to 0.888); generated
  held-out (seed 8) both models P 1.000, F1 0.9942; Febrl 3 0.9989 (labels equal EM);
  fake_1000 0.8532 / 0.9409 at 0.5 (Splink 0.9245), half B labelled 0.9463 at 0.5; Book
  unchanged. 422 tests.
- Next (maintainer): a precision floor for validated thresholds; the hard-negative model as the
  default organisation model; the guard on pairs sharing a key; term-frequency tables by
  default in training; whether to validate on the keyless pairs a definition sends the model.

## 2026-12-29: the maintainer's decisions on the probabilistic tier

- Done (report: `bench/results/2026-12-29-decisions.md`):
  - default thresholds: `ask_at = 0.5`; `merge_at = 0.99`, or 0.95 for a model whose file
    records training with hard negatives;
  - the key guard holds model merges by default (`[key_guard] models = true`, documented and
    tested; a held model merge is always asked);
  - a model's pinned identity records each compared field's normaliser (steps and vocabulary
    hash); a changed normaliser is refused, naming the field. Repository models retrained with
    the same parameters (`bench/train_models.py`);
  - term frequencies from a fixed, SHA-256-pinned table (`splink-train` with
    `term_frequencies = true`, or `medmdm term-frequencies`), applied in the engine's SQL;
    equal to Splink's adjusted prediction on fake_1000 (4.4e-16);
  - `bench/generate.py` hard negatives (business centre, same name other town, parent and
    subsidiary, franchise, successor); training with `labels` (m from true pairs), required
    for `hard_negatives = true` because EM takes look-alikes for matches;
  - tutorial: lesson 5 hands-on (`tour.py match`, `--add tutorial/data/fuzzy.toml`), the key
    guard in lesson 11 (`--add tutorial/data/key-guard.toml`), answer key and course map.
- Results: Febrl 3 F1 0.9992 to 0.9989; fake_1000 F1 0.8754 to 0.8361 at the default 0.99,
  0.8532 with term frequencies, 0.9409 with them at 0.5 (Splink 0.9245); Book unchanged;
  traps unchanged for both definitions (0.932 rules, 0.922 model). The hard-negative model
  is worse (trap P 0.853, F1 0.894) and is not the default. 350 tests.
- Next (maintainer): how to protect model merges against look-alikes (a guard on disagreeing names,
  `when_key_missing`, or combined comparisons), whether 0.95 stays allowed, and whether term
  frequencies become the default.

## 2026-12-29: step 4, the probabilistic tier (Splink, optional)

- Done:
  - `medmdm splink-train` (extra `medmdm[splink]`) writes a reproducible Splink settings
    JSON, kept in git and pinned by SHA-256; the engine scores it in its own SQL, equal to
    Splink's `predict`, and never trains or imports Splink;
  - `merge_at` merges, with decider kind rule and the model hash and probability in the
    lineage; `ask_at` raises a candidate with the probability and comparison levels;
  - the key guard and the keyless-bridge guard hold model merges;
  - ontology: `ProbabilisticMatchRule`, `modelHash`, `matchProbability`, `raisedBy`,
    `explanation`, CQ14 and CQ15, and shapes; Spark needs in `docs/backends.md`.
- Febrl F1 0.975-0.982 to 0.998-0.999 (model trained on Febrl 2); fake_1000 0.655 to 0.875.
  Incremental equals batch with the tier.
- Traps with the model (trained on `bench/generate.py`): F1 0.932 to 0.922, asks up, 2 false
  merges. Not adopted as the default; the model needs training data with hard negatives.

## 2026-12-29: step 3, survivorship by agreement and source rankings

- Done: `most_sources` (distinct sources per normal-form value, optionally weighted by
  `[sources] trust`, exact decimal sums) and `ranked_sources` (a ranking estimated from
  agreement between sources with `medmdm rank-sources`, a JSON file pinned by SHA-256 in the
  definition, never recomputed during a load). Ties stay conflicts. Tests: `tests/test_votes.py`.
- Book gold: 0.71 (`most_sources`, 6 ties to a person), 0.82 (ranked by agreement), 0.78 (trust-
  weighted vote, then ranking; 0.83 on silver). Traps, Febrl, fake_1000 unchanged (traps reward
  recency; Febrl and fake_1000 are single-source).

## 2026-12-29: step 2, named normalisers and SKOS vocabularies

- Done: `[normalisers]` and `[normalise.fields]` (per field, and per rule where a rule needs
  another form): Unicode NFKC, case and accent folding, digraph folding, Cyrillic
  transliteration (a table in `vocab/`), punctuation, word order, person names, name lists
  (Book's normal form), dates, phones, postcodes, identifiers (confusable letters, leading
  zeros), ISBN-10 to ISBN-13; and SKOS steps over `vocab/` (legal forms, abbreviations, noise
  words, placeholders): alternative labels map to the preferred label. Normal forms are computed
  once per distinct value into a lookup table the SQL joins (no SQL functions, no numpy). Also
  `[keyless] bridges = "ask"`: a keyless record linking two keys is asked about, not merged.
  Tests: `tests/test_normalise.py`.
- Traps (tuned and held-out the same): P 1.000, R 0.873, F1 0.932 (was 0.967 / 0.751 / 0.846);
  hard true matches R 0.33 to 0.78; values 119 of 131; order invariance holds. Febrl and
  fake_1000 unchanged; Book with the engine's own `name_list` 0.10 (pipeline-normalised 0.12).

## 2026-12-29: step 1, the reused-key guard

- Done: `[key_guard]` in the entity definition. A shared key alone no longer merges two records
  whose other identifying fields strongly disagree (configurable fields, field groups, measures
  and thresholds); the pair goes to the steward queue as a `key-guard` candidate with the
  question to show and the evidence per field. A person's "not the same" on a candidate also
  removes a direct rule link. Tests: `tests/test_key_guard.py`.
- Traps (tuned set; held-out seed 4242 the same): P 0.902 to 0.967, F1 0.820 to 0.846,
  reused-key P 0.25 to 1.00, values 108 to 115 of 131; order invariance holds. Febrl 3 recall
  0.9486 to 0.9463 (precision 1.000; the 15 pairs held apart are in the queue). fake_1000 and
  Book unchanged. Details: `bench/results/2026-12-29-steps-1-4.md`.

## 2026-12-29: benchmark on public datasets

- Done: `bench/datasets.py` (download into `~/.cache/med-mdm-data/<name>/`, outside the repo,
  pinned SHA-256, licence, credit and a clear-for-CI flag per dataset); loaders for Febrl,
  Splink's fake_1000 and the Book fusion set (`bench/loaders.py`); scoring for pairs, clusters,
  the steward queue and fusion (`bench/scoring.py`); a standard Splink 5 model on DuckDB as the
  reference (`bench/splink_ref.py`); the runner `bench/public.py`; entity definitions per dataset
  in `bench/entities/`. Report: `bench/results/2026-12-29-public-datasets.md`.
- Matching, rules only, best rule set: Febrl 1-4 precision 1.000, recall 0.949-0.968 (Splink
  about 1.000 / 1.000); fake_1000 precision 1.000, recall 0.486 (Splink 1.000 / 0.860). 90-100% of
  the possible-duplicate items in the Febrl queues are true pairs; a person accepting them would
  lift recall to 0.972-0.988. Batch 0.2-0.4 s per set; incremental 67 ms per record on Febrl 3, state equal to
  batch.
- Fusion, Book (licence unclear: local only): accuracy of `current` on the 100-book gold standard
  0.00 with raw author strings, 0.12 normalised first, 0.75 with a store ranking by listings;
  naive majority vote 0.74. Where a conflict opens, the gold value is among its candidates in
  about 96% of books.
- Not run: Leipzig Abt-Buy and DBLP-ACM (site did not answer). No engine logic changed.
- Gaps, most useful first: approximate comparison (or the probabilistic tier), a survivorship
  rule that settles by agreement (`most_sources`, then source trust), per-attribute value
  normalisers, a queue that does not flood when nothing settles, key-less entity types, a
  one-to-one constraint for two-source links.

## 2026-12-29: S5-lite first benchmark

- Done: `bench/generate.py`, a deterministic generator of made-up organisations with planted key
  and name variants, missing keys, hard duplicates (typos with no key), founding-year conflicts,
  disagreements a rule settles, corrections and same-name traps; `bench/run.py` writes a markdown
  report to `bench/results/`; `--check` runs a small case with thresholds in CI.
- First result (5,000 organisations, 10,546 records, seed 7):
  precision 1.0000, recall 0.9496 overall and 1.0000 on the pairs the rules are meant to find;
  178 of 178 planted conflicts found, 0 spurious; batch 0.73 s for the table (0.07 ms per
  record); incremental about 89 ms per record; incremental state equals batch state.
- Fixed on the way: normalised keys are computed once when a record is staged, and the
  candidate search joins only the affected records, so an incremental add no longer scans the
  whole table (it was growing with table size).

## Next

1. Plant false-merge traps in the generator, so precision is really tested.
2. Probabilistic tier with Splink for records with no key (the hard duplicates), as proposals;
   the public benchmark shows it is the main recall gap. Then a `most_sources` survivorship
   rule and per-attribute normalisers (public benchmark gaps 2 and 3).
3. The HTTP API, and a remote MCP server with the person from an authenticated session.
4. Domain packs as configuration (code systems, mappings), on public synthetic data.
5. One question for conflicts that appear in several views (today each view asks separately).
6. Faster incremental adds (about 40 SQL round trips each today), then the Spark backend.

## 2026-12-29: S2 engine on DuckDB

- Done: backend layer (`backend.py`, SQLGlot; DuckDB only; why in `docs/backends.md`); entity
  type definitions in TOML (`config.py`, identifiers checked so a definition cannot inject SQL);
  the pipeline as generated SQL (`sql.py`): stage, block and match per rule (exact, normalised,
  "only when a key is missing"), cluster by label propagation, survivorship per attribute
  (correction supersedes, confirmed beats proposed, source precedence, most recent; rules run in
  order until the candidates agree), two views (`current`, `confirmed_only`), lineage per value,
  conflicts with each source's claim, possible duplicates from candidate rules, a steward queue.
- Batch (`load_batch`) and incremental (`add_record`, `add_records`) share one recompute over a
  scope of whole entities; tests check they give identical state in 5 orders, and that an
  incremental add touches only its entity.
- The guard: `resolve` needs `decided_by=Person(...)` and the question shown; a `Model` can only
  `propose`, with a reason, and a proposal changes nothing. Person decisions survive reloads.
- RDF export (`rdf.py`) validated by the S1 shapes; CQ01, CQ02, CQ06, CQ07 and CQ13 run on it.
- Every SELECT the engine runs is transpiled to Spark SQL and parsed back in a test.
- CLI: `python -m medmdm.cli run <entity.toml> <records.csv> [--queue] [--rdf out.ttl]`.

## 2026-12-29: S1 core ontology

- Done: 13 competency questions with definite answers (`ontology/competency-questions.md`), then
  the lightest core that answers them (`ontology/core.ttl`: 14 classes, 20 properties, one SKOS
  scheme of decider kinds; PROV-O for lineage). Every term carries `mdm:answers`.
- SHACL shapes (`ontology/shapes.ttl`): one decider kind per decision; a match decision is by a rule
  or a person, never a model; whatever resolves a conflict or candidate is a person's decision with
  the question shown; a proposal resolves nothing; a view value has lineage to a source record and
  is selected by a rule or a person's decision.
- Tests: ontology parses; every term traces to a question and every question to a term; each
  question's SPARQL returns the expected answer on `ontology/examples/example.ttl`; the good example
  conforms and 14 bad variants are each rejected.

## 2026-12-29: S0 skeleton

- Done: package layout, Apache-2.0 LICENSE and NOTICE, README (thesis, engine not platform,
  not-a-service notice, threat model), SECURITY, CONTRIBUTING (DCO), CODE_OF_CONDUCT,
  issue templates (no real data), CI (ruff + pytest on 3.11 to 3.13).

## 2026-12-29: blind trap set

- `bench/traps.py` runs the engine on the trap set written blind in a separate repo (148 cases). Rules only: P 0.902 / R 0.751 / F1 0.820, values 108/131, should-ask 18/35, identical results in 3 orders. Weak spots: reused keys (P 0.25), hard true matches (R 0.33), newer-but-wrong values (2/8), too few asks on ambiguous cases (7/22).
