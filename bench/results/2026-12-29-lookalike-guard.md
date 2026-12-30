# The look-alike guard and the maintainer's decisions on thresholds and training: before and after

Run on 2026-12-29, Python 3.12, DuckDB backend, in memory, one laptop (WSL), Splink 5.0.0 for the
reference and for training only. No model or cloud calls. Public data sits in
`~/.cache/med-mdm-data/` and is never committed. "Before" is commit f9b71a5 (the "after" column of
`2026-12-29-decisions.md`); "after" is commit 09b0a10 plus this report.

- **Public sets:** `python -I bench/public.py --out ...` (Febrl 1 to 4, fake_1000, Book), with
  Splink's own reference run; the runner's full output, with the steward-queue tables, is
  `2026-12-29-lookalike-guard-public.md`.
- **Trap set:** the blind set in a separate trap-set repository (not published) (seed 20261229, "tuned") and the held-out
  set from the same generator with `--seed 4242` in a local folder (present, not
  regenerated), each run in three orders with `bench/traps.py` and scored with the set's
  `score.py`. Only the printed scores were read: not the answer key, the generator's case logic
  or the case rows. No threshold was set against them: the guard's settings are the key guard's,
  checked on the repository's own generated data (below), and every other threshold is a default
  the maintainer chose.
- **Generated held-out set:** `bench/generate.py`, 1000 organisations, seed 8, with 300 hard
  negatives (`hard_negatives = 0.3`); the repository's models were trained on seed 7.

## Summary

| Benchmark | Before | After |
|---|---|---|
| Traps, default definition (`organisations.toml`), tuned: P / R / F1 | 1.000 / 0.873 / 0.932 | 1.000 / 0.873 / 0.932 |
| Traps, model definition (`organisations-splink.toml`), tuned: P / R / F1 | 0.983 / 0.868 / 0.922 | **1.000** / 0.863 / **0.926** |
| Traps, hard-negative model (`organisations-splink-hn.toml`), tuned: P / R / F1 | 0.853 / 0.939 / 0.894 (merge_at 0.95) | **1.000** / 0.888 / **0.941** (0.99) |
| Traps, held-out set | the same as tuned, every definition | the same as tuned, every definition |
| Traps: order invariance, every definition, both sets | all | all |
| Febrl 3, EM model, default 0.99: P / R / F1 | 1.000 / 0.9979 / 0.9989 | 1.000 / 0.9979 / 0.9989 |
| Febrl 3, labelled model (trained on Febrl 2), 0.99 / at 0.5 | - | 0.9989 / 0.9992 |
| fake_1000, EM, term frequencies, 0.99 / at 0.5 (Splink 0.9245) | 0.8532 / 0.9409 | 0.8532 / 0.9409 |
| fake_1000 half B, labelled (trained on half A), 0.99 / at 0.5 (Splink on B 0.9174) | - | 0.8368 / 0.9463 |
| Book, gold: precedence / most_sources / ranked / trust | 0.75 / 0.71 / 0.82 / 0.78 | 0.75 / 0.71 / 0.82 / 0.78 |
| Book, silver: most_sources / ranked / trust | 0.777 / 0.823 / 0.831 | 0.777 / 0.823 / 0.831 |
| Tutorial story with the lesson 5 model: P / R | 0.960 / 1.000 | 0.958 / 0.958 (the moved fish bar asked at 0.962) |
| `bench/run.py --check` (CI) | passes | passes |
| Tests | 350 | 422 |

## 1. Look-alike protection for model merges

### a. The model only when a key is missing

`organisations-splink.toml` and `organisations-splink-hn.toml` now say `when_key_missing = true`
in `[probabilistic]`: the model scores only pairs where at least one record has no registry id.
Records with keys on both sides rely on the rules and the key guard. It stays a setting.
`docs/backends.md` and the README recommend it for every entity type with a business key: two
different keys are strong evidence of two things, and a model that weighs each field alone can
be outvoted on it by an agreeing name, address and phone. The tutorial's `fuzzy.toml` already did
this.

### b. The look-alike guard

**What changed.** `[lookalike_guard]` in the entity definition:

```toml
[lookalike_guard]
names = ["name"]                  # the fields that name the thing (a group: ["given", "family"])
contact = ["postcode", "phone"]   # every entry must agree; "street|postcode" means either one
agree_at = 0.5                    # names agree at this word overlap (Jaccard) ...
chars_at = 0.8                    # ... or this character similarity: the key guard's measure
models = true                     # default: hold the model's merges too
# rules: default every match rule that does not compare the key; measure, normalise per field
```

When at least one name field is on both records, none of them agrees, and every contact entry
agrees (a detail missing on either record is not agreement), the pair is not merged by a held
rule, nor by the model. It goes to the steward queue as a `lookalike-guard` candidate, even when
other links put both records in one entity, with the question

> Records A (web) and B (registry) share their contact details (postcode 'MM4 8XB', phone
> '0100 917114'), but their names disagree (name 'North Spruce Optics Co' / 'North Cedar Books').
> Are they the same organisation, renamed or known by another name, or two different
> organisations at the same address and number (for example neighbours in one building, a
> parent and its subsidiary, or a successor)?

and the evidence per field (both values, agrees or not). Names are compared with the key guard's
similarity (`best` of words and characters by default), contact details exactly in normal form.
Pairs that share the business key are left to the key rules and the key guard (a renamed
organisation keeps its key). The test is per pair and in SQL, so batch and incremental runs agree,
and it transpiles to Spark.

**How the settings were chosen.** From general reasoning (the key guard's measure already
separates "a typo or a legal form" from "another name") and the repository's generated data, not
the traps. On the generator's seed 8 with hard negatives, over all pairs that share postcode and
phone:

| Names compared under | agree_at / chars_at | True pairs held (of 1913) | Look-alike pairs held (of 906) |
|---|---|---|---|
| the field's own normaliser (`org_name`), **kept** | 0.5 / 0.8 | **0** | **791** |
| `org_name` | 0.34 / 0.8 | 0 | 785 |
| `org_name` | 0.67 / 0.9 | 8 | 887 |
| `org_key` (legal forms dropped, words sorted) | 0.5 / 0.8 | 7 | 785 |
| legal forms dropped, words not sorted | 0.5 / 0.8 | 0 | 785 |

A normaliser that sorts words is a poor choice for the guard: a typo can move a word in the sort
order, and the character measure then misreads it. The 115 look-alikes not held have similar
names (a successor "X Co" after "X Ltd"): the guard is about names that disagree, and leaves
those to the model and the other guards. The generator's true pairs vary little in name (case,
punctuation, "Limited", one dropped letter), so this measures the look-alike side better than the
true side; a typo together with a dropped legal form ("Birch Tools Ltd" / "Brich Tools") does
disagree in the plain normal form, and `normalise = { name = "<a key without legal forms>" }`
handles it (tested).

**Effect on the trap set** (tuned set; the held-out set gives the same scores, apart from one
survivorship value, as before):

| Definition | P | R | F1 | Values (tuned / held-out) | Should-ask | Over-ask | Parent-subsidiary P | Successor P | Franchise P | Shared-address P |
|---|---|---|---|---|---|---|---|---|---|---|
| default, before | 1.000 | 0.873 | 0.932 | 119 / 120 | 18/35 | 3/71 | 1.000 | 1.000 | 1.000 | 1.000 |
| default, after | 1.000 | 0.873 | 0.932 | 119 / 120 | 18/35 | 3/71 | 1.000 | 1.000 | 1.000 | 1.000 |
| model, before | 0.983 | 0.868 | 0.922 | 117 / 118 | 22/35 | 6/71 | 0.818 | 1.000 | 1.000 | 1.000 |
| model, after | **1.000** | 0.863 | **0.926** | 119 / 120 | 22/35 | 6/71 | **1.000** | 1.000 | 1.000 | 1.000 |
| hard-negative model, before (0.95) | 0.853 | 0.939 | 0.894 | 113 / 113 | 22/35 | 6/71 | 0.391 | 0.385 | 1.000 | 1.000 |
| hard-negative model, after (0.99) | **1.000** | 0.888 | **0.941** | 119 / 120 | 22/35 | 6/71 | **1.000** | **1.000** | 1.000 | 1.000 |

The default definition does not change: its only rule for missing keys compares the name, so
the names agree whenever it matches.

Which change did what (scratch copies of the definitions, trap set, tuned; held-out in brackets
where it differs):

| Definition, merge_at 0.99 | P | R | F1 | Values | Over-ask | Parent-subsidiary P | Successor P |
|---|---|---|---|---|---|---|---|
| model: neither | 0.983 | 0.868 | 0.922 | 117 | 6/71 | 0.818 | 1.000 |
| model: `when_key_missing` only | 0.983 | 0.868 | 0.922 | 117 | 6/71 | 0.818 | 1.000 |
| model: guard only | 1.000 | 0.863 | 0.926 | 119 | 6/71 | 1.000 | 1.000 |
| model: both (kept) | 1.000 | 0.863 | 0.926 | 119 | 6/71 | 1.000 | 1.000 |
| hard-negative model: neither | 0.928 (0.914) | 0.914 | 0.921 (0.914) | 113 | 9/71 | 0.818 | 0.455 (0.385) |
| hard-negative model: `when_key_missing` only | 0.983 | 0.893 | 0.936 | 117 | 6/71 | 0.818 | 1.000 |
| hard-negative model: guard only | 0.947 (0.937) | 0.909 | 0.927 (0.923) | 115 | 9/71 | 1.000 | 0.455 (0.385) |
| hard-negative model: both (kept) | 1.000 | 0.888 | 0.941 | 119 | 6/71 | 1.000 | 1.000 |

So for the EM model, the guard alone removes its one wrong merge (the parent and subsidiary):
`when_key_missing` adds nothing, because EM learned that different keys veto a match. For the
labelled hard-negative model the two are complementary: `when_key_missing` stops its successor
merges (different keys, similar names, the guard does not apply), the guard its parent and
subsidiary merge (no key on one side). Together, and only together, it is the best trap score of
the three definitions.

**Generated held-out set** (seed 8, with hard negatives; pairwise, after clustering):

| Definition | P | R | F1 | False pairs | Look-alike questions |
|---|---|---|---|---|---|
| rules only (`organisations.toml`) | 1.0000 | 0.9412 | 0.9697 | 0 | 0 |
| model, before (no guard, all pairs) | 1.0000 | 0.9885 | 0.9942 | 0 | - |
| model, after | 1.0000 | 0.9885 | 0.9942 | 0 | 3 |
| hard-negative model, before (0.95, from `2026-12-29-decisions.md`) | 0.9154 | 0.9876 | 0.9501 | 191 | - |
| hard-negative model at 0.99, neither | 0.9904 | 0.9885 | 0.9895 | 20 | - |
| hard-negative model at 0.99, guard only | 0.9928 | 0.9885 | 0.9907 | 15 | 7 |
| hard-negative model, after | 1.0000 | 0.9885 | 0.9942 | 0 | 3 |

The three look-alike questions of the model definitions are all different organisations at one
postcode and phone (checked against the generator's truth); before, the keyless-bridge guard
held them with a less specific question.

**Tests** (`tests/test_lookalike_guard.py`, 43, generic hand-written cases): a business centre
pair that the model would merge (probability above 0.99) is asked, not merged; a parent and its
subsidiary that a rule (postcode and phone, a key missing) would merge is asked, with the
question and the evidence; without the guard both merge; one business written two ways still
merges, by rule and by model; a franchise branch with another postcode and a shared booking line,
and a pair with a missing phone, are left alone; a shared key is left to the key rules; named
rules, `models = false`, the measure, `agree_at`, `exact`, alternatives (`street|postcode`), field
groups and a per-field normaliser each change the outcome as declared; a person decides either
way; incremental equals batch in four orders; the SQL transpiles to Spark; 18 bad definitions
refused; the candidate name is reserved.

## 2. Every model defaults to merge_at 0.99, unless validated

**What changed.** `hard_negatives` no longer lowers the default: every model merges at 0.99 by
default. A model may default lower only if its file records a **labelled validation**:
`medmdm splink-train <def> <train> --out <model> --validate <held-out> [--validate-name ...]`
with `[probabilistic.training.validation] merge_at = 0.95` (and `labels`, default the training
spec's) scores the new model on a labelled file not used for training, with the engine's own
SQL, over the pairs its blocking produces, and writes into the model's `medmdm` section (inside
the pinned hash): the file's name and SHA-256, the label column, the threshold, precision,
recall (over every true pair of the file), the pair counts, and how many of its records equal a
training record in every field the model reads. Training refuses a validation file that is the
training file (same hash) or whose records are mostly training records (more than 10%). Without a
validation the default is 0.99; with one, the validated threshold (a validation at 0.99 or above
leaves 0.99).

**What the repository's models would show.** Measured with this step on generated held-out data
(organisation models on seed 8, the tutorial model on seed 32, all with hard negatives; model
alone, all blocked pairs):

| Model | P at 0.95 | R at 0.95 | P at 0.99 | R at 0.99 |
|---|---|---|---|---|
| `organisations.json` (EM) | 0.9835 | 0.9981 | 0.9849 | 0.9976 |
| `organisations-hn.json` (labels, hard negatives) | 0.9521 | 0.9981 | 0.9807 | 0.9967 |
| `tutorial/data/fuzzy-model.json` (labels, hard negatives) | 0.9154 | 0.9960 | 0.9661 | 0.9808 |

None of them earns a lower threshold, so none was given a validation record: the files are
unchanged, and every repository model now merges at 0.99. (These precisions are over all pairs,
keyed ones included; the definitions use the models only when a key is missing.)

**Tests:** a hard-negative model defaults to 0.99; a model validated at 0.95 defaults to 0.95 and
merges a 0.987 pair; a validation at or above 0.99 leaves 0.99; five malformed validation records
refused; training with validation writes the record inside the pinned hash, and its precision
and pair count equal the engine's own scoring of the held-out file; validating on the training
file, on a copy of it, or on a subset of its records is refused; validation needs labels and its
file; the command line prints the validation and the default.

## 3. Explicit thresholds below 0.99

**What changed.** An explicit `merge_at` below the model's default (0.99, or its validated
threshold) is allowed, with a warning: `medmdm.probabilistic.UnvalidatedThreshold` through
`warnings`, and the same message on the `medmdm` logger ("merge_at 0.95 is below 0.99 and the
model file records no labelled validation: merges between 0.95 and 0.99 were never checked on
held-out labelled data ..."). The threshold was not in the lineage before: each model merge now
records it, `mdm_match_pairs.merge_at` (in `snapshot()` too), and `mdm:mergeThreshold` in the RDF
export. The ontology gained the term (answers CQ14, whose query and expected answer now include
the threshold), and a shape: a probabilistic match decision carries exactly one threshold in
(0, 1), at most its probability; no other match decision has one.

**Tests:** the warning and the log message at 0.95 without a validation; below a validated 0.95;
none at or above the default; the threshold in the lineage of a model merge and none on a rule
merge; three new bad RDF examples rejected (no threshold, a threshold above the probability, a
threshold on a rule's decision). The benchmark's `@0.5` runs warn as intended (the runner
silences the Python warning, the log line stays).

## 4. Term-frequency adjustments on by default when a table exists

**What changed.** `medmdm splink-train` with `term_frequencies = true` writes the table next to
the model, and the model file now records its name and SHA-256 (inside the model's pinned hash).
At run time the adjustments are on whenever a table exists for the model: the one the
definition pins (`term_frequencies = "<file>"` with its hash), or else the one the model file
records. They are off when there is none (the model is scored with its plain Bayes factors, and
the engine logs it; before, such a model was refused), or with `term_frequencies = false` in
`[probabilistic]`; `term_frequencies = true` refuses a model without a table. A recorded table
that changed is refused; one that is missing turns the adjustments off with a logged warning.
Training still removes Splink's adjustments unless asked: the table holds the training data's own
values (for real data, personal data that may not belong in git).

**Effect:** none on the scores. The fake_1000 runs now take the table from the model file
(0.8532 at 0.99, 0.9409 at 0.5, as before); no repository model has a table.

**Tests:** scoring without a table uses the plain Bayes factors exactly; `true` without a table
is refused; `false` turns a pinned table off (a common town then counts more); the recorded
table is used by default and gives the same scores as the pinned one; a changed recorded table
is refused; a missing one turns the adjustments off; training records the table.

## 5. Both training kinds in the public benchmarks

**What changed.** `bench/public.py` runs each model at the default thresholds and at 0.5, with two
kinds of training as separate rows:

- **Unsupervised (EM)**, comparable with Splink's reference: `febrl-splink` (the committed model,
  trained on Febrl 2), `fake_1000-splink` (committed, trained on the whole fake_1000) and
  `fake_1000-splink-tf` (trained at run time on the records it scores, as Splink's reference does;
  EM uses no labels).
- **Labelled** (m from the true pairs), always scored on records it was not trained on:
  `febrl-splink-labels:febrl2` is trained on Febrl 2 and scored on Febrl 1, 3 and 4 (Febrl 2 is
  in-sample, shown for completeness). fake_1000 is one set, so it is split by a hash of each true
  person's cluster id into halves A and B (no true pair crosses them):
  `fake_1000-splink-labels-tf:fake_A` is trained on half A and scored on half B, beside EM trained
  on half A, EM on half B and Splink's reference on half B.

Term-frequency adjustments are on where a table exists (the `-tf` runs); the Febrl models have
none.

**Febrl** (F1; precision is 1.000 everywhere except Febrl 4 at 0.5):

| Set | EM, 0.99 | EM, 0.5 | Labels, 0.99 | Labels, 0.5 | Splink, p >= 0.5 |
|---|---|---|---|---|---|
| Febrl 1 | 0.9980 | 0.9990 | 0.9980 | 0.9990 | 1.0000 |
| Febrl 2 (in-sample for both) | 0.9992 | 0.9992 | 0.9992 | 0.9992 | 0.9990 |
| Febrl 3: P / R / F1 | 1.000 / 0.9979 / 0.9989 | 1.000 / 0.9983 / 0.9992 | 1.000 / 0.9979 / 0.9989 | 1.000 / 0.9983 / 0.9992 | 1.000 / 0.9998 / 0.9999 |
| Febrl 4 | 0.9979 | 0.9971 (P 0.9984) | 0.9979 | 0.9971 (P 0.9984) | 0.9996 |

The two kinds give identical precision, recall and pair counts on every Febrl set: Febrl's
corruptions are independent and random, which is the case EM is built for. Lowering to 0.5 gains
3 pairs on Febrl 3 and costs 2 wrong merges on Febrl 4.

**fake_1000:**

| Run | merge_at | P | R | F1 |
|---|---|---|---|---|
| whole set, EM, no term frequencies | 0.99 | 1.000 | 0.7184 | 0.8361 |
| whole set, EM, term frequencies | 0.99 | 1.000 | 0.7440 | 0.8532 |
| whole set, EM, no term frequencies | 0.5 | 0.9885 | 0.8902 | 0.9368 |
| whole set, EM, term frequencies | 0.5 | 0.9886 | 0.8976 | 0.9409 |
| whole set, Splink's reference | 0.5 | 1.000 | 0.8597 | 0.9245 |
| half B, EM trained on half B | 0.99 / 0.5 | 1.000 / 1.000 | 0.7269 / 0.8972 | 0.8418 / 0.9458 |
| half B, EM trained on half A | 0.99 / 0.5 | 1.000 / 0.9787 | 0.7185 / 0.8944 | 0.8362 / 0.9347 |
| half B, **labels, trained on half A** | 0.99 / 0.5 | 1.000 / 1.000 | 0.7194 / 0.8981 | 0.8368 / 0.9463 |
| half B, Splink's reference (trained on half B) | 0.5 | 0.9851 | 0.8583 | 0.9174 |

On held-out records the labelled model is as good as EM trained on the scored records, and better
than EM trained on the same half A (no wrong merge at 0.5: P 1.000 against 0.979). At the default
0.99 all three are within 0.006 of F1: the pairs between 0.5 and 0.99 wait for a person (queue
recall 0.897 to 0.898 on half B).

**Tests:** the halves split people, not pairs; a labelled training file carries each record's
true entity; every benchmark configuration names a known definition and training set.

Incremental mode on Febrl 3 (the last 100 records one at a time) still equals batch, for
`febrl-key` and `febrl-splink` (81 and 170 ms per record, noisy).

## Tutorial

- **Lesson 5:** the fish bar (`reg08`, `crm08`, 0.962) is now asked, not merged: the check
  question asks why the engine asks a person (new `expect` marker `ASKS a person`), and the answer
  explains the 0.99 default and what a validation is. The exercise's recall is 0.958 (was 1.000),
  with the fish bar in the queue (`expect` on its open question); Gorse Hill and Wren are still
  merged by the model. The lineage sentence mentions the threshold.
- `answers.json`: the `fuzzy.toml` overlay lists the fish bar under `asked_by_the_model`, right
  pairs 23 of 24 predicted; the fish bar's idea text says it is asked. Glossary: the threshold
  entry and a new **validation** entry. `tutorial/README.md`: the results line.
- **No look-alike exercise.** It does not fit naturally: no two story businesses share a
  postcode and phone under names that disagree, and the lesson 5 model is labelled, so a
  different name already counts strongly against (a made-up design studio in Dunmore Print Works'
  building, sharing its phone, scores 0.411: "name ... 616 times LESS likely"). The guard would
  change nothing on the story. An exercise would need a "what if" records file and an EM-trained
  model, which is more than a short exercise.
- Every lesson command still runs under `tests/test_tutorial.py`.

## What got worse, and why

- **Trap recall, model definition, 0.868 to 0.863:** one abbreviation case is no longer merged.
  Its names differ so much in the normal form that the guard counts them as disagreeing while
  postcode and phone agree; the pair is now asked. That is the guard's cost by design: a true
  pair whose names disagree, at a shared address and phone, goes to a person.
- **Trap recall, hard-negative model, 0.939 to 0.888** (key typo R 1.00 to 0.67, moved with no
  key 1.00 to 0.29, reused key R 1.00 to 0.75): two of the maintainer's decisions together. The
  default 0.99 instead of 0.95 sends moved records scored between them to a person (0.939 to
  0.914 in the ablation), and `when_key_missing` stops the model from joining records whose keys
  differ by a typo (0.914 to 0.893); the guard costs 0.005. In exchange precision goes from 0.853
  to 1.000.
- **Tutorial recall with the model, 1.000 to 0.958:** the fish bar waits for a person.
- **Febrl 4 at 0.5:** two wrong merges (P 0.9984); at the default 0.99, none. A new row, not a
  regression.

## Decisions left for the maintainer

1. **A precision floor for validations.** Today a recorded validation at a threshold is enough to
   lower the default to it, whatever precision it shows. Should training refuse to record (or
   the engine refuse to default to) a threshold whose validated precision is below a floor, say
   0.99? None of the repository's models would pass at 0.95 (0.915 to 0.984).
2. **Which validation is the right one for a model used `when_key_missing`.** The validation is
   of the model alone, over all its blocked pairs. A definition that uses it only for keyless
   pairs sees a subset; validating on that subset would match the use, but ties the model file to
   one definition.
3. **The hard-negative model as the default organisation model?** With the guard and
   `when_key_missing` it has the best trap score (F1 0.941 against 0.926 for the EM model) and the
   same generated held-out score (0.9942). It was trained from labels, which the generator has
   and real registers mostly do not.
4. **The guard on pairs that share a key.** By default the look-alike guard leaves those to the
   key rules and the key guard, so a renamed organisation that keeps its key, address and phone
   still merges. Including the key rules (`rules = [...]`) would ask about every rename.
5. **Term-frequency tables by default in training.** Training still removes Splink's adjustments
   unless asked, because the table holds the training data's values; flipping it would give
   every new model a second file with those values.
6. **Febrl and fake_1000 model choice.** The labelled models equal EM on Febrl and beat EM trained
   on the same half of fake_1000 at 0.5. The committed models stay EM, comparable with Splink's
   reference.
