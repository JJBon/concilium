"""A draft from ``model suggest`` passes its own check (issue #18).

On the library and invoices examples, and on seeded variants of them (other seeds and sizes,
a subset of the files, the rows in another order), the draft has no violation: open questions
(``ask``) are fine, a wrong element is not. Its entity definitions can be derived (what
``concilium model load`` needs), and every ``refers_to`` names a record id of one of the hub's
sources. Made-up data only; nothing prints a value.
"""

import csv
import importlib.util
import random
import tomllib
from pathlib import Path

import pytest

from concilium.model import check_model, parse_model
from concilium.model_store import entity_definitions
from concilium.model_suggest import suggest_model

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def _generator(name):
    spec = importlib.util.spec_from_file_location(f"gen_{name}", EXAMPLES / name / "generate.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def check_draft(files, base, questions=None):
    s = suggest_model(files, questions=questions, relative_to=base)
    m = parse_model(tomllib.loads(s["toml"]), base_dir=base)
    r = check_model(m, data=True)
    assert r.violations == [], r.violations
    entity_definitions(m)  # the store can be derived from it
    sources = {x.name: x for x in m.sources}
    hubs = {h.name: h for h in m.hubs}
    for lk in m.links:
        for col, targets in lk.refers_to.items():
            hub = hubs[lk.hubs[list(lk.columns).index(col)]]
            for t in targets:
                src, c = t.split(".")
                assert src in hub.sources and sources[src].record_id == (c,), (lk.name, t)
    return s, m


def test_the_library_draft_passes_its_check():
    lib = EXAMPLES / "library"
    check_draft(sorted(lib.glob("*.csv")), lib, lib / "questions.md")


def test_the_invoices_draft_passes_its_check():
    inv = EXAMPLES / "invoices"
    s, m = check_draft(sorted(inv.glob("*.csv")), inv, inv / "questions.md")
    links = {lk.name: lk for lk in m.links}
    # credit notes point to an invoice: through the invoice hub, with a question about
    # matching transactions to transactions (issue #22), never a link type that does not exist
    credit = next(lk for lk in m.links if lk.source == "credit_notes")
    assert "invoice" in credit.hubs and "customer" in credit.hubs
    assert credit.ask and "#22" in credit.ask
    assert {lk.kind for lk in links.values()} == {"transaction"}


def _write(path, rows, columns):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=columns, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


VARIANTS = [1, 2, 3, 4, 5, 6]


@pytest.mark.parametrize("seed", VARIANTS)
def test_a_variant_draft_passes_its_check(seed, tmp_path):
    """Seeded variants: another seed and size of the generator, a subset of its files (at
    least two), the rows shuffled."""
    rng = random.Random(seed)
    name = "invoices" if seed % 2 else "library"
    gen = _generator(name)
    gen.SEED = 1000 + seed
    if name == "invoices":
        gen.CUSTOMERS = rng.choice([45, 60, 80])
        gen.INVOICES = rng.choice([250, 400])
        gen.OTHER_LINES = rng.choice([600, 1000])
    data = gen.build()
    names = sorted(data)
    keep = sorted(rng.sample(names, rng.randint(2, len(names))))
    files = []
    for n in keep:
        rows = list(data[n])
        rng.shuffle(rows)
        cols = gen.COLUMNS[n] if hasattr(gen, "COLUMNS") else list(rows[0])
        _write(tmp_path / f"{n}.csv", rows, cols)
        files.append(tmp_path / f"{n}.csv")
    check_draft(files, tmp_path)
