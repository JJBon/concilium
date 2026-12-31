"""The Splink adapter: runs a pinned Splink model and hands the engine its pairs.

Needs the optional extra (``pip install 'concilium[splink]'``). The engine imports this module only
for an entity type whose ``[probabilistic]`` names a Splink ``model``; rules-only matching and
matchers whose pairs the caller passes in (see ``concilium.matching``) never import Splink.

Scoring is Splink's own, nothing re-implemented: ``linker.inference.predict()`` over every record
for a batch, and for added records ``predict_between`` (the new records against those loaded)
plus ``predict_within`` (the new records among themselves), which is what Splink 5 offers in
place of ``find_matches_to_new_records``. The model's term-frequency table, written at training
and pinned by SHA-256, is registered as Splink's frequency lookup, so Splink never counts values
in the data it predicts on and a pair's probability does not depend on what else is loaded.

Splink runs on a connection of its own: in memory, with the engine's locked configuration (no
file, network or extension access from SQL: a model file holds SQL conditions, and they can read
nothing). The records it needs, the fields the model reads in their normal forms, are copied to
that connection, and kept there between calls (a mirror): before each incremental call the
adapter compares a fingerprint of the engine's records (count and an XOR of row hashes) with the
mirror's and copies them again if they differ (another engine wrote the database, or an
operation was rolled back).

Training (``train``, ``concilium splink-train``) and the optional labelled validation are here too.
"""

from __future__ import annotations

import copy
import json
import logging
from pathlib import Path
from typing import Any

try:
    import duckdb
    import pyarrow as pa
    import splink
    import splink.comparison_library as cl
    from splink import DuckDBAPI, Linker, SettingsCreator, block_on
except ImportError as e:  # pragma: no cover
    raise ImportError(
        "a Splink model needs the optional extra: pip install 'concilium[splink]'"
    ) from e

from .backend import SECURE, quote_literal
from .matching import FORMAT as MODEL_FORMAT
from .matching import (
    MERGE_AT,
    META,
    SPLINK,
    VALIDATION_MAX_OVERLAP,
    BlockingTooLarge,
    Model,
    ModelError,
    TermFrequencies,
    count_values,
    explanations,
    identities,
    load_term_frequencies,
    parse,
    sha256,
    training_columns,
    write_term_frequencies,
)

log = logging.getLogger("concilium")
VERSION = splink.__version__
_ALL_BLOCKS = 2**62  # n_largest_blocks returns this many blocks at most: all of them


def _quiet() -> None:
    logging.getLogger("splink").setLevel(logging.ERROR)


class Scorer:
    """One Splink model on a locked in-memory connection of its own."""

    def __init__(
        self, model: Model, tf: TermFrequencies | None, ask_at: float, keep_below_ask=False
    ):
        _quiet()
        self.con = duckdb.connect(":memory:", config=dict(SECURE))
        self.db = DuckDBAPI(self.con)
        settings = copy.deepcopy(model.settings)
        if tf is None:  # no frequency table: Splink must not count frequencies in the data
            for c in settings["comparisons"]:
                for lv in c["comparison_levels"]:
                    for k in ("tf_adjustment_column", "tf_adjustment_weight", "tf_minimum_u_value"):
                        lv.pop(k, None)
        settings["retain_matching_columns"] = True  # the comparison levels, for explanations
        settings["retain_intermediate_calculation_columns"] = False
        settings.pop("linker_uid", None)
        self.settings = settings
        self.columns = model.columns
        self.tf = tf
        self.tf_columns = model.tf_columns if tf else ()
        self.ask_at = 0.0 if keep_below_ask else float(ask_at)  # the pairs kept
        self._labels = explanations(settings)
        self._linker = None

    def _run(self, sql: str) -> list[tuple]:
        return self.con.execute(sql).fetchall()  # always fetched: DuckDB keeps one open result

    def put(self, name: str, rows: list[dict[str, Any]]) -> None:
        """Replace table ``name`` on Splink's connection with these records."""
        cols = ["record_id", *self.columns]
        data = pa.table({c: pa.array([r[c] for r in rows], type=pa.string()) for c in cols})
        self.con.register("mdm_arrow", data)
        try:
            self._run(f"CREATE OR REPLACE TABLE {name} AS SELECT * FROM mdm_arrow")
        finally:
            self.con.unregister("mdm_arrow")

    def append(self, name: str, rows: list[dict[str, Any]]) -> None:
        self.put("mdm_append", rows)
        self._run(f"INSERT INTO {name} SELECT * FROM mdm_append")
        self._run("DROP TABLE mdm_append")

    def _new_linker(self, table: str) -> Linker:
        linker = Linker(self.db.register(table), self.settings, log_level=logging.ERROR)
        for c in self.tf_columns:
            data = self.tf.of(c)
            lookup = pa.table(
                {
                    c: pa.array([v for v, _ in data], type=pa.string()),
                    f"tf_{c}": pa.array([f for _, f in data], type=pa.float64()),
                }
            )
            linker.table_management.register_term_frequency_lookup(self.db.register(lookup), c)
        return linker

    def _rows(self, frames, at_least: float | None = None) -> list[tuple[str, str, float, str]]:
        """(a, b, probability, explanation) at or above ask_at (or ``at_least``), a < b, from
        Splink's output."""
        at = self.ask_at if at_least is None else float(at_least)
        parts = []
        for f in frames:
            expl = []
            for name, levels in self._labels:
                cases = " ".join(f"WHEN {v} THEN {quote_literal(label)}" for v, label in levels)
                expl.append(
                    f"{quote_literal(name + ': ')} || CASE gamma_{name} {cases} ELSE '?' END"
                )
            parts.append(
                "SELECT LEAST(record_id_l, record_id_r) AS a, GREATEST(record_id_l, record_id_r) "
                f"AS b, match_probability AS p, CONCAT_WS('; ', {', '.join(expl)}) AS e FROM "
                f"{f.physical_name} WHERE match_probability >= {at!r}"
            )
        rows = self._run(
            f"SELECT DISTINCT a, b, p, e FROM ({' UNION ALL '.join(parts)}) u ORDER BY a, b"
        )
        for f in frames:
            f.drop_table_from_database_and_remove_from_cache()
        return [(a, b, float(p), e) for a, b, p, e in rows]

    def check_blocking(
        self, table: str, new: str | None = None, *, max_block_size: int, max_comparisons: int
    ) -> dict:
        """Count, before predicting, what the model's blocking rules would make Splink compare,
        with Splink's own block counts (``splink.blocking_analysis.n_largest_blocks``, which
        groups the records by each rule's join keys without making the pairs), and refuse
        (``BlockingTooLarge``) a block bigger than ``max_block_size`` or more comparisons in
        all than ``max_comparisons``.

        A batch (``new`` None) counts the blocks of ``table``: a block of n records makes
        n(n-1)/2 comparisons. Added records (``new``) count what ``predict_between`` and
        ``predict_within`` compare: per block, the records loaded (l) times the new ones (r),
        plus r(r-1)/2, and the block's size after the add is l + r. The total is an upper
        bound: Splink scores a pair that two rules find once and applies a rule's filter
        conditions after the join, so it compares no more than this. ``count_comparisons_from_
        blocking_rules`` would count exactly, but it builds the blocked pairs to count them,
        which costs as much as the prediction the check guards. Returns the counts."""
        from splink.blocking_analysis import n_largest_blocks

        def blocks(tables, link_type: str) -> list[tuple[int, int]]:
            frame = n_largest_blocks(
                tables, blocking_rule=rule, link_type=link_type, n_largest=_ALL_BLOCKS
            )
            try:
                return [(int(a), int(b)) for a, b in self._run(
                    f"SELECT count_l, count_r FROM {frame.physical_name}"
                )]  # fmt: skip
            finally:
                frame.drop_table_from_database_and_remove_from_cache()

        total, out = 0, []
        # one added record makes no pairs among the added ones: no need to count them
        several = new is not None and self._run(f"SELECT count(*) FROM {new}")[0][0] > 1
        loaded = self.db.register(table)
        added = self.db.register(new) if new is not None else None
        for rule in self.settings["blocking_rules_to_generate_predictions"]:
            text = rule.get("blocking_rule", "?") if isinstance(rule, dict) else str(rule)
            if new is None:
                found = [(n, n * (n - 1) // 2) for n, _ in blocks(loaded, "dedupe_only")]
            else:
                found = [
                    (old + now, old * now) for old, now in blocks([loaded, added], "link_only")
                ]
                if several:
                    found += [(n, n * (n - 1) // 2) for n, _ in blocks(added, "dedupe_only")]
            size = max((n for n, _ in found), default=0)
            pairs = sum(c for _, c in found)
            out.append({"blocking_rule": text, "largest_block": size, "comparisons": pairs})
            if size > max_block_size:
                raise BlockingTooLarge(
                    f"Splink's blocking rule {text} would put {size} records in one block, more "
                    f"than [blocking] max_block_size = {max_block_size} ({size * (size - 1) // 2:,} "
                    "comparisons in that block alone); nothing was scored or stored. Block on "
                    "more columns and train the model again, or raise max_block_size in the "
                    "definition where a block that big is meant (splink.blocking_analysis."
                    "n_largest_blocks shows the values behind the biggest blocks)"
                )
            total += pairs
        if total > max_comparisons:
            per_rule = ", ".join(f"{r['comparisons']:,}" for r in out)
            raise BlockingTooLarge(
                f"Splink's blocking rules would make up to {total:,} comparisons in this "
                f"operation, more than [blocking] max_comparisons = {max_comparisons:,}; nothing "
                "was scored or stored. Block on more columns and train the model again, add the "
                "records in smaller batches, or raise max_comparisons in the definition "
                f"(per rule: {per_rule})"
            )
        return {"rules": out, "comparisons": total}

    def predict_all(
        self, table: str, at_least: float | None = None
    ) -> list[tuple[str, str, float, str]]:
        """Splink's ``predict()`` over every record of ``table``."""
        linker = self._new_linker(table)
        out = self._rows([linker.inference.predict(threshold_match_probability=None)], at_least)
        linker.table_management.delete_tables_created_by_splink_from_db()
        return out

    def predict_new(self, existing: str, new: str) -> list[tuple[str, str, float, str]]:
        """Splink's ``predict_between(existing, new)`` and ``predict_within(new)``."""
        if self._linker is None:
            self._linker = self._new_linker(existing)
        inf = self._linker.inference
        frames = [inf.predict_within(self.db.register(new), warning_mode="never")]
        if self._run(f"SELECT COUNT(*) FROM {existing}")[0][0]:
            frames.append(
                inf.predict_between(
                    self.db.register(existing), self.db.register(new), warning_mode="never"
                )
            )
        return self._rows(frames)


class SplinkMatcher:
    """The engine's matcher for a Splink model: the pairs of a batch, or of added records."""

    name = SPLINK
    version = VERSION

    def __init__(self, et):
        pr = et.probabilistic
        self.et = et
        self.scorer = Scorer(pr.model, pr.term_frequencies, pr.ask_at, pr.keep_below_ask)
        self._fp: tuple[int, int] | None = None  # the engine records the mirror holds
        self.last_check: dict | None = None  # the block counts before the last prediction

    def _projection(self, table: str) -> str:
        cols = ", ".join(f"{self.et.model_column(c)} AS {c}" for c in self.scorer.columns)
        return f"SELECT record_id, {cols} FROM {table}"

    def _fingerprint(self, engine, table: str) -> tuple[int, int]:
        cols = ", ".join(self.et.model_column(c) for c in self.scorer.columns)
        r = engine.db.query(
            f"SELECT COUNT(*) AS n, COALESCE(BIT_XOR(hash(record_id, {cols})), 0) AS h FROM {table}"
        )[0]
        return int(r["n"]), int(r["h"])

    def _sync(self, engine) -> None:
        self.scorer.put("mdm_records", engine.db.query(self._projection(engine.t.records)))
        self._fp = self._fingerprint(engine, engine.t.records)

    def _check(self, new: str | None = None) -> dict:
        return self.scorer.check_blocking(
            "mdm_records",
            new,
            max_block_size=self.et.max_block_size,
            max_comparisons=self.et.max_comparisons,
        )

    def batch(self, engine) -> list[tuple[str, str, float, str]]:
        self._sync(engine)
        self.last_check = self._check()
        return self.scorer.predict_all("mdm_records")

    def add(self, engine, new: str) -> list[tuple[str, str, float, str]]:
        """Pairs of the records in ``new`` (not inserted yet) with each other and with every
        record loaded."""
        if self._fp != self._fingerprint(engine, engine.t.records):
            self._sync(engine)
        rows = engine.db.query(self._projection(new))
        self.scorer.put("mdm_new", rows)
        self.last_check = self._check("mdm_new")
        out = self.scorer.predict_new("mdm_records", "mdm_new")
        self.scorer.append("mdm_records", rows)
        n, h = self._fingerprint(engine, new)
        self._fp = (self._fp[0] + n, self._fp[1] ^ h)
        return out


# -------------------------------------------------------------------------------- training

COMPARISON_KINDS = (
    "ExactMatch",
    "LevenshteinAtThresholds",
    "DamerauLevenshteinAtThresholds",
    "JaroWinklerAtThresholds",
    "JaroAtThresholds",
    "NameComparison",
    "DateOfBirthComparison",
    "EmailComparison",
    "PostcodeComparison",
)


def _round(x: float) -> float:
    return float(f"{float(x):.10g}")


def without_model(definition: dict) -> dict:
    """A copy of an entity definition with no trained model (to train the first one): the
    training spec stays, so the fields it reads still get their normal forms."""
    d = copy.deepcopy(definition)
    for k in ("model", "model_sha256", "term_frequencies", "term_frequencies_sha256"):
        d.get("probabilistic", {}).pop(k, None)
    return d


def tf_path_for(out: str | Path) -> Path:
    """Where ``train`` writes a model's frequency table: next to it, ``<name>-tf.json``."""
    out = Path(out)
    return out.with_name(out.stem + "-tf.json")


def train(
    definition: dict,
    source,
    out: str | Path,
    *,
    base_dir=None,
    validation=None,
    validation_name: str | None = None,
) -> dict:
    """Fit a Splink model on the staged records of ``source`` and write it to ``out``: Splink's
    own settings JSON (``save_model_to_json``) with the engine's section.

    The training spec is ``[probabilistic.training]`` in the definition. Term-frequency
    adjustments (Splink puts them on some levels by default, e.g. a name's exact match; a
    comparison asks for them with ``term_frequency_adjustments = true``) are removed unless the
    spec says ``term_frequencies = true``: then they are kept, and the value frequencies of their
    fields over the training records are written to a table next to the model (``tf_path_for``),
    whose name and SHA-256 the model file records. ``labels`` names a column of the training file
    with each record's true entity: m is then estimated from the true pairs instead of by
    expectation maximisation (which takes look-alikes for matches); ``hard_negatives = true``
    records that the data holds look-alikes, and needs ``labels``.

    ``validation``, a labelled file **not used for training**, adds the optional validation step:
    the model's precision and recall at ``[probabilistic.training.validation] merge_at`` (default
    0.99) on that file, scored by Splink over the pairs its blocking produces (recall over every
    true pair), with the file's name and SHA-256, are written into the model file. Only such a
    record lets a model's default ``merge_at`` be below 0.99. Returns the SHA-256 to pin, the
    columns, the frequency table (if any), the validation (if any) and the defaulted levels.
    """
    from .backend import DuckDBBackend
    from .config import EntityType, _ident
    from .engine import Engine

    _quiet()
    spec = definition.get("probabilistic", {}).get("training")
    if not spec:
        raise ModelError("no [probabilistic.training] in the definition")
    vspec = spec.get("validation", {})
    if not isinstance(vspec, dict):
        raise ModelError("probabilistic.training.validation must be a table")
    if vspec and validation is None:
        raise ModelError(
            "probabilistic.training.validation is set: give the held-out labelled file "
            "(concilium splink-train --validate FILE)"
        )
    et = EntityType.from_dict(without_model(definition), base_dir=base_dir)
    comps = []
    for c in spec.get("comparisons", []):
        kind = c.get("kind")
        if kind not in COMPARISON_KINDS:
            raise ModelError(f"comparison kind {kind!r}: one of {COMPARISON_KINDS}")
        col = _ident(c.get("column", ""), "comparison column")
        skip = ("kind", "column", "args", "term_frequency_adjustments")
        kwargs = {k: v for k, v in c.items() if k not in skip}
        comp = getattr(cl, kind)(col, *c.get("args", []), **kwargs)
        if c.get("term_frequency_adjustments"):
            comp = comp.configure(term_frequency_adjustments=True)
        comps.append(comp)
    if not comps:
        raise ModelError("no comparisons to train")

    def rules(key):
        return [block_on(*[_ident(x, "blocking column") for x in r]) for r in spec.get(key, [])]

    hard = spec.get("hard_negatives", False)
    keep_tf = spec.get("term_frequencies", False)
    if not isinstance(hard, bool) or not isinstance(keep_tf, bool):
        raise ModelError("probabilistic.training: hard_negatives and term_frequencies are booleans")
    labels = spec.get("labels")
    if labels is not None:
        labels = _ident(labels, "probabilistic.training.labels")
    if hard and not labels:
        raise ModelError(
            "hard_negatives = true needs labels (a column with each record's true entity): "
            "expectation maximisation on unlabelled data takes look-alikes for matches and learns "
            "that a different name or key is common among true matches, so the hard negatives "
            "make the model worse, not safer"
        )
    v_labels = vspec.get("labels", labels)
    if validation is not None:
        if not v_labels:
            raise ModelError(
                "the validation needs labels: probabilistic.training.validation.labels"
            )
        v_labels = _ident(v_labels, "probabilistic.training.validation.labels")
        try:
            v_at = float(vspec.get("merge_at", MERGE_AT))
        except (TypeError, ValueError):
            raise ModelError("probabilistic.training.validation.merge_at: a probability") from None
        if not 0 < v_at < 1:
            raise ModelError("probabilistic.training.validation.merge_at must be in (0, 1)")
        if Path(source).is_file() and sha256(validation) == sha256(source):
            raise ModelError("the validation set is the training set: give held-out records")
    needed = training_columns(spec)
    backend = DuckDBBackend(None)
    engine = Engine(et, backend)
    engine.load_batch(source)
    proj = ", ".join(f"r.{et.model_column(f)} AS {f}" for f in needed)
    if labels:  # the true entity of each record, from the training file (not an engine field)
        src = backend.source_relation(source)
        backend.create_table(
            "splink_input",
            f"SELECT r.record_id, {proj}, CAST(s.{labels} AS VARCHAR) AS {labels} FROM "
            f"{engine.t.records} r JOIN {src} s ON CAST(s.{et.record_id} AS VARCHAR) = r.record_id",
        )
    else:
        backend.create_table(
            "splink_input", f"SELECT r.record_id, {proj} FROM {engine.t.records} r"
        )
    db = DuckDBAPI(backend.con)
    settings = SettingsCreator(
        link_type="dedupe_only",
        unique_id_column_name="record_id",
        comparisons=comps,
        blocking_rules_to_generate_predictions=rules("blocking"),
        retain_matching_columns=False,
    )
    linker = Linker(db.register("splink_input"), settings, log_level=logging.WARNING)
    linker.training.estimate_probability_two_random_records_match(
        rules("deterministic"), recall=float(spec.get("recall", 0.8))
    )
    linker.training.estimate_u_using_random_sampling(
        max_pairs=float(spec.get("max_pairs", 1e7)), seed=int(spec.get("seed", 1))
    )
    if labels:  # m from the true matching pairs: look-alikes cannot pass for matches
        linker.training.estimate_m_from_label_column(labels)
    else:
        for rule in rules("em_blocking"):
            linker.training.estimate_parameters_using_expectation_maximisation(rule)
    model = json.loads(json.dumps(linker.misc.save_model_to_json(None)))
    defaulted, tf_cols, removed = [], [], []
    effective = {  # the values Splink's prediction uses, defaults for untrained levels included
        (c.output_column_name, i): lv
        for c in linker._settings_obj.comparisons
        for i, lv in enumerate(c.comparison_levels)
    }
    for c in model["comparisons"]:
        for i, lv in enumerate(c["comparison_levels"]):
            if not lv.get("is_null_level"):
                used = effective[(c["output_column_name"], i)]
                for k in ("m_probability", "u_probability"):
                    if lv.get(k) is None or isinstance(lv.get(k), str):
                        defaulted.append(
                            f"{c['output_column_name']}: {lv['label_for_charts']} ({k[0]})"
                        )
                    lv[k] = getattr(used, k)
            if lv.get("tf_adjustment_column") and keep_tf:
                tf_cols.append(lv["tf_adjustment_column"])
            elif lv.pop("tf_adjustment_column", None):
                lv.pop("tf_adjustment_weight", None)
                lv.pop("tf_minimum_u_value", None)
                removed.append(f"{c['output_column_name']}: {lv['label_for_charts']}")
            for k in ("m_probability", "u_probability"):
                if lv.get(k) is not None:
                    lv[k] = _round(lv[k])
    model["probability_two_random_records_match"] = _round(
        model["probability_two_random_records_match"]
    )
    # random per run, and floating-point noise in the last digits of the estimates: both kept
    # out, so training twice on the same data writes the same file (and the same hash)
    model.pop("linker_uid", None)
    # the engine's own record: how each field was normalised, and whether the training data
    # held hard negatives (as the person training declares)
    meta = {
        "format": MODEL_FORMAT,
        "m_estimated_from": "labels" if labels else "expectation maximisation",
        "hard_negatives": hard,
        "normalisers": identities(et, needed),
    }
    done = {
        "columns": needed,
        "defaulted": defaulted,
        "hard_negatives": hard,
        "term_frequencies": None,
        "tf_removed": removed,
        "validation": None,
    }
    tf = None
    if tf_cols:  # first the table, so the model can record it (inside its own hash)
        tf_out = tf_path_for(out)
        counts = count_values(engine, list(dict.fromkeys(tf_cols)))
        digest = write_term_frequencies(et, counts, tf_out)
        done["term_frequencies"] = {"path": str(tf_out), "sha256": digest, "fields": list(counts)}
        meta["term_frequencies"] = {"file": tf_out.name, "sha256": digest}
        tf = load_term_frequencies(tf_out, digest)
    model[META] = meta
    if validation is not None:
        meta["validation"] = done["validation"] = _validate(
            definition,
            base_dir,
            parse(model),
            tf,
            engine,
            validation,
            validation_name or Path(validation).name,
            v_labels,
            v_at,
        )
    Path(out).write_text(
        json.dumps(model, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )
    parse(model)  # the engine can read what was written
    done["sha256"] = sha256(out)
    return done


def _validate(definition, base_dir, model, tf, trained, path, name, labels, merge_at) -> dict:
    """The model's precision and recall at ``merge_at`` on a held-out labelled file, scored by
    Splink's prediction over the pairs the model's blocking produces."""
    from .backend import DuckDBBackend
    from .config import EntityType
    from .engine import Engine

    et = EntityType.from_dict(without_model(definition), base_dir=base_dir)
    backend = DuckDBBackend(None)
    engine = Engine(et, backend)
    engine.load_batch(path)
    src = backend.source_relation(path)
    lab = {
        r["rid"]: r["lab"]
        for r in backend.query(
            f"SELECT CAST(s.{et.record_id} AS VARCHAR) AS rid, "
            f"NULLIF(TRIM(CAST(s.{labels} AS VARCHAR)), '') AS lab FROM {src} s"
        )
    }
    cols = [et.model_column(c) for c in model.columns]

    def rows(eng) -> list[tuple]:
        sel = ", ".join(f"CAST({c} AS VARCHAR) AS c{i}" for i, c in enumerate(cols))
        return [tuple(r.values()) for r in eng.db.query(f"SELECT {sel} FROM {eng.t.records}")]

    seen = set(rows(trained))
    mine = rows(engine)
    overlap = sum(1 for r in mine if r in seen)
    if mine and overlap / len(mine) > VALIDATION_MAX_OVERLAP:
        raise ModelError(
            f"{overlap} of {len(mine)} validation records equal training records in every field "
            "the model reads: validate on records not used for training"
        )
    scorer = Scorer(model, tf, merge_at)
    proj = ", ".join(f"{et.model_column(c)} AS {c}" for c in model.columns)
    scorer.put("mdm_records", engine.db.query(f"SELECT record_id, {proj} FROM {engine.t.records}"))
    pairs = scorer.predict_all("mdm_records")
    merged = len(pairs)
    right = sum(1 for a, b, _, _ in pairs if lab.get(a) is not None and lab.get(a) == lab.get(b))
    sizes: dict[str, int] = {}
    for v in lab.values():
        if v is not None:
            sizes[v] = sizes.get(v, 0) + 1
    true_pairs = sum(n * (n - 1) // 2 for n in sizes.values())
    if not merged or not true_pairs:
        raise ModelError(
            f"the validation set has {int(true_pairs)} true pairs and the model merges {merged} "
            f"at {merge_at}: nothing to measure"
        )
    return {
        "set": name,
        "set_sha256": sha256(path),
        "labels": labels,
        "merge_at": merge_at,
        "precision": _round(right / merged),
        "recall": _round(right / int(true_pairs)),
        "true_pairs": int(true_pairs),
        "merged_pairs": merged,
        "overlap": overlap,
    }
