# Lesson 10: the ontology and SHACL checks: competency questions as the contract

## The idea

The engine's results can be exported as a graph of facts (RDF), using a small shared vocabulary:
the **ontology** in `ontology/core.ttl`. It names the things this lesson series talked about:
source records, entities, match decisions, conflicts, steward decisions, views and their values.
Lineage uses the W3C provenance vocabulary, PROV-O.

Two kinds of check keep that export honest:

- **Competency questions**: plain questions the graph must be able to answer, each with a query
  and a known answer (`ontology/competency-questions.md`). They are the contract: if a question
  cannot be answered, the model has a gap. The method is described in *Ontology Pipeline*
  (Talisman, Technics 2026), printed pages 192-194 and 298-299.
- **SHACL shapes**: rules the data must obey (`ontology/shapes.ttl`), for example "whatever
  resolves a conflict is a person's decision, with the question shown". A check against shapes
  reports what breaks; it fixes nothing (same book, p. 265-266).

It is like a building inspection: the competency questions are "can we find the fire exits, the
fuse box and the water main?", the shapes are "every door has a handle and every exit a sign".

## Try it

```bash
python tutorial/tour.py check
```
<!-- expect: SHACL check against ontology/shapes.ttl: conforms -->
<!-- expect: CQ13 -->
<!-- expect: 0 answer(s) (empty is the expected answer) -->

## What to look for

- The export conforms to the shapes.
- CQ06 lists the open conflicts: the same two as the steward queue.
- CQ10 finds the correction: `inv05b` corrects `inv05`.
- CQ13, "was anything resolved by something other than a person?", has an empty answer. That is
  the guard from lesson 8, checked a second time, in the data itself.

The same check runs after your lesson 8 decisions:

```bash
python tutorial/tour.py check --cq CQ06 --cq CQ13 --db .mdm-tutor/town.duckdb
```
<!-- expect: conforms -->

## Check question

Why check the guard twice: once in the engine's code (`resolve` refuses a model) and once with a
SHACL shape on the exported data?

<details><summary>Answer</summary>

They catch different failures. The code stops a wrong decision being made through the engine. The
shape checks the data wherever it ends up, so a bug, a different tool, or a hand edit that writes
a model's answer as a decision is still caught. The book recommends running the shapes on every
load, not once (p. 313-314).
</details>

## Exercise

Open `ontology/competency-questions.md` and read CQ02 and CQ03. Which of the tour's commands
answers each one in plain words?

<details><summary>Answer</summary>

CQ02 (which sources disagree, and what each says) is what `queue` shows for a conflict. CQ03 (why
is this value here: which rule or decision) is `lineage`.
</details>
