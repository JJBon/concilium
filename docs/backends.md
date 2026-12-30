# Backends

The engine's logic is SQL, written once. A backend runs it.

## The choice: SQLGlot, not Ibis

The engine writes each step as a `SELECT` in one canonical dialect (DuckDB's) and passes it to a
backend. A backend for another engine translates the `SELECT` with
[SQLGlot](https://github.com/tobymao/sqlglot) and owns the few statements that differ most
between engines: create, insert, delete.

Why SQLGlot rather than Ibis:

- **Small.** SQLGlot is pure Python with no dependencies. Ibis brings a dataframe layer and
  more dependencies, which matters for something meant to be embedded.
- **The steps are naturally SQL.** Self-joins for blocking, window functions for survivorship.
  (Clustering is not SQL: it is one union-find pass in Python over the merge edges, with the
  cannot-link constraints; see [state.md](state.md).) Written as SQL, they are readable in a code review and can be
  pasted into a database console to debug.
- **Proven for this job.** The same approach (one set of SQL, transpiled per engine) is how the
  open-source Splink library runs record linkage on DuckDB, Spark and others.
- **Checked in CI, only as far as transpiling.** `tests/test_backend.py` records every `SELECT`
  the engine runs and checks that each one transpiles to Spark SQL and parses back. Nothing has
  run on Spark: a Spark backend is planned, not built.

What we give up: Ibis would also catch type errors before execution and offer a Python
expression API. If the SQL grows hard to maintain, moving the generators in `sql.py` to Ibis
expressions is a contained change: only `sql.py` and the backends would change.

## The interface

`concilium.backend.Backend` needs: `query`, `create_table` (with `temp=True` for an operation's
working tables), `insert_select`, `delete_where`, `insert_rows`, `has_table`, `drop_table`,
`source_relation` (a table to read records from: a file is copied in by a separate connection),
`transaction()` (one per public operation: commit, or roll everything back) and `writer()` (the
database's writer lock; see [state.md](state.md)). `DuckDBBackend` is the only implementation
today.

## Value normalisers without user-defined functions

Named normalisers (`src/concilium/normalise.py`) are Python. Rather than registering them as SQL
functions (DuckDB's Python functions need numpy; Spark's are slow and need a Python worker), the
engine normalises each **distinct** raw value of a field once, when records are staged, and
keeps the result in a lookup table, `<entity>__norm_map (fn, raw, norm)`. The staging SELECT joins it.
`fn` is the normaliser's name plus a hash of its steps and of the vocabulary files they read,
so a changed normaliser never reuses old normal forms. The table is plain data: any backend
that can insert rows can run it.

## The probabilistic tier

**Matching is delegated.** The engine does not score pairs: a **matcher** gives it match
evidence, pairs of records with the probability that they are the same entity, and the engine
does everything after that (thresholds, the key, look-alike and bridge guards, cannot-links,
stable ids, survivorship, views, lineage, the steward queue). `src/concilium/matching.py` describes
the input; two kinds of matcher are set in `[probabilistic]`:

```toml
[probabilistic]          # a Splink model, run by the engine through the adapter
name = "org-model"
model = "models/organisations.json"
model_sha256 = "2faf2b58..."

[probabilistic]          # or any other matcher, whose pairs the caller passes in
name = "org-model"
matcher = "acme-matcher"
matcher_version = "2.1"
model_sha256 = "..."     # optional: the hash of its model or settings, recorded in the lineage
```

- **Splink, through the adapter** (`src/concilium/splink_adapter.py`, the optional extra
  `pip install 'concilium[splink]'`). The model file is Splink's own settings JSON
  (`linker.misc.save_model_to_json`, written by `concilium splink-train`) with one more section,
  `concilium`: the normaliser identity of every field the model reads, whether the training data
  held hard negatives, an optional labelled validation and an optional term-frequency table. The
  adapter calls `linker.inference.predict()` for a batch, and for added records
  `predict_between(loaded, new)` plus `predict_within(new)` (Splink 5's replacement for
  `find_matches_to_new_records`); it computes no score itself. Splink runs on an in-memory
  connection of its own with the engine's locked configuration (below), and the records it
  needs (the fields the model reads, in their normal forms) are copied there and kept between
  calls, re-copied when a fingerprint of the engine's records (count and XOR of row hashes)
  does not match. On Febrl 3 and fake_1000 the pairs, candidates and probabilities are those of
  the engine's former scorer to 1e-16.
- **Any other matcher**: `Engine.load_batch(records, pairs=...)` and `Engine.add_records(records,
  pairs=...)` (and `concilium run --pairs FILE`) read a **pairs table**, a file, a table or a list
  of mappings: `record_id_l`, `record_id_r`, `match_probability` (required, in either order of
  ids), and optionally `explanation` (text shown to the person asked) or `bf_<comparison>`
  (Bayes factors, turned into an explanation). Splink's other output columns (`match_weight`,
  `match_key`, `gamma_*`, `tf_*`, `*_l`, `*_r`) are ignored, so `predict()` output can be passed
  as it is; any other column is refused. Every row is checked: two different ids, both loaded
  (or among the new records), a probability in [0, 1], no pair twice; in `add_records` each pair
  names a new record (a pair is given when the later of its records arrives, which keeps batch
  and incremental runs equal).

The evidence is kept in `<entity>__evidence (a, b, probability, explanation, matcher,
matcher_version, model_sha256)`, only for pairs at or above `ask_at`. Adding records next to
evidence from another matcher, model or version is refused until `load_batch` scores every
record again. A merge's lineage (`<entity>__pairs`, and `mdm:matcher`, `mdm:matcherVersion`,
`mdm:modelHash` where there is one, `mdm:matchProbability`, `mdm:mergeThreshold` in the RDF
export, CQ14) records the matcher, its version, the model hash, the probability and the
threshold. Rules-only matching (exact, normalised, keys) needs no matcher, and neither it nor a
matcher whose pairs are passed in imports Splink.

**A model file holds SQL; no SQL can read a file.** Splink's settings carry their conditions as
SQL text; the critical review (`docs/reviews/2026-12-29-critical-review.md`, B6) pinned one whose
level read a local file. The engine no longer rebuilds conditions in a data format of its own
(that re-implementation of Splink's scoring was removed): the file is pinned by SHA-256 and
reviewed like code, and Splink runs on a connection that can read nothing, so such a condition
fails (`tests/test_model_format.py`).

**No external access.** Every DuckDB connection the engine opens has
`enable_external_access = false`, `autoload_known_extensions = false`,
`autoinstall_known_extensions = false` and `lock_configuration = true`: no SQL it runs can read
or write a file, reach the network, attach a database, load an extension or change these
settings. Input files are read by a separate in-memory connection that runs only the backend's
own `read_csv` / `read_parquet` / `read_json_auto` of the given path, and copied into a working
table as text. A backend for another engine must give the same guarantee; so does the Splink
adapter's connection.

A pair's probability depends only on the two records and the pinned files, so batch and
incremental runs agree. For incremental runs the matcher's pairs with the new records decide
which existing records they touch. A matcher's blocking is its own: the engine's
`max_block_size` caps the rules' blocks, not Splink's.

**Thresholds.** At or above `merge_at` a pair merges; between `ask_at` and `merge_at` a person
is asked; below `ask_at` nothing happens. Defaults: `ask_at = 0.5`, and `merge_at = 0.99` for
every matcher. A model that never saw look-alikes overrates agreement on address and phone, and
one that did is not reliably better (`bench/results/2026-12-29-decisions.md`), so by default a
model merges only when nearly certain.

A model may default to a lower `merge_at` only if its file records a **labelled validation**
at that threshold: `concilium splink-train <entity.toml> <train> --out <model> --validate <held-out>`
with `[probabilistic.training.validation] merge_at = ...` (and `labels`, the held-out file's
column with each record's true entity; by default the training spec's `labels`) scores the new
model on the held-out file with Splink's prediction and writes, inside the model's pinned hash,
the file's name and SHA-256, the threshold, and the precision and recall there (over the pairs
the model's blocking produces; recall over every true pair of the file). Training refuses a
held-out file that is the training file, or whose records mostly equal training records in
every field the model reads. Without that record the default is 0.99; with it, the validated
threshold. The validation is of the model alone, over all its blocked pairs: a definition that
uses the model only `when_key_missing` sees a subset.

An explicit `merge_at` below that default (below 0.99 for a model without a validation) is
allowed, with a warning: `concilium.matching.UnvalidatedThreshold` through Python's
`warnings`, and the same message logged on the `concilium` logger. Every merge by the model records
the threshold it was made at in its lineage (`<entity>__pairs.merge_at`; `mdm:mergeThreshold`
in the RDF export, CQ14), next to the model's hash and the probability.

`hard_negatives = true` in `[probabilistic.training]` still records, as the person training
declares, that the data holds look-alikes (different organisations that share an address and
phone, a name, a brand or premises); it no longer changes the default. It needs `labels`:
m is then estimated from the true pairs. Expectation maximisation on unlabelled data takes the
look-alikes for matches (on the generator's data it learned that a different name is common
among true matches, m 0.006 to 0.34), so the flag is refused without labels.

**Protecting model merges against look-alikes.** Two generic defences, both configuration:

- for entity types with a business key, use the model only when at least one record of the pair
  has no key (`when_key_missing = true` in `[probabilistic]`, the recommendation, and what the
  organisation definitions do). Pairs with keys on both sides rely on the rules and the key
  guard: two different keys are strong evidence of two things, which a model that compares each
  field independently can be outvoted on by agreeing names, addresses and phones;
- the **look-alike guard** (`[lookalike_guard]`, below) holds any merge, by a model or a rule,
  of two records whose names strongly disagree while their contact details agree.

**The key guard holds model merges.** With a `[key_guard]`, a pair the model would merge on a
shared key whose other fields strongly disagree is not merged, whatever its probability; it
goes to the steward queue as a `key-guard` candidate. This is the default (`models = true` in
`[key_guard]`); `models = false` lets the model merge such pairs.

**The look-alike guard** (`[lookalike_guard]`) holds merges, by the model and by rules alike,
of two records whose names strongly disagree while every shared contact detail agrees:

```toml
[lookalike_guard]
names = ["name"]                  # the fields that name the thing (a group: ["given", "family"])
contact = ["postcode", "phone"]   # every entry must agree; "street|postcode" means either one
agree_at = 0.5                    # names agree at this word overlap (Jaccard) ...
chars_at = 0.8                    # ... or this character similarity: the key guard's measure
# measure = { name = "words" }    # words, chars, exact or best (default) per field
# normalise = { name = "org_match" }   # compare a field under another normaliser
# rules = ["name-postcode"]       # default: every match rule that does not compare the key
models = true                     # default: hold the model's merges (of pairs not sharing a key)
```

Names are compared in their normal form with the key guard's similarity; contact details
exactly in normal form, unless `measure` says otherwise; a detail missing on either record is
not agreement. A held pair goes to the steward queue as a `lookalike-guard` candidate, with the
question ("... share their contact details (postcode ..., phone ...), but their names disagree
(...). Are they the same organisation, renamed or known by another name, or two different
organisations at the same address and number ...?") and the evidence per field; a person's
answer settles it as for any candidate. The test is per pair, so batch and incremental runs
agree. Pairs that share the business key are left to the key rules and the key guard (a renamed
organisation keeps its key). On the generator's data (seed 8, with hard negatives) the
organisation definitions' guard holds none of the 1913 true pairs that share postcode and phone
and 791 of the 906 look-alike pairs; a normaliser that sorts words is a poor choice for the
guard, because the character measure then misreads a typo that moves a word in the sort order.

**The model's identity includes its normalisers.** The model file records, in its own
`concilium` section (left out of the settings the adapter gives Splink),
the normaliser steps of every field it reads and a SHA-256 over them and the vocabulary files
they read (the built-in normal form counts its word replacements). It is part of the pinned
hash. When the definition normalises a field differently, the engine refuses the model and
names the field: m and u were estimated on the old normal forms.

**Term-frequency adjustments from a fixed table.** Splink can weigh agreement on a rare value
more than on a common one, with frequencies it counts on the table it predicts on, so a pair's
score would depend on everything loaded. With `term_frequencies = true` in the training spec,
`concilium splink-train` keeps the adjustments and writes the value counts of each adjusted field
over the training records to a JSON table next to the model (`<model>-tf.json`), whose file name
and SHA-256 the model file records (inside its own pinned hash). Training removes them by
default: the table holds the training data's own values (names, towns), which for real data is
personal data that may not belong in git.

At run time the adjustments are **on by default when a frequency table exists for the model**:
the one the definition pins (`term_frequencies = "<file>"`, `term_frequencies_sha256`), or else
the one the model file records next to it. They are **off** when there is none (the model is
scored with its plain Bayes factors, and the engine logs it), or with `term_frequencies = false`
in `[probabilistic]`; `term_frequencies = true` refuses a model without a table. The adapter
registers the table as Splink's frequency lookup (`register_term_frequency_lookup`), so Splink
never counts frequencies in the records it predicts on; a value missing from the table is not
adjusted. Without a table the adapter drops the adjustments from the settings it gives Splink.
A new table is written by training again, a reviewed change like a new model. The adjustment is
Splink's own. On a generated set and on Splink's fake_1000 the adapter's scores equal Splink's
own term-frequency-adjusted prediction (which counts the frequencies in the same data) within
1e-12 (`tests/test_term_frequencies.py`). The table also records each field's normaliser
identity and is refused under another normaliser.

## Next: Spark

A `SparkBackend` would:

- transpile each `SELECT` with `transpile(sql, "spark")` and run it with `spark.sql`;
- keep tables as Delta or Iceberg tables (so `delete_where` works) or as cached temporary views,
  replacing deletes with overwrites;
- read sources with `spark.read` in `source_relation`, registering a temporary view;
- run the clustering loop the same way (it is a few rounds of a join and a group-by);
- fill `<entity>__norm_map` from the driver (the distinct values of the normalised fields), or, for
  tables too large for that, compute the same lookup with a Python UDF over the distinct values
  (`mapInPandas`), which keeps the one-call-per-distinct-value property.

For the probabilistic tier, Spark needs:

- the string similarity functions the model's conditions use. Spark has `levenshtein`, but not
  Jaro, Jaro-Winkler or Damerau-Levenshtein: register them as functions (Splink's own Spark
  backend ships a JAR of Scala UDFs for this) or train the model with Levenshtein-only
  comparisons. SQLGlot renames `jaro_winkler_similarity` to `JAROWINKLER_SIMILARITY` and passes
  `jaro_similarity` and `damerau_levenshtein` through, so the transpiled SQL parses, but it
  fails when run until the functions are registered under those names;
- `try_strptime`, in the date comparisons: SQLGlot maps `EPOCH` to `UNIX_TIMESTAMP` but leaves
  `TRY_STRPTIME`, which Spark lacks; it becomes `to_timestamp` with the format translated from
  `%Y%m%d` to `yyyyMMdd`, under `try_` semantics (`spark.sql.ansi.enabled` off, or
  `try_to_timestamp` in Spark 3.5+);
- nothing else: the scoring is arithmetic (`POW`, `GREATEST` for term frequencies), `CASE` and
  joins. A model trained for Spark is a
  different file (Splink writes its conditions in the training backend's dialect), so it gets its
  own hash; the engine refuses a model not written in the canonical dialect, rather than
  transpiling the conditions.

Clustering runs in the driver (union-find over the merge edges of the scope): on Spark that means
collecting the edges, or a distributed connected-components step (large-star/small-star) that
keeps the cannot-link constraints, which is not written.

Known gaps to close for Spark: `TRY_CAST` to timestamps, `MD5` returning the same hex string,
and `STRING_AGG(DISTINCT ... ORDER BY ...)`, which becomes `LISTAGG` and needs Spark 4. Each has a
portable alternative if needed.
