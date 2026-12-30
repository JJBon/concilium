# The first independent review (2026-12-29): a summary

A separate agent reviewed the prototype at commit `f9b71a5`, before the project was renamed
Concilium, and was asked for the harshest honest assessment. Its full text discussed a domain the
project no longer targets, so only its findings about the engine are summarised here. Each bug was
probed, and each is now covered by a regression test (PROGRESS.md, "re-scope (revision 4)", and
docs/state.md).

## Correctness bugs, each probed and fixed

| | Finding | Now |
|---|---|---|
| B1 | A steward's decisions were lost when an agreeing record arrived: entity ids came from the smallest record id, so they changed and the decision no longer applied. | Fixed: stable entity ids with aliases; decisions keyed to entity, view, attribute and the claims seen. |
| B2 | A person's "not the same" was not enforced. | Fixed: cannot-link. |
| B3 | No transactions: a failure in the middle of a recompute left the store corrupt. | Fixed: one transaction per public operation. |
| B4 | Fixed table names: no concurrency and no namespacing. | Fixed: tables per entity type, TEMP working tables, a writer lock. |
| B5 | Clustering gave up after 1,000 rounds and aborted the load on long chains. | Fixed: one union-find pass. |
| B6 | A correction that did not repeat the key was ignored and became a separate entity. | Fixed: it joins the corrected record's entity, or is asked about. |
| B7 | Silent data loss at intake: unparseable timestamps became empty, and a misspelt column was ignored. | Partly: a file without a column the definition reads is refused by name, and `concilium ingest` names unknown fields; see "Known issues" in the README. |

It also found unbounded queues and blocks (now `max_block_size` 200 and `max_comparisons` 10M),
model files that could carry SQL (now data only, with external access off on every
connection), SQL built from identifiers without quoting in places, and tests that passed with the optional
matcher missing.

## Benchmarks

- The comparisons with Splink were not like for like: the engine ran with rules Splink did not get.
- Default thresholds were chosen after the results were seen; they are now documented as choices,
  and a threshold below 0.99 needs a validation record.
- The "blind" trap set was not blind (its README listed the variants); it is now described as
  not blind.
- Small samples (100 and 148 cases) and synthetic data only: the numbers show direction, not
  accuracy on real data.

## Approach

Its verdict was to re-scope: let Splink do blocking and scoring, and keep the engine to what comes
after matching (survivorship, views, conflicts, the steward queue, decisions and the PROV-O
export). That is the design today: the engine never scores pairs itself (docs/state.md).

The second review, before the first release, is in
[2026-12-30-second-review.md](2026-12-30-second-review.md), in full.
