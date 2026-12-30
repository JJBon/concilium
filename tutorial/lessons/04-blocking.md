# Lesson 4: blocking, and why we don't compare everything to everything

## The idea

To find duplicates, you could compare every record with every other record. With 40 records that
is 780 comparisons. With a million records it is about 500 billion: far too many. **Blocking**
puts records into groups ("blocks") that share something simple, like the same key or the same
postcode, and only compares records inside the same block.

It is like sorting the post by street before looking for two letters to the same house: you never
compare a letter for Mill Lane with one for Quay Road.

In this engine, each match rule and candidate rule only looks at records that share that rule's
values (the same key, or the same normalised name and postcode). The database does this with an
equality join, so it never builds the 780 pairs.

## Try it

```bash
python tutorial/tour.py blocking
```
<!-- expect: 780 pairs -->
<!-- expect: All rules together look at 24 pairs -->

## What to look for

- 780 possible pairs; the rules only look at 24 of them (3.1%).
- The table shows how many pairs each rule looks at. `same-name` is a candidate rule: it looks
  for possible duplicates to show a person (lesson 8), it never joins records by itself.
- Today every rule is exact after normalising, so being in the same block and matching are the
  same thing. With fuzzy matching (lesson 5), blocking only picks the pairs worth scoring, and the
  scoring decides.

## Check question

The price of blocking: a pair that shares no block is never compared at all. Suppose a CRM
record for Tidewater Boatyard had no registry id and its postcode was mistyped as `LH3 8RF`. Which
rule could still find it, and would it join the boatyard?

<details><summary>Answer</summary>

Only `same-name` (same normalised name) would put it next to the boatyard's records, and that rule
only adds a possible duplicate to the steward queue; it does not join. `name-postcode` would not
see it, because the postcode differs. Real systems use several blocking rules side by side for
this reason: each catches what another misses.
</details>

## Exercise

Look at the `pairs` column. Why does `normalised-key` look at one more pair than `exact-key`?
Run `python tutorial/tour.py pairs --rule normalised-key` to check.

```bash
python tutorial/tour.py pairs --rule normalised-key
```
<!-- expect: crm02   reg02 -->

<details><summary>Answer</summary>

Every pair with exactly equal keys is also equal after normalising, and one more pair
(`crm02` with `lrk 0002`, and `reg02` with `LRK-0002`) is only equal after normalising. The
`pairs` command lists each pair once, under the first rule that matched it, so `normalised-key`
shows only that one pair.
</details>
