# The measure-edit-measure loop

Run from the repository root with the project's virtual environment active. Replace `NAME` with
`before` or `after`.

## Tutorial story (fast, seconds)

```bash
cp tutorial/data/entity.toml .mdm-tutor/my-entity.toml        # once, then edit the copy
python tutorial/tour.py score --entity .mdm-tutor/my-entity.toml | tee .mdm-tutor/score-NAME.txt
python tutorial/tour.py queue --entity .mdm-tutor/my-entity.toml | grep -E '^[0-9]+\.'
```

## Generated benchmark (CI's regression test, about 15 s)

Reads `examples/organisations/entity.toml`; edit that file on a branch.

```bash
python bench/run.py --check | tee .mdm-tutor/bench-NAME.txt   # fails below the CI thresholds
```

## Trap set (optional, local only)

Only if a local trap set exists, in the folder `$CONCILIUM_TRAPS` (the set is not published). `bench/traps.py` takes any entity definition.

```bash
python bench/traps.py examples/organisations/entity.toml "$CONCILIUM_TRAPS"/records.csv .mdm-tutor/traps-NAME
python3 "$CONCILIUM_TRAPS"/score.py "$CONCILIUM_TRAPS"/answers.json .mdm-tutor/traps-NAME | tee .mdm-tutor/traps-NAME.txt
```

Read the `all` row (P, R, F1, values right, asks) and the category rows that moved. Do not open
the trap set's answer key.

## Public datasets (optional; downloads outside the repository)

```bash
python -I bench/datasets.py fetch all
python -I bench/public.py --only febrl --no-splink
```

## Tests and lint (always)

```bash
pytest -q
ruff check . && ruff format --check .
```

## Compare

```bash
diff .mdm-tutor/score-before.txt .mdm-tutor/score-after.txt
diff .mdm-tutor/traps-before.txt .mdm-tutor/traps-after.txt
```

Put the before and after numbers in a small table for the person, then in the commit message.
