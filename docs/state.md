# State: ids, decisions, constraints, transactions, bounds

> The project was renamed from medmdm to Concilium on 2026-12-29; older records (the review,
> `bench/results/`, past `PROGRESS.md` entries) use the old name.

What the engine keeps between operations, and the rules it follows when records arrive. Written
after the critical review of 2026-12-29 ([reviews/2026-12-29-critical-review.md](reviews/2026-12-29-critical-review.md)),
which found that entity ids, decisions and "different" answers did not last, that a failure
could leave the store half-written, and that a common value or a long chain could stop it.

Every table is named `<entity type>__<table>` (for example `organisation__records`), so several
entity types share one database. `Engine.t` lists them.

## The definition a store was built with

A store keeps a fingerprint of the definition it was built with (`__definition`): its fields,
key, attributes and their survivorship, source settings, match and candidate rules, guards and
block size, the probabilistic tier's thresholds, each field's normaliser (by its identity: the
steps and the content of the vocabulary files) and the word replacements, the views, and the
columns of the records table. Records are inserted by column name, so declaring the same fields
in another order changes nothing.

Opening a store with a definition that differs in any of these raises `DefinitionChanged`,
saying what changed ("match rules: changed exact-key", "normalisers: changed name"): its
entities, values and queue follow the old definition, and records added now would get other
normal forms than the stored ones. That covers `add_records`, `concilium ingest`,
`concilium decide` and the MCP server (which does not start). To adopt the new definition:

- `concilium reload DEF --db DB` (`Engine(et, backend, definition_changed="rebuild").reload()`)
  rebuilds every entity from the stored records with the new definition and keeps people's
  decisions. It cannot add a field the old definition did not read (the store never kept it):
  then load the source records again;
- `concilium run DEF FILE --db DB` (a batch load) replaces every record and rebuilds;
- or start a fresh database.

With `definition_changed="rebuild"` the engine opens and refuses every other write until one
of these has run. The matcher's model and version are not in the fingerprint: the stored
evidence records them, and a change is refused with its own message (`MatcherChanged`, below).

## Stable entity ids (`cluster.py`)

An entity id is issued once, stored in `__entity_ids` with a sequence number, its first record,
its origin and its parent, and never reused.

1. A new cluster gets `ent-` + the first 16 hex digits of MD5 of its smallest record id; if that
   id was ever issued, MD5 of `<record id>|1`, `|2` and so on.
2. A cluster that holds the records of one old id keeps it.
3. **Merge**: the cluster keeps the oldest id (the smallest sequence number); the others become
   aliases in `__aliases`, pointing at it (aliases of aliases are re-pointed).
4. **Split**: the part with the most of the old id's records keeps it (a tie: the part with the
   smallest record id); the other parts get new ids, with the old one recorded as their parent.
5. An absorbed id is not revived when its records split off again: they get a new id, and the
   alias stays with the heir.

`current_id(id)` follows an alias to the id in use; `records_of`, `view` and `lineage` accept an
old id. `entity_history(id)` gives origin, parent and aliases.

**Batch and incremental runs agree up to renaming.** Ids depend on the order records arrived
in (rule 1 and the merge rule), so two runs of the same data in different orders can name the
same entity differently. `snapshot(canonical=True)` renames every entity "entity of <its
smallest record>"; the differential tests compare canonical snapshots, and the trap scorer
compares clusters, not ids.

## Decisions that last

A person's answer to a conflict is stored with the entity's id, the view, the attribute and the
claims the person saw (`__decision_claims`: record and normal form of its value). A decision
holds for those claims only: the record ids **and** their values. On every recompute the
latest decision in force on a view, entity and attribute **holds** if the chosen value is still
claimed and every claim with another value is one the person saw, the same record with the
same normal form (a record whose value changed since, after a `load_batch`, is a claim they did
not see).

- A new record that agrees with the decided value: the decision holds, nothing is asked.
- A new record with another value, or a record whose value changed: the conflict reopens; the
  queue item carries `earlier_decisions` (who chose what, the claims they saw, and
  `new_claims`: the claims they did not see).
- **A rule does not overturn a decision.** Survivorship runs first; when the claims changed and
  the rules alone would now set the chosen value aside (a new confirmed record for the value
  the person rejected, under `confirmed_beats_proposed`), the chosen value's claims are put
  back beside the new ones, so the question reopens instead of the rule settling it silently.
  When the person decides again, the new decision holds for the claims they saw then (if it
  agrees with what the rules pick, the value simply shows as settled).
- **A value no source claims any more** (every record that gave it now says something else):
  the decision lapses, as there is nothing left to choose it from. The attribute follows the
  rules again: a conflict if they leave one (with the earlier decision in
  `earlier_decisions`), or settled if the sources now agree. The decision stays in
  `decisions()`.
- After a merge the decision follows the surviving id through the alias.

## Who records a decision

Only a person, through the engine's person guard (`decided_by` a `Person`, the question shown):
in the MCP client's prompt (`concilium mcp`, not in strict mode), or by typing
`concilium decide` themselves. No agent path records one: `tutorial/tour.py decide` prints the
command, and `concilium mcp --strict` returns it from `resolve` and `revise`. The guard checks
the kind of decider, not who calls; [mcp.md](mcp.md) ("Every path to a decision") lists each
path and what keeps an agent off it.

## Revising a decision

`Engine.revise(decision_id, same=... | value=..., decided_by=Person(...), question=...)` gives a
new answer to an earlier person's decision, on a candidate (`same`) or a conflict (`value`, one
of the values claimed now). The new decision **supersedes** the earlier one: both stay in
`decisions()` (the new one's `supersedes` names the old one), only the new one is in force, and
the RDF export links them with `mdm:supersedes` (a sub-property of `prov:wasRevisionOf`; CQ16;
the shapes require every two decisions on one item to be in one chain of revisions). Revising a
"different" to "same" lets the records join; a "same" to "different" makes it a cannot-link.
Only a person revises (a `Model` gets `GuardError`), with the question they were shown; a
proposal cannot be revised, nor a decision a later one already superseded.

## Cannot-link

A person's "different" on two records is a constraint, not a deleted pair. No rule, model,
bridge or person's "same" may put two records a person kept apart into one entity, not even
through other records. Clustering (`cluster.constrained_components`) does not depend on the
order of the edges or of the records' arrival:

1. People's "same" links are settled first, then every rule and model link, each in the same
   way (2 and 3).
2. Records in a constraint are anchors. A record in none goes to its **nearest** anchor (the
   fewest links, through such records only); one equally near both sides of a "different"
   (the third record that links them) is on its own.
3. A link is **held** if it lies on any path between two records kept apart (found with the
   block-cut tree of the graph of anchors and records). Every other link joins.

So a record linked to both sides joins **neither**, whatever the rule or record order, and each
of its links becomes a `cannot-link` item ("joining these would put s1 and s2 in one entity, and
the steward decided those are different"); the queue groups them into one item that asks which
side it belongs to, or none. A person answers them together with
`resolve_many({item: same, ...})`: `same` for its side and `different` for the others, or
`different` for all to keep it on its own. Answered one at a time, a "different" for one side
leaves the record linked to the other side only, so it joins it.

Two people's "same" answers that together would join a kept-apart pair are both held and asked
again; `different` on one of them settles it, or revising the earlier "different" (above).

## Corrections

A record whose `corrects` field names another record is **linked to it** (built-in match rule
`corrects`, before every other rule), whether or not it repeats the key or any other field: a
delta that sends only the corrected phone attaches to the entity of the record it corrects, and
`correction_supersedes` then lets it win. Its key guard and look-alike guard questions are not
asked: the record says what it corrects.

- **Ambiguous**: both records carry a key and the keys differ (the correction names one record
  and carries another's key). It then merges with no keyed record, like a keyless bridge: the
  correction link and its links to keyed records are `correction` questions, each answered on
  its own. While it is kept apart it supersedes nothing: `correction_supersedes` counts only a
  correction in the same entity as the record it corrects. A keyless correction that a rule links to another key attaches to the record it
  corrects; the rule link is a `keyless-bridge` question.
- **Dangling**: a correction of a record that is not loaded links to nothing until that record
  arrives (batch and incremental runs agree in any order). It is listed by
  `Engine.dangling_corrections()` and announced with a `DanglingCorrectionWarning`.

## New versions of a record

Records are immutable by default: a record id that is stored already is refused, and a source
that changes a record is taken with a full `load_batch`. With

```toml
[intake]
versions = true
```

a record with a stored record id is a **version** of that record. Every version is kept in
`<type>__record_versions` (the staged record, and when it was received); the record, the one
that is matched, clustered and claims values, is its latest version by `observed_at`.

- A version **later** than the record's latest replaces it: the record's entity and every entity
  its old or new values touch are recomputed, as for a new record. A version that changes the
  key may move the record to another entity (a split, with the rules of stable ids above).
- A version **earlier** than the latest (it arrived late) is kept and changes nothing else.
- A version **equal** to a stored one (every field) is a replay: taken once, changing nothing.
- Two versions of one record with the **same `observed_at`** that differ, or a record with
  several versions one of which has **no `observed_at`** (or one that does not parse), cannot be
  ordered: the operation is refused and rolled back, naming the record id.
- `load_batch` takes a table with several rows per record id in the same way (the latest is the
  record), and replaces every stored version.
- **Decisions** behave as when a reload changes a value: a decision holds while the claims it
  was made on stand (record and value); a new version that changes a value the person decided
  on reopens the question, with the earlier decision beside it; a decision whose value no record
  still claims lapses.
- A block's size counts every record that ever had the block's value in any version, so that a
  block never shrinks and batch and incremental runs agree on which blocks are too big.
- `reload` rebuilds from every version; `Engine.record_versions(record_id)` lists them.
- `concilium ingest` passes a repeated or stored record id to the engine as a version. It asks
  the engine first, line by line (`Engine.check_versions`, which changes nothing), so a line
  that cannot be ordered is one bad line (skipped with `--on-error skip`), and a replay is
  counted apart, not as added.
- The setting is part of the definition's fingerprint (only when true). It is refused with a
  probabilistic matcher for now: a new version would need its pairs scored again.
- The randomised differential test runs with versions arriving in any order, with the guards,
  corrections and references on.

## Several entity types, and references between them

A store holds any number of entity types, each with its own `Engine` over the same database
(one backend, or one per thread on the same file) and the same writer lock. Each type has its
own tables, so its stable ids, decisions, queue and definition fingerprint are its own: a
reload or a changed definition of one leaves the others as they were, and two types may use the
same record ids. Entity ids are unique within a type; a reader that mixes types names the type
with the id (the RDF export does: `<base><type>/entity/<id>`).

DuckDB's names ignore case, so names are compared in any case: a type whose name differs only in
case from one the store holds (`Member` next to `member`) is refused when it is opened, as it
would share the other's tables; so are two views, or two attributes, of one type whose names
differ only in case.

A definition may declare **reference fields**: a field whose value names a thing of another
entity type (or of its own) in the same store.

```toml
[references.member_ref]
type = "member"
by = "record_id"       # the member's record id (the default)

[references.member_email]
type = "member"
by = "key"             # the member's business key, compared in normal form

[references.member_entity]
type = "member"
by = "entity_id"       # a stable id the member type issued (an old one through its aliases)
```

`<type>__references` is a **view** over the referencing records and the referenced type's
current entities: record_id, field, referenced_type, entity_id, resolved_by (`record_id`, `key`,
`entity_id`, or `alias` for an id a merge absorbed) and status. It is resolved when it is read,
so a merge or a split of the referenced type moves every reference with nothing recomputed: a
record id or key follows its record to the entity that holds it now, and an old entity id
follows its alias to the id that kept its records. `Engine.references()` gives the same rows.

- **Unresolved** references are counted (`stats()["unresolved_references"]`) and listed by
  record id and field with the reason (`Engine.unresolved_references()`), never by value:
  `not_found`; `ambiguous` (a key carried by records of two or more entities, kept apart by a
  guard or a person); `type_missing` (the referenced type has no tables in this store yet: the
  view is made again when they appear); `incomparable`.
- **By key** compares the field's normal form with the referenced records' key normal form, so
  both must be made the same way: the field's normaliser (or the built-in text normal form with
  the same word replacements) must be the one the referenced type's stored definition names for
  its key, and the key must be one field. Otherwise every reference of that field is
  `incomparable`, and a `ReferenceWarning` says so when the store is opened; refer by record id
  instead, or give the field the key's normaliser.
- A record with no value in a reference field has no reference there.
- The referenced type's definition is read from the store (`<type>__definition`), not from its
  file; when it is stored again (a new store, a rebuild), every view that refers to it is made
  again.

## Typed values

An attribute may declare a datatype (`datatype = "integer"`, `"decimal(8,2)"`, `"date"`,
`"timestamp"`, `"boolean"`; `"text"` by default). The text claim is unchanged: it is what is
matched, chosen, shown, traced and decided on. The view values (`<type>__values`) carry the
typed form next to it, in one column per kind (`value_integer`, `value_decimal` as
DECIMAL(38, 18), `value_date`, `value_timestamp`, `value_boolean`), so that one table holds every
attribute; the golden satellites below have one column per attribute, in its own type.

A text casts only when it is written plainly in that type, with no rounding and no guessing:
`-12` for an integer (not `12.0`); for `decimal(p,s)` at most s digits after the point and p - s
before it (`1.234` is no `decimal(8,2)`); `2026-01-31` for a date (no other order, no 30
February); a timestamp as below; true/false, t/f, yes/no, y/n, 1/0 for a boolean. A
text that does not cast keeps its text and has no typed form. Such texts are counted per
attribute and view (`Engine.cast_failures()`, `stats()["uncast_values"]`) and their records
listed by id (`Engine.uncast_records(attribute)`), never shown. A decimal is declared with
`s <= 18` and `p - s <= 20`, so that it fits the values table's column exactly. Datatypes are
part of the definition's fingerprint (only when one is declared: older stores open unchanged).

**Timestamps**, typed values and `observed_at` alike, are ISO 8601 and kept in UTC: a date
(`2026-01-31`, its midnight) or a date-time (`2026-01-31T10:00`, a space for the `T`, with
optional seconds and up to 6 fractional digits), with an optional offset (`Z`, `+05:00`, `+0500`,
`-08`). A value with an offset is converted to UTC (`2026-01-31T10:00+05:00` is 05:00); **a value
without an offset is taken as UTC**. Anything else does not parse: `infinity`, `epoch`, `24:00`,
a leap second, a 7th fractional digit (it would be cut off), a zone name (`10:00 UTC`), a month
or day of one digit, other orders. Versions are ordered on the UTC instant.

The intake keeps an `observed_at` that does not parse as a timestamp empty, as before (that
record never wins `most_recent`), but records it: `<type>__intake_issues` (record id, field,
issue), `Engine.intake_issues()`, `stats()["unparsed_observed_at"]` and an `IntakeWarning`, by
record id only.

## Golden satellites

`<type>__golden_<view>` is the documented output of each view, and the table a warehouse reads
(dbt declares it as a source in phase 3). It is the **golden history** of each stable entity id,
in two times (issue #34): one row per period of its business history, per change of what
Concilium holds:

| Column | |
|---|---|
| `entity_id` | the stable id |
| `valid_from`, `valid_to` | **processing time**: the engine's time of the operation that made the row, and of the one that ended it (NULL while Concilium holds it) |
| `business_from`, `business_to` | **business time**: when the row was true at the sources, from their `observed_at` (`business_to` NULL: still true; `business_from` NULL: no record of the entity has a time) |
| `<attribute>` | the view's value, in the attribute's datatype (text for text; NULL when it is in conflict, or its text does not cast) |
| `<attribute>__text` | the text, for an attribute with a datatype |
| `<attribute>__status` | `settled`, `decided` or `conflict` (NULL: no record gives a value) |
| `<attribute>__rule` | the survivorship rule that chose it (`agreement` when the sources agree) |
| `<attribute>__decision_id` | the person's decision that chose it, a pointer into `<type>__decisions` |
| `<attribute>__records` | the records behind it (its lineage then), sorted |

These names are reserved: no attribute may be named `entity_id`, `valid_from`, `valid_to`,
`business_from` or `business_to`, in
any case (DuckDB compares column names in any case), and no attribute name has a double
underscore, so none ends in `__text`, `__status`, `__rule`, `__decision_id` or `__records`. A
definition that does is refused in those words. **Upgrading**: a store whose definition has an
attribute named `valid_from`, `valid_to`, `business_from` or `business_to` must rename it (and
rebuild) before it opens.

**Business time.** The row true at a business instant is what survivorship gives over what the
sources had said by then: each record as its latest version observed at or before it (a record
with no `observed_at` counts at every instant), the same rules, and the people's decisions in
force, each holding where the claims are ones the person saw. The rows change only at the
sources' `observed_at`; an entity's first row starts at its earliest, its last has no end, and
the rows Concilium holds now follow one another with no gap or overlap. The **current row** is
the held row with no `business_to`. Entity membership is as Concilium knows it now.

A row ends, and the entity's next row starts, at the operation that changed anything in it: a
value, its status, the rule or decision behind it, or the records behind it (MQ07 asks which
value held on a date and from which records). An operation that changes nothing for an entity
(a reload of the same records, a record of another entity) adds no row for it. When entities
merge, the absorbed id's last row ends and the surviving id's next row starts at that operation
(`<type>__aliases` maps the old id); after a split the id that keeps the larger part starts a
new row (its records changed) and each new id its first; an entity a batch load no longer holds
ends.

- `valid_from` and `valid_to` are **processing time** (transaction time: when the engine's view
  changed: a load's time, under `concilium build` the build's load time, or a person's
  decision's); `business_from` and `business_to` are **business time** (from the sources'
  `observed_at`). A record that arrives late (observed before the ones loaded, or an earlier
  version of a record, which now recomputes its entity) changes the business history: the rows
  it changes end, their successors start, and every other row stays as it was held, so the
  history as held at an earlier processing time reads as it did.
- **The times never go backwards.** An operation whose time (`now`, given by the caller or read
  from the clock) is not later than the satellite's latest change is recorded 1 microsecond
  after that change, so no row ends before it starts and none is empty; the operation itself
  is not refused (a clock stepped back must not stop the engine). A `now` with a time zone is
  taken in UTC.
- `Engine.golden(view)` gives the current rows; `business_at=` the rows true at a business
  instant, as held now; `as_of=` as held at a processing instant (the current rows then, or with
  `business_at=` the rows held true at that instant); `history=True` every row, of both times.
  The current row of an old id finds the entity that absorbed it.
- A store made before business time keeps its rows, their business times empty, until each
  entity is next recomputed: its business history is then held from that operation, and the row
  before ends. It needs no rebuild (no `DefinitionChanged`).
- A store made before the satellites gets one row per entity, valid from when it is opened. A
  definition rebuilt with other attributes, datatypes or views keeps the history in the columns
  both layouts have. An attribute keeps its text (from its `__text` column, or its value when it
  was text), and a new datatype is cast from that text with the same strict casts as the live
  rows: a text that does not cast stays in `__text` with no typed value, and no rounding makes a
  value no source gave. A view that is no longer declared keeps its table, unchanged.
- Batch and incremental runs agree on the business history held now (the canonical snapshot
  compares it); their processing histories differ, as their operations do.

**The export.** `concilium export --db DB --out warehouse.duckdb` (or a directory for Parquet;
`concilium.export.export`) writes every type's golden satellites (all rows), its references (as
resolved at the export, as a table), entities, aliases and id registry, and a `concilium_export`
manifest, to a separate file. dbt reads that file, not the store, because DuckDB lets one
process open a file for writing and then no other process may open it at all, not even to read:
dbt would fail while an engine process (`concilium mcp`, `concilium ingest`) holds the store,
and a dbt run would stop the engine. The export is taken under the writer lock in one
transaction (one consistent state), replaces its file atomically, and holds only these outputs.
No table that holds source records or claims is exported: not the records, not
`<type>__record_versions` (every version, losing values included), not the claims, values,
lineage, questions or decisions (`concilium.export.EXPORTED`; a test checks every exported table
and column against a list). The engine's own connection cannot write files; a separate
connection writes the export.

- **While the engine runs.** `concilium export` opens the store read-only. While another process
  has it open for writing, DuckDB lets no other process open it, so the command waits and
  retries for up to `--busy-timeout` seconds (30 by default), then stops with a plain error
  (exit 3). `concilium mcp` and `concilium ingest` close the store after each tool call and each
  batch, so an export runs in the next gap. An application that keeps its engine open exports
  through it: `Engine.export(out)` uses the engine's own connection. There is no MCP tool for it:
  the server writes no file an agent names.
- **A Parquet export is one directory, whole.** It is written into a new directory next to the
  one named, which then takes its place (two renames: a reader sees the old export or the new
  one, or for that instant none), so no file of an earlier export is left (another type, a view
  no longer declared). A directory that holds anything but Parquet files is not replaced.
- **dbt reads the export, read-only.** Attach it (`ATTACH 'concilium.duckdb' AS concilium
  (READ_ONLY)`, or a dbt-duckdb `attach` entry with `read_only: true`) and build the warehouse
  in another file: the next export replaces the whole file, and any model built into it would
  be lost.

## Transactions and one writer

Every public operation that writes (`load_batch`, `add_record`, `add_records`, `resolve`,
`propose`, setting up the tables) runs in **one transaction** under the database's **writer
lock**. A failure rolls everything back, so the store is as before and the operation can be
retried. Working tables are TEMP tables, private to the connection, dropped at the end.

- In one process, the lock is per database file (or per in-memory database): a second writer
  waits up to `lock_timeout` (60 s by default) and then gets `WriterBusy`. Use one
  `DuckDBBackend` per thread; reads do not wait.
- Across processes, DuckDB allows one process to open a file for writing; a second one gets
  `WriterBusy` at once. Its message names the file (and, where DuckDB says, the program and its
  process id) and what to do: close the other program, or, to only read a store that the other
  program also only reads, open it read-only (`concilium mcp --read-only`, `concilium export`,
  `DuckDBBackend(path, read_only=True)`). Every command prints it as one line and exits with 3,
  no traceback. On Windows DuckDB locks the file for every other program and passes on the
  system's message, in the system's language; the file is then tried directly, and a sharing
  violation is read as busy.

## External access

Every DuckDB connection runs with external access, extension autoloading and autoinstalling off,
and its configuration locked, the Splink adapter's own connection included: a Splink model file
holds SQL conditions, and they can read nothing. See
[backends.md](backends.md#the-probabilistic-tier).

## Match evidence

The engine does not score pairs. A matcher gives it pairs with their probability
(`src/concilium/matching.py`): a pinned Splink model, which the engine runs through the adapter
(`src/concilium/splink_adapter.py`: Splink's `predict()` for a batch, `predict_between` and
`predict_within` for added records, the pinned term-frequency table registered as Splink's
lookup), or any other matcher, whose pairs table the caller passes with `pairs=` (checked row by
row; in `add_records` each pair names a new record). The pairs at or above `ask_at` are kept in
`<type>__evidence` with the matcher, its version and the model hash; adding records next to
evidence from another matcher, model or version is refused until `load_batch`. Everything after
that is the engine's: the thresholds, guards, bridges, cannot-links, ids, survivorship, lineage
(the matcher, version, model hash, probability and threshold of each merge) and the queue. Rules
alone need no matcher and never import Splink.

- **Below `ask_at`.** By default only the pairs at or above `ask_at` are stored. With
  `[probabilistic] keep_below_ask = true` every pair the matcher gives is kept, for explanations
  (`Engine.match_evidence(a, b)` gives the row and its outcome: merge, ask or nothing); the
  pipeline still reads only the pairs at or above `ask_at`, so the result is the same.
- **Validation records.** A Splink model records its validation on held-out labelled data in
  its file. Another matcher's validation is a sidecar file (`concilium-matcher-validation/1`),
  named in `[probabilistic] validation` and pinned by `validation_sha256`, written by
  `concilium validate-matcher DEF RECORDS --pairs P --labels COL --training T --out FILE`: the
  held-out set's name and hash, the pairs file's hash, precision and recall at `merge_at`, and
  the overlap with the matcher's training records (refused above the limit, or if they are the
  same file). The record must name the definition's matcher, version and model hash. Only with
  one does `merge_at` default below 0.99; without one it is 0.99 and a lower one warns.
- **A matcher or Splink upgrade.** Adding records next to evidence from another matcher, model
  or Splink version is refused (`MatcherChanged`). For a Splink version change the message
  names both versions and the full reload: `concilium reload DEF --db DB` (`Engine.reload()`:
  `load_batch` of the stored records; people's decisions are kept). Another matcher reloads
  with its new pairs for every record (`--pairs`).

## Bounds

- **Clustering** is one union-find pass: a chain of any length finishes, the same in any order
  (tested on the reviewer's 1,800-record chain).
- **Block size.** A block is the set of records equal (and not null) on the columns a rule
  compares: a match rule, a candidate rule, or the guards and bridge checks that reuse them (a
  matcher's blocking is its own; Splink's is capped below). A block of n records costs n(n-1)/2 comparisons. One with more
  than `[blocking] max_block_size` records (default 200, at most 19,900 comparisons per block;
  raise it in the definition, `[blocking] max_block_size = 1000`, where a bigger block is meant) is
  not compared pairwise by any rule
  that blocks on those columns; other rules still compare its records. It is stored in
  `__oversized_blocks` (columns, value, size, rules), counted in `stats()["oversized_blocks"]`,
  listed by `oversized_blocks()` and announced with an `OversizedBlockWarning`. Records are never
  removed, so a block that grew too big stays too big: when it grows past the limit, its old
  records (at most `max_block_size`) are recomputed without its pairs, as a batch run would
  have them. Records that merged through that block alone split apart. The exception is a
  match rule on the business key alone (no rule for a missing key, no guard): an exact key
  match is never dropped for block size, so in an oversized block it links each record to the
  block's first record (n - 1 pairs, one entity), in batch and incremental runs alike; the
  block is still listed, the rule named as linking it (issue #17).
- **Splink's blocking.** Before Splink predicts (a batch, or records added), the adapter counts
  each of the model's blocking rules with Splink's own block counts
  (`splink.blocking_analysis.n_largest_blocks`, a group-by on the rule's columns that makes no
  pairs, looked up in the installed Splink). In a batch a block of n records costs n(n-1)/2
  comparisons; for added records, new times stored plus new among themselves. The operation is
  refused (`BlockingTooLarge`), with nothing scored or stored, when one block has more records
  than `[blocking] max_block_size`, or when the rules' comparisons add up to more than
  `[blocking] max_comparisons`: default 10 million, about half a minute of Splink on one core
  (Febrl 4's 0.39 million take 1.2 s), and well within memory. The total is an upper bound: a
  pair in blocks of two rules counts twice (Febrl 3: 104,712 counted, 87,583 made). Febrl's
  Splink definitions raise `max_block_size` to 300 (Febrl 4's surname block has 256 records).
- **Steward queue.** `steward_queue(limit=None, offset=0, pairs_per_item=50)`: conflicts (by
  entity, attribute, view), then possible duplicates grouped by the entities open candidates
  link. A group of one pair is a `candidate` item; a bigger one a `candidate_group` with its
  first `pairs_per_item` pairs (each answered on its own) and `pair_count`. `queue_size()` counts
  items. 1,000 records with one name (with the limit raised to 1,000) are one item (about 1 s),
  not 499,500.
- **Keyless bridges** default to `"ask"`: a record with no key that the rules for missing keys
  (or the model) link to two or more keys merges with none; each link is a question.

## Not fixed yet

- Incremental adds still take about 40 SQL round trips each.
- Grouping the queue reads every open candidate pair into Python; a store with tens of millions
  of open pairs would need it in SQL.
- An incremental add with a Splink model also runs two Splink predictions (about 50 ms, plus a
  fingerprint of the loaded records) and the block count (about 20 ms on Febrl 3); a large store would need Splink's own blocking index
  rather than the mirror.
- A matcher's validation record is checked against its own pins, but the held-out set itself is
  not stored: the hash in the record names it, and the person who pins it vouches for it.
- The MCP server ([mcp.md](mcp.md)) is for one local person over stdio; a remote server would
  need the person from an authenticated session. Outside strict mode it trusts the client to
  show the person the prompt.
