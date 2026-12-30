# Lesson 6: clusters, and how chains of matches join records

## The idea

Matching works on **pairs**. An entity can have many records, so the engine joins pairs into
**clusters**: if A matches B and B matches C, then A, B and C are one entity, even when A and C
never matched each other. That is a **chain**.

It is like "friends of friends": if Ana knows Ben and Ben knows Caro, they are all in one circle,
even if Ana has never met Caro.

## Try it

```bash
python tutorial/tour.py entity inv04
```
<!-- expect: inv04 -> crm04 -> reg04 -->

## What to look for

- Dunmore Print Works has three records.
- `crm04` matched `reg04` on the key; `inv04` (no key) matched `crm04` on name and postcode.
- `inv04` and `reg04` never matched: "Printworks" and "Print Works" differ even after
  normalising. The chain `inv04 -> crm04 -> reg04` joins them anyway.

Chains are useful: they find records no single rule links. They are also a danger: one wrong link
can **glue** two entities together, and everything chained to either side comes along.

## Check question

Suppose a new invoicing record arrives: "Mill Lane Motors", postcode `LH2 5KK`, with no registry
id. The two registry records `reg12` and `reg13` are different companies with that same name and
postcode. What happens?

<details><summary>Answer</summary>

The new record matches `reg12` by name-postcode (it has no key), and it also matches `reg13` the
same way. It **bridges** two different registry ids. If it were allowed to merge with both,
the chain would glue the old company and its successor into one entity: one ambiguous record
would cause a wrong merge of two others.

So by default (`[keyless] bridges = "ask"`) it merges with neither. The two links become one
item in the steward queue (lesson 8): "is it the same business as `reg12`, as `reg13`, or
neither?". With `bridges = "merge"` the engine glues them instead. (The tests
`tests/test_tutorial.py::test_lesson_6_*` check both.)
</details>

## Exercise

Find an entity whose three records all matched each other directly, with no chain. Try
`python tutorial/tour.py entity reg01`.

```bash
python tutorial/tour.py entity reg01
```
<!-- expect: no chains -->
