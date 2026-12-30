# Lesson 11: measuring quality: precision, recall, the answer key, the trap set

## The idea

How good is the result? You can only say if you know the right answers. The tutorial's
**answer key** (`tutorial/data/answers.json`) lists the real businesses, their records and their
right values, each with a reason.

Two numbers describe matching:

- **Precision**: of the pairs the engine joined, how many were right? Low precision means wrong
  merges (two businesses mixed up).
- **Recall**: of the pairs it should have joined, how many did it find? Low recall means missed
  matches (one business counted twice).

It is like a fishing net: precision is how much of the catch is fish rather than old boots;
recall is how many of the fish in the lake you caught.

## Try it

```bash
python tutorial/tour.py score
```
<!-- expect: precision 0.955 -->
<!-- expect: recall    0.875 -->
<!-- expect: crm07 + reg07 -->

## What to look for

- 24 true pairs; the engine joined 22, of which 21 are right. Precision 21/22 = 0.955, recall
  21/24 = 0.875.
- The wrong merge: the copied key on `crm07` (lesson 2).
- The misses: Gorse Hill (fuzzy, lesson 5), Harbour Fish Bar (a person, lesson 8), Wren (a word
  swap, lesson 12). The matching model of lesson 5 finds all three; it is not switched on here.
- Values: five are wrong, all because of the one wrong merge; one waits for a person.

Now score again with your lesson 8 decisions:

```bash
python tutorial/tour.py score --db .mdm-tutor/town.duckdb
```
<!-- expect: recall    0.917 -->

## The key guard: ask instead of merging

The wrong merge came from a copied key: `exact-key` trusts the registry id and looks at nothing
else. A **key guard** looks at the other details of a pair that shares a key, and when none of
them agrees, it does not merge: it asks a person. `tutorial/data/key-guard.toml` adds one:

```toml
[key_guard]
rules = ["exact-key", "normalised-key"]   # the rules that trust the key
fields = ["name", "street", "postcode"]   # the other details compared
agree_at = 0.5      # half the name words in common counts as agreeing
chars_at = 0.8      # or nearly the same letters (one typo)
min_compared = 2    # at least two of the details are on both records
max_agreeing = 0    # and none of them agrees
models = true       # the default: the guard also holds a matching model's merges
```

Score with the guard on:

```bash
python tutorial/tour.py score --add tutorial/data/key-guard.toml
```
<!-- expect: precision 1.000 -->
<!-- expect: right 104, wrong 0, waiting for a person 1 -->
<!-- expect: crm07, reg07 same or different?: open in the queue; right answer 'different' -->

The wrong merge is gone, and with it all five wrong values. Nothing else changed: every other
pair that shares a key also shares a name, a street or a postcode. The two records now wait in
the steward queue, with the question a person should see:

```bash
python tutorial/tour.py queue --add tutorial/data/key-guard.toml
```
<!-- expect: found by candidate rule 'key-guard' -->
<!-- expect: share the registry_id 'LRK-0007', but their other details disagree -->

You answer it (here in a state file of its own). As in lesson 8, `tour.py decide` prints the
command and you type it yourself (with `!` in Claude Code, adding `--yes`). With `--add` the
command reads the definition with the guard laid over it, written next to the state file:

```bash
python tutorial/tour.py decide --pair crm07 reg07 --different --add tutorial/data/key-guard.toml --db .mdm-tutor/guard.duckdb
```
<!-- person: runs each printed concilium decide command -->
<!-- expect: guard.entity.toml -->
<!-- expect: Recorded dec- -->

Then it has left the queue:

```bash
python tutorial/tour.py score --add tutorial/data/key-guard.toml --db .mdm-tutor/guard.duckdb
```
<!-- expect: crm07, reg07 same or different?: not open (decided, or not asked) -->

## The trap set and the benchmark

A small, hand-made answer key can fool you: the person who wrote the rules also wrote the
answers. The project therefore also measures against:

- a generated benchmark (`bench/run.py`), which CI runs on every change;
- public datasets (`bench/public.py`, with Splink as a reference);
- a **trap set** written by a separate agent in a separate local repository
  (a local folder named by `$CONCILIUM_TRAPS`, optional and not published; not blind: its README lists the variants). Its cases are built to fool rules: reused keys, successors,
  franchises.

These are slower and need the project set up; the `mdm-rules` skill runs them. For reference:

```text
python bench/run.py --check
python bench/traps.py examples/organisations/entity.toml "$CONCILIUM_TRAPS"/records.csv .mdm-tutor/traps
python3 "$CONCILIUM_TRAPS"/score.py "$CONCILIUM_TRAPS"/answers.json .mdm-tutor/traps
```

## Check question

Your decisions in lesson 8 raised recall from 0.875 to 0.917 but did not change precision much.
Why did "same" for the fish bar raise recall, and why did your two "different" answers not change
either number?

<details><summary>Answer</summary>

"Same" joined a pair the rules had missed: one more right pair found, so recall rose (22 of 24).
"Different" kept apart records the engine had already kept apart, so nothing changed; it only
stops the question being asked again. Precision moved a little (21/22 to 22/23) only because one
more right pair was added.
</details>

## Exercise

"Juniper Accountants" and "Juniper Yoga Studio" share the word "Juniper", yet the guard counts
their names as disagreeing. Why? What would happen with `agree_at = 0.25`? Try it on a copy
(`cp tutorial/data/key-guard.toml .mdm-tutor/my-guard.toml`, edit, then `score --add` the copy).

<details><summary>Answer</summary>

Word overlap is the shared words over all the words: 1 ("juniper") of 4 ("juniper",
"accountants", "yoga", "studio") is 0.25, below 0.5. With `agree_at = 0.25` the names agree,
one detail agrees, the guard does not act (`max_agreeing = 0`), and the wrong merge is back. A
guard is a rule too: its thresholds trade questions for a person against wrong merges. The
trap set's `reused-key` cases measure exactly this.
</details>
