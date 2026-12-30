---
name: mdm-rules
description: Change a Concilium matching or survivorship rule as code - explain the rule, edit the entity definition (TOML), rerun the tutorial score, the benchmark and the trap set, compare before and after, and explain the precision/recall trade-off. Use when someone says "change a rule", "tune matching", "why did precision drop?", "MDM as code", or wants to try a rule change and measure it.
---

# Change a rule, the "MDM as code" way

Rules are files in git. A change is: explain, measure before, edit, measure after, compare,
explain the trade-off, and (if kept) a reviewed pull request. Go one step at a time and show the
person each result. Lesson 12 (`tutorial/lessons/12-mdm-as-code.md`) is the gentle version.

## 1. Pick the file and explain the rule

| Data | Entity definition | Measured by |
|---|---|---|
| the tutorial story | `tutorial/data/entity.toml` (work on a copy in `.mdm-tutor/`) | `tutorial/tour.py score` |
| generated benchmark and trap set | `examples/organisations/entity.toml` | `bench/run.py --check`, `bench/traps.py` |
| public datasets | `bench/entities/*.toml` | `bench/public.py` (data must be fetched first) |

Read the rule and say in plain words what it does today, with an example record from the data.
Agree with the person on the change before editing. For project files, work on a branch.

**Rules and the matcher are different things.** The engine's own rules (exact, normalised,
keys), its guards and its thresholds are in the definition and are what this skill changes. Fuzzy
scores come from a matcher, never from the engine: a Splink model (`[probabilistic] model`, run by
Splink through `concilium.splink_adapter`) or another matcher's pairs table (`[probabilistic]
matcher`, passed with `pairs=`). What to change where:

- `ask_at` and `merge_at`: in `[probabilistic]`. Below 0.99 the engine warns unless the model
  file records a labelled validation at that threshold (`concilium splink-train --validate`); say
  so, and never lower it just to raise recall.
- `when_key_missing`, the key guard's and the look-alike guard's `models`, `keyless.bridges`:
  in the definition; they apply to the matcher's pairs as to the rules'.
- The model itself (comparisons, blocking): in `[probabilistic.training]`, then train again
  (`python -I bench/train_models.py <name>`, which rewrites `model_sha256`). A new model is a
  reviewed change like a new rule: measure before and after the same way.
- Another matcher's pairs: change that matcher, not the engine; record its new
  `matcher_version`, then `load_batch` again (the engine refuses to mix versions).

## 2. Measure before, edit, measure after

Use the commands in [loop.md](loop.md). Save each result under `.mdm-tutor/` (git-ignored) so
before and after can be compared. Run `pytest -q` and `ruff check .` after the edit too.

## 3. Compare and explain

Show one table: precision, recall (and F1 for the trap set), values right and wrong, items asked,
for before and after, with the difference. Then explain:

- which pairs or values changed, by name, and why the rule caused it;
- the trade-off: rules that join more raise recall and risk precision; rules that settle more
  values shrink the steward queue and risk silent wrong values;
- whether the change is worth a review.

## Rules

- **Keep the trap set's answers unread.** It is not blind (its README lists the variants), so
  do not make it less so: do not read `$CONCILIUM_TRAPS/answers.json` or its case list to
  tune a rule to single cases; talk about the scorer's categories only. It is optional and local:
  skip it if the folder does not exist.
- Never lower the CI thresholds in `bench/run.py` to make a change pass.
- A rule change and its measurement go in one commit or pull request, with the before and after
  numbers in the message. Do not push or merge for the person.
