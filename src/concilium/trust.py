"""Source rankings estimated from the data, without gold labels.

How far to trust each source is estimated from how often it agrees with the other sources:
for every entity and attribute where at least two *other* sources give a value, the other
sources' plurality value is computed (each source counts once per value, in normal form); if
it is unique, the source's claim either agrees with it or not. A source's trust is its share of
agreements with one success and one failure added (so a source seen rarely stays near 0.5).
Sources with equal trust share a rank.

This is the simplest member of the truth-discovery family (TruthFinder, ACCU) and is run once,
as a separate step: ``concilium rank-sources`` writes a JSON file that is reviewed and kept in git,
and the entity definition pins it by SHA-256. The engine only reads the file, so batch and
incremental runs see the same ranking, and a ranking changes only by a reviewed change.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING

from .backend import quote_ident

if TYPE_CHECKING:  # pragma: no cover
    from .engine import Engine

FORMAT = "concilium-source-ranking/1"


class RankingError(ValueError):
    """A ranking file is missing, malformed or not the one the definition pins."""


def estimate(engine: Engine, attributes: list[str] | None = None) -> dict:
    """A ranking of the sources of the records loaded in ``engine`` (see the module text)."""
    et = engine.et
    attrs = attributes or list(et.attribute_names)
    for a in attrs:
        if a not in et.attribute_names:
            raise ValueError(f"{a!r} is not an attribute of {et.name}")
    agree: Counter = Counter()
    total: Counter = Counter()
    sources = {
        r["source"] for r in engine.db.query(f"SELECT DISTINCT source FROM {engine.t.records}")
    }
    for a in attrs:
        col = et.norm_column(a)
        rows = engine.db.query(
            f"SELECT e.entity_id, r.source, r.{quote_ident(col)} AS v FROM {engine.t.records} r "
            f"JOIN {engine.t.entities} e "
            f"ON e.record_id = r.record_id WHERE r.{quote_ident(col)} IS NOT NULL"
        )
        claims: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        for r in rows:
            claims[r["entity_id"]][r["source"]].add(r["v"])
        for by_source in claims.values():
            if len(by_source) < 3:
                continue
            for s, mine in by_source.items():
                votes = Counter(v for t, vals in by_source.items() if t != s for v in vals)
                (top, n), *rest = votes.most_common(2) + [(None, 0)]
                if rest and rest[0][1] == n:
                    continue  # the other sources tie: no plurality to agree with
                total[s] += 1
                agree[s] += top in mine
    out = []
    for s in sorted(sources):
        trust = Fraction(agree[s] + 1, total[s] + 2)
        out.append({"source": s, "agreements": agree[s], "checked": total[s], "_t": trust})
    ranks = {t: i for i, t in enumerate(sorted({x["_t"] for x in out}, reverse=True), start=1)}
    for x in out:
        x["rank"] = ranks[x.pop("_t")]
        x["trust"] = round((x["agreements"] + 1) / (x["checked"] + 2), 6)
    out.sort(key=lambda x: (x["rank"], x["source"]))
    return {
        "format": FORMAT,
        "method": "leave-one-out agreement with the other sources' plurality, add-one smoothed",
        "entity": et.name,
        "attributes": attrs,
        "sources": out,
    }


def without_ranking(definition: dict) -> dict:
    """A copy of an entity definition that does not use a ranking (to compute the first one)."""
    import copy

    d = copy.deepcopy(definition)
    src = d.get("sources", {})
    for k in ("ranking", "ranking_sha256"):
        src.pop(k, None)
    if src.get("trust") == "ranking":
        src.pop("trust")
    for spec in d.get("attributes", {}).values():
        spec["survivorship"] = [r for r in spec.get("survivorship", []) if r != "ranked_sources"]
    return d


def write(ranking: dict, path: str | Path) -> str:
    """Write a ranking as canonical JSON; returns its SHA-256 (to pin in the definition)."""
    text = json.dumps(ranking, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
    Path(path).write_text(text, encoding="utf-8", newline="\n")
    return sha256(path)


def sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read(path: str | Path, expected_sha256: str | None) -> tuple[tuple[str, int, str], ...]:
    """(source, rank, trust) per source, after checking the file is the pinned one."""
    p = Path(path)
    if not p.is_file():
        raise RankingError(f"no ranking file {str(p)!r}")
    actual = sha256(p)
    if not expected_sha256 or actual != expected_sha256:
        raise RankingError(
            f"ranking file {p.name} has SHA-256 {actual}; the definition must pin it "
            "(sources.ranking_sha256) and a new ranking needs a reviewed change"
        )
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        if d.get("format") != FORMAT:
            raise RankingError(f"{p.name}: not a {FORMAT} file")
        rows = tuple(
            (str(x["source"]), int(x["rank"]), f"{float(x['trust']):.6f}") for x in d["sources"]
        )
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as e:
        raise RankingError(f"{p.name}: malformed ranking ({e})") from None
    return rows
