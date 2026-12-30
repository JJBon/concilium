# The maintainer's decisions of 2026-12-29: before and after

Run on 2026-12-29, Python 3.12, DuckDB backend, in memory, one laptop (WSL), Splink 5.0.0 for the
reference and for training only. No model or cloud calls. Public data sits in
`~/.cache/med-mdm-data/` and is never committed. "Before" is the step 4 column of
`2026-12-29-steps-1-4.md` (commit 3e2d986); "after" is commit 483ce6e plus this report.

- **Public sets:** `python -I bench/public.py` (Febrl 1 to 4, fake_1000, Book), with Splink's own
  reference run, which gave the same numbers as before.
- **Trap set:** the blind set in a separate trap-set repository (not published) (seed 20261229, "tuned") and the held-out
  set from the same generator with `--seed 4242` in a local folder, each run in
  three orders with `bench/traps.py` and scored with the set's `score.py`. Only the printed scores
  were read; not the answer key, the generator's case logic or the case rows. No threshold was
  set against them: every threshold below is a default the maintainer chose.
- **Generated held-out set:** `bench/generate.py`, 1000 organisations, seed 8, with 300 hard
  negatives (`hard_negatives=0.3`); the models were trained on seed 7. This set, not the traps,
  is where the hard-negative training was examined.

## Summary

| Benchmark | Before (step 4) | After |
|---|---|---|
| Febrl 3, `febrl-splink`: P / R / F1 | 1.000 / 0.9983 / 0.9992 (merge_at 0.95) | 1.000 / 0.9979 / 0.9989 (default 0.99) |
| Febrl 1, 2, 4, `febrl-splink`: F1 | 0.9980, 0.9992, 0.9975 | 0.9980, 0.9992, 0.9979 |
| fake_1000, no term frequencies, at the defaults: P / R / F1 | 1.000 / 0.7784 / 0.8754 (0.95) | 1.000 / 0.7184 / 0.8361 (0.99) |
| fake_1000, term frequencies, at the defaults | - | 1.000 / 0.7440 / 0.8532 (0.99) |
| fake_1000 at Splink's threshold 0.5: no term frequencies / term frequencies | - | 0.9885 / 0.8902 / 0.9368 ; 0.9886 / 0.8976 / 0.9409 |
| fake_1000, Splink's own reference (p >= 0.5, term frequencies) | 1.000 / 0.8597 / 0.9245 | 1.000 / 0.8597 / 0.9245 |
| Book, gold: precedence / most_sources / ranked / trust | 0.75 / 0.71 / 0.82 / 0.78 | 0.75 / 0.71 / 0.82 / 0.78 |
| Book, silver: most_sources / ranked / trust | 0.777 / 0.823 / 0.831 | 0.777 / 0.823 / 0.831 |
| Traps, default definition (tuned; held-out the same): P / R / F1 | 1.000 / 0.873 / 0.932 | 1.000 / 0.873 / 0.932 |
| Traps, default: values / should-ask / over-ask | 119/131 (120 held-out), 18/35, 3/71 | 119/131 (120 held-out), 18/35, 3/71 |
| Traps, model definition (`organisations-splink`): P / R / F1 | 0.983 / 0.868 / 0.922 (0.95) | 0.983 / 0.868 / 0.922 (default 0.99) |
| Traps, model: values / should-ask / over-ask | 117/131 (118), 22/35, 6/71 | 117/131 (118), 22/35, 6/71 |
| Traps, hard-negative model (`organisations-splink-hn`, labels, 0.95): P / R / F1 | - | 0.853 / 0.939 / 0.894 |
| Traps, hard-negative model: values / should-ask / over-ask | - | 113/131 (113), 22/35, 6/71 |
| Traps, hard-negative model trained by EM (not kept): P / R / F1 | - | 0.806 / 0.888 / 0.845, values 110/131 (111) |
| Traps: order invariance, every definition, both sets | all | all |
| Tutorial story (rules / + model / + key guard / both): P, R | 0.955, 0.875 | 0.955, 0.875 / 0.960, 1.000 / 1.000, 0.875 / 1.000, 1.000 |
| Tests | 304 | 350 |

The tuned and held-out trap sets give the same scores for every definition, apart from one
survivorship value (as before).

## 1. Hard negatives for the organisation model

**What changed.** `bench/generate.py` takes `hard_negatives` (a fraction of extra organisations)
and adds groups of different organisations that look alike, written from general MDM knowledge:
a business centre (three to five organisations at one postcode behind one switchboard phone),
the same name in another town, a parent and a subsidiary ("X Group" and "X Services Ltd", same
office, usually the same phone), a franchise (one brand in two to four towns, half with one
booking line) and a successor at the same address (half under a similar name, half keeping the
phone). Each has its own key and its own truth. A separate random stream keeps the data byte for
byte the same when the option is 0, so `bench/run.py --check` and its CI thresholds are
untouched.

`medmdm splink-train` records `hard_negatives = true` from the training spec in the model file,
and a model with it defaults to `merge_at = 0.95`; others to 0.99.

**What happened when the model was retrained on that data.** As specified (same comparisons,
expectation maximisation), the model got much worse: trap P 0.806, F1 0.845. The model file shows
why. EM has no labels; it sees pairs that agree on postcode and phone and differ on name and key,
takes them for true matches, and learns that true matches often differ:

| Level | m before | m with hard negatives, EM |
|---|---|---|
| name: all other comparisons | 0.006 | 0.336 |
| registry_id: all other comparisons | 0 | 0.076 |
| name: exact | 0.937 | 0.600 |

So the hard negatives taught the opposite of what they were for. The general fix kept here:
`labels = "<column>"` in the training spec estimates m from the true pairs of a labelled file
(Splink's `estimate_m_from_label_column`) instead of EM, and **`hard_negatives = true` is refused
without labels**. The generator knows the truth, so the organisation and tutorial models are
trained that way.

**Even with labels, the hard negatives did not make the model safer.** This model compares each
field independently (Fellegi-Sunter); hard negatives are a small share of random pairs, so u moves
little (the evidence of an exact postcode goes from 1488 to 1117 times, of an exact phone from
1466 to 1053), and m comes from true pairs only. What changed most is elsewhere: levels the true
pairs never reach (a different key, a different postcode) now get Splink's default m (0.025 to
0.05, evidence about 0.03) instead of EM's near 0 (evidence 5e-14). EM's near 0 was a veto: any
pair with different keys scored 0. On the generated held-out set (seed 8, with hard negatives):

| Model, merge_at | P | R | F1 | False pairs, all with a hard negative |
|---|---|---|---|---|
| rules only (`organisations.toml`) | 1.0000 | 0.9412 | 0.9697 | 0 |
| EM, no hard negatives (the kept model), 0.99 | 1.0000 | 0.9885 | 0.9942 | 0 |
| EM, no hard negatives, 0.95 | 0.9981 | 0.9876 | 0.9928 | 4 |
| labels, no hard negatives, 0.95 / 0.99 | 0.9154 / 0.9673 | 0.9876 / 0.9885 | 0.9501 / 0.9778 | 191 / 70 |
| labels, hard negatives, 0.95 (`organisations-hn.json`) | 0.9154 | 0.9876 | 0.9501 | 191 |
| labels, hard negatives, 0.99 | 0.9904 | 0.9885 | 0.9895 | 20 |
| EM, hard negatives, 0.95 | 0.7550 | 0.9527 | 0.8424 | 647 |

On the trap set the labelled hard-negative model finds more hard true matches (R 0.796 to 0.959:
key typo 0.67 to 1.00, moved with no key 0.14 to 1.00, bridge chain 0.73 to 1.00, reused key R
0.75 to 1.00) and merges more look-alikes (false-merge P 0.938 to 0.585: parent-subsidiary 0.82 to
0.39, successor 1.00 to 0.39; near-name-other-key and parent-or-subsidiary ambiguous cases).

**Kept:** `organisations-splink.toml` keeps the earlier model (trained by EM without hard
negatives), now at the default 0.99, which gives exactly the step 4 scores (its false merges
score above 0.99). The hard-negative model is a separate file and definition
(`organisations-hn.json`, `organisations-splink-hn.toml`), not the default.

**Tests:** the generator plants every kind and keeps the old data at 0 (`test_model_identity.py`);
hard negatives need labels; a labelled model records `hard_negatives` and
`m_estimated_from = labels` and defaults to 0.95; EM's m for a different name is higher than the
labelled one on the same data.

## 2. The key guard holds model merges

**What changed.** It already did; now it is the documented default, `models = true` in
`[key_guard]` (`models = false` lets the model merge such pairs), in the `KeyGuard` docstring,
`docs/backends.md` and the TOML comments. One gap found and closed: a model merge the guard held
raised no question when no guarded rule matched the pair; it is now always a `key-guard`
candidate.

**Tests** (`test_model_identity.py`): with no setting, a pair the model scores above `merge_at`
on a shared key, with name and city disagreeing, is not merged and is asked; `models = false`
merges it; the same in an incremental run; pairs that agree still merge; a bad value is refused.

## 3. Default thresholds

`ask_at = 0.5`; `merge_at = 0.99`, or 0.95 when the model file says `hard_negatives`. Explicit
values in the definition still win. Documented in `config.py`, `probabilistic.py`,
`docs/backends.md` and the TOML comments of every `*-splink*.toml` and of
`tutorial/data/fuzzy.toml`; the bench definitions now leave both out.

**Effect:** Febrl 3 recall 0.9983 to 0.9979 (2 more true pairs wait in the queue), Febrl 4
precision 0.9992 to 1.000 (its one false pair scored between 0.95 and 0.99), fake_1000 F1 0.8754
to 0.8361 (pairs between 0.95 and 0.99 go to the queue: queue recall 0.890). Traps unchanged.

**Tests:** defaults with and without hard negatives, explicit values win, an `ask_at` above the
default `merge_at` is refused, the flag must be a boolean.

## 4. Term-frequency adjustments from a fixed table

**What changed.** With `term_frequencies = true` in the training spec, `medmdm splink-train`
keeps Splink's adjustments (by default it still removes them, as before) and writes the value
counts of each adjusted field over the training records, with the field's normaliser identity,
to `<model>-tf.json`. The definition pins it (`term_frequencies`, `term_frequencies_sha256`); a
model with adjustments is refused without it. The engine loads it into
`mdm_term_frequencies` and applies Splink's adjustment in its own SQL: the level's Bayes factor
times (u of the exact-match level / the larger of the two values' frequencies, at least
`tf_minimum_u_value`) to the power `tf_adjustment_weight`; a value not in the table is not
adjusted. It never counts frequencies at run time; `medmdm term-frequencies` rebuilds a table on
request.

**Check against Splink.** On fake_1000, with the reference model's adjustments (first name's
and e-mail's exact match, city), the engine and Splink's own adjusted `predict` give the same
4002 blocked pairs, with probabilities equal within **4.4e-16**. The fake_1000 model and table
are trained at run time into the data cache (`bench/public.py`), because the table holds the
dataset's own values.

**F1 against Splink's 0.9245** (fake_1000, Splink p >= 0.5):

| Engine | merge_at | P | R | F1 |
|---|---|---|---|---|
| no term frequencies (before: 0.8754 at 0.95) | 0.99 | 1.000 | 0.7184 | 0.8361 |
| term frequencies | 0.99 | 1.000 | 0.7440 | 0.8532 |
| no term frequencies | 0.5 | 0.9885 | 0.8902 | 0.9368 |
| term frequencies | 0.5 | 0.9886 | 0.8976 | 0.9409 |

At Splink's threshold the engine is above Splink's own run (its deterministic rules and
normalisers come first) but makes one over-merged cluster; at the default 0.99 it is below, the
pairs between 0.5 and 0.99 waiting for a person. Term frequencies add 0.004 to 0.017 of F1.

**Tests** (`test_term_frequencies.py`, 18): a common value counts less than a rare one, exactly
Splink's formula; a value not in the table is not adjusted; scores do not change when more
records are loaded; batch equals incremental in 4 orders; the SQL transpiles to Spark; refusals
(no table, unpinned or changed table, missing field, another normaliser, a table for a model
without adjustments, malformed counts, no exact-match level); the rebuild command; training is
reproducible and equals Splink's prediction within 1e-9 on generated data; fake_1000 within
1e-9 (skipped when the dataset is not cached).

## 5. The model's identity includes its normalisers

A model file's `medmdm` section records the normaliser steps of every field it reads and a
SHA-256 over them and the vocabulary files they read (the built-in normal form counts its word
replacements); it is inside the pinned hash. The engine refuses a model whose field is now
normalised differently, naming the field: `field 'postcode' was normalised with ['builtin:text']
when the model was made, but the definition now normalises it with [...]`. A model without the
record is refused. The repository's models were retrained by `bench/train_models.py`: same
parameters, metadata added.

**Tests:** the record per field; another normaliser, other word replacements, a changed
vocabulary file each refused by field name; a renamed normaliser with the same steps accepted;
an unrecorded model refused; the record is covered by the hash; every repository model loads.

## 6. Tutorial

- Lesson 5 is hands-on: `tour.py match reg06 inv06 --add tutorial/data/fuzzy.toml` shows the
  prior (1 pair in 1,376), each field's comparison level and its evidence in words ("350 times
  more likely if they are the same business"), the probability (above 0.999) and that the
  engine merged the pair. The model (`fuzzy-model.json`) was trained with labels on 600
  generated businesses with hard negatives, never on the story; it is used only when one record
  has no key, because Mill Lane Motors (a successor) scores above 0.999 on name, address and
  phone. The moved fish bar is the check question (0.962). Recall 0.875 to 1.000.
- Lesson 11 shows the Juniper wrong merge, then `--add tutorial/data/key-guard.toml`: precision
  1.000, values 104 right and 0 wrong, the pair in the queue with its question; a person decides
  and the item leaves the queue. New exercise: why the shared word "Juniper" is not agreement.
- `answers.json`, the course map, the glossary and the tutor and explore skills are updated.

## What got worse, and why

- **fake_1000 F1 at the defaults, 0.8754 to 0.8361**, and Febrl 3 recall by 2 pairs: the maintainer's
  `merge_at = 0.99` sends the pairs between 0.95 and 0.99 to a person. Nothing is lost if the
  queue is answered (queue recall 0.890 and 1.000).
- **The hard-negative model** is worse on precision than the model it was meant to replace, on the
  trap set (0.983 to 0.853) and on generated look-alikes (1.000 to 0.915): see section 1. With EM
  it is much worse (0.806). It is kept as an option, not as the default.

## Decisions left for the maintainer

1. **The hard-negative model.** Training with hard negatives did not fix the look-alike merges in
   this kind of model. Options: keep the EM model at 0.99 (today's default definition); or move
   the protection out of the model: a guard for model merges where names disagree although
   address and phone agree (like the key guard, generic), or `when_key_missing = true` for the
   model (as the tutorial does); or comparisons that combine fields (Splink can compare name and
   address together), with labelled training.
2. **Should 0.95 stay allowed for hard-negative models?** On the evidence here it gives more false
   merges than 0.99 for every model trained with labels.
3. **Should an explicit `merge_at` below 0.99 be refused** for a model without hard negatives?
   Today an explicit value wins (the benchmark uses 0.5 to compare with Splink).
4. **Term frequencies by default?** They help a little on fake_1000 (+0.004 to +0.017 F1) and
   need a second pinned file per model; today they are opt-in.
5. **Label-based training for the public sets** (Febrl and fake_1000 have labels) would change
   their models; not done, to keep them comparable with Splink's reference, which uses EM.
