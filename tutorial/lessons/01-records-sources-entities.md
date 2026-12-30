# Lesson 1: records, sources and entities

## The idea

A **record** is one row that one system holds about something. A **source** is the system it came
from. An **entity** is the real thing in the world the records are about. MDM (master data
management) starts from records and works out the entities.

Think of three friends who each keep a contact list. Each list has an entry for the same baker,
spelt a little differently, one with an old phone number. There is one baker (the entity) and three
entries (the records) from three lists (the sources).

Our story: **Larkhaven Supplies**, a made-up wholesaler in the made-up town of Larkhaven, wants
one clean list of the local businesses it deals with. It has three sources:

| Source | What it is | Trust |
|---|---|---|
| `registry` | the town's business registry: legal names, registry ids, founding years | always confirmed |
| `crm` | the sales team's customer list, typed in by salespeople | sometimes only "proposed" |
| `invoicing` | the accounts system | confirmed: invoices were paid with these details |

## Try it

```bash
python tutorial/tour.py records
```
<!-- expect: 40 of 40 records -->
<!-- expect: reg01 -->

## What to look for

- 40 records. The id tells you the source: `reg..` registry, `crm..` CRM, `inv..` invoicing.
- The same business appears more than once: find the three `Alder Bakery` rows.
- Some records have no `registry_id` (shown as `-`).
- `status` is `confirmed` or `proposed`.

Now ask the engine how many entities it finds:

```bash
python tutorial/tour.py entities
```
<!-- expect: 40 records -> 23 entities -->
<!-- expect: Tidewater Boatyard -->

The engine's own command line gives the same count as a one-line summary:

```bash
python -m concilium.cli run tutorial/data/entity.toml tutorial/data/records.csv
```
<!-- expect: "entities": 23 -->

## Check question

The engine found 23 entities in 40 records. The answer key (`tutorial/data/answers.json`) says
there are 21 real businesses. What could make the engine's count higher than the truth, and what
could make it lower?

<details><summary>Answer</summary>

Higher: it failed to join records that belong together (a missed match), so one business is
counted twice. Lower: it joined records that belong to different businesses (a wrong merge). Here
both happen: three businesses are split in two and two businesses are merged into one,
so 21 + 3 - 1 = 23. Lessons 5, 8 and 11 find each of them.
</details>

## Exercise

Run `python tutorial/tour.py records --source invoicing`. How many records does invoicing hold,
and how many of them have no registry id?

<details><summary>Answer</summary>

11 records; 4 have no registry id (`inv02`, `inv04`, `inv06`, `inv20`).
</details>

```bash
python tutorial/tour.py records --source invoicing
```
<!-- expect: 11 of 40 records -->
