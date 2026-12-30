"""The benchmark generator is deterministic and its answers are consistent."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))

from generate import generate  # noqa: E402


def test_deterministic():
    a, b = generate(60, seed=3), generate(60, seed=3)
    assert a.records == b.records and a.truth == b.truth
    assert a.planted_conflicts == b.planted_conflicts
    assert generate(60, seed=4).records != a.records


def test_truth_covers_every_record():
    d = generate(60, seed=3)
    assert {r["record_id"] for r in d.records} == set(d.truth)
    assert d.hard <= set(d.truth)
    assert d.planted_conflicts <= set(d.truth.values())


def test_small_run_meets_the_ci_thresholds():
    import run

    res = run.run(80, 10, 7)
    assert res["incremental_equals_batch"]
    assert res["matching"]["findable_recall"] == 1.0
    assert res["conflicts"]["conflict_recall"] == 1.0
    assert res["conflicts"]["spurious"] == 0
