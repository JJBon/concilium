# Review 4: phase 4, the business vault, the semantic layer and `concilium build` (`main...phase4-semantic`, 10f2cbb)

Scope: the diff from `main` to `origin/phase4-semantic` (PR #31, 25 files), judged against
issue #6, `docs/design/modelling.md` (sections 2, 7, 9, 11), `docs/modelling.md` ("The semantic
layer", "Build", "Check the project against the model"), `docs/architecture.md` and the code's
own docstrings. Every finding has a probe in `review4-probes/` (outside the package; `base.py`
builds the accepted library once into `review4-probes/base` and the probes copy it). Made-up
data only: the library example, and rows I added to it. Decisions were made only in the
probes' own stores. Installed: duckdb 2.0.1, dbt-core 1.12.8, dbt-duckdb 1.12.0,
dbt-metricflow 0.16.0, metricflow 0.214.0; a second venv with duckdb 1.1.3 for the floor.

Counts: **5 must-fix, 9 should-fix, 8 minor.** Things I checked that held are at the end.

The short version: on the unedited library, the numbers are right and follow merges and splits
(I checked merge, split, merge, split against a truth computed from the store). The weak
parts are the claims around it. `model check --dbt` lets through hand edits that change
MetricFlow's answers, and one `enabled: false` turns off its whole semantic part. Metrics on a
hub satellite measure something other than what the model says. A late transaction gets into
the engine but never into the metrics, and the build still reports that the project matches
the model.

---

## Must-fix

### M1. One `enabled: false` turns off every check of the export layers; build and check pass with a metric missing

`src/concilium/dbt_check.py:202` (`export_layers_on`), `:384` (the note), `build.py:194-206`
(step 4 does not show the notes).

`export_layers_on` decides that a project was "parsed without an export" if **any** semantic
model, metric or `concilium` source of the project is in the manifest's `disabled` list. A hand
edit that disables one metric (`config: {enabled: false}`) therefore turns off every shape gated
on `dbt:ExportLayers`: the "has no MetricFlow metric", "has no semantic model" and "has no golden
satellite" checks. The project then "matches the model" with 2 metrics where the model has 3.
`concilium build` exits 0. `model check --dbt --parse`, which passes the export, also exits 0,
with a note that is false: it says the project was parsed without an export. Disabling the
whole semantic layer in `dbt_project.yml` (`+enabled: false` under `semantic-models:` and
`metrics:`) is also accepted by `model check --parse` (exit 0, 0 semantic models). Only
`concilium build` catches that case, and only because `mf validate-configs` happens to find no
metrics.

Probe `p04_disable_passes_build.sh`:
```
== one_metric: concilium build
4/4 check: the project matches the model (36 models, 3 semantic models, 2 metrics, 54 tests)
exit 0
== one_metric: model check --dbt --parse
The dbt project in ... matches the model 'library' (..., 3 semantic models, 2 metrics checked).
Note: parsed without an export: ... were not checked
exit 0
== whole_layer: model check --dbt --parse
The dbt project in ... matches the model 'library' (36 models, 113 columns, 54 tests checked).   exit 0
```
Fix: work out whether there was an export from what dbt itself records, not from the disabled
list: the invocation's vars (`metadata.invocation_vars`, or `run_results.args.vars`), or whether
the `concilium` source is enabled. If the export was given, every disabled node that implements
an element is drift and should be named. `build` and `model check --parse` pass the export
themselves, so they should treat "layers off" as a failure, not a note.

### M2. `model check --dbt` accepts hand edits that change MetricFlow's answers

`src/concilium/dbt_check.py:130-199` (`semantic_graph` maps no filter, no measure parameters
and no dimension `expr` check), `ontology/dbt-shapes.ttl:322-340` (a foreign entity only has to
end in `__entity_id`), `:375-395` (`SemanticMetricShape`).

The section-7 promise is that "a hand edit to the dbt project cannot leave the ontology behind".
Each edit below parses, passes the check and passes `concilium build` (exit 0, "the project
matches the model"), and changes the answer:

| hand edit to `_semantic_models.yml` | check | MetricFlow afterwards |
|---|---|---|
| `filter:` on the metric `late_fees` (loans from June) | 0 violations | total 162.50 -> **90.00** |
| `type_params.measure: {name: late_fee_sum, filter: ..., fill_nulls_with: 7}` | 0 | (not measured) |
| the foreign entity `member` of `loan` reads `item_code__entity_id` | 0 | groups "by member": 61 -> **108** (item ids) |
| the dimension `name` of `member` gets `expr: phone` | 0 | `member__name` shows **60 phone numbers** |
| a second measure with `non_additive_dimension`, which `late_fees` switches to | 0 | (not measured) |
| a `unique` entity on the hub by `name` | 0 | (another join path) |
| a dimension `phone_prefix` (`expr: left(phone, 3)`) | 0 | (a new dimension) |
| `time_granularity: year` added to `late_fees`; `loaned_on` grain day -> month | 0 | (default grain changed) |

Probes `p03_semantic_drift.py` (the check, one line per edit) and `p07_drift_changes_answers.py`
(a full `concilium build` and `mf query` per edit):
```
unedited: [{'late_fees': '162.5'}] groups by member: 61 names that look like phones: 0
== metric filter          4/4 check: the project matches the model ...   total: [{'late_fees': '90.0'}]
== foreign entity swapped 4/4 check: the project matches the model ...   groups by member: 108
== dimension expr         4/4 check: the project matches the model ...   names that look like phones: 60
```
Fix: map and check everything that changes a result. A metric must have no `filter`. Its
`type_params.measure` must have no filter, no `fill_nulls_with` and no `join_to_timespine`
other than what was generated. A measure must have no `non_additive_dimension` or `agg_params`.
Every entity's `expr` must equal `<the column of its reference>__entity_id`, matched by
`dbt:implements ?r` through the reference's column, not by a suffix. Every dimension's `expr`
must equal its attribute's column. A dimension, entity or measure with a name the generator did
not write should be drift. The simplest form of all this is to compare each semantic node with
the one the generator would write, field by field, and name the field that differs.

### M3. Semantic nodes added by hand pass whenever they borrow any element's IRI, including a semantic model on a vault table; sub-nodes can never be "untraced"

`ontology/dbt-shapes.ttl:474-490` (`TracedShape`), `:229-395` (the hub and link shapes target
only `dbt:role "hub"`/`"link"`; the metric shape targets only `mdl:Metric`),
`model_dbt.py:1838-1846` (hub dimensions carry the hub's IRI, not the attribute's).

- dbt copies a semantic model's `config.meta` onto each of its entities, dimensions and
  measures. A dimension or measure written with no `meta` therefore "implements" the semantic
  model's element, so `TracedShape` can never fire for an entity, dimension or measure. The
  test `test_the_project_matches_the_model_and_every_semantic_node_traces_back` asserts
  "nothing untraced", which inheritance guarantees whatever the project holds.
- A semantic model and a metric added by hand with `meta.concilium` set to the hub's IRI and
  any role other than `hub`/`link` are not checked by any shape. Here the semantic model is
  on `sat_member_golden`, the full history (a vault table: design section 7, "never on a vault
  table"), and the project has 4 semantic models and 4 metrics where the model has 3 and 3.

Probes `p16_hand_metric_with_borrowed_iri.py` and `p03b_more_drift.py`:
```
dbt parse exit 0
violations: [] | counts: 4 4
dim_no_meta      violations=0      (its meta, from the manifest: {'concilium': '.../hub/member', 'concilium_role': 'hub'})
measure_no_meta  violations=0
```
Fix: make the role part of what traces. An entity must have role `entity`; a dimension
`dimension`, `reconciled_at` or `loaded_at`; a measure `measure`; a semantic model `hub` or
`link`; a metric `metric` with a metric's IRI. A node whose role is inherited or not one of
these is drift. Any `dbt:Metric` that implements something other than an `mdl:Metric` is drift,
and so is any `dbt:SemanticModel` that is not one hub's or one reconciled link's. Give each hub
dimension the IRI of what it implements (one IRI per hub attribute), so that MQ11 can say which
dimension implements which attribute.

### M4. A metric on a hub satellite measures the golden value of every member, not that satellite's; two such metrics share one measure

`src/concilium/model_dbt.py:1808-1832` (`owner = s.parent`, `expr: mt.column`, measures
deduplicated by name), `:1748` (`HUB_TIME`), `:1764` (`<hub>_current`).

A metric whose measure is `{satellite = "member_events", column = "name", agg = "count"}` is
generated as `count(name)` on `member_current`. That is the golden `name`, reconciled across both
satellites, for every member, including members who were never at an event. A second metric
on `member_members.name` gets the same measure name, `name_count`. It is deduplicated into the
first measure, whose IRI is the other satellite's attribute, so the two metrics are one and the
same. The check passes: it compares labels (`name` = `name`). With no `time`, the measure's time
is `reconciled_at`, the day Concilium last changed the entity's values. After a build, every
member is therefore "in" the build's month.

Probe `p10_satellite_metrics.py`:
```
member measures: [('name_count', ['member_members', 'attribute', 'name'])]
metrics -> measure: {..., 'named_members': 'name_count', 'named_attendees': 'name_count'}
mf: [{'named_members': '73', 'named_attendees': '73'}]
truth: records with a name in members: 57 | in events: 40
mf by month (reconciled_at): [{'metric_time__month': '2026-12-01 00:00:00', 'named_members': '73'}]
```
Fix: there are two ways. Either generate a satellite metric on that satellite's own rows (a
semantic view of `sat_<sat>` current rows, joined to the stable id), or refuse in `plan` and
in the shapes any satellite metric whose attribute exists in another satellite of the same
hub, and say that it measures the hub's reconciled value. Key measures by the attribute's IRI,
not by `column_agg`. Require a `time` for metrics on a hub, or leave out the time dimension
instead of using `reconciled_at`.

### M5. A late-arriving transaction gets into the engine and never into the metrics; the build passes

`staging` (from phase 3: `ldts` is the source's `observed_at`, here `loaned_on`), datavault4dbt's
`nh_link` high-water mark (`WHERE src.ldts > max(ldts)` in the target), and `build.py`, which
does not compare the engine's counts with the warehouse's.

A new loan whose `loaned_on` (2026-03-15) is before the latest loan already loaded (2026-11-29)
is the usual case for a back-dated or late-delivered transaction. The engine stores it: 301
loans, with references. The vault's transaction link drops it, because its load date is below
the high-water mark, so `loan_facts` and every metric stay at 300 loans and 162.50. dbt passes
every test and the check says "the project matches the model". Nothing compares the two
counts. The same high-water mark keeps the new hash key of a loan out when its member's email
changes (`p01`: 9 stg rows not in `nhl_loan`). That is why this case does not double count,
but it is the same silent loss. The root cause is in phase 3's staging. Phase 4 is where it
becomes a wrong metric. It also departs from design section 10 ("reading hub input from the
raw vault"): the engine and dbt each read the source files themselves, so they can disagree.

Probe `p02_late_loan_never_counted.py`:
```
max loaned_on: 2026-11-29
engine loan records: 301
export loan__references rows for L00301: [(2,)]
stg_loans rows / nhl_loan non-ghost / loan_facts: [(303, 300, 300)]
mf: [{'loans_per_month': '300', 'late_fees': '162.5'}]
```
Fix: the load date must be the time of the load (or of the batch), never a business date. Keep
`observed_at` as a payload or applied-time column, which is what datavault4dbt's design
expects. In `concilium build`, or as a dbt test, compare per link the engine's record count
(the export's references, by record id) with `<link>_entities`, and fail with the counts when
they differ.

---

## Should-fix

### S1. A failed build leaves a mixed state that MetricFlow answers from

`build.py:146-191`. Step 2 replaces the export before dbt runs. When dbt then fails part-way,
the models that read only the export (`sat_<hub>_golden`, `<hub>_ids`, `<hub>_current`) are
rebuilt, and those downstream of the failure (`nhl_loan`, `loan_entities`, `loan_facts`) keep
the earlier build. After a person merges EV-025 and M0057 and the next build fails (one late fee
that does not cast), `member_current` no longer has M0057's old id, while `loan_facts` still
points to it. MetricFlow then shows 4 loans and 3.25 in late fees with no member. Another
trigger: a source correction to a loan (another member, a later date) passes the engine and
then fails `unique_nhl_loan_loan_id` on every later build (the link is insert-only), so the
warehouse stays mixed until a full refresh.

Probes `p08_failed_build_mixed_state.py` and `p13_corrected_loan_twice.py`:
```
build failed at: dbt build exit 1
built: ['item_current', 'item_ids', 'member_current', 'member_ids', 'sat_item_golden', 'sat_member_golden'] | skipped: [..., 'loan_entities', 'loan_facts', 'nhl_loan', ...]
after the failed build: ... loans whose member is in no member row: [(4,)]
late_fees with no member name: ['3.25']
build failed: dbt build 1 dbt build failed (1: unique_nhl_loan_loan_id.7d8fe40dc6)
```
Fix: build into a copy of the warehouse (or a staging schema) and swap it in only after steps 3
and 4 pass. Or make the export layers depend on the vault (one `--select` in two phases, the
vault first, as design section 7 says) and write the export to a temporary name that replaces
the old one only after dbt succeeds. Document what a person sees after a failed build.

### S2. The semantic views' SQL is not checked: a hand edit that fans out or doubles counts passes

`dbt_check.py` maps only the YAML. Removing ` WHERE valid_to IS NULL` from `member_current.sql`
(the guard that keeps one row per stable id) passes the check and `concilium build`. The golden
history then fans out the join: grouped by `member__name`, late fees go from 162.50 to 164.00.
A `loan_facts` that reads `loan_entities` twice (`UNION ALL`) also passes.

Probes `p07_drift_changes_answers.py` (last case) and `p03b_more_drift.py` (`facts_twice`):
```
== current view, history rows   4/4 check: the project matches the model ...   by member__name sum: 164.0
facts_twice                              violations=0
```
Fix: the semantic views are generated and short. Record a checksum of each generated model's
`raw_code` in `concilium-generated.json` (or in `meta`), and have the check name any model whose
code no longer matches. Also add a dbt test: `<hub>_current` unique on `entity_id`, and
`<link>_facts` unique on the link's record id.

### S3. A model with no metrics cannot be built

`build.py:174-186`. With no `[[metrics]]`, the project still has semantic models, and
`mf validate-configs` fails with "ERROR: No metrics present in the model.". `concilium build`
exits 1 at "dbt build", although the docs present metrics as optional and the vault builds
without any.

Probe `p12_no_metrics_empty.py`:
```
no metrics: build failed at dbt build 1 mf validate-configs found errors in the semantic models or metrics
```
Fix: skip `mf validate-configs` when the model has no metrics (or generate no semantic models
then), and add a test that builds a model with no metrics.

### S4. Names that MetricFlow refuses are checked only for metrics; the project then fails to parse with an export

`model_dbt.py:175` (`_mf_name` covers the metric name, column and `by` only). An attribute or a
hub named `Signed_Up_On`, `signed_up_on_` or `x` is accepted by the model and by `generate`. It
becomes a dimension or semantic model name that MetricFlow refuses, so `dbt parse` with the
export fails ("Semantic Manifest validation failed", the name only in `logs/dbt.log`).
`concilium build` then fails at "dbt build" without naming the node. In phase 3 the same model
built its vault, so this is a regression for any model with such a name.

Probe `p15_names.py`:
```
'Signed_Up_On': generated; dbt parse exit 2 [... 'Parsing Error']
'signed_up_on_': generated; dbt parse exit 2
'x': generated; dbt parse exit 2      (log: Invalid name `x` - names may only contain lower case letters ...)
```
Fix: apply `_mf_name` to every hub, attribute and payload name that becomes a semantic name.
When one fails, leave that dimension out and list it in `left_out`, or refuse with the name,
as is done for metrics.

### S5. Renaming a metric or measure, or changing a grain, passes

`dbtsh:SemanticMetricShape` never compares `dbt:name` with the metric's label, and no shape
compares a dimension's granularity. Renaming `late_fees` to `fees_total` with its `meta` kept
passes (`rename_metric`, `rename_measure` in `p03`), even though people and dashboards query
metrics by name (`mf query --metrics late_fees`). So do a `time_granularity` added to a metric
that has no `grain` and a time dimension's grain changed from day to month (`grain_added`,
`dim_time_grain`). Probe `p03_semantic_drift.py`: `violations=0` for each.
Fix: require `dbt:name` = the element's name for metrics (and for the generated measure, entity
and dimension names), a metric's default grain only when the model has one, and day grain for
generated time dimensions.

### S6. Privacy: every reconciled attribute becomes a MetricFlow dimension, with no way to leave one out, and the export lands in the project folder

`model_dbt.py:1838-1846`, `dbt-shapes.ttl` (`SemanticAttributeShape` requires a dimension per
attribute), `build.py:111` (`export = dbt_dir / EXPORT_NAME`).

`phone` and `name` are dimensions of `member`, so `mf query ... --group-by member__phone` lists
every member's phone. The model has no way to mark an attribute as not a dimension, and
removing the dimension by hand is refused by the shape ("has no dimension phone"). A hub with
no satellite gets its business key as its dimension (`_hub_attributes` falls back to the key:
`item_code` here, an email for a person hub). Nothing MetricFlow shows is something the export
withholds, since the golden values are in the export too. But the export (golden values of
every person) is written by default into the dbt project folder, which design section 7 says
is reviewed and run in CI like code. The generated project has no `.gitignore` for
`*.duckdb`, `target/` or `logs/` (checked in `review4-probes/base/dbt`).
Fix: add an attribute-level opt-out (`dimension = false`, or a `[semantic] exclude` list),
honoured by the generator and the shape. Do not fall back to the business key as a dimension.
Write a `.gitignore` into the project and default the export to the store's folder.

### S7. At the DuckDB 1.1 floor, `concilium build` fails (the control snapshot)

The ported control snapshot uses `DATE(sdts)`, which DuckDB 1.1.3 does not have ("Scalar
Function with name date does not exist"). The build fails at `control_snap_v0` with exit 1.
The macro predates phase 4, but `concilium build` now puts it on the main path. CI's minimum
job (`ci.yml:172`) installs `.[dev]` only, so dbt is never run at the floor. The rest of the
semantic layer works on 1.1: with the PIT skipped, `mf query` gave 162.5 and 300.

Probe `p11_duckdb11.sh`:
```
duckdb 1.1.3
concilium.build.BuildFailed: dbt build failed (1: control_snap_v0); ...
      162.5                300
```
Fix: `CAST(sdts AS DATE)`. Also run the dbt job at the floor in CI, or raise the floor for the
`dbt` extra and say so.

### S8. `model check --dbt` without an export reports success

`dbt_check.py:381-388`. A manifest parsed without an export (a person's plain `dbt build` or
`dbt parse`) checks nothing of phase 4 and exits 0, with a note. Since M1 shows the note can
also be wrong, "matches the model" covers less than it claims, and the test
`test_without_an_export_the_semantic_layer_is_off_and_said_so` makes that the expected
behaviour. Fix: once the model has metrics or hubs with exports, exit 1 (or 3, "not checked")
when the layers were off, unless the person passes an explicit `--vault-only`.

### S9. The tests check what the shapes catch, not what drift can do

`tests/test_semantic_layer.py` tests three hand edits, the ones the shapes were written for: a
dimension type, an aggregation and a metric with no meta. It does not test the edits in
M1-M3 or S2, S5. The "every semantic node traces back" assertion is always true (M3). Nothing
compares the engine's counts with the warehouse's (M5). Missing cases: a metric on a hub
satellite (M4), a model with no metrics (S3), names MetricFlow refuses (S4), a failed build
followed by `mf query` (S1), a late transaction, two merges in one build, and an empty link
(it builds, and every metric returns empty, `p12`). Merge, split, merge holds (see below), but
only one merge and one split are tested.
Fix: add `p02`, `p03`, `p04`, `p07`, `p08`, `p10`, `p12` and `p16` as tests. Each needs only a
copy of the built library project.

---

## Minor

- **m1. Exit codes and early validation.** A dbt compile or runtime error comes back as 1
  ("found a problem"), while the docs say 2 on an error. A bad `--load-date` (`2026-13-45`) is
  not checked before steps 1 and 2: the store is loaded and the export replaced before dbt
  fails at `control_snap_v0` (exit 1). A dbt timeout says "cannot run dbt (pip install ...)".
  `p09_build_cli_edges.sh`. Fix: validate `--load-date` with the date rule first, map dbt's
  return code 2 to 2, and give a timeout its own message.
- **m2. "Counts only" has an exception: the load step's errors name record ids.**
  `error: load: record 'M0001': two versions with the same observed_at differ` (`p09`-style run
  in `work/p14`). A record id can be personal (an email used as the id). Fix: count them, or
  name the first by line number.
- **m3. A busy store fails the build at once (exit 3); the export step waits up to 30 s.**
  `build` has no `--busy-timeout`, unlike `export` and `ingest`. `p09`: `real 0m0.150s ... exit 3`.
- **m4. The `ERRORS: 0` string match on `mf validate-configs`' output** (`build.py:180`) depends
  on MetricFlow's wording. Use its exit code (and `--skip-dw` when appropriate) or its JSON
  output.
- **m5. Spec deviations to record.** Design section 7 says "dimensions from the golden satellite
  through the PIT (MQ07)". The semantic layer gives current values only, so historic loans are
  grouped by today's phone or name (Type 1). Bridges, part of phase 4's "Delivers" column, are
  left out. The engine reads the files rather than the raw vault (section 10; see M5). Either
  write these down as deferrals in design section 11 or implement them.
- **m6. `valid_from`/`valid_to` in MQ07 are Concilium's processing times, not business dates.**
  The query's comment answers "which value held on date D" with the golden satellite's
  validity, which is "what Concilium held at D". Say so in the query and the docs, and point to
  the PIT for business dates.
- **m7. Reference IRIs are positional** (`link/<name>/reference/<i>`, from phase 1). The foreign
  entity check and MQ08 depend on them, so reordering a link's columns quietly changes what
  `reference/1` means. Use the column name.
- **m8. Counts on an empty link return empty, not 0** (`p12`: `{'late_fees': '', 'loans_per_month': ''}`).
  This is MetricFlow's behaviour. For `count` measures, `fill_nulls_with: 0` (generated, and
  then expected by the check) would give 0.

---

## Checked and held (no finding)

- **Merges and splits follow the stable id:** merge, split, merge, split of EV-025 and M0057,
  with a build after each. MetricFlow's loans and late fees for M0057's member equal a truth
  computed from the store's `loan__references` and `loans.csv` at every step: (4, 3.25),
  (8, 5.75), (4, 3.25), (8, 5.75), (4, 3.25). Member groups: 61/60/61/60/61. The warehouse's
  `member_ids.current_id` equals the engine's current id for all 73 to 75 ids at every step
  (`p05_merge_split_merge.py`).
- **No fan-out on the unedited project:** one reference row per (record, field), one current
  golden row per stable id (the `concilium_one_current` test), `loan_facts` = 300 rows = 300
  distinct loan ids, and ghost hash keys are filtered out of the facts.
- **An unknown reference is counted, not lost:** a loan pointing to `M9999` shows up as a
  null-member group (1 loan, 9.00), the totals include it, and a `warn` test counts it
  (`p06_unknown_reference.py`).
- **A key change (a new email version) does not double count** (`p01`), although only because
  of the high-water mark in M5.
- **The check does refuse:** a changed aggregation, a dimension of the wrong type, a metric
  without meta, a dropped measure or metric, a missing foreign entity meta (as a missing join),
  a semantic model moved to the vault view `member_rows`, and a duplicate metric IRI
  (`p03b`, the branch's own tests). By reading: a metric made `ratio`, `derived` or
  `cumulative` fails "a simple metric of one measure".
- **Paths with spaces** for the store, project and export work end to end (`p09`). The export
  path goes to dbt as JSON with forward slashes, and the attach macro escapes quotes.
- **The build prints counts only on success, and test names (not rows) when dbt fails**
  (`p02`, `p08`, branch tests). Except for m2.
- **`mf validate-configs` reads the `semantic_manifest.json` that `dbt build --vars` wrote**,
  so it validates the layers that were built. It needs no network.
- **DuckDB 1.1:** the generated semantic SQL (`SELECT * REPLACE`, `ARG_MAX`, list columns) runs
  on 1.1.3. Only the control snapshot fails (S7).
- **An empty link builds and passes** (`p12`).
