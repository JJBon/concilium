"""Benchmark the engine on public datasets, with Splink as a reference point.

    python -I bench/datasets.py fetch all          # first, outside the repository
    python -I bench/public.py                      # writes bench/results/<date>-public-datasets.md
    python -I bench/public.py --only febrl --no-splink

The engine runs with the entity definitions in ``bench/entities/`` only: configuration a user
would write, with the rules the engine has today. Splink runs a standard model
(``splink_ref.py``) as a reference, not as a target. The data never enters the repository.
"""

from __future__ import annotations

import argparse
import platform
import sys
import time
import tomllib
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import datasets  # noqa: E402
import loaders  # noqa: E402
import scoring  # noqa: E402

from concilium import Engine, EntityType  # noqa: E402

ENTITIES = HERE / "entities"


def _prepared_dir(name: str) -> Path:
    return datasets.data_root() / name / "prepared"


def engine_clusters(engine: Engine) -> dict[str, str]:
    rows = engine.db.query(f"SELECT record_id, entity_id FROM {engine.t.entities}")
    return {r["record_id"]: r["entity_id"] for r in rows}


def run_engine_matching(et: EntityType, prep: loaders.Prepared) -> dict:
    t0 = time.perf_counter()
    engine = Engine(et)
    stats = engine.load_batch(prep.path)
    seconds = time.perf_counter() - t0
    pred = engine_clusters(engine)
    cands = [(c["a"], c["b"]) for c in engine.open_candidates()]
    return {
        "seconds": seconds,
        "stats": stats,
        "matching": scoring.matching(pred, prep.truth),
        "queue": scoring.queue(pred, prep.truth, cands),
    }


def run_incremental(et: EntityType, prep: loaders.Prepared, n: int) -> dict:
    """Batch-load all but the last ``n`` records, add those one at a time, compare with batch."""
    full = Engine(et)
    full.load_batch(prep.path)
    head = prep.path.with_name(prep.path.stem + f"-head{n}.csv")
    cols = list(prep.records[0])
    loaders.write_csv(head, prep.records[:-n], cols)
    inc = Engine(et)
    inc.load_batch(head)
    t0 = time.perf_counter()
    for rec in prep.records[-n:]:
        inc.add_record(rec)
    seconds = time.perf_counter() - t0
    return {
        "records": n,
        "base": len(prep.records) - n,
        "ms_per_record": 1000 * seconds / n,
        "equals_batch": inc.snapshot(canonical=True) == full.snapshot(canonical=True),
    }


def run_splink(model, prep: loaders.Prepared, link_sources=None) -> dict:
    import splink_ref

    res = splink_ref.run(model, prep.path, link_sources=link_sources)
    return {
        "seconds": res["seconds"],
        "settings": res["settings"],
        "matching": {th: scoring.matching(c, prep.truth) for th, c in res["clusters"].items()},
    }


FEBRL = (
    "febrl-key",
    "febrl-rules",
    "febrl-splink",  # EM (unsupervised), committed model trained on Febrl 2
    "febrl-splink@0.5",
    "febrl-splink-labels:febrl2",  # labels, trained at run time on Febrl 2
    "febrl-splink-labels:febrl2@0.5",
)
FAKE_HALF = (
    "fake_1000-splink-tf",  # EM on the records it scores (half B), as Splink's reference does
    "fake_1000-splink-tf@0.5",
    "fake_1000-splink-tf:fake_A",  # EM on half A only
    "fake_1000-splink-tf:fake_A@0.5",
    "fake_1000-splink-labels-tf:fake_A",  # labels, trained on half A
    "fake_1000-splink-labels-tf:fake_A@0.5",
)
MATCHING = {
    # dataset label: (download name, loader, entity definitions, Splink model, link sources)
    "Febrl 1": ("febrl", "1", FEBRL, "FEBRL", None),
    "Febrl 2": ("febrl", "2", FEBRL, "FEBRL", None),
    "Febrl 3": ("febrl", "3", FEBRL, "FEBRL", None),
    "Febrl 4 (link 4a to 4b)": ("febrl", "4", FEBRL, "FEBRL", ("a", "b")),
    "Splink fake_1000": (
        "fake_1000",
        None,
        (  # keyless.bridges "ask" (the default) and "merge", as separate rows (maintainer)
            "fake_1000-key",
            "fake_1000-key~merge",
            "fake_1000-rules",
            "fake_1000-rules~merge",
            "fake_1000-splink",
            "fake_1000-splink~merge",
            "fake_1000-splink-tf",
            "fake_1000-splink-tf~merge",
            "fake_1000-splink@0.5",
            "fake_1000-splink@0.5~merge",
            "fake_1000-splink-tf@0.5",
            "fake_1000-splink-tf@0.5~merge",
        ),
        "FAKE_1000",
        None,
    ),
    "Splink fake_1000, half B (held out)": ("fake_1000", "B", FAKE_HALF, "FAKE_1000", None),
}
INCREMENTAL = ("febrl-key", "febrl-splink")  # on Febrl 3
LABELS = "true_entity"  # the label column of a labelled training file
_TRAINED: dict = {}
TRAINING_SETS = {  # tag: (download name, loader, what it is)
    "febrl2": ("febrl", "2", "Febrl 2 with each record's true person"),
    "fake_A": ("fake_1000", "A", "fake_1000 half A with each record's true person"),
}


def labelled(prep: loaders.Prepared) -> Path:
    """The prepared records with their true entity, for training from labels."""
    cols = [*prep.records[0], LABELS]
    rows = [{**r, LABELS: prep.truth[r["record_id"]]} for r in prep.records]
    return loaders.write_csv(prep.path.with_name(prep.path.stem + "-labelled.csv"), rows, cols)


def entity_type(cfg: str, prep: loaders.Prepared) -> EntityType:
    """An entity definition from ``bench/entities/``. ``name@p`` sets both thresholds to ``p``
    (to compare with Splink at its own threshold; the engine warns that p is not validated).
    ``name:tag@p`` trains on the training set ``tag`` (``TRAINING_SETS``, written with a label
    column) instead of the dataset scored. A definition with a training spec and no model is
    trained here, into the local data cache, and pinned at run time: its files hold the
    dataset's values (a term-frequency table), so they stay out of git. A model's frequency
    table is recorded in the model file, so the engine uses it by default. ``name~merge`` sets
    ``keyless.bridges = "merge"`` (the default is "ask"), to report both settings."""
    import warnings

    from concilium.matching import UnvalidatedThreshold

    cfg, _, bridges = cfg.partition("~")
    name, _, at = cfg.partition("@")
    name, _, tag = name.partition(":")
    with open(ENTITIES / f"{name}.toml", "rb") as f:
        d = tomllib.load(f)
    spec = d.get("probabilistic")
    if spec and "model" not in spec and "training" in spec:
        source = labelled(prepare(*TRAINING_SETS[tag][:2])) if tag else prep.path
        out = (source if tag else prep.path).with_name(
            f"{name}{'-' + tag if tag else ''}-model.json"
        )
        key = (str(out), str(source))
        if key not in _TRAINED:  # one training per model and training set in a run
            from concilium.splink_adapter import train

            _TRAINED[key] = train(d, source, out, base_dir=ENTITIES)["sha256"]
        spec.update(model=str(out), model_sha256=_TRAINED[key])
    if at:
        spec["merge_at"] = spec["ask_at"] = float(at)
    if bridges:
        d.setdefault("keyless", {})["bridges"] = bridges
    with warnings.catch_warnings():  # an explicit 0.5 is below 0.99 on purpose
        warnings.simplefilter("ignore", UnvalidatedThreshold)
        return EntityType.from_dict(d, base_dir=ENTITIES)


def _half(cluster: str) -> str:
    import hashlib

    return "AB"[int(hashlib.sha256(cluster.encode()).hexdigest()[:8], 16) % 2]


def prepare(name: str, which: str | None) -> loaders.Prepared:
    raw = datasets.verify(datasets.DATASETS[name])
    if name == "febrl":
        return loaders.prepare_febrl(raw, which, _prepared_dir(name))
    if name == "fake_1000":
        full = loaders.prepare_fake_1000(raw, _prepared_dir(name))
        if which is None:
            return full
        # a half, by true person: no true pair is split between the halves
        rows = [r for r in full.records if _half(full.truth[r["record_id"]]) == which]
        truth = {r["record_id"]: full.truth[r["record_id"]] for r in rows}
        path = full.path.with_name(f"fake_1000-{which}.csv")
        return loaders.Prepared(loaders.write_csv(path, rows, list(full.records[0])), truth, rows)
    if name == "book":
        return loaders.prepare_book(raw, _prepared_dir(name))
    raise KeyError(name)


# ---------------------------------------------------------------------------------- fusion

BOOK_VARIANTS = (
    "book-raw",
    "book-normalised",
    "book-normalisers",
    "book-precedence",
    "book-sources",
    "book-ranked",
    "book-trust",
)


def book_entity_type(variant: str, prep: loaders.Prepared) -> EntityType:
    from concilium import trust

    with open(ENTITIES / f"{variant}.toml", "rb") as f:
        d = tomllib.load(f)
    if "precedence" in d.get("sources", {}):  # stores ranked by listings: needs no gold data
        n = Counter(r["source"] for r in prep.records)
        d["sources"]["precedence"] = [
            s for s, _ in sorted(n.items(), key=lambda kv: (-kv[1], kv[0]))
        ]
    if "ranking" in d.get("sources", {}):  # stores ranked by agreement: needs no gold data
        base = Engine(EntityType.from_dict(trust.without_ranking(d), base_dir=ENTITIES))
        base.load_batch(prep.path)
        path = prep.path.with_name(f"{variant}-ranking.json")
        d["sources"]["ranking"] = str(path)
        d["sources"]["ranking_sha256"] = trust.write(trust.estimate(base), path)
    return EntityType.from_dict(d, base_dir=ENTITIES)


def run_fusion(variant: str, prep: loaders.Prepared) -> dict:
    et = book_entity_type(variant, prep)
    attr = et.attribute_names[0]
    t0 = time.perf_counter()
    engine = Engine(et)
    stats = engine.load_batch(prep.path)
    seconds = time.perf_counter() - t0
    book_of_record = prep.truth  # record id -> ISBN-13
    books_of_entity = defaultdict(set)
    for rid, ent in engine_clusters(engine).items():
        books_of_entity[ent].add(book_of_record[rid])
    split = sum(1 for b in books_of_entity.values() if len(b) > 1)
    chosen: dict[str, str | None] = {}
    conflicts: dict[str, list[str]] = defaultdict(list)
    for row in engine.view("current"):
        if row["attribute"] != attr:
            continue
        for book in books_of_entity[row["entity_id"]]:
            chosen[book] = row["value"]
    for c in engine.open_conflicts():
        if c["view"] == "current" and c["attribute"] == attr:
            for book in books_of_entity[c["entity_id"]]:
                conflicts[book] += [x["value"] for x in engine.claims(c["conflict_id"])]
    for book in {b for bs in books_of_entity.values() for b in bs}:
        chosen.setdefault(book, None)  # no listing gave an author list
    out = {"seconds": seconds, "stats": stats, "entities_with_two_books": split}
    for std in ("gold", "silver"):
        truth = prep.extra[std]
        out[std] = scoring.fusion(chosen, conflicts, truth, loaders.normalise_authors)
        out[std + "_lenient"] = scoring.fusion(
            chosen, conflicts, truth, lambda v: loaders.normalise_authors(v, lenient=True)
        )
    return out


def run_vote(prep: loaders.Prepared) -> dict:
    claims = [(prep.truth[r["record_id"]], r["source"], r["authors"]) for r in prep.records]
    out = {}
    for lenient in (False, True):

        def norm(v, lenient=lenient):
            return loaders.normalise_authors(v, lenient=lenient)

        voted = scoring.majority_vote(claims, norm)
        chosen = {b: loaders.authors_text(v) for b, v in voted.items()}
        for b in set(prep.truth.values()):
            chosen.setdefault(b, None)
        for std in ("gold", "silver"):
            key = std + ("_lenient" if lenient else "")
            out[key] = scoring.fusion(chosen, {}, prep.extra[std], norm)
    return out


# ---------------------------------------------------------------------------------- report


def _f(x: float) -> str:
    return f"{x:.4f}"


def report(res: dict) -> str:
    L = [
        "# Benchmark: public datasets",
        "",
        f"Run on {res['date']}, Python {platform.python_version()}, {platform.system()} "
        f"{platform.machine()}, DuckDB backend, in memory; Splink {res.get('splink_version', '-')} "
        "on DuckDB as the reference. No model or cloud calls. Data downloaded by "
        "`bench/datasets.py` into a directory outside the repository and checked against pinned "
        "SHA-256 sums; nothing from the datasets is committed.",
        "",
        "The engine runs with configuration only (the entity definitions in `bench/entities/`): "
        "exact and normalised rules, the rule kinds it has today. Splink runs a standard, untuned "
        "model as a reference point, not as a target. Pairs are counted after clustering for "
        "both (two records form a predicted pair when they end in one entity).",
        "",
        *summary(res),
        "## Licences and credit",
        "",
        datasets.licence_table(),
        "",
        'Scores on datasets marked "no (local only)" are a local benchmark only: not for CI, '
        "not for redistribution, not for a public claim.",
        "",
    ]
    if res["matching"]:
        L += ["## Matching", "", *TRAINING_NOTES]
        for label, r in res["matching"].items():
            L += [f"### {label}", ""]
            m0 = next(iter(r["engine"].values()))["matching"]
            L += [
                f"{m0['records']} records, {m0['entities']} true entities, {m0['true_pairs']} true "
                "pairs.",
                "",
                "| Run | Precision | Recall | F1 | Predicted pairs | Clusters | Exact clusters "
                "| Over-merged clusters | Split entities | Batch time |",
                "|---|---|---|---|---|---|---|---|---|---|",
            ]
            for cfg, e in r["engine"].items():
                m = e["matching"]
                L.append(
                    f"| engine, `{cfg}` | {_f(m['precision'])} | {_f(m['recall'])} | {_f(m['f1'])} "
                    f"| {m['predicted_pairs']} | {m['clusters']} | {m['exact_clusters']} | "
                    f"{m['merged_clusters']} | {m['split_entities']} | {e['seconds']:.2f} s |"
                )
            if r.get("splink"):
                s = r["splink"]
                for th, m in s["matching"].items():
                    L.append(
                        f"| Splink, p >= {th} | {_f(m['precision'])} | {_f(m['recall'])} | "
                        f"{_f(m['f1'])} | {m['predicted_pairs']} | {m['clusters']} | "
                        f"{m['exact_clusters']} | {m['merged_clusters']} | {m['split_entities']} "
                        f"| {s['seconds']:.2f} s (train + predict) |"
                    )
            L += [
                "",
                "Steward queue (engine): possible duplicates the candidate rules left for a person.",
                "",
                "| Run | Queue items | True pairs among them | True pairs not merged | Of those, "
                "in the queue as an item | Recovered if a person accepts every correct item | "
                "Recall then | Open conflicts (all attributes) |",
                "|---|---|---|---|---|---|---|---|",
            ]
            for cfg, e in r["engine"].items():
                q = e["queue"]
                L.append(
                    f"| `{cfg}` | {q['items']} | {q['true_items']} | {q['missed_true_pairs']} | "
                    f"{q['missed_pairs_in_queue_as_items']} | "
                    f"{q['missed_pairs_recovered_if_accepted']} | {_f(q['recall_if_accepted'])} | "
                    f"{e['stats']['open_conflicts']} |"
                )
            L.append("")
        splink_text = {r["splink"]["settings"] for r in res["matching"].values() if r.get("splink")}
        if splink_text:
            L += ["### Splink settings", ""]
            L += [f"- {t}" for t in sorted(splink_text)]
            L += [
                "- Link type `dedupe_only`, except Febrl 4: `link_only` between 4a and 4b. "
                "Predictions kept at p >= 0.5, then connected components at 0.5 and at 0.95 "
                "(the threshold in Splink's own examples). All fields read as text.",
                "",
            ]
    if res.get("fusion"):
        b = res["fusion"]
        L += [
            "## Data fusion: Book (local only)",
            "",
            f"{b['listings']} listings from {b['stores']} bookstores on {b['books']} books; "
            "gold standard on 100 books (author lists from the covers), silver standard on "
            f"{b['silver_books']} books.",
            "",
            "Author lists are compared in the normal form of Dong, Berti-Equille and Srivastava "
            '(VLDB 2009, section 6.5): "preserves the order of the authors and the first name '
            'and last name (ignoring the middle name) of each author". Implemented in '
            "`bench/loaders.py` (`normalise_authors`): lower case, HTML entities decoded, "
            'accents dropped; role markers like "(Author)" or "(Edt)" split authors, other '
            "bracketed text is dropped; authors split on `;`, `/`, `and`, `&`, `with`; a part "
            'with commas is read as "Last, First" pairs unless every part has two or more words; '
            'each author is reduced to first and last name, letters only; "Not Available" '
            "counts as no list. Strict: the full first name must agree (so an initial is an "
            "error, as the paper counts incomplete names). Lenient: first initial and last name.",
            "",
            "| Run | Standard | Accuracy (strict) | Accuracy (lenient) | Books answered | "
            "Books with an open conflict | Truth among the conflict's values | Distinct values "
            "per conflict | Batch time |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for variant, r in b["engine"].items():
            for std in ("gold", "silver"):
                s, sl = r[std], r[std + "_lenient"]
                L.append(
                    f"| engine, `{variant}` | {std} | {_f(s['accuracy'])} | "
                    f"{_f(sl['accuracy'])} | {s['answered']} of {s['items']} | "
                    f"{s['items_with_conflict']} ({s['conflicts_per_item']:.2f} per book) | "
                    f"{s['truth_among_conflict_values']} ({s['truth_among_conflict_share']:.1%}) | "
                    f"{s['mean_distinct_values_per_conflict']:.1f} | {r['seconds']:.2f} s |"
                )
        for std in ("gold", "silver"):
            s, sl = b["vote"][std], b["vote"][std + "_lenient"]
            L.append(
                f"| reference: naive majority vote (not the engine) | {std} | "
                f"{_f(s['accuracy'])} | {_f(sl['accuracy'])} | {s['answered']} of {s['items']} | "
                "- | - | - | - |"
            )
        L += [
            "",
            "A book with an open conflict has no value in `current` (a person decides), so it "
            "counts as not answered and as wrong. Each book is at most one conflict per view "
            '(one attribute is fused), so "per book" is the share of books with a conflict. '
            "For comparison, the paper reports naive voting at 0.71 precision on the gold "
            "standard with its own cleaning.",
            "",
        ]
    if res.get("incremental"):
        L += ["## Incremental mode", ""]
        for i in res["incremental"]:
            L += [
                f"{i['label']}, `{i['config']}`: {i['base']} records loaded in batch, then the "
                f"last {i['records']} added one at a time: {i['ms_per_record']:.1f} ms per "
                "record; state afterwards equals the batch state: "
                f"{'yes' if i['equals_batch'] else 'NO'}.",
                "",
            ]
    if res.get("skipped"):
        L += ["## Not run", ""] + [f"- {s}" for s in res["skipped"]] + [""]
    L += GAPS + CAVEATS + FIXES
    return "\n".join(L) + "\n"


TRAINING_NOTES = [
    "Two kinds of model training, as separate rows. A run `name@0.5` sets both thresholds to "
    "0.5 (Splink's), otherwise they are the engine's defaults (`merge_at` 0.99, `ask_at` 0.5). "
    'A run `name~merge` sets `keyless.bridges = "merge"`; without it the default `"ask"` '
    "holds a record with no key that links to records of two keys, and asks about each link "
    "(fake_1000 is shown with both).",
    "",
    "The engine does not score pairs: Splink does, through the adapter (`concilium.splink_adapter`: "
    "`predict()` for a batch, `predict_between` and `predict_within` for added records), and "
    "the engine applies the thresholds, guards, cannot-links and survivorship to Splink's "
    "pairs.",
    "",
    "- **Unsupervised (expectation maximisation)**, comparable with Splink's reference: "
    "`febrl-splink` (the committed model, trained once on Febrl 2), `fake_1000-splink` (the "
    "committed model, trained on the whole fake_1000), `fake_1000-splink-tf` (trained at run "
    "time on the records it scores, as Splink's own example and its reference here do: EM uses "
    "no labels), `fake_1000-splink-tf:fake_A` (trained on half A, scored on half B).",
    "- **Labelled** (m from the true pairs; u from random pairs, the prior from deterministic "
    "rules, as for EM), always scored on records it was not trained on: "
    "`febrl-splink-labels:febrl2` is trained on Febrl 2 and scored on Febrl 1, 3 and 4 (on "
    "Febrl 2 itself it is in-sample, shown for completeness); "
    "`fake_1000-splink-labels-tf:fake_A` is trained on half A of fake_1000 and scored on half B "
    "(the halves split the true people by a hash of their cluster id, so no true pair crosses "
    "them; pairs across halves are not scored).",
    "- Term-frequency adjustments are on wherever a model has a frequency table (`-tf` "
    "definitions: first name's and e-mail's exact match, city); the Febrl models have none.",
    "",
]


def summary(res: dict) -> list[str]:
    L = [
        "## Summary",
        "",
        "| Dataset | Licence | Engine, best rule set: P / R / F1 | Splink p >= 0.5: P / R / F1 | "
        "Engine recall if a person accepts every correct queue item |",
        "|---|---|---|---|---|",
    ]
    for label, r in res["matching"].items():
        sp = r.get("splink", {}).get("matching", {}).get(0.5)
        sp_text = (
            f"{sp['precision']:.3f} / {sp['recall']:.3f} / {sp['f1']:.3f}" if sp else "not run"
        )
        lic = "clear for CI" if datasets.DATASETS[r["dataset"]].ci else "local only"
        # The default bridge setting ("ask") and "merge" are reported apart, never mixed into
        # one "best" (maintainer, 2026-12-29: defaults are not changed to win numbers).
        for setting, suffix in (("", ""), ("~merge", ', `keyless.bridges = "merge"`')):
            runs = {c: v for c, v in r["engine"].items() if c.endswith("~merge") == bool(setting)}
            if not runs:
                continue
            cfg, best = max(runs.items(), key=lambda kv: kv[1]["matching"]["f1"])
            m = best["matching"]
            L.append(
                f"| {label}{suffix} | {lic} | `{cfg}`: {m['precision']:.3f} / "
                f"{m['recall']:.3f} / {m['f1']:.3f} | {sp_text} | "
                f"{best['queue']['recall_if_accepted']:.3f} |"
            )
    if res.get("fusion"):
        b = res["fusion"]
        parts = ", ".join(f"`{v}` {r['gold']['accuracy']:.2f}" for v, r in b["engine"].items())
        L += [
            "",
            f"Book fusion (local only), accuracy of `current` against the gold standard (strict): "
            f"{parts}; naive majority vote, for reference, {b['vote']['gold']['accuracy']:.2f}.",
        ]
    L.append("")
    return L


GAPS = [
    "## Gaps found, most useful first",
    "",
    "1. **No approximate comparison.** Rules compare exact or normalised values, so one typo, "
    "a swapped day and month or an abbreviated street name keeps two records apart. This is "
    "the whole recall gap to Splink on Febrl and most of it on fake_1000. What it would take: "
    "the probabilistic tier already planned (Splink scores pairs, the engine records them as "
    "proposals or as candidate items, never as silent merges), and a `similar` rule kind for "
    "candidate rules (Jaro-Winkler or Levenshtein over a threshold; DuckDB and Spark both have "
    "the functions, SQLGlot maps the names), with blocking so it does not compare every pair.",
    "2. **No survivorship rule that settles a disagreement without dates or trust.** With no "
    "`observed_at`, no status and no source ranking, every disagreement is a conflict: nearly "
    "every book in the Book set is left to a person, and every typo inside a merged Febrl entity is a "
    "conflict on that attribute. What it would take: a `most_sources` rule (rank values by the "
    "number of distinct sources that give them; a window count in the same chain), and later a "
    "source-trust rule that estimates each source's accuracy from agreement (TruthFinder, "
    "ACCU), an iterative loop like the clustering one. Naive voting alone reaches the "
    "reference row in the Book table.",
    "3. **One text normaliser for every attribute.** Values are compared lower-cased with "
    'punctuation removed, so "Knuth, Donald E." and "Donald E. Knuth" disagree and a '
    "conflict opens; the same holds for dates written two ways and ISBN-10 against ISBN-13. "
    "What it would take: named normalisers per attribute in the entity definition (person "
    "name, name list, date, identifier with check digit), as SQL macros so they still "
    "transpile, used in matching, survivorship and conflict detection alike. The Book "
    "`book-normalised` variant shows the effect when the pipeline does it before the engine.",
    "4. **The steward queue floods when nothing settles.** One conflict per attribute per "
    "entity per view, with no ranking, gives thousands of items on 5,000 Febrl records. What it "
    "would take: gaps 2 and 3 first; then one queue item per entity listing its open "
    "attributes, an attribute flag for values not worth a person's time, and an order by how "
    "many sources disagree.",
    "5. **A business key is required.** fake_1000 has none, so e-mail had to stand in, and "
    '`when_key_missing` then means "no e-mail". What it would take: allow entity types with '
    "no key, where every match rule applies to every pair.",
    "6. **No one-to-one constraint for linking two sources.** Febrl 4 is a one-to-one link; "
    "the engine (and Splink's connected components) can join several records of one source. "
    "It did not cost precision here. What it would take: an optional constraint per source "
    "pair, applied after scoring (Splink has `cluster_using_single_best_links`).",
    "7. **Untested: product and bibliographic matching** (Abt-Buy, DBLP-ACM), where no field "
    "is a key and titles need token similarity (Jaccard or TF-IDF over words). Expect the rule "
    "engine to find few pairs there until gap 1 is closed.",
    "",
]

CAVEATS = [
    "## Caveats",
    "",
    "- **Small gold standards.** The Book gold standard has 100 books, so one book is one "
    "point of accuracy; the silver standard is partly produced by fusion methods that agreed, "
    "so it favours what those methods do.",
    '- **The classic benchmarks are easy.** Papadakis, Kirielle, Christen and Palpanas, "A '
    "critical re-evaluation of benchmark datasets for (deep) learning-based matching "
    'algorithms" (ICDE 2024, arXiv:2307.01231), find that most established matching '
    "benchmarks pose fairly easy classification tasks. Febrl is generated with independent, "
    "random corruptions, so a near-perfect score from a probabilistic model is expected and "
    "says little about real data.",
    "- **Synthetic people only.** Febrl and fake_1000 are generated; no real person's record "
    "is used, and no health data. Real registers have correlated errors, family members "
    "sharing addresses and names, and keys reused by mistake, none of which these sets test.",
    "- **The rule sets are a first try.** They were written once, before the run, the way a "
    "user would, and not tuned on the results. The Splink model is a standard one, also "
    "untuned; its fake_1000 blocking was widened because the example's blocking admits few "
    "true pairs (see the settings).",
    "- **Normalisation decides the Book scores.** The author-list normal form is an "
    "implementation of the paper's description, not the authors' code; different cleaning "
    "moves the numbers by several points (the paper reports naive voting at 0.71).",
    "- **Time** is wall-clock on one laptop, in memory, single run; Splink time includes training.",
    "",
]

FIXES = [
    "## Changes made for this benchmark",
    "",
    "- Engine changes since the first run (key guard, normalisers, votes, the probabilistic "
    "tier) are described in `bench/results/2026-12-29-steps-1-4.md`.",
    '- Loaders in `bench/loaders.py` for the CSV dialects: Febrl\'s ", "-separated files '
    "(the engine's CSV reader would keep the space in column names), Splink's CSV, and the "
    "Book set's tab-separated listings inside a zip; each writes the engine's layout "
    "(`record_id`, `source`, `observed_at`, fields) outside the repository.",
    "- The Book precedence variant's source ranking is computed from the data (listings per "
    "store) and injected into the definition at run time; the ranked and trust variants' "
    "ranking is estimated from agreement between stores (`concilium.trust`, no gold data), "
    "written next to the prepared data and pinned by its hash at run time.",
    "",
]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--only", choices=["febrl", "fake_1000", "book"], action="append")
    p.add_argument("--no-splink", action="store_true")
    p.add_argument("--incremental", type=int, default=100)
    p.add_argument("--out", type=Path)
    args = p.parse_args(argv)
    only = set(args.only or ["febrl", "fake_1000", "book"])
    res: dict = {"date": date.today().isoformat(), "matching": {}, "skipped": []}
    if not args.no_splink:
        import splink

        res["splink_version"] = splink.__version__
    for label, (name, which, configs, model, link) in MATCHING.items():
        if name not in only:
            continue
        prep = prepare(name, which)
        r = {"engine": {}, "dataset": name}
        for cfg in configs:
            r["engine"][cfg] = run_engine_matching(entity_type(cfg, prep), prep)
        if not args.no_splink:
            import splink_ref

            r["splink"] = run_splink(getattr(splink_ref, model), prep, link)
        res["matching"][label] = r
        print(f"{label}: done", file=sys.stderr)
        if label == "Febrl 3" and args.incremental:
            res["incremental"] = []
            for cfg in INCREMENTAL:
                inc = run_incremental(entity_type(cfg, prep), prep, args.incremental)
                res["incremental"].append({"label": label, "config": cfg, **inc})
    if "book" in only:
        prep = prepare("book", None)
        res["fusion"] = {
            "listings": len(prep.records),
            "stores": len({r["source"] for r in prep.records}),
            "books": len(set(prep.truth.values())),
            "silver_books": len(prep.extra["silver"]),
            "engine": {v: run_fusion(v, prep) for v in BOOK_VARIANTS},
            "vote": run_vote(prep),
        }
        print("Book: done", file=sys.stderr)
    for name in ("abt_buy", "dblp_acm"):
        d = datasets.DATASETS[name]
        res["skipped"].append(f"{d.title}: {d.status}.")
    text = report(res)
    out = args.out or HERE / "results" / f"{res['date']}-public-datasets.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text(text)
    print(text)
    print(f"written to {out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
