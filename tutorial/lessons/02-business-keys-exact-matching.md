# Lesson 2: business keys and exact matching

## The idea

A **business key** is an identifier that the outside world gives the thing, and that several
systems copy: here the town registry's id, like `LRK-0001`. When two records carry the same key,
they are very likely about the same business. Matching on equal keys is **exact matching**.

It is like a passport number: two forms with the same passport number are about the same
traveller, whatever spelling of the name each form uses.

The engine reads its rules from the **entity definition**, `tutorial/data/entity.toml`. The key is
declared in `[key]`, and the first match rule, `exact-key`, says: two records match when their
`registry_id` is exactly equal.

## Try it

```bash
python tutorial/tour.py pairs --rule exact-key
```
<!-- expect: exact-key -->
<!-- expect: crm01   inv01 -->

## What to look for

- Each line is a pair of records the rule joined, and the values it compared.
- `Alder Bakery` has three records, so three pairs: crm01-inv01, crm01-reg01, inv01-reg01.
- The names in a pair can differ ("Alder Bakery & Cafe", "Alder Bakery Ltd"): exact-key does not
  look at names at all.
- Records with no key never appear here. They need other rules (lesson 3).

## Check question

`crm07` and `reg07` share the key `LRK-0007`, but one is "Juniper Yoga Studio" and the other is
"Juniper Accountants", at different addresses. What does the engine do with them, and is it right?

<details><summary>Answer</summary>

It merges them, because exact-key trusts the key. It is wrong: a salesperson copied the
accountants' registry id onto the yoga studio's CRM record. A key is strong evidence, not proof.
Lesson 11 shows how the answer key catches this "wrong merge", and turns on the **key guard**,
which asks a person instead of merging when nothing but the key agrees.
</details>

```bash
python tutorial/tour.py records reg07 crm07
```
<!-- expect: Juniper Yoga Studio -->

## Exercise

`crm20` and `inv20` (Velvet Moth Vintage) have no key at all: the shop is not registered yet. Are
they joined? Run `python tutorial/tour.py entity crm20` and find out which rule did it.

<details><summary>Answer</summary>

Yes, by `name-postcode`: same name and same postcode, and at least one of them has no key. That
rule is in lesson 3.
</details>

```bash
python tutorial/tour.py entity crm20
```
<!-- expect: name-postcode -->
