# Feeding records from a stream: `concilium ingest`

`concilium ingest` reads JSON lines, one record per line, and adds them to a database in
**micro-batches**, each in one transaction, with the engine's incremental path (the same as
`Engine.add_records` and the MCP `add_records` tool): only the entities the new records touch
are recomputed.

```sh
concilium ingest --entity entity.toml --db state.duckdb --jsonl new.jsonl
producer | concilium ingest --entity entity.toml --db state.duckdb --jsonl -
```

| Option | Default | What it does |
|---|---|---|
| `--jsonl FILE` | (required) | the JSON lines to read; `-` for standard input |
| `--batch-size N` | 100 | a batch is added when it holds N records |
| `--max-wait S` | 2 | or when its first record has waited S seconds (a slow stream still gets its records in) |
| `--on-error stop\|skip` | `stop` | what a bad line does (below) |
| `--busy-timeout S` | 30 | how long a batch waits for another writer before ingest stops |

After each batch it prints one line, and a summary at the end:

```text
batch 1 (lines 1 to 2): 2 records added, 1 entity touched, queue 5 (+0): 1 conflict, 4 possible duplicates
batch 2 (lines 3 to 4): 2 records added, 2 entities touched, queue 4 (-1): 0 conflicts, 4 possible duplicates
done: 4 lines read, 4 records added in 2 batches
```

"Entities touched" counts the entities recomputed after the batch (the ones the new records
joined, and any they merged); the queue counts open conflicts and possible duplicates, as
`concilium run` does, with the change since before the batch.

## Records

Each line is a JSON object of plain values: text, numbers, `true`, `false` or `null` (all kept
as text, as when a CSV file is loaded). It needs the definition's record id and source. Fields
the definition does not read are ignored, and named once on standard error. Records are
immutable: a record id that is stored already, or that appeared earlier in the input, is a bad
line; a change is a new record (with a newer `observed_at`), or a correction naming the record
it corrects.

With `[intake] versions = true` a repeated or stored record id is a version of that record
instead (see [state.md](state.md)). Each line is judged as the engine would judge it, after the
lines before it: a line that cannot be ordered among the record's versions (the same
`observed_at` with other values, or a missing one among several versions) is a bad line, on its
own; a line equal to a stored version is a replay, not added, and counted apart; the summary
says how many of the records added were later and earlier versions.

## Bad lines

A bad line is reported on standard error with its line number and the reason, never its
content:

```text
line 7: not valid JSON (Expecting ',' delimiter at column 41)
line 9: this record id is stored already (records are immutable: send a correction record instead)
```

- `--on-error stop` (the default): the records before the bad line are added, and nothing from
  it on. The message says which line to resume from, for example with
  `tail -n +7 new.jsonl | concilium ingest ... --jsonl -`. Exit code 1.
- `--on-error skip`: the line is counted and left out, and ingest goes on. The summary gives the
  number of bad lines. Exit code 0.

Blank lines are ignored, and so is a UTF-8 byte-order mark at the start of the first line (some
Windows tools write one). A record id is compared as the engine stores it, trimmed: replaying a
stream whose ids carry a trailing tab or space skips the stored ones with `--on-error skip`.

## The writer lock

DuckDB lets one process at a time open a database file for writing, and the engine lets one
writer at a time write (see `docs/backends.md`). Ingest **opens the database for each batch and
closes it after**, so that a person can answer the steward queue with `concilium decide` (or an
MCP server can serve a call) between batches. When another writer holds the database, the batch
waits and retries for up to `--busy-timeout` seconds; if it is still busy, ingest stops and says
which lines were not added (exit code 3). A failure inside a batch rolls the whole batch back,
so a batch is either all added or not at all.

Exit codes: 0 done, 1 stopped at a bad line, 2 the engine refused the definition or a batch
(nothing of that batch was added), 3 the database stayed busy, 130 interrupted (the batches
before were added; the lines read since were not). When the interrupt comes while a batch is
being added, that batch is rolled back, and the message names its lines and the line to resume
from.

## Streams and brokers

The engine connects to nothing: no network, no broker client. To feed it from a broker, pipe a
consumer's output into it. For example, with kcat (a Kafka command-line client) reading a topic
to its end:

```sh
kcat -C -b localhost:9092 -t products -o beginning -e -q \
  | concilium ingest --entity entity.toml --db state.duckdb --jsonl -
```

Without `-e`, kcat keeps reading, and ingest keeps adding a batch whenever one is full or its
first record has waited `--max-wait` seconds. Offsets, retries and delivery guarantees are the
consumer's: ingest reports the last line it added, and a record sent twice is refused as stored
already (with `--on-error skip`, left out), so replaying from an earlier offset adds nothing
twice.

A definition whose matcher has its pairs passed in (`[probabilistic] matcher`) cannot be fed
this way: the pairs must come with the records, through `Engine.add_records(records,
pairs=...)` or the MCP `add_records` tool. A Splink model pinned in the definition works: the
engine runs it on each batch.
