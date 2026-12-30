"""Train the repository's Splink models again, from their recorded sources, and update the pins.

    python -I bench/train_models.py                 # every model
    python -I bench/train_models.py organisations   # one

Each model is trained with ``concilium.splink_adapter.train`` from the ``[probabilistic.training]``
of its entity definition, on the data named below, and written to ``bench/models/`` (or
``tutorial/data/``). Training is deterministic, so a model file only changes when its data, its
comparisons or the engine's normalisers change. The definition's ``model_sha256`` (and
``term_frequencies_sha256``) lines are rewritten to the new hashes: review the diff.

Public data is read from the data directory (``bench/datasets.py``: ``~/.cache/concilium-data/``,
or the older ``~/.cache/med-mdm-data/``); synthetic training data is generated into a temporary
folder. Nothing from either is committed.
Needs Splink (``pip install 'concilium[splink]'``).
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
import tempfile
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "src"))

from concilium import splink_adapter as P  # noqa: E402

ENTITIES = HERE / "entities"
MODELS = HERE / "models"


def _write(rows: list[dict], path: Path, columns: list[str] | None = None) -> Path:
    columns = columns or list(rows[0])
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    return path


def labelled(data) -> list[dict]:
    """Generated records with their true organisation (``true_org``), to estimate m from."""
    return [{**r, "true_org": data.truth[r["record_id"]]} for r in data.records]


def organisations_data(tmp: Path) -> Path:
    """1000 generated organisations, seed 7 (not the trap set)."""
    from generate import generate

    return _write(generate(1000, seed=7).records, tmp / "orgs.csv")


def organisations_hn_data(tmp: Path) -> Path:
    """The same, plus 300 generic hard negatives, with each record's true organisation."""
    from generate import generate

    return _write(labelled(generate(1000, seed=7, hard_negatives=0.3)), tmp / "orgs-hn.csv")


def tutorial_data(tmp: Path) -> Path:
    """Generated organisations in the tutorial's columns (never the tutorial's own records)."""
    from generate import generate

    rows = labelled(generate(600, seed=31, hard_negatives=0.3))
    cols = [
        "record_id",
        "source",
        "registry_id",
        "name",
        "street",
        "postcode",
        "phone",
        "founded_year",
        "status",
        "updated_at",
        "corrects",
        "true_org",
    ]
    return _write([{**r, "street": ""} for r in rows], tmp / "tutorial-train.csv", cols)


def public_data(name: str, which: str | None):
    def get(tmp: Path) -> Path:
        import public

        return public.prepare(name, which).path

    return get


# model name: (entity definition, model file, training data)
JOBS = {
    "febrl": (ENTITIES / "febrl-splink.toml", MODELS / "febrl.json", public_data("febrl", "2")),
    "fake_1000": (
        ENTITIES / "fake_1000-splink.toml",
        MODELS / "fake_1000.json",
        public_data("fake_1000", None),
    ),
    "organisations": (
        ENTITIES / "organisations-splink.toml",
        MODELS / "organisations.json",
        organisations_data,
    ),
    "organisations-hn": (
        ENTITIES / "organisations-splink-hn.toml",
        MODELS / "organisations-hn.json",
        organisations_hn_data,
    ),
    "tutorial": (
        ROOT / "tutorial" / "data" / "fuzzy.toml",
        ROOT / "tutorial" / "data" / "fuzzy-model.json",
        tutorial_data,
    ),
}


def definition(path: Path) -> dict:
    """The definition to train from; the tutorial's fuzzy.toml is an overlay on entity.toml."""
    with open(path, "rb") as f:
        d = tomllib.load(f)
    if path.name == "fuzzy.toml":
        sys.path.insert(0, str(ROOT / "tutorial"))
        import tour

        d = tour.overlay(tour.read_toml(tour.DEFAULT_ENTITY), d)
    return d


def pin(toml: Path, key: str, digest: str) -> None:
    text = toml.read_text()
    new, n = re.subn(rf'^{key} = "[0-9a-f]*"', f'{key} = "{digest}"', text, flags=re.M)
    if n != 1:
        raise SystemExit(f"{toml}: expected one {key} line")
    toml.write_text(new)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("models", nargs="*", help=f"default: all of {', '.join(JOBS)}")
    args = p.parse_args(argv)
    unknown = set(args.models) - set(JOBS)
    if unknown:
        p.error(f"unknown models {sorted(unknown)}; known: {', '.join(JOBS)}")
    with tempfile.TemporaryDirectory() as tmp:
        for name in args.models or JOBS:
            toml, out, data = JOBS[name]
            done = P.train(definition(toml), data(Path(tmp)), out, base_dir=toml.parent)
            pin(toml, "model_sha256", done["sha256"])
            tf = done["term_frequencies"]
            if tf:
                pin(toml, "term_frequencies_sha256", tf["sha256"])
            hn = "with" if done["hard_negatives"] else "without"
            print(f"{name}: {out.name} {done['sha256'][:12]} ({hn} hard negatives)")
            if tf:
                print(f"  term frequencies: {Path(tf['path']).name} {tf['sha256'][:12]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
