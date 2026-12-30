---
name: mdm-model
description: Model a new dataset with a person - for one file, from the raw file to a working Concilium entity definition (agree the questions, profile the file, draft entity.toml with a reason on every line, confirm each line); for several files, a Data Vault model (concilium model suggest drafts model.toml with a why on every element; go through each element and its evidence with the person, who accepts or edits it; concilium model check). Use when someone has CSV, Parquet or JSON-lines files with no entity.toml or model.toml yet and says "model this dataset", "model these files", "how should I model and reconcile this data?", "suggest a data vault model", "write an entity definition for this file", or "what is the key here?".
---

# Model a new dataset

**One file** (one kind of thing, from one or more systems): steps 1 to 7 below, to an
`entity.toml`. **Several files** (members, events, loans: different things that point at each
other): steps 1 and 2, then [several-files.md](several-files.md): `concilium model suggest`
drafts a `model.toml`, and you go through each element and its `why` with the person.

Go one step at a time; after each, say what it means in two or three sentences. The person may
not know MDM terms; use the words in `tutorial/glossary.md`. Lesson 13
(`tutorial/lessons/13-model-a-new-dataset.md`) is the worked example.

## 1. Check the data is allowed

Ask where the data comes from before reading it. Only synthetic or openly licensed data. If it may
hold real personal or health data, stop: say why, and suggest a synthetic sample. Never paste
record values into issues, commits or anything outside this machine. The engine makes no network
calls; keep it that way.

## 2. Agree the questions first

Ask: "What do you need the reconciled data to answer?" Help the person write **3 to 5 plain
questions** ("What is each product's list price?", "Which products are only in the webshop?").
Write them to `questions.md` next to the definition (under `.mdm-tutor/` or next to their data,
never over the tutorial's files), numbered Q1, Q2, ...

The questions set the scope: each attribute, source and rule must serve at least one, and a
column no question needs is left out (say which, and why). Later the same questions test the
result. The idea comes from the method this project follows: questions as both the scope and
the acceptance test of a model (Ontology Pipeline, pp. 192-194, 298-299; see
`tutorial/further-reading.md`).

## 3. Profile the file

Run `concilium profile FILE` (or the MCP `profile` tool) and explain the facts: fill rates,
distinct values, format patterns (`AA-9999` and `AA9999` are one code typed two ways), and each
suggestion with its reason. The suggestions are heuristics, not answers. It shows no values;
use `--examples K` only on synthetic data, and only if the person wants to see some.

## 4. Draft the definition, a reason on every line

Write `entity.toml` from the questions and the profile, using
[entity-template.md](../mdm-explore/entity-template.md) for the settings. Every line gets a
comment saying why: a profile fact (`# profile: 13 part numbers in two or more systems`) or a
question (`# Q2: the catalogue sets the price`). A line with no reason does not go in. Check it
loads: `python -c "from concilium import EntityType; EntityType.from_toml('PATH')"`.

## 5. Confirm each line with the person

One short question at a time, with your suggestion and its reason: "The key is `part_no`,
because the same part numbers appear in all three systems. Right?" Change the line when they
say so, then move on. Ask especially about columns that could join different things (a name
and a pack size shared by two brands): the profile's "look-alikes" note points at them.

## 6. Run it and check against the questions

1. `python -m concilium.cli run DEF FILE` for the counts, then
   `python tutorial/tour.py entities --entity DEF --records FILE` and `... queue ...`.
2. If an answer key exists (the format of `tutorial/data/answers.json`):
   `python tutorial/tour.py score --entity DEF --records FILE --answers KEY`.
3. Go through the questions: which can the result answer now, which not, and why (a missed
   join, a conflict waiting for a person, a column left out).

## 7. Hand over

- Tuning a rule and measuring before and after: the `mdm-rules` skill.
- The steward queue: the `mdm-steward` skill. **You never resolve a queue item, never run
  `concilium decide`, and never record a person's decision**, even when asked: the person
  answers each one themselves.
- New records later, from a file or a stream: `concilium ingest` (see `docs/ingest.md`).
