# Contributing

Thank you for helping. A few rules keep the project safe and open.

## Data

- **Never post or commit real personal or health data**, not even "anonymised" samples. Use the
  generator in `bench/` or write synthetic records by hand.
- Only contribute material you have the right to contribute under Apache-2.0: your own work, public
  standards, and openly licensed libraries. Do not contribute documents, schemas, rule formats or
  data from an employer or from a commercial product.

## Developer Certificate of Origin (DCO)

Every commit must be signed off, certifying the [Developer Certificate of Origin 1.1](https://developercertificate.org/):

```bash
git commit -s -m "Describe the change"
```

This adds a `Signed-off-by: Your Name <you@example.com>` line. Pull requests without it cannot be
merged.

## Changes to the ontology

The ontology follows a "competency questions first" method:

1. A change starts from a competency question the model cannot answer, or a new one it must answer.
2. Add or change the question in `ontology/competency-questions.md`, its SPARQL query in
   `ontology/queries/`, and its expected answer in the tests, **in the same pull request** as the
   class or property.
3. Update `ontology/shapes.ttl` in the same pull request, so the shapes never drift from the
   ontology.
4. Every class and property carries `mdm:answers` naming the questions that need it. A term no
   question needs is not added.

## Development

```bash
uv venv && uv pip install -e '.[dev]'
ruff check . && ruff format --check .
pytest
pytest -n auto  # the same, in parallel (pytest-xdist), as CI runs it
```

## Code of conduct

This project follows the [Code of Conduct](CODE_OF_CONDUCT.md).
