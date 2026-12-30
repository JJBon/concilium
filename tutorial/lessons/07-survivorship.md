# Lesson 7: survivorship: which value wins, and why

## The idea

Once records are joined into one entity, their values may disagree: two phone numbers, two
addresses. **Survivorship** picks the value that "survives" into the master view. Each attribute
has its own list of rules, tried in order, until the remaining values agree.

It is like a family deciding which address to put on a party invitation: first, if someone said
"that one is wrong", drop it; then prefer what was confirmed; then the most recent.

The rules the engine knows:

| Rule | Plain words |
|---|---|
| `correction_supersedes` | a value that a later record explicitly corrects is dropped |
| `confirmed_beats_proposed` | confirmed values beat values nobody checked |
| `source_precedence` | the most trusted source wins (`[sources] precedence`: registry, then invoicing, then crm) |
| `most_recent` | the newest value wins |
| `agreement` | not a rule you choose: all values were the same from the start |

The order per attribute is in `entity.toml`, under `[attributes.<name>]`. If the rules run out and
values still differ, nothing is picked: it becomes a **conflict** for a person (lesson 8).

## Try it

```bash
python tutorial/tour.py lineage reg03 phone
```
<!-- expect: confirmed_beats_proposed -->
<!-- expect: 555 0199 -->

## What to look for

- The Copper Kettle has two phone numbers. The CRM's `555 0199` is newer, but only proposed.
- The phone rules are `correction_supersedes -> confirmed_beats_proposed -> most_recent`. The
  first removes nothing; the second keeps only the confirmed registry value; the values now agree,
  so `most_recent` is never needed.
- "chosen by" names the last rule that removed a value.

Three more, one per rule:

```bash
python tutorial/tour.py lineage reg05 phone
```
<!-- expect: corrected by inv05b -->

```bash
python tutorial/tour.py lineage reg01 name
```
<!-- expect: source_precedence -->

```bash
python tutorial/tour.py lineage reg17 street
```
<!-- expect: most_recent -->
<!-- expect: 19 Harbour Steps -->

## Check question

`founded_year` has only `correction_supersedes -> confirmed_beats_proposed`, with no
`most_recent`. Why might the person who wrote the rules have left recency out for this attribute?

<details><summary>Answer</summary>

A newer founding year is not more likely to be true: the year a business was founded does not
change. With `most_recent`, the engine would silently pick whatever was typed last. Without it,
two confirmed sources that disagree become a conflict that a person settles (lesson 8).
</details>

## Exercise

Run `python tutorial/tour.py lineage reg07 street`. The value is `11 Station Road`, chosen by
`most_recent`. The rule worked as written, yet the value is wrong for Juniper Accountants. Why?

```bash
python tutorial/tour.py lineage reg07 street
```
<!-- expect: 11 Station Road -->

<details><summary>Answer</summary>

The rule was fed a record that does not belong to the entity: the yoga studio's CRM record, merged
by a copied key (lesson 2). Survivorship can only be as good as the matching before it.
</details>
