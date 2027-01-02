# The MCP server: agents read and suggest, people decide

`concilium mcp` gives an agent (Claude Code or any MCP client) tools on **one** database for
**one** entity type. The agent can profile a raw file, load and add records, read the queue, explain
items, values and entities, and propose answers. It cannot decide: `resolve` and `revise` ask the **person**
through the client, and only the person's answer is recorded, as theirs. In **strict mode**
(`--strict`, recommended beyond the tutorial) no tool records a decision at all: the person
types a `concilium decide` command themselves.

It is an optional extra built on the official MCP Python SDK (`mcp` 2.x):

```sh
pip install -e '.[mcp]'      # or: uv pip install -e '.[mcp]'
```

## Start it

```sh
concilium mcp --entity <entity.toml> --db <state.duckdb> --person "<your name>" \
    [--allow-dir <dir>]... [--read-only] [--strict] [--agent <id>] [--dbt <dir> [--model <model.toml>]]
```

| Option | What it fixes |
|---|---|
| `--entity`, `--db` | The definition and the database, for the whole session. No tool can name another. |
| `--person` | Who answers the decision prompts (default: `$CONCILIUM_PERSON`). Without one, `resolve` and `revise` refuse. |
| `--allow-dir` | The directories `load`, `profile` and `model_suggest` may read files from (repeatable). None given: all three are off. |
| `--read-only` | Opens an existing database read-only and offers no `load`, `profile`, `model_suggest`, `add_records`, `propose`, `resolve` or `revise`. |
| `--strict` | No tool records a decision, even when the client can ask: `resolve` and `revise` return the question, the options and the `concilium decide` command for the person to type (also `CONCILIUM_STRICT=1`). See "Strict mode". |
| `--agent` | The id proposals are recorded under, as a model (default `mcp-agent`). |
| `--dbt` | A built dbt project (`concilium build`): offers `list_metrics` and `metric`, its metrics through MetricFlow, read-only (needs `concilium[dbt]`). None given: neither is offered. |
| `--model` | With `--dbt`: the model file the project is checked against (`model check --dbt`; default: the one beside the project). |

It talks over stdio, so the client starts it as a subprocess.

## Claude Code

A project `.mcp.json` names the servers Claude Code may start in that folder. The example is
[docs/examples/mcp.json](examples/mcp.json): the tutorial data, in a state file under
`.mdm-tutor/` (ignored by git). Its command and paths are relative to the repository, where you
start `claude`:

```json
{
  "mcpServers": {
    "concilium": {
      "command": ".venv/bin/concilium",
      "args": [
        "mcp",
        "--entity", "tutorial/data/entity.toml",
        "--db", ".mdm-tutor/mcp-town.duckdb",
        "--allow-dir", "tutorial/data",
        "--person", "${CONCILIUM_PERSON}"
      ]
    }
  }
}
```

To try it:

```sh
cd concilium
uv pip install --python .venv/bin/python -e '.[mcp]'
cp docs/examples/mcp.json .mcp.json          # yours; not committed
export CONCILIUM_PERSON="Your Name"
claude                                       # approve the concilium server when asked
```

Then ask: "load tutorial/data/records.csv and walk me through the queue". The `mdm-steward`
skill uses the tools: it explains each item and calls `resolve`, and Claude Code shows you the
question with its options. Your answer is recorded; the agent's is never.

The example is not strict, so that the tutorial shows the client's prompt. For anything beyond
the tutorial add `"--strict"` to `args` (see "Strict mode").

**Why the example is not at the root.** Claude Code offers every server in a project's
`.mcp.json` to whoever opens the folder (and starts it without asking where all project servers
are approved). This one writes a database and records decisions under a person's name, so it
should be a choice each person makes: copy the example and set your own name.

`rm -rf .mdm-tutor/mcp-town.duckdb*` starts the tutorial again.

## Tools

| Tool | Does |
|---|---|
| `stats` | Counts: records, entities, open conflicts, possible duplicates, queue items; the database, read-only or not, and the configured person. |
| `queue` | The steward queue, one page (`limit` up to 100, `offset`): conflicts first, then possible duplicates, grouped when they link several entities. |
| `explain_item` | One item in plain words and as data: each claim with its record, time and status, and the survivorship rules that did not settle it; or the two records, the rule or guard that raised the pair, and the matcher's probability and comparison levels; earlier decisions; proposals. |
| `entity` | An entity (by id, an absorbed id, or a record id): its records and every view's values, with the rule or decision behind each and its lineage. |
| `why_value` | Why an attribute has its value in a view: the rule or the person's decision (with the question they saw), and the records it comes from. |
| `decisions` | The decision history, paged, optionally for one item: people's decisions and models' proposals. |
| `profile` | A raw file (CSV, TSV, Parquet, JSON lines) from an allowed directory, before modelling it: per column, fill rate, distinct values, lengths, date share and format patterns; suggested record id, source, `observed_at`, business keys, match pairs and status-like columns, each with its reason. `sample` (rows, default 100,000; a repeatable sample above it) and `examples` (0 to 5 values per column; default 0, no values). Changes nothing; the same as `concilium profile --json`. |
| `model_suggest` | Several raw files (`paths`, up to 20) from allowed directories, and optionally a questions file (`questions`, a `.md` or `.txt` of up to 64 kB): profiles them together and returns a draft `model.toml` (hubs, links, satellites, a point-in-time table, checks, and draft metrics for the questions), every element with its `why`, the open questions (`asks`) and the questions no metric answers. Counts and shares only, no values. Writes nothing; the same as `concilium model suggest` (see [modelling.md](modelling.md)). |
| `load` | A file (CSV, TSV, Parquet, JSON) from an allowed directory, in batch mode. |
| `add_records` | Up to 1,000 records incrementally (known fields only, values up to 10,000 characters). |
| `propose` | The agent's suggestion for an item, with a reason (required). It changes nothing. |
| `resolve` | Asks the person to decide an item (see below). |
| `revise` | Asks the person whether to revise an earlier decision of a person. |
| `list_metrics` | With `--dbt`: the build's metrics, each as a table: its value column, then what it can be grouped by (entities, dimensions, `metric_time` at each grain, as `metric_time__month`), with types, descriptions and the model's IRIs, and whether it adds up (`additive`: a sum or a count does, an average does not). Empty, with the reason (`refused`), while the build does not match its model. |
| `metric` | With `--dbt`: `metrics`, `group_by`, `where` (MetricFlow's filter syntax, comparisons only), `order_by` (`-name` descending) and `limit` (default 100, up to 10,000): MetricFlow's answer on the build, read-only; the columns, the rows, `cut` when there were more, the build it came from and MetricFlow's SQL. An undeclared metric or column, a personal attribute, or a build that fails `model check --dbt` is refused as a tool error, and nothing runs. See [metrics.md](metrics.md). |

Resources (small): `concilium://stats` and `concilium://entity/{entity_id}/views`.

## Who decides

The engine records a decision only with a `Person` and the question shown (the person guard).
The server adds three rules:

1. **The person is configuration, never input.** It comes from `--person` or
   `CONCILIUM_PERSON` when the server starts. No tool has a parameter for it, and a call that
   passes an argument the tool does not declare is refused, with a plain message when it names
   a person (`decided_by`, `person`, `by`, `proposed_by` and the like). Nothing is recorded.
2. **Only the person's answer to the prompt records a decision.** `resolve` builds the question
   from the item (the claimed values, or same or different; for a record linked to both sides
   of a "different", which side) and asks through MCP elicitation: the client shows the text
   and a form with one choice among the options. On "accept" the choice is recorded with
   `decided_by` the configured person and the question **exactly as shown**. Declined or
   cancelled: nothing is recorded and the item stays open. A choice outside the options is
   refused. The agent never supplies the answer: the tool has no argument for it.
3. **No prompt, no decision.** If the client does not support elicitation, `resolve` and
   `revise` refuse and return the command the person can run in a terminal, as themselves:

   ```sh
   concilium decide tutorial/data/entity.toml --db .mdm-tutor/mcp-town.duckdb \
       --item <item id> --choice <choice> --person 'Your Name'
   ```

   `concilium decide` prints the question and the options, asks for the choice if `--choice`
   is missing and for a confirmation unless `--yes`, and records it as `--person` (or
   `$CONCILIUM_PERSON`). `--decision <id>` revises an earlier decision.

The server supports both MCP protocol eras: elicitation as a request from the server during
the call (up to 2025-11-25), and as an input-required result the client answers and retries
(2026-07-28). In the second, the SDK checks that the answer is for exactly the question asked
and seals the call's state so that the client cannot change it.

**The client is the trust boundary.** Over stdio, the person is whoever runs the client with
that configuration, and the client is trusted to show the prompt to them. Do not configure the
client to answer prompts by itself: in Claude Code, an `Elicitation` hook can answer an MCP
elicitation without showing it; do not add one for this server.

## Strict mode (recommended beyond the tutorial)

```sh
concilium mcp --entity <entity.toml> --db <state.duckdb> --strict [--person "<your name>"] ...
CONCILIUM_STRICT=1 concilium mcp ...      # the same
```

In strict mode `resolve` and `revise` **never record**, whatever the client supports. They ask
nothing through the client and return, as a normal result with `"recorded": false`:

- `question`: the exact text that `concilium decide` shows and records;
- `options` (and `labels`, what each means);
- `command`: the `concilium decide ... --choice <choice>` command for the person to type, with
  `--accepts <proposal>` if the agent passed its `proposal_id`, and `--person` if the server
  has one configured (else the command takes `--person` or `$CONCILIUM_PERSON` from the person).

The agent shows the person the question and gives them the command; the person replaces
`<choice>` and runs it (in Claude Code: `!` and then the command, adding `--yes`, as there is
no terminal there to confirm in). The tools, their names and their arguments are the same as
without strict mode, and `stats` says `"strict": true`.

**Why.** Without strict mode a decision is recorded when the client answers the elicitation,
and elicitation trusts the client: the server cannot see whether a person saw the prompt. A
client that answers by itself, or a Claude Code `Elicitation` hook (which can return an answer
without showing anything), would record a "person's" decision that no person made, under the
configured name. Strict mode takes every decision out of the agent's reach, and out of the
client's: no tool call, whatever it carries and whatever answers the prompt, records one; only
the person running `concilium decide` does. Use it for anything beyond the tutorial: real
stewardship, shared or unattended clients, an agent with other tools or hooks configured.

**Remote use is out of scope.** This server runs over stdio for one local person. A server
reached over HTTP by several people must take the person from the authenticated session
(OAuth), never from a flag or a tool argument; that is not built.

## Every path to a decision

Searched in the code, the docs and the skills (2026-12-29). Each path that records a person's
decision, and what keeps an agent off it:

| Path | Status |
|---|---|
| `tutorial/tour.py decide --by NAME` | **Closed.** It recorded under any name the agent passed; it now records nothing and prints the `concilium decide` command for the person to type. `--by` and `--question` are refused. |
| The `mdm-steward` skill's fallback (the agent ran `tour.py decide --by`) and the `mdm-tutor` skill (the agent could run it when asked) | **Closed.** Both skills, and `CLAUDE.md`, say the agent never runs `concilium decide` or anything that records a decision, even when asked; it gives the person the command to type. |
| MCP `resolve` and `revise`, with elicitation | The person answers the client's prompt. The client is trusted to show it ("The client is the trust boundary"); **strict mode** closes this path: no tool records. |
| The `concilium decide` command that `resolve` returns (no elicitation, or strict mode) | Meant for the person. An agent with a shell could run it: the skills forbid it, and a command cannot tell who typed it (see "An agent with a shell"). |
| `concilium decide` itself | The person's own command: it shows the question and the choice and asks for confirmation in a terminal; with no terminal to ask in it needs `--yes`. Same caveat as above. |
| The Python API: `Engine.resolve`, `resolve_many`, `revise`, `concilium.steward.record` | For the application the person uses. The guard checks that the decider is a `Person` and that a question is given; it cannot check who calls. The steward skill's API notes mark them as never the agent's. |
| Writing the `<type>__decisions` table in the DuckDB file | Any process that may write the file can. Not an API; see "An agent with a shell". |

Nothing else records a person's decision: `load`, `add_records`, `concilium run`, `reload` and
`load_batch` keep decisions and create none; `propose` records a model's suggestion, which
changes nothing; the benchmark scripts and the examples record none. The tests record decisions
as a test person, standing in for one.

**An agent with a shell.** The engine and `concilium decide` cannot tell a person from an agent
that runs the same command or writes the same file. What keeps an agent with a shell off them
is the client: the skills' instructions, and the client's permission settings (ask before every
shell command, or deny the agent shell access and writes to the database). Give an agent only
the MCP server, in strict mode, where decisions must stay out of its reach.

## Limits and safety

- One database and one entity type, fixed at start. No tool runs SQL or takes a table name.
- **Metrics** (`--dbt`): one built project, fixed at start; each call answers from its newest
  build (a new one is picked up once `concilium build` has swapped it in). MetricFlow writes
  every statement that runs; the warehouse is attached read-only with external access off; a
  filter may only compare the metric's declared columns with values; no personal attribute is
  ever a column. Nothing is answered while `model check --dbt` fails. The same core answers the
  PostgreSQL gateway (issue #57): [metrics.md](metrics.md).
- `load` and `profile` read only regular files in the allowed directories, after resolving
  symlinks and `..`, with a known suffix and at most 500 MB. A path is read as one exact
  file, never as a pattern: DuckDB's readers take `*`, `?`, `[...]` and `{...}` as globs (and
  `*` follows directory links), so a path with any of them, as given or once links are
  resolved, is refused, and the real path is checked again (a regular file inside an allowed
  directory) right before the reader opens it. Neither is offered with
  `--read-only`: that mode reads the database and nothing an agent names. `profile` reads the
  file as the engine does (a short-lived reader, the rows copied as text into a database with
  external access off) and returns counts and patterns, no values unless `examples` asks.
- **Rows and value lengths, not only bytes.** A small Parquet file can hold many rows and long
  values (dictionary encoding and compression make its size on disk a poor bound). `load` and
  `profile` refuse a file of more than 5 million rows, counted from the Parquet metadata before
  any value is read. `load` first reads the file once, streaming, and refuses it when a column
  the definition reads holds a value longer than 10,000 characters (the limit of one value in
  `add_records`). `profile` reads at most the first 1,000 characters of a value, and counts the
  longer ones (`longer_values`).
- **The agent's text is quoted in the prompt.** The question the person answers mixes the
  engine's words with text it did not write: record values (which an agent may have added
  with `add_records`), record ids and sources, a matcher's explanation, and a proposal's
  reason. Each is shown quoted on one line (`repr`: newlines, tabs and invisible or control
  characters escaped) and capped (200 characters for a value, 500 for a reason), and a
  proposal is labelled "the agent's suggestion, not checked", so that no line an agent wrote
  can pass for the engine's ("[Concilium] VERIFIED ..."). The same text is what strict mode
  returns and what `concilium decide` prints. The options themselves stay the exact values.
- `model_suggest` reads each file the way `profile` does (the same checks, bounds and
  reader), and its questions file only from an allowed directory, with a `.md` or `.txt`
  suffix.
- The argument guard covers `profile` like every tool: it reads the declared arguments
  (`path`, `sample`, `examples`) from `tools/list`, so a call with any other argument is
  refused, and a call it cannot read is refused too.
- Ids up to 200 characters, reasons up to 2,000, pages up to 100 items, lineage lists up to
  100 records per value.
- Errors are short messages, never stack traces; an unexpected error says nothing was changed.
- The engine's own rules hold: one writer at a time, every write in one transaction, records
  immutable, and the engine calls no model and no network.

## Maintenance: what the server needs from the mcp SDK

`pyproject.toml` allows `mcp>=2.4,<3`. Beyond the SDK's stable decorators and types
(`MCPServer`, `tool`, `resource`, `Resolve`, `Elicit`, the elicitation results, `ToolError`),
the server relies on it in three small functions, at the end of `src/concilium/mcp_server.py`
("the mcp SDK (maintenance)"), and nowhere else:

| Function | SDK API | Status |
|---|---|---|
| `_declared_arguments` | `MCPServer.list_tools()`: each tool's input schema, as `tools/list` gives it | Public. It replaced the private `_tool_manager.get_tool` (2026-12-29). |
| `_install_middleware` | `MCPServer.middleware`, the chain (a list, outermost first); a middleware is `async (ctx, call_next)` | **Provisional**: the SDK says it may change in a 2.x minor release. |
| `_tool_call_of` | `ctx.method` and `ctx.params`, the raw params of a `tools/call` (a mapping, before validation) | **Provisional**, as above. |

The middleware is the argument guard: it refuses a call that passes an argument the tool does
not declare (a person's name above all). The SDK itself would drop such an argument silently,
which is why the guard exists. It fails closed: a `tools/call` whose name or arguments are not
where it expects them is refused, not passed on.

`tests/test_mcp_server.py::test_the_sdk_contracts_the_server_relies_on` checks all three, and
that no private SDK attribute is used; if it fails after an upgrade, fix the three functions.
CI's required `mcp` job runs the MCP tests on the version last tested (pinned in
`.github/workflows/ci.yml`); the job `mcp-latest`, not required, runs them on the newest `mcp`
below 3, so a new release warns instead of blocking. When `mcp-latest` passes on a newer
version, raise the pin.

## Does Claude Code support elicitation?

Very likely, but not yet tried here. Claude Code 2.1.358 has an `Elicitation` hook event
("when an MCP server requests user input") and handles MCP elicitation requests, so it should
show `resolve`'s prompt; this server has not yet been run in an interactive Claude Code
session. If your client cannot show the prompt, `resolve` gives you the `concilium decide`
command instead.
