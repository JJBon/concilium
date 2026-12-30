"""Scores for the public benchmarks: pairwise and cluster matching, the steward queue, fusion.

Pure Python over plain dicts, so the same code scores the engine and the reference (Splink).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping


def _pairs(n: int) -> int:
    return n * (n - 1) // 2


def _f1(p: float, r: float) -> float:
    return 2 * p * r / (p + r) if p + r else 0.0


def matching(pred: Mapping[str, str], truth: Mapping[str, str]) -> dict:
    """Pairwise precision, recall and F1 of a clustering, and cluster-level counts.

    ``pred`` and ``truth`` map every record id to a cluster id. A pair is predicted when both
    records are in one predicted cluster, true when both belong to one true entity.
    """
    if set(pred) != set(truth):
        missing = set(truth) ^ set(pred)
        raise ValueError(f"prediction and truth cover different records ({len(missing)} differ)")
    by_pred = defaultdict(set)
    by_true = defaultdict(set)
    for r, c in pred.items():
        by_pred[c].add(r)
    for r, e in truth.items():
        by_true[e].add(r)
    both = Counter((pred[r], truth[r]) for r in truth)
    tp = sum(_pairs(n) for n in both.values())
    predicted = sum(_pairs(len(m)) for m in by_pred.values())
    actual = sum(_pairs(len(m)) for m in by_true.values())
    p = tp / predicted if predicted else 1.0
    rec = tp / actual if actual else 1.0
    true_sets = {frozenset(m) for m in by_true.values()}
    ents_in_pred = Counter(c for c, _ in both)  # number of true entities in each predicted cluster
    preds_of_ent = Counter(e for _, e in both)  # number of predicted clusters per true entity
    return {
        "records": len(truth),
        "true_pairs": actual,
        "predicted_pairs": predicted,
        "correct_pairs": tp,
        "precision": p,
        "recall": rec,
        "f1": _f1(p, rec),
        "clusters": len(by_pred),
        "entities": len(by_true),
        "exact_clusters": sum(1 for m in by_pred.values() if frozenset(m) in true_sets),
        "merged_clusters": sum(1 for n in ents_in_pred.values() if n > 1),
        "split_entities": sum(1 for n in preds_of_ent.values() if n > 1),
    }


class _UnionFind:
    def __init__(self, items: Iterable[str]):
        self.parent = {i: i for i in items}

    def find(self, x: str) -> str:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


def queue(
    pred: Mapping[str, str], truth: Mapping[str, str], candidates: Iterable[tuple[str, str]]
) -> dict:
    """What the steward queue's possible-duplicate items hold.

    ``candidates`` are the record pairs the engine left for a person. Reported: how many items
    there are and how many are true pairs; of the true pairs the rules did not merge, how many
    sit in the queue as an item, and how many would be recovered (through the clusters) if a
    person accepted every correct item and rejected every wrong one.
    """
    cands = [(a, b) for a, b in candidates]
    true_items = [(a, b) for a, b in cands if truth[a] == truth[b]]
    base = matching(pred, truth)
    missed = base["true_pairs"] - base["correct_pairs"]
    missed_in_queue = sum(1 for a, b in true_items if pred[a] != pred[b])
    uf = _UnionFind(pred)
    first_of: dict[str, str] = {}
    for r, c in pred.items():
        if c in first_of:
            uf.union(first_of[c], r)
        else:
            first_of[c] = r
    for a, b in true_items:
        uf.union(a, b)
    after = matching({r: uf.find(r) for r in pred}, truth)
    return {
        "items": len(cands),
        "true_items": len(true_items),
        "missed_true_pairs": missed,
        "missed_pairs_in_queue_as_items": missed_in_queue,
        "missed_pairs_recovered_if_accepted": after["correct_pairs"] - base["correct_pairs"],
        "recall_if_accepted": after["recall"],
        "precision_if_accepted": after["precision"],
    }


def fusion(
    chosen: Mapping[str, str | None],
    conflicts: Mapping[str, list[str]],
    truth: Mapping[str, str],
    normalise: Callable[[str | None], tuple[str, ...]],
) -> dict:
    """How the chosen value for each item compares with a gold (or silver) standard.

    ``chosen`` maps an item (a book) to the value the view shows (``None`` when a conflict is
    left open), ``conflicts`` maps an item to the values claimed in its open conflict, and
    ``truth`` maps an item to its right value. Values are compared after ``normalise``. Only
    items present in both the data and the truth are scored.
    """
    items = [i for i in truth if i in chosen]
    answered = [i for i in items if chosen[i] is not None]
    correct = [i for i in answered if normalise(chosen[i]) == normalise(truth[i])]
    with_conflict = [i for i in items if conflicts.get(i)]
    gold_in_conflict = [
        i for i in with_conflict if normalise(truth[i]) in {normalise(v) for v in conflicts[i]}
    ]
    distinct = [len({normalise(v) for v in conflicts[i]}) for i in with_conflict]
    n = len(items)
    return {
        "items": n,
        "answered": len(answered),
        "correct": len(correct),
        "accuracy": len(correct) / n if n else 0.0,
        "accuracy_of_answered": len(correct) / len(answered) if answered else 0.0,
        "items_with_conflict": len(with_conflict),
        "conflicts_per_item": len(with_conflict) / n if n else 0.0,
        "truth_among_conflict_values": len(gold_in_conflict),
        "truth_among_conflict_share": (
            len(gold_in_conflict) / len(with_conflict) if with_conflict else 0.0
        ),
        "mean_distinct_values_per_conflict": sum(distinct) / len(distinct) if distinct else 0.0,
    }


def majority_vote(
    claims: Iterable[tuple[str, str, str | None]],
    normalise: Callable[[str | None], tuple[str, ...]],
) -> dict[str, tuple[str, ...]]:
    """Naive voting, the NAIVE baseline of Dong et al. 2009: per item, the normalised value
    given by the most sources (each source counted once per item; ties broken by the value)."""
    votes: dict[str, Counter] = defaultdict(Counter)
    seen = set()
    for item, source, value in claims:
        v = normalise(value)
        if not v or (item, source, v) in seen:
            continue
        seen.add((item, source, v))
        votes[item][v] += 1
    return {i: sorted(c.items(), key=lambda kv: (-kv[1], kv[0]))[0][0] for i, c in votes.items()}
