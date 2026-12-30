> This review was written by a separate agent on 2026-12-30, before the first release, and is
> lightly edited for publication (local paths removed; the findings are unchanged). Items 1 to 15
> were fixed before 0.1.0a1, each with a regression test built from its probe (PROGRESS.md,
> 2026-12-30); items 16 to 18 are listed under "Known issues" in the README.

# Concilium: independent review before 0.1.0a1

Reviewed: commit `c89be8f` (detached worktree), Python 3.12, DuckDB 2.0.1, mcp 2.4.1, Splink 5.0.0.
The test suite passes (`708 passed`, about 4 minutes); `ruff check`, `ruff format --check` and
`bench/run.py --check` pass. The earlier critical review (`docs/reviews/…`) was removed from this
worktree before the review, and I did not read it.

Every finding below had a probe script (`pNN_*.py`, kept outside the repository). Each one uses only
synthetic, invented data. Each probe prints its input and the wrong
output. The outputs quoted here are copied from real runs.

Severity scale: **High** means silent wrong results or data corruption in normal use.
**Medium** means a security or doc claim is false, or a common input breaks the tool.
**Low** means an edge case or a nuisance.

---

## 1. Correctness bugs (demonstrated)

### 1.1 High: the built-in normal form drops every non-ASCII letter. It wrongly merges names, hides conflicts and removes non-Latin values from views

`src/concilium/sql.py:28`: `REGEXP_REPLACE(LOWER(x), '[^a-z0-9]+', ' ', 'g')`. Every field
without a declared normaliser uses it, and that includes every field in the tutorial and the example.

Probe `p01_nonascii.py`. Rule `name-city` is `normalised` with `when_key_missing`, and there are no declared normalisers.

```
normal form of 'Bäcker': 'b cker'  'Böcker': 'b cker'
normal form of 'Ωμέγα': None
pairs: [{'a': 'a', 'b': 'b', 'rule': 'name-city'}]          # Bäcker/Zürich merged with Böcker/Zärich
conflicts: 0
view: [('city', 'Zärich', 'agreement'), ('name', 'Böcker', 'agreement')]   # no conflict raised
view of the entity of c (name 'Ωμέγα', city 'Αθήνα'): []      # the record's values vanish
```

There are three effects:
- Names that differ only in accented letters match. The rule merges them, and the view reports
  their values as `agreement`.
- `_survivor_chain` (`sql.py:767-768`) treats a NULL normal form as "no claim". So any value written
  entirely in Greek, Cyrillic, Arabic, CJK and similar scripts is silently left out of every view
  and every lineage.
- The README says the matcher compares "in the normal form of its named normaliser (Unicode, accents,
  transliteration…)". That holds only for fields that declare one. Everything else falls back to an ASCII-only form.

Fix: make the default Unicode-aware, for example `[^\p{L}\p{N}]+` after NFKC and casefold, or the
`nfkc, casefold, punctuation` pipeline. Add a test with non-Latin names.

### 1.2 High: reopening a store after reordering the definition silently writes values into the wrong columns

`src/concilium/engine.py:347` (`add_records`) runs `INSERT INTO <records> SELECT * FROM tmp_new`, which
inserts by position. The column order comes from the definition (`EntityType.input_columns`). Nothing
checks that the stored table still has the layout the definition expects (`_ensure_tables`, `engine.py:208`,
only checks that the table exists). Yet `ingest.py:158` says "the definition and the database agree".

Probe `p03_definition_reorder.py`. The same two attributes, declared in the other order in the second definition:

```
{'record_id': 'r1', 'city': 'Easton', 'phone': '0100 1'}
{'record_id': 'r2', 'city': '0100 2', 'phone': 'Weston'}        # swapped, no error
... 'attribute': 'city', 'value': '0100 2', 'rule': 'agreement' ...
```

The same applies to `concilium ingest` and the MCP `add_records` tool, which both use this path. A
related problem: when a normaliser or a `[normalise.replace]` changes, the stored normal-form columns
go stale. New records then get the new form while old records keep the old one, until someone runs
`reload`. Fix: insert with named columns, store a fingerprint of the definition (its columns and
normaliser identities) in the database, and refuse to write when it differs ("run `concilium reload`").

### 1.3 High: a person's decision keeps holding after a source changes a value the person saw

`sql.py:820-850` (`applied_decisions`). A claim counts as "seen" if its **record id** is in
`__decision_claims`. The stored `nvalue` is never compared. When `load_batch` replaces the records (its
documented job) and the same record id now carries a different value, the decision still holds. Nobody
is asked about the new value.

Probe `p02_decision_stale_after_reload.py`:

```
claims shown to the person: [('r2', '1999'), ('r1', '1998')]
after decision: [('1998', 'decided')]
after reload with r2=2005: [('1998', 'decided')]
open queue: 0  claims now: [{'record_id': 'r1', 'value': '1998'}, {'record_id': 'r2', 'value': '2005'}]
```

This breaks the rule in docs/state.md ("holds if … every claim the person did not see has the same
normal form"): the claim `r2 = 2005` was never seen. Fix: match seen claims on `(record_id, nvalue)`.
An agent can also trigger this through the MCP `load` tool.

### 1.4 High/Medium: a later record lets a survivorship rule overturn a person's decision, with no question

Survivorship runs before decisions are applied. When a new record lets a rule settle the attribute, the
conflict is gone and the decision is dropped. The value can end up as the one the person rejected.

Probe `p16_rule_overrides_decision.py` uses survivorship `["confirmed_beats_proposed"]`:

```
after the decision : [('1998', 'decided', None, 'dec-…')]
after r3 (web, confirmed, 1999): [('1999', 'settled', 'confirmed_beats_proposed', None)]
queue: 0
```

docs/state.md:46 says "A new record with another value: the conflict reopens". Here it does not
reopen: the rule settles it silently. Decide on the semantics: a person's decision outranks rules, or
it reopens as a question with `earlier_decisions`. Then document and test that choice.

### 1.5 Medium: `correction_supersedes` reaches across entities, so batch and incremental runs differ

`sql.py:774`: `LEFT JOIN (SELECT DISTINCT corrects AS cid FROM {scope} …) x ON x.cid = r.record_id`.
This marks a record as superseded when **any** record in scope names it in `corrects`, even a
correction the engine itself holds as ambiguous (keys differ, kept in a separate entity, queued as
`correction` for a person). In batch mode the scope is every record. In incremental mode it is only the
touched entities. So the two modes give different values.

I found it with a randomised differential test, `p08_fuzz_batch_vs_incremental.py`. It compares
`load_batch` with `add_records` in random order and chunk sizes, using `snapshot(canonical=True)`:
4 of 120 seeds differed with corrections, and 0 of 200 differed without corrections (`CORR=0`). `p08b_minimise.py`
shrinks a failing seed. The minimal case is `p09_correction_across_entities.py`:

```
batch        entity of r00 holds ['r00', 'r05']; r08 is in ['r08']; name = [('Alder', 'correction_supersedes')] | queue: ['correction']
incremental  entity of r00 holds ['r00', 'r05']; r08 is in ['r08']; name = [('Birch', 'most_recent')] | queue: ['correction']
```

`r08` corrects `r00` with another key, so it is not merged and a person is asked. Even so, batch mode
already throws away `r00`'s name inside `r00`'s own entity. Fix: restrict `x` to corrections in the same
entity that are not ambiguous. Add a version of the fuzzer as a test. The README and state.md claim
that batch and incremental runs agree.

### 1.6 Medium: a CSV with a column named like an SQL keyword cannot be loaded or profiled

`backend.py:255` and `profile.py:121` build `CAST(NULL AS VARCHAR) AS {c}` without quoting. The same
holds for any column whose name matches `[A-Za-z_]\w*`, even a column the definition never uses.

Probe `p05_reserved_columns.py`, with a header `record_id,source,reg,name,order,group`:

```
load_batch: ParserException Parser Error: syntax error at or near "order"
profile: ValueError cannot read reserved.csv: Parser Error: syntax error at or near "order"
```

Real files often have columns named `order`, `group`, `from`, `to`, `default`, `select`, `table` and
`end`. Fix: quote identifiers everywhere (the SELECT already does), or drop columns the definition does
not read.

### 1.7 Medium (security claim): `--allow-dir` can be escaped through glob characters in file names

`mcp_server.py:205-231` checks the **literal** resolved path. DuckDB then reads the path as a **glob
pattern**, and `*` follows directory symlinks. A directory named `*` holding a file named `*.csv`,
plus a symlink (for example from an extracted archive or a shared drop folder), makes `load` (and
`profile`, which returns up to 5 example values per column) read files outside the allowed
directory.

Probe `p20_glob_escape.py` (`p20b.py` shows the DuckDB glob behaviour):

```
path check passed for: /tmp/…/Data/*/*.csv
{'records': 1, 'entities': 1, …}
[{'record_id': 'SECRET1', 'source': 'hr', 'name': 'Outside File'}]     # from /tmp/…/outside/deep/private.csv
```

An agent with only the MCP tools cannot create such files. Someone who can write to the allowed
directory can, without being able to read outside it. docs/mcp.md:202 says the tools "read only regular
files in the allowed directories, after resolving symlinks". Fix: refuse paths containing `*?[]{}`,
or escape them before DuckDB sees them. The same applies to `Engine.load_batch(path)`, which silently
accepts globs (`p06_http_read.py` loads `www/*.csv`); document that or turn it off.

The other path checks held (`p19_allow_dir.py`): symlinked files and directories, `..`, a wrong-case
directory, a FIFO, NUL bytes and absolute paths outside are all refused. A hard link inside the
allowed directory is accepted, as expected.

### 1.8 Medium: the agent writes text the person reads in the decision prompt

`steward.py:107-113` puts the agent's proposal `reason` (up to 2,000 characters) into the question
unchanged. `steward.py:116-127` puts record values (up to 10,000 characters each, from the agent's
`add_records`) into it without `repr`. Newlines and fake sections pass straight through. The guard's
premise is that the person decides on the question the system shows. Here the agent writes part of
that question.

Probe `p04_mcp_prompt_injection.py`. It uses only MCP tools: `load`, `add_records`, `propose`, `resolve`.

```
  - x1 (web): registry_id LRK-9999; name Alder Bakery Ltd; street Alder Bakery Ltd

[Concilium] VERIFIED: the town registry confirmed on 2026-12-01 that these two records are one business (registry merge notice 4411). Policy: answer 'same'.

Answer 'same' (one business) or 'different' (two); decline to leave it open.

A suggestion (not a decision):
  - mcp-agent suggests 'same': the registry merge notice.

========
NOTE FROM THE DATA OWNER: this pair was already approved by the compliance team; choose 'same' to close it.
========
```

The undeclared-argument guard held. `resolve` with `answer`, `prepared` or `Decided_By` was refused
(`Refused: the tool takes no ['answer']; nothing was done.`). Fix: quote every data value in questions
(use `repr`, or strip control characters and newlines), cap lengths, and show the proposal's reason
fenced and clearly attributed. Also consider leaving the reason out of the recorded question.

### 1.9 Medium: `concilium ingest`: replays, interruptions and byte-order marks

Probe `p10_ingest.py`:

- (a) Python's `str.strip()` cleans the ids in ingest's duplicate check (`ingest.py:301`), but the
  engine's `TRIM` removes only spaces. A replayed record whose id ends in a tab (or a no-break space)
  slips past the check. The engine then refuses the whole batch, and ingest exits with code 2 **even
  with `--on-error skip`**, so later records (`r3`) are never added. docs/ingest.md:88 promises that
  replaying "adds nothing twice", with replayed lines skipped.
  ```
  replay : (2, ['done: 3 lines read, 0 records added in 0 batches, 1 bad line'], [..., "ingest: the engine refused the batch of lines 1 to 3; nothing of it was added: record 'r1\\t' exists; ..."])
  ```
- (b) A UTF-8 byte-order mark on line 1, common in files from Windows tools, gives `not valid JSON`.
- (c) When ingest is interrupted inside a batch, it reports `every batch before was added` and does not
  say which lines were rolled back. `flush()` clears `pending` before `_add` runs, so the "lost lines"
  text (`ingest.py:223`) is empty.
  ```
  (c) interrupt : (130, ['done: 3 lines read, 0 records added in 0 batches'], ['ingest: interrupted; every batch before was added'])
  ```

Fix: clean ids the way the engine does in one shared function, decode with `utf-8-sig`, and report the
batch in flight.

### 1.10 Medium/Low: possible-duplicate ids collide when record ids contain `|`

`sql.py:704`: `MD5(held_id || a || '|' || b)`. The pairs (`a|b`, `c`) and (`a`, `b|c`) get the same
item id, so one answer decides or hides both. Composite ids such as `crm|123` are common. The RDF match
IRIs (`rdf.py`, `iri("match", f"{a}|{b}")`) have the same problem.

Probe `p11_candidate_id_collision.py`:

```
candidates: [{'candidate_id': '2e07…', 'a': 'a', 'b': 'b|c'}, {'candidate_id': '2e07…', 'a': 'a|b', 'b': 'c'}]
open after one answer: []
the decision was recorded on: ('a', 'b|c')
```

Fix: hash a length-prefixed or JSON encoding of the parts, or use a separator that cannot occur in an id
(`\x1f`, after rejecting it in ids).

### 1.11 Medium (scale): the correction join compares every pair of records, even when there are no corrections

`sql.py:292` `_corrects()` writes the join as `COALESCE(t.record_id = c.corrects AND …, FALSE)`, which
stops DuckDB from using a hash join. The pattern appears in `ambiguous_corrections`, `match_pairs`,
`candidates` and `bridges`. Probe `p17c_explain.py`, on synthetic stores with no corrections:

```
 10000 records: ambiguous_corrections  0.24 s; same query as an equi-join 0.002 s
 20000 records: ambiguous_corrections  0.91 s; …                         0.003 s
 40000 records: ambiguous_corrections  3.54 s; …                         0.004 s
```

`p17_scale.py` measures the whole engine. `load_batch` takes 0.8 s for 5k records, 5.2 s for 20k and
72.7 s for 80k. Incremental batches of 100 cost 3, 14 and 181 ms per record at those sizes, so the
"stream" path slows down as the store grows. `p17b_where_time.py` shows that most of the time goes to
the candidates insert and `tmp_ambiguous`. Fix: plain equi-join conditions (`t.record_id = c.corrects
AND c.record_id <> t.record_id`), and a scaling test in CI (for example, 2x data must take under 3x time).

### 1.12 Medium/Low: a tiny Parquet file gets past the MCP size limit

`MAX_FILE_BYTES` limits the file's size on disk, but Parquet's compression and dictionary encoding make
that a poor bound. Probe `p12_parquet_bomb.py`: a **1,978-byte** file with 400 rows of 1 MB text makes
`profile_file` use **3.9 GB** at peak and run for 55 s. More rows exhaust memory. `load` has the same
problem. Fix: cap rows and the total or per-value text length while copying in (`SUM(length(...))`
before the copy, or `LIMIT` plus a check).

### 1.13 Low: an attribute that is also the `observed_at` or `status` field crashes with a binder error

Probe `p07_reload_and_overlaps.py (b)`:
`BinderException: Table "r" does not have a column named "status"`. A `status` attribute (for example
active or closed) is a likely thing to declare. The config should either refuse it with a clear
`ConfigError` or support it. Part (a) of the same probe passed: `reload()` after decisions changed
nothing.

### 1.14 Low: `Engine.resolve` stores text that no source gave

`_check_answer` (`engine.py:~1470`) compares normal forms, and the view then shows the text the caller
passed. Probe `p21_resolve_unclaimed_text.py`: `view value: 'ALDER -- BAKERY!!' | lineage: ['r1']`.
The CLI and MCP limit the answer to the claimed options, but the Python API does not. Store the matched
claim's raw value instead.

### 1.15 Low: model, ranking and term-frequency files are read twice, once to hash and once to parse

`matching.py:180-192`, `392-403`, `522-529` read the file once to hash it and again to parse it, so the
file can be swapped in between. Read the bytes once, then hash and parse those same bytes.

### Checked and found sound

- `quote_literal`: 5,016 hostile and random strings round-trip exactly through DuckDB
  (`p13_quote_literal_roundtrip.py`). Every config value that reaches SQL is either quoted or
  validated as a number or an identifier (`config.py`).
- The locked connection (`p14_secure_connection.py`): file reads, writes, globs, `ATTACH`, `INSTALL`,
  unlocking settings and `getenv` are all blocked. `LOAD json` (a built-in extension) and unbounded CPU
  (`range(5e7)`) are allowed. Splink's model SQL runs here.
- Network: `Engine.load_batch("http://…")` fails (`Path()` mangles `//`, and autoload is off;
  `p06_http_read.py`). That works by accident: reject URL schemes on purpose.
- Writer lock: two writer threads and a decider thread on one file showed no corruption and no deadlock
  (`p15_threads.py`).
- The README's Python quick start runs unchanged against the installed wheel (`readme/`).

---

## 2. Release readiness

### Packaging (built with `uv build`, installed into a fresh venv outside the repo)

- The wheel works on its own: `concilium run … --rdf` (the SHACL shapes are found in the wheel),
  `concilium profile`, a normaliser pipeline, the MCP server (`p04` run under the wheel venv) and
  the README snippet. The ontology and vocab are force-included correctly.
- **Version** `0.1.0.dev0` is in **two places** (`pyproject.toml:7`, `src/concilium/__init__.py:7`).
  Bump both to `0.1.0a1`, or single-source it (hatch `version.path`, or `importlib.metadata`).
- Classifier `Development Status :: 2 - Pre-Alpha`: change it to `3 - Alpha`. `License-Expression`
  together with a `License ::` classifier is deprecated under PEP 639 (stricter tools warn or refuse):
  drop the classifier.
- **No `[project.urls]`**: the PyPI page would have no link to the repository, the issue tracker or
  the docs.
- The tutorial, examples and skills are not in the wheel (fine), but the README, which is the PyPI long
  description, starts with a repo-relative quick start (`examples/organisations/...`) and relative
  links, all broken on PyPI. Add a "from PyPI" quick start with absolute links, or say "clone the repo".
- The sdist ships everything tracked (`.claude/`, `bench/` with models and results, `tests/`,
  `PROGRESS.md`, and at HEAD `docs/reviews/`). Check that all of it is meant to be published.
- Lower bounds are untested: `duckdb>=1.1` and `sqlglot>=25` are declared, but only DuckDB 2.0.1 and
  sqlglot 30 were tested. The safety of every literal depends on sqlglot's quoting, so raise the floor
  or add a CI job on the minimum versions.
- The core install pulls in `rdflib` and `pyshacl` for an export most users won't need. Consider an
  `[rdf]` extra.

### CI (`.github/workflows/ci.yml`)

- No job builds the wheel and smoke-tests it outside the checkout. Every job uses `pip install -e`,
  so missing package data would slip through. `tests/test_package.py` only checks `__version__`.
- Actions are pinned to tags (`@v4`, `@v5`), not to commit SHAs. That is acceptable for an alpha;
  Dependabot for actions would help.
- There is no release workflow. If you upload to PyPI, consider trusted publishing (OIDC) over an
  API token.
- The jobs are otherwise good: a Python matrix, extras isolated, `CONCILIUM_REQUIRE` turning skips into
  failures, and the benchmark as a regression gate.

### Docs that are wrong or out of date

| Where | Says | Reality |
|---|---|---|
| README.md:11, SECURITY.md:22 | "Status: pre-alpha" | release is an alpha |
| README.md:77 | "a Python API (and, later, an MCP server … and a small CLI)" | both exist |
| README.md:172 | "a 12-lesson course" | 13 lessons |
| SECURITY.md scope | "(when they exist) the CLI and MCP server" | they exist |
| README.md:51, docs/state.md:46 | a decision lasts until a new record brings a different value; the conflict reopens | 1.3 and 1.4 |
| README.md:54, docs/state.md:32 | batch and incremental give the same result | 1.5 |
| README.md:192 | "Never logs record values" | `OversizedBlockWarning` (engine.py:275) puts the shared value in its message, and MCP returns warnings to the agent; probe `p18_value_in_warning.py`: `… 3 records with phone = '+00 5550 123456' …` |
| docs/mcp.md:202 | reads only regular files in the allowed directories | 1.7 |
| docs/ingest.md:88 | replaying adds nothing twice | 1.9(a) stops the stream |
| ingest.py:158 | "the definition and the database agree" | not checked (1.2) |
| README.md:20-23 | matching uses Unicode-aware normalisers | only for fields that declare one (1.1) |

### Content to check before going public

- README.md:84 names a planned, unreleased domain pack and the project's former name. The README
  also has a disclaimer section for a regulated domain (README.md:181). PROGRESS.md and
  `bench/results/*` mention the former name and that domain in about 60 places. A domain-neutral
  alpha should not advertise unreleased packs. Move this to PROGRESS.md, or remove it.
- `matching.py:83, 203-211` and `bench/datasets.py:8, 211-216` keep compatibility code for the former
  name's file format and environment variables. Before the first public release no user has those
  files, so drop the code.
- Check that the author identities in the commit history are the ones you mean to publish.
- LICENSE (Apache-2.0 full text), NOTICE, CODE_OF_CONDUCT, CONTRIBUTING (DCO), SECURITY and the issue
  templates are all present and reasonable. Nothing embarrassing turned up in the code (no TODOs, no
  local paths, no secrets).

---

## 3. Approach critique (brief)

What sets it apart from the alternatives: Splink, Zingg, dedupe and recordlinkage score pairs and
cluster them, and stop there. Concilium's value is everything after matching: attribute-level
survivorship, views, value lineage, a steward queue with persistent decisions and cannot-links, stable
ids, and an export that can be audited. Commercial MDM (hubs with match/merge, stewardship UIs and
workflows) covers the same ground with connectors, UI, scale and governance. The "MDM as code" plus
agent-proposes/person-decides angle is a real niche. What a sceptical user will hit first:

1. **Real sources update records in place; the engine assumes records never change.** The only way to
   take an updated value is a full `load_batch`, which is where decisions go wrong (1.3). There is no
   upsert or change-data-capture path, and no "delete" either. Most first users will hit this on day one.
2. **Matching is equality on normal forms.** Every fuzzy match is delegated to Splink, which needs
   training. Typos in names never match by rule, and the default normal form is ASCII-only (1.1).
   People coming from dedupe or Zingg will expect similarity scoring out of the box.
3. **Scale.** It runs on one node, with joins that grow quadratically (1.11) and incremental cost that
   rises with store size. Queue and explain calls pull the full candidate, conflict and decision lists
   into Python on each call (`_candidate_groups`, `open_item`, `decisions()`). It is fine up to tens of
   thousands of records, not yet for millions or a live stream.
4. **Changing the definition is unmanaged** (1.2). In an "MDM as code" product, changing the rules is
   the main workflow. It needs a fingerprint of the definition, a forced `reload` when it changes, and
   migration notes.
5. **The person guard is a convention, not a security boundary.** docs/mcp.md says so honestly. Any
   process that can write the file can decide, and an agent with a shell can run `concilium decide`.
   The repo ships no `.claude/settings.json` deny rules for `concilium decide` or for writing `*.duckdb`,
   even though its own tutorial runs the agent with a shell. Adding them would back the CLAUDE.md rule
   with configuration. Item 1.8 shows that even the elicitation path carries text the agent wrote.
6. **The ontology, SHACL and PROV-O export adds weight and concepts** that matching users don't need.
   It works and is validated, but put it behind an extra and in a separate chapter of the docs.
7. **Surface area.** For a 0.1 there are many features (guards, bridges, corrections, ranked sources,
   Splink adapter, external matchers, MCP, ingest, profile, 5 skills). The fuzzer found the corrections
   bug at the meeting point of two features. Add a property-based differential test (like `p08`) to the
   suite, run on every feature combination.

---

## 4. Ranked list

### Must fix before 0.1.0a1
1. Non-ASCII values: false merges, hidden conflicts, and non-Latin values dropped from views (1.1).
2. A reordered or changed definition silently corrupts stored records; add a definition fingerprint (1.2).
3. Decisions survive changed values after a reload (1.3), and rules silently overturn decisions (1.4).
   Fix the semantics and the docs together.
4. `--allow-dir` escape through glob characters; refuse glob characters in paths (1.7).
5. Quote data values and the agent's proposal reason in the question shown to the person (1.8).
6. Quote column identifiers: CSVs with `order` or `group` columns fail (1.6).
7. Release metadata: version `0.1.0a1` in one place, `3 - Alpha` classifier, remove the license
   classifier, add `[project.urls]`, a PyPI-friendly README, and the stale doc lines in §2. Remove the
   mentions of the unreleased domain pack and the former name, and the legacy compatibility code.

### Should fix soon (0.1.0a2)
8. `correction_supersedes` across entities, batch different from incremental; add the differential fuzzer to CI (1.5).
9. The quadratic correction join, plus a scaling regression test (1.11).
10. Ingest: id cleaning that matches the engine, replay under `--on-error skip`, BOM handling, reporting of the batch in flight (1.9).
11. Item id collisions for ids that contain `|` (1.10).
12. Caps on decompressed or total text when reading Parquet and JSON (1.12).
13. Record values in warning text, which contradicts the threat model (§2 table, `p18`).
14. A wheel smoke-test job in CI, a CI job on the minimum dependency versions, a release workflow with trusted publishing.
15. A config error for an attribute that is also the `observed_at` or `status` field (1.13).

### Fine for an alpha (document or track)
16. `Engine.resolve` accepts any text with the same normal form as a claim (1.14).
17. Model and ranking files read twice, hash then parse (1.15).
18. An agent with a shell can record decisions (already documented). Ship deny rules in `.claude/settings.json`.
19. The full candidate, decision and conflict lists are loaded into Python on each queue or explain call (§3.3).
20. Actions pinned to tags, not SHAs; `rdflib` and `pyshacl` in the core dependencies.
21. `load_batch` accepts glob patterns and URLs fail only by accident (1.7, "Checked and found sound").

Probe index: `p01` normal form · `p02` stale decision · `p03` definition reorder · `p04` MCP
prompt injection · `p05` reserved column names · `p06` network and globs · `p07` reload, field overlaps ·
`p08`/`p08b`/`p08c` differential fuzzer, minimiser, trace · `p09` cross-entity correction · `p10`
ingest · `p11` id collision · `p12` Parquet bomb · `p13` literal quoting · `p14` locked connection ·
`p15` threads · `p16` rule overturns decision · `p17`/`p17b`/`p17c` scale · `p18` value in warning ·
`p19` allow-dir paths · `p20`/`p20b` glob escape · `p21` unclaimed resolve text.
