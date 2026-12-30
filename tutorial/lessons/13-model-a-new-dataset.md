# Lesson 13: model a new dataset

## The idea

Until now the entity definition was given to you. With new data you write it yourself. Start
from **questions**, not from columns: write down three to five plain questions the clean list
must answer. They decide what goes into the definition, and anything no question needs stays
out. Then **profile** the file, to see what each column really holds. Then write the
definition with a reason on every line, run it, and check it against the questions.

It is like packing for a trip: first decide where you are going and what you will do there,
then look in the wardrobe, and pack only what the trip needs.

The new data is made up, like Larkhaven: a garden and home goods seller keeps its products in
three systems. 44 records describe 17 products.

| Source | What it is |
|---|---|
| `catalogue` | the product catalogue: part numbers, names, pack sizes, list prices |
| `warehouse` | the stock system: part numbers typed `tw1001`, names in capitals, parcel weights, shelf bins |
| `webshop` | the shop's listings: some without a part number, prices that may be promotions, star ratings |

The questions are in `tutorial/data/products/questions.md`. In short: which products do we
sell (brand, pack size, which systems)? What is each list price? What does each weigh? Which
are only in the webshop?

## Try it

Profile the file. It shows counts and format patterns (each letter `A`, each digit `9`), not
the values:

```bash
concilium profile tutorial/data/products/records.csv
```
<!-- expect: 44 rows, all profiled -->
<!-- expect: business key:  part_no -->
<!-- expect: look-alikes may share them -->

With Claude Code, say **"model this dataset"**: the `mdm-model` skill asks for your questions,
runs the profile, drafts each line of `entity.toml` with its reason, and asks you to confirm
them one by one. On your own, read the worked answer, `tutorial/data/products/entity.toml`
(every line says which question or which profile fact it is for), and score it:

```bash
cp tutorial/data/products/entity.toml .mdm-tutor/products.toml
python tutorial/tour.py score --entity .mdm-tutor/products.toml --records tutorial/data/products/records.csv --answers tutorial/data/products/answers.json
```
<!-- expect: precision 1.000 -->
<!-- expect: recall    0.974 -->
<!-- expect: right 83, wrong 1, waiting for a person 1 -->

New records rarely come as one file. `concilium ingest` reads them as JSON lines, one record per
line, and adds them in small batches, one transaction each. Load the file, then pipe four new
records in, two per batch:

```bash
python -m concilium.cli run .mdm-tutor/products.toml tutorial/data/products/records.csv --db .mdm-tutor/products.duckdb
cat tutorial/data/products/new-records.jsonl | concilium ingest --entity .mdm-tutor/products.toml --db .mdm-tutor/products.duckdb --jsonl - --batch-size 2
```
<!-- expect: batch 1 (lines 1 to 2): 2 records added, 1 entity touched -->
<!-- expect: queue 4 (-1): 0 conflicts -->
<!-- expect: done: 4 lines read, 4 records added in 2 batches -->

## What to look for

- **The key.** `part_no` has three patterns, `AA-9999`, `AA9999` and `AA 9999`: one code typed
  three ways. "13 of them only ignoring case and punctuation" is why the definition compares it
  normalised, with the `id` normaliser (letters and digits only). It is filled on 86% of rows,
  so the rows without it need a rule for a missing key.
- **The look-alike.** The profile suggests `name + pack_size`, and warns that one combination
  is found twice within one source. Those are two kitchen towels in the webshop, one by
  Tarnwell and one by Kelderby. Question 1 says the brand tells products apart, so the rule is
  `name + brand + pack_size`.
- **Left out.** `bin` and `rating` are in the file, and no question needs them, so they are
  not in the definition.
- **The score.** No wrong merge. One miss: the watering can's pack size is `10 L` in the
  warehouse and `10 litre` in the webshop, so no rule joins the two rows; the `same-name`
  candidate rule asks a person instead. One value waits: the decorating sheet's weight, where
  two systems disagree one against one and `most_sources` cannot settle it.
- **Ingest.** One line per batch. Batch 2 adds the catalogue's weight for the decorating sheet:
  now two systems of three agree, and the conflict closes (`-1`). The `rating` field is named
  once as ignored, on the error output.

For a real stream, pipe its consumer into the same command (the engine connects to nothing
itself); `docs/ingest.md` has an example with a Kafka client:

```text
kcat -C -b localhost:9092 -t products -e | concilium ingest --entity .mdm-tutor/products.toml --db .mdm-tutor/products.duckdb --jsonl -
```

## Check question

The profile suggested matching on `name + pack_size` when the part number is missing. Why does
the definition use `name + brand + pack_size`, and how would you check that it matters?

<details><summary>Answer</summary>

Two different products, Tarnwell's and Kelderby's kitchen towel, share a name and a pack size.
The profile pointed at it (a combination found twice within one source), and question 1 says
the brand tells products apart. To check, take `brand` out of the rule in
`.mdm-tutor/products.toml` and score again: precision falls from 1.000 to 0.927 (Kelderby's
towel joins Tarnwell's, three wrong pairs) and three of its values become wrong.
</details>

## Exercise

Send the same four records again. What happens, and why?

```bash
concilium ingest --entity .mdm-tutor/products.toml --db .mdm-tutor/products.duckdb --jsonl tutorial/data/products/new-records.jsonl
```
<!-- exit: 1 -->
<!-- expect: line 1: this record id is stored already -->

<details><summary>Answer</summary>

Nothing is added. Records are immutable: a record id that is stored already is a bad line, and
by default ingest stops at the first bad line (exit code 1), adding the lines before it and
none after. With `--on-error skip` it would report all four and go on. So a stream that is
replayed from an earlier point adds nothing twice; a real change is a new record with a newer
`updated_at`.
</details>
