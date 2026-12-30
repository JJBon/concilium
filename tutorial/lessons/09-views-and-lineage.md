# Lesson 9: views and lineage ("why is this value here?")

## The idea

There is no single "golden record". The engine builds **views**: each view applies the rules to a
chosen set of records. Here `current` uses every record; `confirmed_only` leaves out the proposed
ones. Different users need different views: sales wants the newest address, accounts only the
confirmed one.

**Lineage** answers "why is this value here?": which records it came from, and which rule or which
person's decision picked it.

It is like a newspaper and its sources: one story can run in a "breaking" edition and a "verified"
edition, and each sentence can be traced to who said it.

## Try it

```bash
python tutorial/tour.py views reg09
```
<!-- expect: 12 Quay Road -->
<!-- expect: 4 Mill Lane -->

## What to look for

- Hazel Books told a salesperson it is moving to 12 Quay Road. The CRM record is proposed.
- `current` shows the new address; `confirmed_only` keeps the confirmed old one. Both are right
  for their purpose.

Now trace a value. This one was set by your decision in lesson 8 (it uses the same state file):

```bash
python tutorial/tour.py lineage reg14 founded_year --db .mdm-tutor/town.duckdb
```
<!-- expect: decided by Test Person -->
<!-- expect: the person was asked -->

## Check question

Oakfield Bike Repair (`crm15`) has only one, proposed, record. What does it show in each view?
Check with `python tutorial/tour.py views crm15`.

<details><summary>Answer</summary>

`current` shows its name, street, postcode and phone. `confirmed_only` shows nothing: no confirmed
record says anything about it. A view never invents a value.
</details>

```bash
python tutorial/tour.py views crm15
```
<!-- expect: Oakfield Bike Repair -->

## Exercise

Use lineage to explain the wrong street of Juniper Accountants in the `current` view, and then
look at the same attribute in `confirmed_only`. Why is that view right here?

```bash
python tutorial/tour.py lineage reg07 street --view confirmed_only
```
<!-- expect: 5 Chapel Yard -->

<details><summary>Answer</summary>

In `current` the value comes from `crm07`, the yoga studio's record merged by mistake. In
`confirmed_only` that record is left out because it is proposed, so the registry's `5 Chapel Yard`
is the only value. The view is right by luck: the merge is still wrong (lesson 11).
</details>
