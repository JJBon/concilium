---
name: mdm-explore
description: Explore a dataset with the Concilium engine and explain the result in plain words - how many entities, why records were merged (with lineage), which conflicts exist and why, and what waits in the steward queue. Use when someone points at a CSV or Parquet file that has an entity definition (entity.toml), or the tutorial data, and asks "what does the engine make of this?", "explore this data", "why were these merged?". For a new dataset with no definition yet, use mdm-model.
---

# Explore a dataset

Explain, don't dump: after each command, say what it means in two or three sentences and offer
the next step. The person may not know MDM terms; use the words in `tutorial/glossary.md`.

## 1. Check the data is allowed

Ask where the data comes from before reading it. Only synthetic or openly licensed data. If it may
hold real personal or health data, stop: say why, and suggest a synthetic sample. Never paste
record values into issues, commits or anything outside this machine. The engine makes no network
calls; keep it that way.

## 2. Get an entity definition

If there is an `entity.toml` for the data, read it and summarise it in plain words. If not, the
dataset is new: switch to the `mdm-model` skill, which agrees the questions the data must
answer, runs `concilium profile`, and writes the definition with the person, a reason on every
line. For a small change to an existing definition, [entity-template.md](entity-template.md)
lists the questions and everything a definition accepts. Save it next to the data or under
`.mdm-tutor/`, never over `tutorial/data/entity.toml`.

## 3. Load and explain

`tutorial/tour.py` works on any data with `--entity <toml> --records <file>` (add `--db <file>` to
keep state). Go in this order and explain each result:

| Question | Command |
|---|---|
| How many records and entities? | `python tutorial/tour.py entities --entity E --records R` |
| Why were these records merged? | `python tutorial/tour.py entity <record_id> ...` (shows each pair, its rule, any chain) |
| Which rules fired, on which values? | `python tutorial/tour.py pairs ...` |
| Why is this value here? | `python tutorial/tour.py lineage <record_id> <attribute> ...` |
| How do the views differ? | `python tutorial/tour.py views <record_id> ...` |
| What needs a person? | `python tutorial/tour.py queue ...` |
| Does the export pass the shapes? | `python tutorial/tour.py check ...` |

The engine's own summary: `python -m concilium.cli run E R --queue`.

If the `concilium` MCP server is connected ([docs/mcp.md](../../../docs/mcp.md)), its tools
answer the same questions on the database it was started with: `stats`, `entity` (views, values
and lineage), `why_value`, `queue` and `explain_item`. Prefer them; use `tour.py` for other data.

When you explain a merge, name the rule and the compared values, and point out chains (a record
joined through another). When you explain a conflict, show each source's claim, the attribute's
rule order, and why none of the rules settled it. When the queue is long, group it by kind and
attribute before going item by item; offer the `mdm-steward` skill for decisions.

## 4. Be honest about limits

Rules match exact or normalised values. Fuzzy matching needs a matcher: a trained Splink model
pinned in the definition (`[probabilistic] model`, trained once with `concilium splink-train` on
other data, run by Splink through the engine's adapter; needs `pip install -e '.[splink]'`), or
the pairs table of another matcher (`[probabilistic] matcher`, passed with `pairs=` or
`concilium run --pairs FILE`); see lesson 5 and `docs/backends.md`. The engine never scores pairs
itself. Without a matcher, say so when records that look alike to a person were not joined.
`tour.py match A B` explains a Splink model's score for a pair. If the data has an answer key,
`python tutorial/tour.py score --answers <answers.json> ...` measures it; the format is
`tutorial/data/answers.json`.

Never resolve a queue item yourself: only a person decides (see `mdm-steward`).
