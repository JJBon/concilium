# Review 3: modelling phases 1 and 2 (`design-modelling..HEAD`, merged tree d1bf9a1)

Scope: the diff from `design-modelling` to a merge of PRs #10 (phase 1) and #11 (phase 2), 58
files, judged against `docs/design/modelling.md` (sections 4-6, 10, 11), `docs/state.md`, README
and the code's own docstrings. An independent reviewer wrote a probe for every finding
(`pNN_*`, named below); each one became a regression test in the fix (#10, #11). All data is made
up.

Counts: **5 must-fix, 11 should-fix, 7 minor.** Things I checked that held are at the end.

---

## Must-fix

### M1. The export copies every raw source record and every past version (`<type>__record_versions`)

`src/concilium/export.py:38` (`REGISTRY = (..., "record_versions")`) and `:59`.

docs/state.md:310 and export.py:9 promise that the export "holds only these outputs: no claims,
questions or texts of decisions". With `[intake] versions = true` the export also copies
`<type>__record_versions`: the staged rows of every record and every version: every field the
definition reads, the losing values, the superseded versions, `key_raw` and the normal-form
columns. That is more than the claims, sent to a file that is designed to be handed to a
warehouse. state.md's list of exported tables does not mention it either; only the module
docstring does.

Probe `p05_export_leaks_records.py`:
```
{'member__golden_current': 2, ..., 'member__record_versions': 2}
[('1', 2026-01-01, 'ann@x.org', '555 0001 (old private line)', 'Ann Oak'), ('1', 2026-02-01, 'ann@x.org', '555 0002', 'Ann Oak')]
```
Fix: drop `record_versions` from the export (or export only `record_id, observed_at, received_at`,
as the snapshot does), and say so in state.md.

### M2. Timestamps lose their UTC offset silently; versions are then ordered wrongly

`src/concilium/sql.py:1123-1124` (`typed`, timestamp: `TRY_CAST(t AS TIMESTAMP)`),
`sql.py:80` (staging of `observed_at`), used for ordering at `engine.py:961`.

DuckDB's cast of a text to `TIMESTAMP` drops the offset without converting:
`2026-01-31T10:00:00+05:00`, `... 10:00:00-08` and `... 10:00:00 UTC` all become `10:00`. It also
takes `infinity` (9999-12-31), `epoch`, `24:00:00` (next day), `2026-1-5`, and truncates a 7th
fractional digit. state.md promises a cast "with no rounding and no guessing". The new versions
feature orders versions on this staged value, so the later instant can lose. Here B
(09:00Z) is later than A (12:00+05:00 = 07:00Z), but A stays the record and B is kept as a
"late" version that changes nothing. The typed golden column says 12:00 and its `__text` says
+05:00.

Probe `p16_versions_offset_order.py`:
```
versions: [('2026-03-01 09:00:00', 'phone B'), ('2026-03-01 12:00:00', 'phone A')]
golden phone: phone A | seen typed: 2026-03-01 12:00:00 | seen text: 2026-03-01T12:00:00+05:00
```
Probe `p03_typed_casts.py` (the whole cast table: offsets, `infinity`, `epoch`, `24:00`,
`2026-1-5`, fraction truncation).
Fix: give timestamps the same plain-form regex as dates, and either refuse offsets or cast them
through `TIMESTAMPTZ` to UTC, in both `typed()` and the staging of `observed_at`. Refuse
`infinity`/`epoch`.

### M3. An attribute named `valid_from` or `valid_to` (any case) now breaks every write: a regression

`src/concilium/config.py:47` (`RESERVED` lacks them) and `sql.py:1186` (`golden_layout`).

The golden satellite's columns `valid_from`/`valid_to` collide with an attribute of that name,
which is plausible in MDM (contracts, addresses). The definition is still accepted, and then
every `add_records`/`load_batch` fails with a DuckDB binder error. On `design-modelling` the
same definition works, so an existing store with such an attribute breaks on upgrade.

Probes `p11_golden_column_names.py` and `p11b_valid_from_before.py`:
```
--- before (design-modelling):
records: 1 | view: [('name', 'Ann'), ('valid_to', '2026-12-31')]
--- after (merged tree):
_duckdb.BinderException: Binder Error: Duplicate column name "valid_to" in INSERT
```
Fix: name the time columns so they cannot collide (for example `__valid_from`, which `__` in
attribute names already prevents), or reserve the names in any case with a migration note.
Also compare names case-insensitively: `Valid_From` collides too.

### M4. Rebuilding with a datatype rewrites the golden history with values no source gave

`src/concilium/engine.py:310` (in `_ensure_golden`, `engine.py:289`).

When a definition changes an attribute's datatype, `_ensure_golden` rewrites the stored history
with `TRY_CAST(col AS <type>)`, not with the strict casts (`sql.typed`). It also leaves the new
`<attribute>__text` empty in the old rows. A historic phone `12.7` becomes `13` (DuckDB rounds)
and `12.9` becomes `13`, while the current row correctly says `12.9` does not cast. A text that
does not cast (`555 0101`) is lost from the history: typed NULL, text NULL. MQ07 ("which value
held on a date") then answers with fabricated values. This runs when the store is opened in
`rebuild` mode, before any reload.

Probe `p19_rebuild_golden_history.py`:
```
2026-03-01 .. 2026-03-02 phone = 13 | phone__text = None
2026-03-02 .. 2026-03-03 phone = 13 | phone__text = None
2026-03-03 .. None       phone = None | phone__text = 12.9
```
Fix: carry the old text into `__text` (old `c` -> new `c__text` when the old column was text),
and compute the typed column with `sql.typed(...)`, not `TRY_CAST`.

### M5. Two type names that differ only in case wipe each other's data (several types in one store)

`src/concilium/backend.py:274` (`has_table` compares `table_name = ?` exactly),
`config.py:608` (`_entity_name` allows capitals), `create_table` uses `CREATE OR REPLACE`.

DuckDB identifiers ignore case. `Engine(type "Member")` on a store that holds `member` does not
see `member__records`, so it "creates" its tables with `CREATE OR REPLACE`, which replaces
`member`'s records, entities and decisions with empty tables. There is no error and no
`DefinitionChanged`, even for a completely different definition. The root cause predates this
change (`p26b` shows it on `design-modelling`), but phase 2 makes several types in one store the
documented use (README, state.md "Several entity types"), so one typo now loses another type's
data. View names that differ only in case also share one golden table (`p11`, last lines).

Probes `p26_type_name_case.py` and `p26b_type_case_before.py`:
```
the first type 'member' afterwards: {'records': 0, 'entities': 0, ...}
tables: ['MEMBER__records']
```
Fix: lower-case (or refuse capitals in) type and view names. Make `has_table`/`columns`
case-insensitive. Refuse to create a type's tables when any `<type>__*` table exists under
another case.

---

## Should-fix

### S1. Golden `valid_from`/`valid_to` trust the caller's `now`: rows can end before they start

`engine.py:1103-1135` (`_golden`), `engine.py:1113`. The callers' `now=` parameter (public on
`add_records`, `load_batch`, `resolve`, `revise`, `reload`) is used with no check that time moves
forward. A `now` earlier than the current row's `valid_from` writes `valid_to < valid_from`; an
equal `now` writes empty rows. A wall clock that steps back (NTP) does the same.
Probe `p01_golden_time.py`:
```
ent-... 2026-03-05 -> 2026-03-01  phone 1      # ends before it starts
same-now ent-... 2026-03-05 -> 2026-03-05  phone 1
```
Fix: take `max(now, latest valid_from + 1 µs)` per table, or refuse a `now` before the
satellite's latest time.

### S2. `concilium export` cannot run while the engine is running, which is the case it exists for

`cli.py` export branch (`DuckDBBackend(args.db, read_only=True)` sits before the `try`, and only
`ValueError` is caught); docs/state.md "The export" and PROGRESS.md.

The docs justify the export by DuckDB's one-writer-process rule ("dbt would fail while an engine
process holds the store"). But the export opens the store itself, so it is refused in exactly
that situation. No MCP tool or ingest option exports from inside the engine process. The
refusal is an uncaught `WriterBusy` with a traceback.
Probe `p06_export_while_engine_runs.sh`:
```
concilium.backend.WriterBusy: ...: another process has this database open for writing ...
exit 1   (traceback)
```
Fix: an `export` MCP tool and/or `concilium ingest --export-every`, and catch `WriterBusy` in
the CLI. Also say in the docs that dbt must ATTACH the export read-only rather than build into
it: an atomic replace would discard dbt's own models.

### S3. The Parquet export is not one consistent state, and it leaves stale files

`export.py:110-116`. Each Parquet file is replaced on its own, so a reader can see a mix of
two exports, and a failure part-way leaves a mixed directory. Files of tables that are not in
this export (another type, `--type`, a view no longer declared) are left in place, older than
the manifest, and a dbt source reads them with no sign that they are stale.
Probe `p21_export_parquet_stale.py`:
```
manifest: only member__* tables (2026-03-02)
loan golden rows in the directory: 1 | in the store: 2
```
Fix: write into a fresh sibling directory and swap it (rename), or remove the files that are
not in the manifest.

### S4. Cross-file profiling is quadratic in columns, unbounded, and blocks the MCP server

`crossprofile.py:388-405` (one SQL query per comparable column pair of every file pair, both
directions) and `mcp_server.py:630` (`async def model_suggest` runs it synchronously; up to 20
files, no column cap). Three files of 40 columns and 500 rows take 80 s. Twenty such files
would take hours, with the stdio server unresponsive the whole time.
Probe `p07_suggest_scale.py`:
```
3 files x 10 columns x 500 rows: 6.4 s
3 files x 20 columns x 500 rows: 21.8 s
3 files x 40 columns x 500 rows: 79.7 s
```
Fix: one query per file pair (all distinct normal-form values with column tags, joined once),
a cap on comparable columns, a time budget, and `anyio.to_thread` in the tool.

### S5. Inclusions are measured between samples, and weak references are dropped without an `ask`

`crossprofile.py:347` (each file read with `sample`); `model_suggest.py:449` (`WEAK`). Above
`--sample` rows (the default is 100,000; MCP up to 1M), the referencing values are looked up in a
*sample* of the referenced file. A reference that holds for 100% of rows is then reported at
about sample/rows (31% here), and the why states that wrong share. Below 50% the reference is
dropped silently: `member_ref` becomes a text payload column, with no ask. Design §6 says weak
evidence "says so and asks the person". The member hub even asks "Is members.member_no known
outside members?" when loans hold it on 100% of rows.
Probe `p08_suggest_sample.py`:
```
sample=100000: rows_share=1.0  link loan ['member', 'item']
sample=1000:   rows_share=0.315 link loan ['item']; payload has member_ref; no ask about member_ref
```
Fix: compare against the full distinct set of the referenced column (a cheap `SELECT DISTINCT`
on the whole file), say in the why when a share comes from a sample, and turn 5-50% into an
ask.

### S6. Columns with ordinary export names (`Member No`, `E-mail`) are dropped, and the evidence then states falsehoods

`crossprofile.py:347` ignores the skipped-columns list that `_read` returns. A file whose
`Member No` is unique gets the why "no column or pair of columns is unique on every row", an
empty satellite, and no link from loans. The person never learns that columns were left out.
Probe `p17_suggest_header_names.py`:
```
members source: {'record_id': [], 'why': '40 rows; no column or pair of columns is unique on every row; ...'}
hubs: [('loan', ['loan_id']), ('member', [])] | links: []
```
Fix: report skipped columns in the draft (an ask per file) and in the why, or map names to
plain identifiers with the original kept.

### S7. Whole-number ids under four digits are never compared: the commonest foreign key is missed

`crossprofile.py:469` (`integer_digits < 4` is not comparable). With `member_id` = 1..300 in
both files, there is no inclusion, so loans are not linked to members. The draft asks whether
member_id is known outside members.
Probe `p18_suggest_small_integer_ids.py`:
```
inclusions of loans.member_id: []
link loan ['item'] ... ask: loans points to 1 hub only
```
Fix: compare them, and judge chance overlap by the share of the *referenced* column's range
that is covered, or by the column names; ask rather than skip.

### S8. Suggested datatypes come from lenient profile casts, not the engine's strict ones

`crossprofile.py:113` (decimal precision is not bounded) and `model_suggest.py:808` (the why
uses the profile's `TRY_CAST` date share). A date column written `2026-1-5` is suggested as
`date` with "100% parse as dates", and then 0 of its values cast in the engine. A decimal with
25 places is suggested as `decimal(28,25)`, which the engine refuses (s <= 18). Design §6 asks
for "the share of rows that break them today", which here is 100%, not 0%.
Probe `p13_suggest_datatype_vs_engine_cast.py`:
```
member_members.joined_on date | why: ...; 100% parse as dates
joined_on values that cast to date in the engine: 0 of 40
member_members.ratio decimal(28,25) ... engine refuses the datatype
```
Fix: measure the shares with `sql.typed()`, cap at the engine's bounds, and ask when the strict
share is low.

### S9. `model check` accepts models that name nothing real; the shapes allow datatypes the engine refuses

`ontology/model-shapes.ttl:53` (`keyColumn` has no `minCount`; `model_graph` makes a typed
`mdl:Column` for any name), `:99` and `:170` (pattern allows `bigint`, `double`,
`decimal(5,9)`, `decimal(99,99)`). The shapes file's header says "every hub has a business key,
found in a column of each of its sources". Nothing reads the files' headers, so a key, record
id or attribute that no file has passes. So do `bigint` and `decimal(5,9)`, which
`config.parse_datatype` refuses. Phase 1 is accepted when "a malformed model is refused".
Probe `p10_model_check_names_nothing.sh`:
```
record_id = "membr_no", business_key = ["no_such_column"], nmae = "text", phone = "bigint",
joined_on = "decimal(5,9)"  (header: member_no,name,email,phone,joined_on,updated_at)
The model 'library' is well formed (the model shapes hold).   exit 0
```
Fix: have `model check` read each source's header (no values) and add `mdl:Column` only for
real columns. Align the datatype pattern with `parse_datatype` (s <= p, s <= 18, p - s <= 20; no
`bigint`/`double`, or add them to the engine). Correct the shapes' header text.

### S10. `ingest` with versions: one unorderable line loses the whole micro-batch and stops, even with `--on-error skip`

`ingest.py:326-363`. With versions, the per-line checks are skipped (`exists = set()`). The
engine's refusal ("two versions with the same observed_at differ") then comes for the whole
batch, so `skip` stops the stream, names no line, and drops the good lines. The docs promise
"the line is counted and left out, and the rest goes on". Replays and late versions are also
counted as "records added" (3 added, 2 records stored).
Probe `p12_ingest_versions_skip.sh`:
```
ingest: the engine refused the batch of lines 1 to 5; nothing of it was added: record '1': ...
done: 5 lines read, 0 records added in 0 batches   exit 2     (with --on-error skip)
done: 3 lines read, 3 records added in 3 batches              (one was a replay)
```
Fix: check version order per line before the batch (as is done for immutability), and report
versions, late versions and replays separately.

### S11. Phase 2's acceptance ("the example loads into one store") is not shown and cannot be met as built

Design §11, phase 2; PROGRESS.md says phase 2 is done on the engine side. No entity definition
exists for the library's hubs, no hub has an `entity =`, and no test or script builds an Engine
over `examples/library`. Also, `members.csv` has versions (`member_no + updated_at`, 3 records),
which need `[intake] versions = true`, but `model.toml` has no way to say so.
Probe `p29_phase2_acceptance.sh` (no `*.entity.toml`, 0 `entity =` lines, no test, 0 `versions`
in model.toml or `model.py`).
Fix: add the entity definitions and a test that loads all three files into one store, with
references from loans to members. Add a source-level `versions` to the model file.

---

## Minor

- **m1. MQ01 misattributes composite keys.** `ontology/queries/mq01.rq:13` joins every
  `keyColumn` of the hub to every key name, so each key part is "carried by" every column. The
  RDF also loses which source column matches which key part (no order).
  `p22_mq01_composite_key.py`: `person country <- people.national_id, people.country, crm.nid, crm.ctry`.
- **m2. `[model] base` is not checked** (`model.py:219`). A non-IRI base passes `model check` as
  well formed, then `--rdf` fails with a traceback after writing 158 bytes (rdflib refuses to
  write it, so this is not an injection). `p09_base_iri.py`.
- **m3. Read-only open of a store made before the typed columns:** `to_rdf()` fails
  (`value_integer` not found), because the columns are added only when not read-only
  (`engine.py:282`). A read-only open of a store made before the golden satellites shows an
  empty TEMP golden table, so readers see "no rows" rather than "not built".
  `p25_readonly_old_store.py`.
- **m4. `uncast_records("unknown")` raises a bare `StopIteration`** (`config.py:352-353`
  `datatype_of`), which a generator caller would swallow silently. `p23_small_checks.py`.
- **m5. The golden step costs about 20% per incremental add** (two views: 95 -> 117 ms on 500
  records). Each view builds three temp tables and scans separately; one pass over all views
  would do. Growth with history is not the problem: 2.5M history rows added about 5 ms.
  `p27_incremental_cost.py`.
- **m6. The same file named twice** (CLI: no check; MCP `mcp_server.py:647` compares strings, so
  `loans.csv` and `./loans.csv` both pass) is profiled against itself and doubles every hub and
  link. `p28_suggest_same_file_twice.sh`.
- **m7. The questions file is read after its checks** (`model_suggest.py:850`,
  `read_text` unbounded). A local writer in an allowed directory can swap it for a large file
  or a symlink between `allowed_file`'s checks and the read. This needs local write access to
  the allowed directory. Code reading, no probe.

---

## Checked and held (no finding)

- **Versions, batch against incremental:** 720 arrival orders of six versions, including a
  key change that splits and a late version, all equal the batch (`p04_versions_diff.py`). A
  widened random differential (later versions also change `corrects`, a guard field and both
  reference fields) agrees on 40 of 40 seeds (`p24_versions_diff_more.py`).
- **Golden invariants under random adds, same/different decisions, conflict decisions and
  revisions (monotone clock):** no overlap, no gap, one current row, and current rows equal to
  the current entities, on 12 of 12 seeds (`p20_golden_invariants.py`).
- **The default still refuses a stored record id** (`p23_small_checks.py`).
- **A refused open (changed definition, `refuse`) leaves the golden table untouched:** the
  setup runs in one transaction and rolls back (probe removed after it showed this).
- **References** (by record id, key and entity id, aliases, `type_missing` rebinding) behaved
  as documented in the cases I tried, and the RDF IRIs agree across types. Ambiguous keys are
  never guessed: `n > 1` gives `ambiguous`.
- **MCP `model_suggest` path handling** reuses `allowed_file` (resolve, glob refusal, suffix,
  size) and the reader's `exact_file`. It is not offered with `--read-only`. A newline in a file
  name cannot inject TOML elements, because the reader refuses `[ ] { }`.
