# Lesson 8: conflicts and the steward, the person's role

## The idea

Some questions no rule should answer. Two confirmed sources disagree on a founding year; two
records with the same name might be one shop or two. The engine puts these in the **steward
queue**. A **steward** is the person who answers them.

- A **conflict**: the survivorship rules ran out and values still differ.
- A **possible duplicate**: a candidate rule found two records that might be the same, but no
  match rule may join them.

It is like a referee: the rules of the game settle most moments, and the referee is called only
for the ones the rules cannot.

**The guard.** An agent (or any model) may *suggest* an answer, with a reason, but only a person
*decides*. The engine refuses a decision unless it names the person (`decided_by`) and records the
question the person was shown. A model's answer is stored as a proposal, and a proposal changes
nothing.

## Try it

```bash
python tutorial/tour.py queue
```
<!-- expect: The steward queue has 5 item(s) -->
<!-- expect: POSSIBLE DUPLICATE -->

## What to look for

- 2 conflicts: Nettle & Thistle Tea Room's founding year, 1987 (registry) against 1988
  (invoicing). It appears once per view (`current` and `confirmed_only`); today the engine asks
  separately for each view.
- 3 possible duplicates, each shown side by side: Harbour Fish Bar, the two Corner Shops, the two
  Mill Lane Motors.
- For each, look for the clue. Harbour Fish Bar: same phone, the CRM's address is older. Corner
  Shop: different street, phone and founding year. Mill Lane Motors: same everything except the
  registry id and the founding year.

## Your decisions

Decisions are kept in a state file, so use `--db`. First, an agent's suggestion, which changes
nothing:

```bash
python tutorial/tour.py propose --pair crm08 reg08 --same --model tutor-agent --reason "Same name and same phone; the CRM address is older than the registry's." --db .mdm-tutor/town.duckdb
```
<!-- expect: A proposal changes no view -->

Now you decide, one item at a time. `tour.py decide` records nothing: it prints a
`concilium decide` command, and **you type that command yourself**. It shows you the question
and the options and records your answer under your name (`$CONCILIUM_PERSON`, or add
`--person "Your Name"`). In Claude Code, type `!` and then the command, so that you run it and
not the agent, and add `--yes` (there is no terminal there to ask you to confirm; typing it is
your confirmation). An agent never runs it for you.

```bash
python tutorial/tour.py decide --pair crm08 reg08 --same --db .mdm-tutor/town.duckdb
python tutorial/tour.py decide --pair reg10 reg11 --different --db .mdm-tutor/town.duckdb
python tutorial/tour.py decide --pair reg12 reg13 --different --db .mdm-tutor/town.duckdb
python tutorial/tour.py decide --conflict reg14 founded_year --view current --value 1987 --db .mdm-tutor/town.duckdb
python tutorial/tour.py decide --conflict reg14 founded_year --view confirmed_only --value 1987 --db .mdm-tutor/town.duckdb
```
<!-- person: runs each printed concilium decide command -->
<!-- expect: Nothing is recorded yet: only you decide. -->
<!-- expect: --choice same -->
<!-- expect: Recorded dec- -->

Each command you ran printed the question it recorded with your answer. Now the queue:

```bash
python tutorial/tour.py queue --db .mdm-tutor/town.duckdb
```
<!-- expect: The steward queue is empty -->

The fish bar's two records are one entity now, and the founding year is your choice:

```bash
python tutorial/tour.py entity crm08 --db .mdm-tutor/town.duckdb
python tutorial/tour.py values reg14 --db .mdm-tutor/town.duckdb
```
<!-- expect: has 2 record(s) -->
<!-- expect: decided by -->

To start the lesson again, delete the state file: `rm .mdm-tutor/town.duckdb`.

## Check question

An agent suggests "same" for `crm08` and `reg08` because the phone is the same. Who records the
decision, and which two things must the engine keep with it?

<details><summary>Answer</summary>

The person. The engine keeps who decided (`decided_by`, a person) and the question they were
shown. The agent's suggestion is kept as a proposal with its reason; the person's decision may say
which proposal it accepts.
</details>

## Exercise

Try to decide without a person. `concilium decide` must refuse (type it yourself; it records
nothing):

```bash
concilium decide tutorial/data/entity.toml --db .mdm-tutor/town.duckdb --item any-item --choice same --person ""
```
<!-- exit: 2 -->
<!-- expect: who decides? -->

Then list what was recorded:

```bash
python tutorial/tour.py decisions --db .mdm-tutor/town.duckdb
```
<!-- expect: tutor-agent -->
<!-- expect: person -->

Each of your decisions is there with your name and the exact question you were shown; the
agent's suggestion is there as a model's proposal, with its reason.
