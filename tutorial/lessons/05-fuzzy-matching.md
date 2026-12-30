# Lesson 5: fuzzy matching and match probabilities

## The idea

Exact and normalised rules say yes or no. **Fuzzy matching** asks "how alike?" and adds up the
evidence. Two names one letter apart ("Gorse Hil Garage", "Gorse Hill Garage") are very alike.
Agreeing on something rare (the same phone number) is strong evidence; agreeing on something
common (the same town) is weak. The result is a **match probability**: how likely the two records
are the same thing.

It is like a detective: no single clue proves it, but a similar name, the same street and the
same phone together make a strong case.

The usual method (Fellegi and Sunter, 1969; the Splink library implements it) learns two numbers
for each **comparison level** of each field ("exactly the same", "nearly the same", "different",
"missing"):

- **m**: how often two records that really are the same thing fall in this level;
- **u**: how often two records that are not the same thing fall in it by chance.

The **evidence** of a level is m divided by u: how many times more likely this level is for a
true pair than for a chance pair. Above 1 it argues for "same", below 1 against. The model
starts from how rare true pairs are, multiplies in the evidence of every field, and turns the
result into a probability. Two **thresholds** turn the probability into an action: merge, ask a
person, or do nothing.

The engine does not score pairs itself, and it learns nothing while it runs. A **matcher** does
the scoring and hands the engine pairs with their probability; the engine decides what to do
with them. Here the matcher is **Splink**, an open-source record-linkage library, run by the
engine through a small adapter (it needs `pip install -e '.[splink]'`, which the tutorial's
install step includes). A Splink model is trained once, on other data, with `concilium
splink-train`, and kept in a file whose fingerprint (SHA-256) the definition pins. The lesson's
model is `tutorial/data/fuzzy-model.json`, trained on made-up businesses from the project's
generator, never on the Larkhaven records. `tutorial/data/fuzzy.toml` switches it on; the tour
lays it over the definition with `--add`. (Another matcher's pairs can be passed in instead, as a
table of `record_id_l, record_id_r, match_probability`: the engine treats them the same way.)

## Try it

First the two records the rules missed:

```bash
python tutorial/tour.py records reg06 inv06
```
<!-- expect: Gorse Hil Garage -->

Now ask the model about them:

```bash
python tutorial/tour.py match reg06 inv06 --add tutorial/data/fuzzy.toml
```
<!-- expect: Jaro-Winkler distance of name >= 0.95 -->
<!-- expect: registry_id is NULL -->
<!-- expect: more than 0.999 -->
<!-- expect: MERGED -->

## What to look for

- **Before any field**: about 1 pair in 1,376 is a match. A random pair is almost never the same
  business, so the evidence has to be strong.
- **name** falls in the level "Jaro-Winkler at least 0.95": the names are nearly the same (one
  letter missing). That level is 350 times more likely for a true pair.
- **postcode** and **phone** are exactly the same: each about 760 to 780 times more likely.
- **registry_id** is missing on the invoice: no evidence either way.
- Multiplied together the evidence is overwhelming: a probability above 0.999, above the merge
  threshold of 0.99, so the engine merged them. The lineage records the model's fingerprint, the
  probability and the threshold, so anyone can see later which model joined them, how sure it
  was and how sure it had to be.

The model has the same blind spot as the name-postcode rule of lesson 3. Look at the two Mill
Lane Motors, the old company and its successor at the same address:

```bash
python tutorial/tour.py match reg12 reg13 --add tutorial/data/fuzzy.toml
```
<!-- expect: Exact match on name -->
<!-- expect: evidence against -->
<!-- expect: when_key_missing = true -->

Same name, address and phone outweigh the different registry ids: the model alone would merge
two different companies. `fuzzy.toml` therefore uses the model only when one record has no
registry id (`when_key_missing = true`), as the name-postcode rule does.

## Check question

The fish bar moved (`reg08`, `crm08`): same name and phone, a different postcode, no key on the
CRM record. Which field argues against, and why does the engine ask a person instead of merging?

```bash
python tutorial/tour.py match reg08 crm08 --add tutorial/data/fuzzy.toml
```
<!-- expect: 0.962 -->
<!-- expect: ASKS a person -->

<details><summary>Answer</summary>

The postcode: a different postcode is 20 times less likely for a true pair. The exact name
(about 900 times) and the exact phone (about 760 times) outweigh it, but only to 0.962: below
the merge threshold of 0.99, above the ask threshold of 0.5, so a person is asked. It is a true
pair (the shop moved), yet a model this sure is wrong often enough on look-alikes (two
businesses sharing a phone line) that 0.99 is the default. A model may merge lower only if its
file records a **validation**: its precision and recall at that threshold on held-out records
with known answers, never used for training. This model's file records none. Thresholds decide
how much a person sees.
</details>

## Exercise

Score the whole story with and without the model. Which missed pairs does it find, which does it
leave to a person, and does it make a wrong merge?

```bash
python tutorial/tour.py score
python tutorial/tour.py score --add tutorial/data/fuzzy.toml
```
<!-- expect: gorse-garage -->
<!-- expect: recall    0.958 -->
<!-- expect: crm08, reg08 same or different?: open in the queue; right answer 'same' -->

<details><summary>Answer</summary>

Without it, recall is 0.875: Gorse Hill, Harbour Fish Bar and Wren are missed. With it, recall is
0.958: the model merges Gorse Hill (a typo) and Wren ("Co" and "Company"), and puts the moved
fish bar in the queue at 0.962; a person's "same" (lesson 8) completes it. It adds no wrong
merge. Precision is still below 1 because of Juniper, a copied key: the key rule merged those
before the model was asked. Lesson 11 shows the guard for that.
</details>

How the model was made (slower, needs `pip install 'concilium[splink]'`; it writes the same file):

```text
python -I bench/train_models.py tutorial
```
