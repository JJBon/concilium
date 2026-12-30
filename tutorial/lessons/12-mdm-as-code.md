# Lesson 12: MDM as code: change a rule, rerun, review

## The idea

In this project every rule lives in a text file (`entity.toml`) kept in git. Changing how
records are matched is a code change: you edit the file, rerun the measurements, compare before
and after, and someone reviews it before it goes live. Nobody tweaks rules in a hidden settings
screen.

It is like a recipe card shared by a kitchen: you write the change on the card, cook a test
batch, taste it against the last one, and the head chef approves the new card.

Every rule change trades **precision** against **recall**: rules that join more find more true
matches, and also risk more wrong ones.

## Try it

Work on a copy, so the tutorial data stays as it is:

```bash
cp tutorial/data/entity.toml .mdm-tutor/my-entity.toml
python tutorial/tour.py score --entity .mdm-tutor/my-entity.toml
```
<!-- expect: precision 0.955 -->

That is your "before". Now open `.mdm-tutor/my-entity.toml` and make **change 1**: under
`[normalise.replace]`, add the line

```toml
company = "co"
```

Save, and run the same `score` command again.

## What to look for

- **Change 1**: recall rises from 0.875 to 0.917; precision rises to 0.957. Wren & Co Joinery is
  no longer missed. A good change: more found, nothing wrong added.
- Now **change 2**: in the `name-postcode` rule, set `when_key_missing = false`, save and score
  again. The rule now joins records with the same name and postcode even when both have keys.
  With change 1 still in, precision falls from 0.957 to 0.917 (22 right of 24 joined): the two
  Mill Lane Motors, old company and successor, are merged. Recall stays at 0.917. Run `queue` with
  `--entity .mdm-tutor/my-entity.toml` and you will also see a new founding-year conflict: the
  wrong merge made one.
- Put `when_key_missing = true` back. Change 1 is worth a review; change 2 is not.

In the real project the loop is the same, at a larger scale: edit the rule on a branch, run the
tests, the benchmark (`python bench/run.py --check`), and, if you have it, the trap set;
write the before and after numbers in the pull request; CI runs the benchmark again; a person
reviews and merges. The `mdm-rules` skill walks you through it.

## Check question

Change 2 made the rules join more records, yet recall did not go up. Why not, and what did it
cost?

<details><summary>Answer</summary>

No true pair in the data needed it: every pair of keyed records that belongs together already
shares a key. The only extra pair it joined was wrong (the old and new Mill Lane Motors), so it
cost precision and created a conflict. More matching is not better matching; only the
measurements tell you.
</details>

## Exercise

Propose your own change and measure it: for example, put `crm` before `invoicing` in
`[sources] precedence`, or add `most_recent` to `founded_year`. Before scoring, write down what you
expect to happen. Was your prediction right?

<details><summary>Hint for founded_year</summary>

With `most_recent`, the Nettle & Thistle conflict disappears and the engine picks invoicing's
1988, which is newer and wrong: one fewer question for a person, and one more wrong value. Check
it with `score`.
</details>
