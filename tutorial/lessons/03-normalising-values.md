# Lesson 3: normalising values

## The idea

People type the same thing in different ways: `LRK-0002` and `lrk 0002`, `Birch & Sons` and
`BIRCH AND SONS`. **Normalising** turns each value into a plain standard form before comparing:
lower case, punctuation turned into spaces, and a few agreed word swaps. Two values that are equal
after normalising count as the same. Letters of every script are kept as they are ("Zürich",
"Αθήνα"), accents included: "Bäcker" and "Böcker" stay different unless a definition asks for
accents to be folded.

It is like comparing two shopping lists after writing both in lower case without commas: "Eggs,
MILK" and "eggs milk" are the same list.

In `entity.toml`, a rule with `kind = "normalised"` compares normalised values, and
`[normalise.replace]` lists the word swaps (`limited` becomes `ltd`, `and` is dropped).

## Try it

```bash
python tutorial/tour.py normalise "Birch & Sons Hardware" "BIRCH AND SONS HARDWARE"
```
<!-- expect: birch sons hardware -->
<!-- expect: All the same after normalising. -->

## What to look for

- Both become `birch sons hardware`: `&` became a space, `AND` was dropped, capitals went.
- Now see where the engine used this. Two rules compare normalised values:

```bash
python tutorial/tour.py pairs --rule normalised-key
```
<!-- expect: lrk 0002 -->

```bash
python tutorial/tour.py pairs --rule name-postcode
```
<!-- expect: BIRCH AND SONS HARDWARE -->
<!-- expect: Dunmore Printworks -->

- `crm02`'s key `lrk 0002` equals `LRK-0002` once normalised: exact-key missed it,
  `normalised-key` caught it.
- `inv02` has no key; `name-postcode` joined it on name and postcode, both normalised. That rule
  only runs when at least one of the two records has no key (`when_key_missing = true`); lesson 12
  shows why that guard matters.

## Check question

Would a record with the key `LRK0002` (no hyphen) match `LRK-0002` under `normalised-key`? Guess
first, then check with `python tutorial/tour.py normalise LRK0002 LRK-0002`.

<details><summary>Answer</summary>

No. The hyphen turns into a space, so `LRK-0002` becomes `lrk 0002`, but `LRK0002` becomes
`lrk0002`, with no space. Normalising only removes the differences it was told about.
</details>

```bash
python tutorial/tour.py normalise LRK0002 LRK-0002
```
<!-- expect: Still different. -->

## Exercise

"Wren & Co Joinery" (`reg16`) and "Wren and Company Joinery" (`crm16`) are the same business, at
the same postcode. Are they the same after normalising? What one line in `[normalise.replace]`
would fix it? (You will make the change, and measure it, in lesson 12.)

```bash
python tutorial/tour.py normalise "Wren & Co Joinery" "Wren and Company Joinery"
```
<!-- expect: Still different. -->

<details><summary>Answer</summary>

Still different: `wren co joinery` against `wren company joinery`. Adding `company = "co"` under
`[normalise.replace]` makes both `wren co joinery`, and `name-postcode` then joins them.
</details>
