# Lesson 14: from the model to a data vault, with dbt

## The idea

Lesson 13 gave one file a definition. Here the data is in three files of a made-up library
(members, events, loans), and the model is a **Data Vault**: hubs for the things (members,
items), a link for the loans between them, satellites for what is said about them over time.
`concilium model suggest` drafted the model with a reason on every element; **you** accept it.
Concilium then **generates** a dbt project from what you accepted, nothing written by hand, and
dbt builds the vault in DuckDB: it loads the sample data (`dbt seed`), builds the tables and
runs their tests. Concilium's store reconciles who is who, and dbt joins its stable ids back in; the model's
metrics become **MetricFlow** metrics on those stable ids, so a decision about who is who moves
the numbers. Last, the **ontology check** reads the project as dbt understands it and compares it with the
model, so a hand edit cannot drift unseen.

It is like building from an architect's plan: the plan is checked and signed first (the model,
accepted by a person), the builder works only from the signed plan (the generated project), and
an inspector compares the building with the plan afterwards (the ontology check).

This lesson needs dbt. Install it once (it needs the network, as `pip` does):

```text
uv pip install -e '.[dev,dbt]'
```

Every command runs from the repository's root folder, except the dbt ones, which run in the
project folder: `cd` there, and `cd -` to come back. Everything the lesson writes is under
`.mdm-tutor/library/`, and the last step removes it.

## Try it

### 1. Copy the example and look at the draft

Copy the library's files and its draft model (made-up data) into the tutorial's folder:

```bash
python tutorial/tour.py library .mdm-tutor/library
```
<!-- expect: members.csv: 60 rows -->
<!-- expect: loans.csv: 300 rows -->

Check the draft. It is well formed, and it has open questions:

```bash
concilium model check .mdm-tutor/library/model.toml
```
<!-- expect: Open questions for the person (4) -->
<!-- expect: are those members too -->
<!-- expect: Not yet accepted by a person: 25 of 25 elements -->

Nothing is generated from a model nobody accepted. `generate` refuses, writes nothing, and names
what blocks:

```bash
concilium model generate .mdm-tutor/library/model.toml --out .mdm-tutor/library/dbt --seed
```
<!-- exit: 2 -->
<!-- expect: Nothing was written -->
<!-- expect: hub 'member': not accepted by a person (accepted_by) -->

### 2. Accept the model: your step

Read each element and its reason. The link `loan` asks a question: 16 loans point to an
attendee id of the events system, not to a member number. Are those people members too? The
draft says yes (the hub `member` takes its rows from members and events). `review` shows every
element that waits for you, and records nothing:

```bash
python tutorial/tour.py review .mdm-tutor/library/model.toml
```
<!-- person: the learner accepts the elements -->
<!-- expect: 25 element(s) wait for a person -->
<!-- expect: ASK: 16 rows of loans (5%) point to events.attendee_id -->
<!-- expect: Answered the ask of loan as drafted -->

It ends with the command you type yourself to accept them: `tour.py accept`, which writes your name
as `accepted_by` on each element and takes out the ask you answered. In Claude Code type `!`
and then the command, with `--yes` and `--person "Your Name"`: the agent never accepts for you.
The three metrics are drafts too: accepting them confirms the drafted measure (Q4's
`late_fees` is the sum of `late_fee`, by member). Now generate:

```bash
concilium model generate .mdm-tutor/library/model.toml --out .mdm-tutor/library/dbt --seed
```
<!-- expect: (from accepted elements): 36 models, 3 seeds -->

`--seed` copies the three files into the project's `seeds/`, for `dbt seed`: the project holds
its sample data, and its sources point at the seeded tables. 10 of the 36 models (the golden
satellites, the reconciled ones and the marts) are built from Concilium's export, and stay off
until step 6 gives them one.

The draft also proposed three **information marts**, for people who query tables directly: a
dimension per hub (`member`, with its satellites' attributes but the personal `phone`; `item`,
its stable ids only) and a fact per link (`loan`, at the link's grain). You accepted them with
the rest, so `generate` wrote them too, in `models/marts/`: `dim_member`, `dim_item` and
`fct_loan`, views with enforced contracts, each at version 1 (`dim_member_v1`). The member's
key, an email, is personal (the draft said so), so `dim_member` shows the stable entity id and
the member's attributes, not the email; every record's key is in the key crosswalk
`member_keys`. `dim_item` shows the item code. The fact has the stable entity id of each member
and item (`member_entity_id`, `item_entity_id`).

The marts are also where the metrics come from: MetricFlow's semantic models are on them, one
per mart (`member` and `item` on the dimensions, `loan` on the fact, with its measures), so a
person who queries `fct_loan_v1` in SQL and a person who asks MetricFlow read the same rows.

### 3. Build the vault with dbt

`dbt deps` fetches datavault4dbt from dbt Hub (it **needs the network**, once); `dbt seed` loads
the sample data into the warehouse, every column as text; `dbt build` builds every model and
runs every test:

```bash
cd .mdm-tutor/library/dbt
dbt deps
dbt seed
dbt build
cd -
```
<!-- expect: WARN=1 ERROR=0 -->
<!-- expect: concilium_none_held_events_true -->

One warning, on purpose. One attendee has no email, and no member has their name and phone, so
the vault cannot know which member they are. The row is **held back** and counted, not staged
under a made-up key. `tour.py sql` asks the warehouse a read-only question:

```bash
python tutorial/tour.py sql .mdm-tutor/library/dbt/warehouse.duckdb "select attendee_id, name, email from held_events"
```
<!-- expect: EV-034       Bruno Juniperwood  - -->

### 4. The planted hazards, in the vault

`examples/library/answers.json` lists the traps planted in the data. Each one, in the vault:

Two members named Rosa Lind, with different emails: the key is the email, so they stay two.

```bash
python tutorial/tour.py sql .mdm-tutor/library/dbt/warehouse.duckdb "select name, count(distinct email) as emails, count(distinct hk_member_h) as hub_keys from stg_members where name = 'Rosa Lind' group by name"
```
<!-- expect: Rosa Lind  2       2 -->

An email typed in capitals in the events system: compared in the engine's normal form, it is the
same member, with the same hash key.

```bash
python tutorial/tour.py sql .mdm-tutor/library/dbt/warehouse.duckdb "select distinct e.attendee_id, r.email as typed, e.email as normal_form, e.hk_member_h = m.hk_member_h as same_member from stg_events e join read_csv('.mdm-tutor/library/events.csv', all_varchar = true) r using (attendee_id) join stg_members m on m.email = e.email where e.attendee_id = 'EV-009'"
```
<!-- expect: OLGA.FERNLOW@EXAMPLE.NET -->
<!-- expect: True -->

Five attendees without email: four take their member's key by name and phone (the model's
`when_key_missing`), one is held (above).

```bash
python tutorial/tour.py sql .mdm-tutor/library/dbt/warehouse.duckdb "select member__key_from as key_from, count(*) as attendees from prep_events group by 1 order by 1"
```
<!-- expect: when_key_missing  4 -->

Two attendees share a household phone: phone is not a key, so they stay two.

```bash
python tutorial/tour.py sql .mdm-tutor/library/dbt/warehouse.duckdb "select count(distinct hk_member_h) as hub_keys, count(distinct phone) as phones from stg_events where attendee_id in ('EV-029', 'EV-030')"
```
<!-- expect: 2         1 -->

Three members changed phone in 2026: each change is a second row in members.csv, so a second
satellite row. The vault keeps two times. The load date (`ldts`) is when the warehouse loaded a
row (today, for every row of this first load); the source's `updated_at` is when the row was
true, its business time (`observed_at` in the satellite). The point-in-time table on business
time (`pit_member_business`) gives each member's version for each range of business time: member
M0007 as of a day before the change and a day after.

```bash
python tutorial/tour.py sql .mdm-tutor/library/dbt/warehouse.duckdb "select d.as_of, s.phone from (values (date '2026-06-01'), (date '2026-06-15')) as d(as_of) join pit_member_business p on p.business_from <= d.as_of and d.as_of < p.business_to join sat_member_members_v0 s on s.hk_member_h = p.hk_sat_member_members and s.ldts = p.ldts_sat_member_members where p.hk_member_h = (select distinct hk_member_h from stg_members where member_no = 'M0007') order by 1"
```
<!-- expect: 2026-06-01  020 7946 0710 -->
<!-- expect: 2026-06-15  020 7946 0525 -->

The other point-in-time table, `pit_member`, is on load time: what the warehouse had loaded at
the start of each day, for audit ("what did we know on day X"). A row dated in the past that
arrives later changes the business-time table, never what the load-time one said before.

### 5. A second load

The vault is insert-only. The members file holds 60 rows, so the satellite holds 60:

```bash
python tutorial/tour.py sql .mdm-tutor/library/dbt/warehouse.duckdb "select count(*) as satellite_rows from sat_member_members_v0 where rsrc = 'members'"
```
<!-- expect: 60 -->

A member changes phone. The membership system adds a new row (the old one stays), you generate
again so that the seed holds the new file, and dbt loads it:

```bash
python tutorial/tour.py change .mdm-tutor/library/members.csv M0012 phone "020 7946 0999"
concilium model generate .mdm-tutor/library/model.toml --out .mdm-tutor/library/dbt --seed
cd .mdm-tutor/library/dbt
dbt seed
dbt build
cd -
python tutorial/tour.py sql .mdm-tutor/library/dbt/warehouse.duckdb "select count(*) as satellite_rows from sat_member_members_v0 where rsrc = 'members'"
```
<!-- expect: Added a new version of M0012 -->
<!-- expect: 61 -->

One new satellite row; the hubs and links did not change.

### 6. Reconcile with Concilium, and join the stable ids back

The vault keeps what the sources said. **Who is who** is Concilium's: load the files into one
store (an entity type per hub and link), and export what it decided:

```bash
concilium model entities .mdm-tutor/library/model.toml
concilium model load .mdm-tutor/library/model.toml --db .mdm-tutor/library/store.duckdb
concilium export --db .mdm-tutor/library/store.duckdb --out .mdm-tutor/library/export.duckdb
```
<!-- expect: "open_candidates": 1 -->
<!-- expect: "unresolved_references": {} -->

Build again with the export: the reconciled models (`loan_entities`) give each loan the stable
entity id of its member and its item.

```bash
cd .mdm-tutor/library/dbt
dbt build --vars '{concilium_export: ../export.duckdb}'
cd -
python tutorial/tour.py sql .mdm-tutor/library/dbt/warehouse.duckdb "select count(*) as loans, count(e.member_ref__entity_id) as resolved, count(distinct e.member_ref__entity_id) as members from loan_entities e join read_csv('.mdm-tutor/library/loans.csv', all_varchar = true) l using (loan_id) where l.member_ref like 'EV-%'"
```
<!-- expect: WARN=1 ERROR=0 -->
<!-- expect: 16     16        4 -->

The 16 loans made under an attendee id all resolve to a member's stable entity id: four people
known only to the events system.

### 7. The possible duplicate: you decide

The store left one question for a person. EV-025 (events) and M0057 (members) have the same
name and phone but different emails:

```bash
python tutorial/tour.py queue --entity .mdm-tutor/library/member.entity.toml --db .mdm-tutor/library/store.duckdb --store
python tutorial/tour.py sql .mdm-tutor/library/dbt/warehouse.duckdb "select r.record_id, count(*) as loans from loan_entities e join export.member__entities r on r.entity_id = e.member_ref__entity_id where r.record_id in ('EV-025', 'M0057') group by 1 order by 1" --attach .mdm-tutor/library/export.duckdb
```
<!-- expect: Records EV-025 (events) and M0057 (members): do they describe the same member? -->
<!-- expect: EV-025     4 -->

Apart, each has 4 loans. If you think they are one member, `tour.py decide` prints the
`concilium decide` command that you type yourself (it records nothing itself):

```bash
python tutorial/tour.py decide --pair EV-025 M0057 --same --entity .mdm-tutor/library/member.entity.toml --db .mdm-tutor/library/store.duckdb --store
```
<!-- person: the learner decides -->

Export again and build: the reconciled layer follows your decision.

```bash
concilium export --db .mdm-tutor/library/store.duckdb --out .mdm-tutor/library/export.duckdb
cd .mdm-tutor/library/dbt
dbt build --vars '{concilium_export: ../export.duckdb}'
cd -
python tutorial/tour.py sql .mdm-tutor/library/dbt/warehouse.duckdb "select r.record_id, count(*) as loans from loan_entities e join export.member__entities r on r.entity_id = e.member_ref__entity_id where r.record_id in ('EV-025', 'M0057') group by 1 order by 1" --attach .mdm-tutor/library/export.duckdb
```
<!-- expect: EV-025     8 -->
<!-- expect: M0057      8 -->

Now both records are one entity with 8 loans. The vault did not change: EV-025 and M0057 are
still two hub rows, since the sources gave two emails.

### 8. One build, and a metric by stable id

`concilium build` does steps 6 and 7's chain in one command: load the files into the store
(your decision stays), export, `dbt build` with the export, and the ontology check. It stops at
the first step that fails and prints counts only:

```bash
concilium build .mdm-tutor/library/model.toml --db .mdm-tutor/library/store.duckdb --dbt .mdm-tutor/library/dbt
```
<!-- expect: 1/4 load: 505 records of 3 types -->
<!-- expect: MetricFlow's checks passed -->
<!-- expect: 4/4 check: the project matches the model (36 models, 3 semantic models, 3 metrics -->

Q4 asks for the late fees by member. MetricFlow answers it from the semantic layer, on the
marts: it sums `late_fee` in `fct_loan_v1` and joins `dim_member_v1` by the member's stable
entity id (`member_entity_id`). Ask for the member you just decided about:

```bash
cd .mdm-tutor/library/dbt
mf query --metrics late_fees,loans_per_month --group-by member,member__name --where "{{ Dimension('member__name') }} = 'Quinn Eastholm'"
cd -
```
<!-- expect: Quinn Eastholm -->
<!-- expect: 5.75 -->

One row: 8 loans and 5.75 in late fees (3.25 and 2.50 before your decision, two rows). Nobody
recomputed anything in dbt: the loans point to the member's stable id, and your decision
changed which records that id holds.

### 9. The ontology check catches a hand edit

`concilium model check --dbt` reads the project as dbt parsed it (`target/manifest.json`) as
RDF, and checks it against the model with SHACL: one model per hub, link and satellite, their
tests, each attribute's column and type, the semantic layer exactly as the model generates it
(every field MetricFlow reads), each generated file as it was written, and every dbt node
traced to an element.

```bash
concilium model check .mdm-tutor/library/model.toml --dbt .mdm-tutor/library/dbt
```
<!-- expect: matches the model 'library' -->

A colleague edits the generated project by hand and drops a test:

```bash
python tutorial/tour.py drop-test .mdm-tutor/library/dbt
```
<!-- expect: dropped the unique test on hub_member's hash key -->

The check, after `dbt parse` (`--parse` runs it), names what is missing and exits with 1:

```bash
concilium model check .mdm-tutor/library/model.toml --dbt .mdm-tutor/library/dbt --parse
```
<!-- exit: 1 -->
<!-- expect: hub 'member': its hub model hub_member has no unique test on its hash key hk_member_h -->

The fix is not another hand edit: generate again from the model.

```bash
concilium model generate .mdm-tutor/library/model.toml --out .mdm-tutor/library/dbt --seed
concilium model check .mdm-tutor/library/model.toml --dbt .mdm-tutor/library/dbt --parse
```
<!-- expect: matches the model 'library' -->

## What to look for

- **Nothing without a person.** `generate` refused the draft and named all 20 reasons; after
  your `accept`, it wrote 36 models (the three marts among them) and the three metrics, which
  MetricFlow computes from the marts.
- **Resolved before hashing.** A missing key is resolved by name and phone before the vault
  hashes it (4 attendees), and a row that stays unknown is held and counted (1), so no row
  lands on datavault4dbt's "unknown" key.
- **The vault keeps what the sources said; the store says who is who.** Two Rosa Linds, a
  household phone, EV-025 and M0057: the vault keys are the emails. Your decision changed the
  reconciled `loan_entities` (8 loans each), not the hubs, and so the metric `late_fees`:
  one member with 5.75.
- **History is insert-only, in two times.** The second load added one satellite row, at its load
  time; the point-in-time table on business time answers "which phone, as of that day?", the
  one on load time "what had the warehouse loaded by then?".
- **Seeds.** `dbt seed` loaded the three files as tables, every column as text, as the sources
  give them; the strict casts happen in staging, and a value that does not cast is a counted
  test failure, not a lost row.
- **Drift is named.** The check compared dbt's own view of the project with the model and
  named the missing test; generating again repaired it.

## Check question

After your decision, EV-025 and M0057 are one member in `loan_entities`, but still two rows in
`hub_member`. Why is that the right place for each?

<details><summary>Answer</summary>

The hub holds the business keys as the sources gave them: two emails, so two hub rows. A
decision about who is who is a person's, kept in Concilium's store with who decided and what
they were shown; it can be revised. If the vault merged them, the sources' own history would be
lost and a revised decision could not be undone. So the vault stays as the sources said, and
the reconciled models read the store's export: rebuild with a new export, and they follow the
latest decision.
</details>

## Exercise

Which data tests apply to the attribute `phone`, and how many rows broke each at the last run?

```bash
concilium model check .mdm-tutor/library/model.toml --dbt .mdm-tutor/library/dbt --tests
```
<!-- expect: member_members.phone: not_null (pass, 0 rows broke it) -->

<details><summary>Answer</summary>

One test each: `not_null` on `phone` in both satellites, `member_members` and `member_events`,
from the model's checks (`required = true`); 0 rows broke them. `phone` is text, so it has no
cast count: `joined_on`, a date, has one (`concilium_casts`). This is the competency question
MQ06, answered from the model joined with the dbt project. Only counts are shown, never a row.
</details>

## Reset to default

One command removes everything the lessons wrote: the library copy, its store, export, dbt
project, warehouse and dbt's `target/`, `logs/` and `dbt_packages/`, and the state of the
earlier lessons (`.mdm-tutor/`, which git ignores). It says what it removed:

```bash
python tutorial/tour.py reset .mdm-tutor/
```
<!-- expect: The tutorial is at its default -->

`git status` then shows nothing new. To take the course again, start at lesson 1.
