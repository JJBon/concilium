"""Run the open benchmark on generated data and write a short markdown report.

    python bench/run.py                    # full run, writes bench/results/<date>.md
    python bench/run.py --check            # small run with thresholds, for CI (writes nothing)

Synthetic data only. The numbers measure the engine's rules on planted cases whose right answers
are known; they say nothing about any other product.
"""

from __future__ import annotations

import argparse
import platform
import sys
import tempfile
import time
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "src"))

from generate import generate  # noqa: E402

from concilium import Engine, EntityType  # noqa: E402

ENTITY_TYPE = HERE.parent / "examples" / "organisations" / "entity.toml"

# CI thresholds for --check: regressions below these fail the build.
CHECK = {
    "precision": 0.99,
    "recall": 0.90,
    "findable_recall": 1.0,
    "conflict_recall": 1.0,
    "spurious_conflicts": 0,
}


def pairs(n: int) -> int:
    return n * (n - 1) // 2


def matching_scores(engine: Engine, truth: dict[str, str], hard: set[str]) -> dict[str, float]:
    ent_of = {
        r["record_id"]: r["entity_id"]
        for r in engine.db.query(f"SELECT record_id, entity_id FROM {engine.t.entities}")
    }
    by_entity = Counter(ent_of.values())
    by_org = Counter(truth.values())
    both = Counter((ent_of[r], o) for r, o in truth.items())
    tp = sum(pairs(n) for n in both.values())
    predicted = sum(pairs(n) for n in by_entity.values())
    actual = sum(pairs(n) for n in by_org.values())
    # recall on the pairs the rules are meant to find: leave out the planted hard duplicates
    easy = {r: o for r, o in truth.items() if r not in hard}
    easy_both = Counter((ent_of[r], o) for r, o in easy.items())
    easy_tp = sum(pairs(n) for n in easy_both.values())
    easy_actual = sum(pairs(n) for n in Counter(easy.values()).values())
    return {
        "findable_recall": easy_tp / easy_actual if easy_actual else 1.0,
        "true_pairs": actual,
        "predicted_pairs": predicted,
        "true_positive_pairs": tp,
        "precision": tp / predicted if predicted else 1.0,
        "recall": tp / actual if actual else 1.0,
        "entities": len(by_entity),
        "organisations": len(by_org),
    }


def conflict_scores(engine: Engine, truth: dict[str, str], planted: set[str]) -> dict:
    members = defaultdict(list)
    for r in engine.db.query(f"SELECT record_id, entity_id FROM {engine.t.entities}"):
        members[r["entity_id"]].append(truth[r["record_id"]])
    org_of_entity = {e: Counter(orgs).most_common(1)[0][0] for e, orgs in members.items()}
    found = {
        org_of_entity[c["entity_id"]]
        for c in engine.open_conflicts()
        if c["view"] == "current" and c["attribute"] == "founded_year"
    }
    other = [
        c
        for c in engine.open_conflicts()
        if c["view"] == "current" and c["attribute"] != "founded_year"
    ]
    return {
        "planted": len(planted),
        "found_planted": len(found & planted),
        "spurious": len(found - planted) + len(other),
        "conflict_recall": len(found & planted) / len(planted) if planted else 1.0,
        "queue_conflicts_all_views": len(engine.open_conflicts()),
        "queue_candidates": len(engine.open_candidates()),
    }


def run(n_orgs: int, n_incremental: int, seed: int) -> dict:
    data = generate(n_orgs, seed)
    et = EntityType.from_toml(ENTITY_TYPE)
    with tempfile.TemporaryDirectory() as tmp:
        path = data.write(Path(tmp))

        t0 = time.perf_counter()
        batch = Engine(et)
        batch.load_batch(path)
        batch_s = time.perf_counter() - t0

        # incremental: batch-load all but the last records, then add those one at a time
        head = data.records[:-n_incremental]
        tail = data.records[-n_incremental:]
        head_path = Path(tmp) / "head"
        from generate import Dataset

        Dataset(head, {}, set()).write(head_path)
        inc = Engine(et)
        inc.load_batch(head_path / "records.csv")
        t0 = time.perf_counter()
        for rec in tail:
            inc.add_record(rec)
        inc_s = time.perf_counter() - t0
        same = inc.snapshot(canonical=True) == batch.snapshot(canonical=True)

    return {
        "n_orgs": n_orgs,
        "seed": seed,
        "notes": data.notes,
        "matching": matching_scores(batch, data.truth, data.hard),
        "conflicts": conflict_scores(batch, data.truth, data.planted_conflicts),
        "batch_seconds": batch_s,
        "batch_ms_per_record": 1000 * batch_s / len(data.records),
        "incremental_records": n_incremental,
        "incremental_ms_per_record": 1000 * inc_s / n_incremental,
        "incremental_equals_batch": same,
    }


def report(res: dict) -> str:
    m, c, n = res["matching"], res["conflicts"], res["notes"]
    lines = [
        f"# Benchmark: generated organisations, seed {res['seed']}",
        "",
        f"Run on {date.today().isoformat()}, Python {platform.python_version()}, "
        f"{platform.system()} {platform.machine()}, DuckDB backend, in memory. "
        "Synthetic data only (`bench/generate.py`).",
        "",
        "## Data",
        "",
        "| Planted case | Count |",
        "|---|---|",
        *[f"| {k.replace('_', ' ')} | {v} |" for k, v in n.items()],
        "",
        "## Matching (pairwise, against the known organisations)",
        "",
        "| Measure | Value |",
        "|---|---|",
        f"| precision | {m['precision']:.4f} |",
        f"| recall, all pairs | {m['recall']:.4f} |",
        f"| recall, pairs the rules are meant to find (no planted hard duplicate) | "
        f"{m['findable_recall']:.4f} |",
        f"| true pairs / predicted pairs / correct pairs | {m['true_pairs']} / "
        f"{m['predicted_pairs']} / {m['true_positive_pairs']} |",
        f"| entities found / organisations | {m['entities']} / {m['organisations']} |",
        "",
        "## Conflicts (founding year, view `current`)",
        "",
        "| Measure | Value |",
        "|---|---|",
        f"| planted | {c['planted']} |",
        f"| found of planted | {c['found_planted']} ({c['conflict_recall']:.1%}) |",
        f"| spurious (found, not planted) | {c['spurious']} |",
        f"| steward queue: conflicts in all views / possible duplicates | "
        f"{c['queue_conflicts_all_views']} / {c['queue_candidates']} |",
        "",
        "## Time",
        "",
        "| Mode | Time |",
        "|---|---|",
        f"| batch, whole table | {res['batch_seconds']:.2f} s ({res['batch_ms_per_record']:.3f} ms "
        "per record) |",
        f"| incremental, one record at a time ({res['incremental_records']} records) | "
        f"{res['incremental_ms_per_record']:.1f} ms per record |",
        f"| incremental state equals batch state | {'yes' if res['incremental_equals_batch'] else 'NO'} |",
        "",
        "## Reading it",
        "",
        "- Recall below 1 comes from the planted hard duplicates (a typo in the name of a record "
        "with no key): exact and normalised rules cannot find them. That is the job of a "
        "probabilistic tier (Splink) or an agent's proposal, both still to come.",
        "- Precision of 1 is expected here: no planted case tempts the rules into a wrong merge "
        "(for example two organisations with the same name and postcode, one without a key). "
        "The next version of the generator should plant such traps.",
        "- The possible-duplicate count is in record pairs, not entity pairs, so one same-name "
        "trap can add several items to the queue.",
        "- Incremental time is per record and includes every SQL round trip for that entity; "
        "batch time is amortised over the whole table. Incremental is for one record arriving, "
        "not for bulk loads.",
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--orgs", type=int, default=5000)
    p.add_argument("--incremental", type=int, default=200)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--check", action="store_true", help="small run with thresholds, for CI")
    args = p.parse_args()
    if args.check:
        res = run(400, 40, args.seed)
        print(report(res))
        failures = []
        if res["matching"]["precision"] < CHECK["precision"]:
            failures.append("precision")
        if res["matching"]["recall"] < CHECK["recall"]:
            failures.append("recall")
        if res["matching"]["findable_recall"] < CHECK["findable_recall"]:
            failures.append("recall on findable pairs")
        if res["conflicts"]["conflict_recall"] < CHECK["conflict_recall"]:
            failures.append("conflict recall")
        if res["conflicts"]["spurious"] > CHECK["spurious_conflicts"]:
            failures.append("spurious conflicts")
        if not res["incremental_equals_batch"]:
            failures.append("incremental differs from batch")
        if failures:
            print("FAILED: " + ", ".join(failures), file=sys.stderr)
            return 1
        return 0
    res = run(args.orgs, args.incremental, args.seed)
    text = report(res)
    out = HERE / "results" / f"{date.today().isoformat()}-orgs{args.orgs}-seed{args.seed}.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text(text)
    print(text)
    print(f"written to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
