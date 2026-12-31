# Learn MDM, step by step

A short course in master data management (MDM) and data reconciliation, for people who have never
done it. Each lesson is one idea, one command on a small made-up dataset, one question, and one
exercise. No MDM knowledge needed; you need to be able to copy a command into a terminal.

## Set up (once)

```bash
uv venv && uv pip install -e '.[dev,splink]'
source .venv/bin/activate
python tutorial/tour.py records
```

If the last command prints a table of 40 records, you are ready. Run every command from the
repository's root folder.

## Two ways to take the course

**With Claude Code (recommended).** Open Claude Code in this repository and say **"teach me
MDM"**. The `mdm-tutor` skill asks what you already know, starts at the right lesson, and goes one
step at a time: it explains, you run the command (type `!` and then the command to run it inside
Claude Code), it explains the output, asks one question and waits for your answer. Your progress
is kept in `.mdm-tutor/progress.md`, which git ignores, so you can stop and come back. Ask for the
glossary at any time.

Other skills, for after the course:

| Say | Skill | What it does |
|---|---|---|
| "teach me MDM", "next lesson" | `mdm-tutor` | the course |
| "model this dataset" | `mdm-model` | a new (synthetic) file to an entity definition: your questions first, then `concilium profile`, a reason on every line |
| "explore this dataset" | `mdm-explore` | load data that has a definition, explain the result |
| "walk me through the steward queue" | `mdm-steward` | one queue item at a time; the agent suggests, you decide |
| "change a rule" | `mdm-rules` | edit a rule, rerun the benchmark, compare before and after |

**On your own.** Read the lessons in order, run the commands, answer the question before opening
the answer. Look terms up in the [glossary](glossary.md).

## The course map

| # | Lesson | The idea in one line | Status |
|---|---|---|---|
| 1 | [Records, sources and entities](lessons/01-records-sources-entities.md) | many rows, from many systems, about fewer real things | ready |
| 2 | [Business keys and exact matching](lessons/02-business-keys-exact-matching.md) | the same registry id means the same business, usually | ready |
| 3 | [Normalising values](lessons/03-normalising-values.md) | compare `BIRCH AND SONS` and `Birch & Sons` after cleaning | ready |
| 4 | [Blocking](lessons/04-blocking.md) | only compare records that share something | ready |
| 5 | [Fuzzy matching and match probabilities](lessons/05-fuzzy-matching.md) | "how alike?" instead of "equal?": a trained model adds up the evidence | ready |
| 6 | [Clusters and chains](lessons/06-clusters-and-chains.md) | friends of friends become one entity | ready |
| 7 | [Survivorship](lessons/07-survivorship.md) | which value wins, by rules in order | ready |
| 8 | [Conflicts and the steward](lessons/08-conflicts-and-the-steward.md) | what rules cannot settle, a person decides | ready |
| 9 | [Views and lineage](lessons/09-views-and-lineage.md) | several views, and "why is this value here?" | ready |
| 10 | [The ontology and SHACL checks](lessons/10-ontology-and-shacl.md) | questions the data must answer, rules it must obey | ready |
| 11 | [Measuring quality](lessons/11-measuring-quality.md) | precision, recall, the answer key, the trap set; the key guard asks instead of merging | ready |
| 12 | [MDM as code](lessons/12-mdm-as-code.md) | change a rule, measure, review | ready |
| 13 | [Model a new dataset](lessons/13-model-a-new-dataset.md) | questions first, then the profile, then a definition with a reason on every line; new records from a stream | ready |
| 14 | [From the model to a data vault, with dbt](lessons/14-from-model-to-vault-with-dbt.md) | you accept the model; Concilium generates the dbt project; dbt seeds the sample data and builds the vault; the store says who is who; the ontology check catches a hand edit; one command resets everything | ready (needs `concilium[dbt]`) |

Lessons 5 and 11 switch on one feature at a time by laying a small file over the definition
(`--add tutorial/data/fuzzy.toml`, `--add tutorial/data/key-guard.toml`); `entity.toml` itself
stays as it is, so the other lessons see the same results. Lesson 8 keeps decisions in
`.mdm-tutor/town.duckdb`; lessons 9 to 11 reuse it. Delete the file to start over. Lesson 13
uses the second dataset and keeps its state in `.mdm-tutor/products.duckdb`. Lesson 14 uses the
library example (`examples/library/`, three made-up files) and needs dbt
(`uv pip install -e '.[dev,dbt]'`; `dbt deps` fetches datavault4dbt once, over the network); it
works in `.mdm-tutor/library/` and ends with `python tutorial/tour.py reset .mdm-tutor/`, which
removes every lesson's state.

## The story data

`data/` holds one made-up story: **Larkhaven Supplies**, a wholesaler in the made-up town of
Larkhaven, wants one clean list of the 21 local businesses it deals with. Three sources describe
them in 40 records: the town's business `registry`, the sales `crm` and the `invoicing` system.
Every name, address, phone number and id is invented; there is no personal or health data.

Each record is there to show one idea:

| Business | Records | Shows |
|---|---|---|
| Alder Bakery | reg01, crm01, inv01 | exact key matching; source precedence picks the legal name |
| Birch & Sons Hardware | reg02, crm02, inv02 | a key typed `lrk 0002`; a keyless record joined on normalised name and postcode |
| The Copper Kettle | reg03, crm03 | a newer phone nobody confirmed: confirmed beats proposed |
| Dunmore Print Works | reg04, crm04, inv04 | a chain: inv04 and reg04 never match directly |
| Elm Street Florist | reg05, inv05, inv05b | a correction record |
| Gorse Hill Garage | reg06, inv06 | a typo with no key: the rules miss it, the matching model (lesson 5) merges it |
| Juniper Accountants, Juniper Yoga Studio | reg07, crm07 | a copied key: a wrong merge; the key guard (lesson 11) asks instead |
| Harbour Fish Bar | reg08, crm08 | moved shop, no key: a possible duplicate for a person (same) |
| Hazel Books | reg09, crm09 | a proposed move: the two views differ |
| Corner Shop (two) | reg10, reg11 | a common name: a possible duplicate for a person (different) |
| Mill Lane Motors (two) | reg12, reg13 | a successor company at the same address: why `when_key_missing` matters |
| Nettle & Thistle Tea Room | reg14, inv14 | two confirmed founding years: a conflict for a person |
| Oakfield Bike Repair | crm15 | a lone proposed lead: nothing in `confirmed_only` |
| Wren & Co Joinery | reg16, crm16 | "Co" and "Company": fixed by one word swap (lesson 12) |
| Quarry Pottery | reg17, inv17 | a confirmed move: most recent wins |
| Tidewater Boatyard, Upland Wool Shop | reg18, crm18, inv18, reg19, inv19 | easy cases: everything agrees |
| Velvet Moth Vintage | crm20, inv20 | not registered yet: matched on name and postcode only |

Files:

- `data/records.csv`: the 40 records.
- `data/entity.toml`: the entity definition the engine runs, commented for learners.
- `data/answers.json`: the answer key: the 21 true businesses, their records, the right value of
  every attribute in the `current` view with the reason, the right answer to each steward
  queue item, and what each file in `data/` laid over the definition should change
  (`overlays`).
- `data/fuzzy.toml` and `data/fuzzy-model.json`: lesson 5's matching model, trained with
  `concilium splink-train` on made-up businesses from `bench/generate.py` (with look-alikes that
  are different businesses), never on the story records; `python -I bench/train_models.py
  tutorial` writes the same file again.
- `data/key-guard.toml`: lesson 11's key guard.
- `tour.py`: a small teaching aid that prints the engine's results as plain tables. It uses the
  engine's public API (plus read-only queries on its tables) and calls no model or network.
  Run `python tutorial/tour.py --help` for its commands. It works on any data: pass `--entity`
  and `--records`. Lesson 14's commands (`library`, `review`, `accept`, `sql`, `change`,
  `drop-test`, `reset`) work on the library example; `accept` is the person's step, like
  `concilium decide`: the learner types it, never an agent.

## The second dataset

`data/products/` is lesson 13's: a made-up garden and home goods seller with its products in
three made-up systems, the `catalogue`, the `warehouse` and the `webshop`. 44 records describe
17 products of three invented brands. Its hazards: part numbers typed three ways (`TW-1001`,
`tw1001`, `TW 1001`), rows with no part number, a brand written with `&` and with `and`, pack
sizes `500 ml` and `500ML`, a look-alike (two brands' kitchen towels with one name and pack
size) that must not merge, a webshop promotion that must not become the list price, a weight
on which two systems disagree one against one, and a watering can no rule joins (`10 L` and
`10 litre`).

- `products/questions.md`: the four questions the definition is written for; the columns no
  question needs (`bin`, `rating`) are left out.
- `products/records.csv`, `products/entity.toml` (every line with its reason),
  `products/answers.json` (the same format as `data/answers.json`), and
  `products/new-records.jsonl`, four new records for `concilium ingest`.
- Results with today's engine: 18 entities for 17 true ones; precision 1.000, recall 0.974; 83
  of 85 values right, 1 wrong (the watering can's price, until a person joins its two rows), 1
  waiting for a person. Without the brand in the missing-key rule, precision falls to 0.927.

## Notes for authors

- Every command in a ` ```bash ` block of a lesson is run by `tests/test_tutorial.py`, in lesson
  order, with `.mdm-tutor/` redirected to a temporary folder (`cat FILE | concilium ...` gives
  the file to the command on standard input). An `<!-- expect: text -->` comment
  after a block says what the output must contain, and `<!-- exit: 1 -->` marks a block that must
  fail. ` ```text ` blocks are not run: use them for the slower project benchmark commands.
  Lesson 14's blocks run only with dbt installed (`cd DIR` and `cd -` move between the root and
  the dbt project; its `dbt deps` uses the copy of datavault4dbt in pytest's cache, once fetched).
- When the engine changes, run `pytest tests/test_tutorial.py`. A failing expectation means a
  lesson now promises something the engine no longer does: fix the lesson or the data, and the
  answer key, in the same change.
- `tour.py match A B --add tutorial/data/fuzzy.toml` explains a model's score for a pair: the
  prior, each field's comparison level and its evidence (m / u) in words, the probability, and
  what the engine did with it.
- Results on the story data with today's engine: 23 entities found for 21 true ones; precision
  0.955, recall 0.875 on record pairs; 99 of 105 current values right, 5 wrong (all from the one
  wrong merge) and 1 waiting for a person; 5 steward queue items (2 conflicts, 3 possible
  duplicates). After the lesson 8 decisions: precision 0.957, recall 0.917. With the matching
  model (`fuzzy.toml`, merging at the default 0.99): precision 0.958, recall 0.958, the moved
  fish bar asked at 0.962. With the key guard (`key-guard.toml`): precision 1.000, recall 0.875,
  104 values right and none wrong. With both: 1.000 and 0.958.
