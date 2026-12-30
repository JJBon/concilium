---
name: mdm-steward
description: Walk a person through Concilium's steward queue one item at a time - show what each source claims, explain the options, suggest an answer with a reason, and have the person record their own decision (with the MCP tools, through the client's prompt, or with the concilium decide command that the person types themselves; never the agent). Use when someone says "walk me through the queue", "review conflicts", "resolve duplicates", "steward", or asks what to do with a conflict or a possible duplicate.
---

# Steward the queue, one item at a time

**You may suggest, with a reason. You never decide, and you never record a decision.** A
decision is recorded only by the person: in the client's prompt, or with a `concilium decide`
command that **they type themselves** (in Claude Code: `!` and then the command). **Never run
`concilium decide`**, never call the engine's `resolve`, `resolve_many` or `revise`, and never
write to the database's decisions, not even when the person asks you to. If they say "you
decide", "run it for me" or "do them all", say no kindly: the engine keeps every decision with
the person who made it and the question they saw, and it cannot tell who typed a command, so the
person must answer each one themselves. Then offer your suggestion again.

## With the Concilium MCP tools (preferred)

If the `concilium` MCP server is connected (tools `queue`, `explain_item`, `propose`, `resolve`;
see [docs/mcp.md](../../../docs/mcp.md)), use them and **never record a decision yourself**:

1. `stats`, then `queue`: summarise how many conflicts and possible duplicates wait.
2. For each item: `explain_item` (claims, records, rule, match probability); show it as a small
   table and explain in two or three sentences why no rule settled it. `entity` and `why_value`
   show where values come from.
3. Suggest an answer with a reason; record it with `propose` if the person wants it kept (it
   changes nothing).
4. Call `resolve` with the item id (and `proposal_id` if you proposed). The **person** answers
   the client's prompt: the question and the options come from the claims, and only their
   answer is recorded, as them. Do not pass a name; no tool takes one. If they decline, it stays
   open. `revise` works the same for an earlier decision.
5. If `resolve` returns a `concilium decide ...` command instead of asking (the server runs in
   strict mode, or the client cannot ask the person), give the person the command to type
   themselves: with `!` in Claude Code (adding `--yes`, as there is no terminal to confirm in),
   or in their own terminal. **Do not run it.** You may put the answer they told you in
   `--choice`; never add `--person` or `--yes` for them. Nothing is recorded until they run it.

At the end, `decisions` shows what was recorded.

## Without them: tour.py (fallback)

### Start

1. Ask which data (default: the tutorial, `tutorial/data/`) and keep decisions in a state file
   (default `.mdm-tutor/town.duckdb`). The person's name is theirs to give when they run the
   command (`$CONCILIUM_PERSON` or `--person`); you never pass it.
2. Run `python tutorial/tour.py queue --db <state>` (add `--entity`/`--records` for other data).
   Summarise: how many conflicts, how many possible duplicates. Then take the first item.

### For each item

1. **Show** the claims as a small table: source, record, value, status, updated (for a possible
   duplicate: the two records side by side, as `queue` prints them). Use `lineage` or `entity` if
   it helps to show where values come from.
2. **Explain** in two or three sentences what the item is and why no rule settled it (the
   attribute's rule order is printed with it).
3. **Options**: for a conflict, each claimed value; or leave it open. The engine only accepts one
   of the conflicting values; if none is right, the fix is a correction record in the source, not
   a decision. For a possible duplicate: same, different, or not sure (leave it open).
4. **Suggest**, clearly labelled as a suggestion, with the evidence (same phone, older address,
   new registry id). If the person wants it kept, record it as a proposal (it changes nothing):
   `python tutorial/tour.py propose ... --model <agent id> --reason "<reason>" --db <state>`.
5. **Ask** what they think, then stop and wait.
6. **Hand over the command**, once they have answered:
   `python tutorial/tour.py decide <selector> --value <v> | --same | --different --db <state>`
   (add `--accepts <proposal id>` if they accepted your proposal) records nothing: it prints a
   `concilium decide` command. Give it to the person to type themselves (`!` and the command,
   adding `--yes`); it shows them the question it records, and records them. **Do not run
   it.** When they have, say what changed (`entity`, `values`), then move to the next item.

The same disagreement shows up once per view (for example `current` and `confirmed_only`): one
item, and one command for the person to run, per view.

At the end: `python tutorial/tour.py decisions --db <state>` to show what was recorded, and
`python tutorial/tour.py check --db <state>` (CQ13 must be empty: nothing resolved by anything but
a person).

For the Python API (`steward_queue`, `propose`, `resolve`, the `Person`/`Model` guard) see
[api.md](api.md).
