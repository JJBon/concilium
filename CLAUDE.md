# Concilium: notes for Claude Code

An embeddable MDM engine (Python, DuckDB). Read `README.md` for what it does and `PROGRESS.md` for
what is built.

## Skills in this repository

| Say | Skill |
|---|---|
| **"teach me MDM"**, "next lesson" | `mdm-tutor`: the step-by-step course in `tutorial/` |
| "model this dataset" | `mdm-model`: a new file to an entity definition: questions, `concilium profile`, a reason on every line |
| "explore this dataset" | `mdm-explore`: load data, explain entities, merges, conflicts, the queue |
| "walk me through the steward queue" | `mdm-steward`: one item at a time; the agent suggests, the person decides |
| "change a rule" | `mdm-rules`: edit the TOML, rerun the benchmark and the trap set, compare |

New to MDM? Start with: **teach me MDM**. Without Claude, read `tutorial/README.md`.

## Rules for agents

- **An agent never resolves a conflict or a possible duplicate, and never records a person's
  decision.** It may explain and suggest, with a reason (and record it with `propose`, which
  changes nothing). Only a person decides: in the MCP client's prompt, or by typing the
  `concilium decide` command themselves (in Claude Code after `!`). An agent never runs
  `concilium decide`, never calls `Engine.resolve`, `resolve_many` or `revise`, and never writes
  the decisions table, even when asked. `tour.py decide` only prints the command.
- **No real personal or health data**, ever: not in the repository, tests, issues, commits or
  prompts. Use the tutorial data, `bench/generate.py`, or hand-written synthetic records.
- The engine calls no model and no network; keep it that way.
- Rules are code: change them in the TOML on a branch, with before and after measurements.
- Checks before a commit: `ruff check . && ruff format --check . && pytest -q`.
  `tests/test_tutorial.py` runs every lesson command, so a behaviour change that breaks a lesson
  fails there: fix the lesson, the data and the answer key together.
- Learner state lives in `.mdm-tutor/` (git-ignored). Do not commit it.
