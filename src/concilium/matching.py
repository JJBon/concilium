"""The probabilistic tier's input: match evidence from a matcher, not scores the engine computes.

The engine does not score pairs itself. A **matcher** gives it pairs of records with the
probability that they are the same entity, and the engine does everything after that: the two
thresholds, the key, look-alike and bridge guards, cannot-links, stable ids, survivorship,
views, lineage and the steward queue, with batch and incremental runs giving the same answer.

Two kinds of matcher, set in ``[probabilistic]``:

- **Splink**, run by the engine through a thin adapter (``concilium.splink_adapter``, the optional
  extra ``concilium[splink]``): ``model = "<file>"`` with its ``model_sha256``. The file is Splink's
  own settings JSON (``linker.misc.save_model_to_json``) with one more section, ``concilium``: how
  each field the model reads was normalised at training, whether the training data held hard
  negatives, an optional labelled validation and an optional term-frequency table. The adapter
  calls Splink's ``predict()`` for a batch and ``predict_between`` + ``predict_within`` for
  added records; it never computes a score itself.
- **Any other matcher**, whose pairs the caller passes in: ``matcher = "<name>"`` and
  ``matcher_version = "<version>"`` (and ``model_sha256``, the hash of its model or settings,
  where it has one). ``Engine.load_batch(records, pairs=...)`` and ``Engine.add_records(records,
  pairs=...)`` read a **pairs table**, for example the output of Splink's ``predict()``:

  ============== ======================================================================
  column          meaning
  ============== ======================================================================
  record_id_l     a record id (required)
  record_id_r     the other record id (required); the order does not matter
  match_probability  the probability that they are the same entity, in [0, 1] (required)
  explanation     optional text a person is shown with the question
  bf_<name>       optional: the Bayes factor of comparison <name>; turned into an explanation
                  when there is no ``explanation`` column
  ============== ======================================================================

  Splink's other output columns (``match_weight``, ``match_key``, ``gamma_*``, ``tf_*``,
  ``*_l``, ``*_r``, ...) are ignored; any other column is refused, so a misspelt name is not
  silently dropped. The loader checks every row (see ``check_pairs``).

The evidence is kept per entity type (``<type>__evidence``), for pairs at or above ``ask_at``
(below it nothing happens), with the matcher's name and version and the model hash; each
merge's lineage records them with the probability and the threshold.

The evidence is kept only at or above ``ask_at`` by default; ``keep_below_ask = true`` keeps
every pair the matcher gives (for explanations: why two records were not even asked about).
The pairs below ``ask_at`` are never read by matching, clustering or the queue.

**Thresholds.** ``ask_at`` 0.5; ``merge_at`` 0.99 for every matcher, unless it has a
**labelled validation** at a lower one: a Splink model file records it
(``concilium splink-train --validate``); another matcher's is a **validation record**, a
sidecar file pinned by hash (``validation`` and ``validation_sha256`` in ``[probabilistic]``),
which ``concilium validate-matcher`` computes from the matcher's pairs on a held-out labelled
set and that set's true clusters. An explicit ``merge_at`` below the validated one (or 0.99) is
allowed with a warning (``UnvalidatedThreshold``).

**The model's identity includes the normalisers** (Splink models): the file records, for every
field the model reads, the normaliser steps it was trained with and a SHA-256 over them and
their vocabulary files. The engine refuses a model with a field normalised differently.

**Term frequencies come from a fixed table** (Splink models): Splink would count them over the
table it predicts on, so a pair's score would depend on everything else loaded. The adapter
registers the table written at training (pinned by SHA-256) as Splink's frequency lookup, so a
pair's score depends only on the two records and that file, and batch and incremental runs
agree.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .config import EntityType


class ModelError(ValueError):
    """A model file, frequency table or pairs table the engine refuses."""


META = "concilium"  # the engine's own section of a model file
OLD_META = "medmdm"  # the section's name before the rename to Concilium (2026-12-29)
FORMAT = "concilium-splink/1"  # Splink's settings JSON plus the engine's section
SPLINK = "splink"  # the matcher name of a Splink model run by the adapter
TF_FORMAT = "concilium-term-frequencies/1"
VALIDATION_FORMAT = "concilium-matcher-validation/1"  # another matcher's validation record
ASK_AT = 0.5
MERGE_AT = 0.99  # every matcher's default, unless a model file records a labelled validation lower
VALIDATION_MAX_OVERLAP = 0.1  # a validation set mostly made of training records is refused

PAIR_COLUMNS = ("record_id_l", "record_id_r", "match_probability")
# Splink's predict() output columns the loader ignores (the records' values are the engine's)
_IGNORED = re.compile(r"^(match_weight|match_key|gamma_.*|tf_.*|bf_tf_adj_.*|mw_.*|.*_l|.*_r)$")
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class BlockingTooLarge(ValueError):
    """A Splink model's blocking would put more records in one block than ``[blocking]
    max_block_size``, or make more comparisons than ``[blocking] max_comparisons``: refused
    before Splink predicts anything."""


class UnvalidatedThreshold(UserWarning):
    """An explicit ``merge_at`` below the threshold the model file records a labelled validation
    at (0.99 when it records none): allowed, but merges below it were never checked on held-out
    labelled data."""


@dataclass(frozen=True)
class Validation:
    """A labelled validation recorded in a model file: the model's precision and recall at
    ``merge_at`` on a held-out labelled set (named, and pinned by its SHA-256), over the pairs
    its blocking rules produce; recall is over every true pair of the set."""

    set_name: str
    set_sha256: str
    labels: str
    merge_at: float
    precision: float
    recall: float
    true_pairs: int
    merged_pairs: int
    overlap: int  # records of the set equal, in every field the model reads, to a training record
    # another matcher's validation record (a sidecar file) only: the pairs file scored, and the
    # records the matcher was trained on (whose overlap with the set was checked)
    pairs_sha256: str | None = None
    training_sha256: str | None = None


@dataclass(frozen=True)
class Model:
    """A Splink model file, pinned by SHA-256: Splink's settings and the engine's section."""

    path: str
    sha256: str
    settings: dict = field(compare=False, repr=False)  # Splink's settings, without META
    columns: tuple[str, ...] = ()  # the record fields the model reads
    comparisons: tuple[str, ...] = ()  # Splink's output column name of each comparison
    tf_columns: tuple[str, ...] = ()  # fields with term-frequency adjusted levels
    hard_negatives: bool = False  # trained on data with hard negatives (the file says so)
    # field -> (SHA-256 of its normaliser at training, the steps), from the file
    normalisers: tuple[tuple[str, str, tuple[str, ...]], ...] = ()
    validation: Validation | None = None  # a labelled validation, if the file records one
    # the frequency table written with the model: (file name next to it, SHA-256), if any
    tf_table: tuple[str, str] | None = None

    @property
    def default_merge_at(self) -> float:
        """0.99, or the lower threshold the file records a labelled validation at."""
        if self.validation and self.validation.merge_at < MERGE_AT:
            return self.validation.merge_at
        return MERGE_AT


@dataclass(frozen=True)
class TermFrequencies:
    """A fixed table of value frequencies per field, pinned by SHA-256."""

    path: str
    sha256: str
    # (field, SHA-256 of its normaliser, the steps, total non-null values, ((value, count), ...))
    fields: tuple[tuple[str, str, tuple[str, ...], int, tuple[tuple[str, int], ...]], ...]

    def of(self, column: str) -> list[tuple[str, float]]:
        """(value, frequency) of one field, as Splink's ``tf_<column>`` lookup."""
        for f, _, _, total, counts in self.fields:
            if f == column:
                return [(v, n / total) for v, n in counts]
        return []


def sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# ------------------------------------------------------------------------- the model file


def load(path: str | Path, expected_sha256: str | None) -> Model:
    """Read a Splink model file, after checking it is the file the definition pins."""
    p = Path(path)
    if not p.is_file():
        raise ModelError(f"no model file {str(p)!r}")
    actual = sha256(p)
    if not expected_sha256 or actual != expected_sha256:
        raise ModelError(
            f"model file {p.name} has SHA-256 {actual}; the definition must pin it "
            "(probabilistic.model_sha256), and a new model needs a reviewed change"
        )
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ModelError(f"{p.name}: not JSON ({e})") from None
    return parse(d, str(p), actual)


def parse(d: Any, path: str = "<model>", digest: str = "") -> Model:
    """Read Splink's settings and the engine's section of a model file."""
    name = Path(path).name
    if not isinstance(d, dict):
        raise ModelError(f"{name}: not a model file")
    if d.get("format") == "medmdm-model/2":
        raise ModelError(
            f"{name} is in the engine's old data format (medmdm-model/2), which the engine no "
            "longer scores: train the model again (concilium splink-train), which writes Splink's "
            "own settings"
        )
    if META not in d and isinstance(d.get(OLD_META), dict):
        raise ModelError(
            f"{name} was written before the engine was renamed from medmdm to Concilium (its "
            f"section is {OLD_META!r}): train the model again (concilium splink-train)"
        )
    meta = d.get(META)
    if not isinstance(meta, dict) or meta.get("format") != FORMAT:
        raise ModelError(
            f"{name}: not a model file ({FORMAT}): Splink's settings with a {META!r} section "
            "that records how each field was normalised at training (concilium splink-train "
            "writes one)"
        )
    settings = {k: v for k, v in d.items() if k != META}
    if settings.get("link_type", "dedupe_only") != "dedupe_only":
        raise ModelError(f"{name}: the engine runs dedupe_only models")
    if settings.get("unique_id_column_name", "unique_id") != "record_id":
        raise ModelError(f"{name}: the model's unique_id_column_name must be record_id")
    comps = settings.get("comparisons")
    if not isinstance(comps, list) or not comps:
        raise ModelError(f"{name}: no comparisons")
    if not settings.get("blocking_rules_to_generate_predictions"):
        raise ModelError(f"{name}: no blocking rules: every pair would be scored")
    names, tf_cols = [], []
    for c in comps:
        if not isinstance(c, dict) or not isinstance(c.get("comparison_levels"), list):
            raise ModelError(f"{name}: a comparison without levels")
        names.append(_ident_of(c.get("output_column_name"), "a comparison's output column"))
        for lv in c["comparison_levels"]:
            if not isinstance(lv, dict):
                raise ModelError(f"{name}: a malformed level")
            if lv.get("tf_adjustment_column"):
                tf_cols.append(_ident_of(lv["tf_adjustment_column"], "a term-frequency column"))
    out = _meta(meta)
    columns = tuple(f for f, _, _ in out["normalisers"])
    for c in columns:
        _ident_of(c, "a model field")
    missing = [c for c in tf_cols if c not in columns]
    if missing:
        raise ModelError(f"{name}: term-frequency columns {missing} are not fields the model reads")
    return Model(
        path,
        digest,
        settings,
        columns,
        tuple(names),
        tuple(dict.fromkeys(tf_cols)),
        **out,
    )


def _ident_of(x, what: str) -> str:
    if not isinstance(x, str) or not _IDENT.match(x):
        raise ModelError(f"{what} must be a simple name, not {x!r}")
    return x


def _meta(meta: dict) -> dict:
    norms = []
    raw = meta.get("normalisers")
    if not isinstance(raw, dict) or not raw:
        raise ModelError(
            "the model file does not record how its fields were normalised when it was trained: "
            "train it again with concilium splink-train"
        )
    for f, spec in sorted(raw.items()):
        if not isinstance(spec, dict) or not isinstance(spec.get("sha256"), str):
            raise ModelError(f"the model's normaliser record for {f!r} is malformed")
        norms.append((str(f), spec["sha256"], tuple(str(x) for x in spec.get("steps", []))))
    hn = meta.get("hard_negatives", False)
    if not isinstance(hn, bool):
        raise ModelError("the model's hard_negatives must be true or false")
    return {
        "hard_negatives": hn,
        "normalisers": tuple(norms),
        "validation": _validation(meta.get("validation")),
        "tf_table": _tf_record(meta.get("term_frequencies")),
    }


def _validation(v) -> Validation | None:
    if v is None:
        return None
    try:
        out = Validation(
            set_name=str(v["set"]),
            set_sha256=str(v["set_sha256"]),
            labels=str(v["labels"]),
            merge_at=float(v["merge_at"]),
            precision=float(v["precision"]),
            recall=float(v["recall"]),
            true_pairs=int(v["true_pairs"]),
            merged_pairs=int(v["merged_pairs"]),
            overlap=int(v.get("overlap", 0)),
        )
    except (KeyError, TypeError, ValueError):
        raise ModelError(
            "the model's validation record is malformed: it needs set, set_sha256, labels, "
            "merge_at, precision, recall, true_pairs and merged_pairs"
        ) from None
    if not re.fullmatch(r"[0-9a-f]{64}", out.set_sha256):
        raise ModelError("the model's validation set_sha256 must be a SHA-256")
    if not 0 < out.merge_at < 1 or not all(0 <= x <= 1 for x in (out.precision, out.recall)):
        raise ModelError(
            "the model's validation: merge_at in (0, 1), precision and recall in [0, 1]"
        )
    return out


def _tf_record(v) -> tuple[str, str] | None:
    if v is None:
        return None
    if not isinstance(v, dict) or not isinstance(v.get("file"), str):
        raise ModelError("the model's term_frequencies record needs file and sha256")
    name, digest = v["file"], str(v.get("sha256", ""))
    if Path(name).name != name or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ModelError("the model's term_frequencies record: a file name next to it, a SHA-256")
    return name, digest


def explanations(settings: dict) -> list[tuple[str, list[tuple[int, str]]]]:
    """For each comparison: its name and (Splink's comparison vector value, label) of each
    level, as Splink numbers them (a null level -1, the others counting down to 0)."""
    out = []
    for c in settings["comparisons"]:
        levels = c["comparison_levels"]
        n = sum(1 for lv in levels if not lv.get("is_null_level"))
        k, vals = n - 1, []
        for lv in levels:
            label = str(lv.get("label_for_charts") or lv.get("sql_condition", "?"))
            if lv.get("is_null_level"):
                vals.append((-1, label))
            else:
                vals.append((k, label))
                k -= 1
        out.append((c["output_column_name"], vals))
    return out


# ------------------------------------------------------------------- normaliser identity


def field_identity(et: EntityType, field: str) -> dict:
    """How the engine normalises a field for the model: the normaliser's steps (or the built-in
    text normal form with its word replacements) and a SHA-256 over them and the vocabulary
    files they read. Recorded in a model file at training, checked when it is loaded."""
    from .normalise import identity

    name = dict(et.model_normalise).get(field) or et.normaliser_of(field)
    if name is None:
        steps = ["builtin:text", *(f"replace:{a}={b}" for a, b in et.replacements)]
        digest = hashlib.sha256("\x1f".join(steps).encode()).hexdigest()
    else:
        steps = list(et.steps_of(name))
        digest = identity(tuple(steps), et.vocab_paths())
    return {"steps": steps, "sha256": digest}


def identities(et: EntityType, fields) -> dict:
    return {f: field_identity(et, f) for f in fields}


def _check_field(et: EntityType, field: str, sha: str, steps, what: str) -> None:
    got = field_identity(et, field)
    if got["sha256"] != sha:
        raise ModelError(
            f"field {field!r} was normalised with {list(steps)} when the {what} was made, but the "
            f"definition now normalises it with {got['steps']}: make the {what} again "
            "(concilium splink-train), or give the field its old normaliser"
        )


def check_identities(et: EntityType, model: Model, tf: TermFrequencies | None) -> None:
    """Refuse a model, or a frequency table, made with other normalisers than the definition's."""
    for f, sha, steps in model.normalisers:
        _check_field(et, f, sha, steps, "model")
    if tf:
        for f, sha, steps, _, _ in tf.fields:
            _check_field(et, f, sha, steps, "term-frequency table")


# ---------------------------------------------------------------------- term frequencies


def load_term_frequencies(path: str | Path, expected_sha256: str | None) -> TermFrequencies:
    p = Path(path)
    if not p.is_file():
        raise ModelError(f"no term-frequency file {str(p)!r}")
    actual = sha256(p)
    if not expected_sha256 or actual != expected_sha256:
        raise ModelError(
            f"term-frequency file {p.name} has SHA-256 {actual}; the definition must pin it "
            "(probabilistic.term_frequencies_sha256), and a new table needs a reviewed change"
        )
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        if d.get("format") != TF_FORMAT:
            raise ModelError(f"{p.name}: not a term-frequency file ({TF_FORMAT})")
        fields = []
        for f, spec in sorted(d["fields"].items()):
            counts = tuple(sorted((str(v), int(n)) for v, n in spec["counts"].items()))
            total = int(spec["total"])
            if total <= 0 or any(n <= 0 for _, n in counts) or sum(n for _, n in counts) != total:
                raise ModelError(f"{p.name}: the counts of {f!r} must be positive and sum to total")
            norm = spec["normaliser"]
            fields.append((str(f), str(norm["sha256"]), tuple(norm["steps"]), total, counts))
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        if isinstance(e, ModelError):
            raise
        raise ModelError(f"{p.name}: malformed term-frequency file ({e})") from None
    return TermFrequencies(str(p), actual, tuple(fields))


def count_values(engine, fields) -> dict:
    """Value counts of each field's model normal form over the engine's staged records."""
    et = engine.et
    out = {}
    for f in fields:
        col = et.model_column(f)
        rows = engine.db.query(
            f"SELECT {col} AS v, COUNT(*) AS n FROM {engine.t.records} WHERE {col} IS NOT NULL "
            "GROUP BY v ORDER BY v"
        )
        out[f] = {r["v"]: int(r["n"]) for r in rows}
    return out


def write_term_frequencies(et: EntityType, counts: dict, out: str | Path) -> str:
    """Write a frequency table (the counts per field's value, with the normaliser identity);
    returns its SHA-256, to pin."""
    d = {
        "format": TF_FORMAT,
        "fields": {
            f: {
                "normaliser": field_identity(et, f),
                "total": sum(c.values()),
                "counts": dict(sorted(c.items())),
            }
            for f, c in sorted(counts.items())
        },
    }
    Path(out).write_text(
        json.dumps(d, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )
    return sha256(out)


def training_columns(spec: dict) -> list[str]:
    """Every field a training spec reads: comparison columns and blocking columns."""
    cols = [c.get("column", "") for c in spec.get("comparisons", [])]
    cols += [
        x for k in ("blocking", "deterministic", "em_blocking") for r in spec.get(k, []) for x in r
    ]
    return list(dict.fromkeys(cols))


# ---------------------------------------------------------------------------- pairs tables


def pair_columns(columns: list[str]) -> tuple[list[str], str | None]:
    """The explanation columns a pairs table carries (``bf_<name>``), and its ``explanation``
    column if it has one; refuses a table without the required columns or with a column it
    does not know."""
    missing = [c for c in PAIR_COLUMNS if c not in columns]
    if missing:
        raise ModelError(
            f"the pairs table has no {missing} column(s); it needs {list(PAIR_COLUMNS)}"
        )
    bfs, expl, unknown = [], None, []
    for c in columns:
        if c in PAIR_COLUMNS:
            continue
        if c == "explanation":
            expl = c
        elif c.startswith("bf_") and not c.startswith("bf_tf_adj_"):
            bfs.append(c)
        elif not _IGNORED.match(c):
            unknown.append(c)
    if unknown:
        raise ModelError(
            f"the pairs table has columns {unknown} the engine does not know: it reads "
            f"{list(PAIR_COLUMNS)}, explanation and bf_<comparison>, and ignores Splink's other "
            "output columns"
        )
    return bfs, expl


def bf_text(name: str, bf) -> str:
    """One comparison of an explanation from a Bayes factor."""
    try:
        x = float(bf)
    except (TypeError, ValueError):
        return f"{name}: no Bayes factor"
    if math.isnan(x):
        return f"{name}: no Bayes factor"
    side = "for" if x > 1 else "against" if x < 1 else "neutral"
    return f"{name}: Bayes factor {x:.3g} ({side})"


# ------------------------------------------------- another matcher's validation record


def load_validation(
    path: str | Path,
    expected_sha256: str | None,
    *,
    matcher: str,
    matcher_version: str,
    model_sha256: str | None,
) -> Validation:
    """Read another matcher's validation record (a sidecar file, ``concilium validate-matcher``),
    after checking it is the file the definition pins and that it validates this matcher, at
    this version, with this model hash."""
    p = Path(path)
    if not p.is_file():
        raise ModelError(f"no validation record {str(p)!r}")
    actual = sha256(p)
    if not expected_sha256 or actual != expected_sha256:
        raise ModelError(
            f"validation record {p.name} has SHA-256 {actual}; the definition must pin it "
            "(probabilistic.validation_sha256), and a new record needs a reviewed change"
        )
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ModelError(f"{p.name}: not JSON ({e})") from None
    if not isinstance(d, dict) or d.get("format") != VALIDATION_FORMAT:
        raise ModelError(
            f"{p.name}: not a validation record ({VALIDATION_FORMAT}); concilium "
            "validate-matcher writes one"
        )
    want = {"matcher": matcher, "matcher_version": matcher_version, "model_sha256": model_sha256}
    got = {k: d.get(k) for k in want}
    if got != want:
        raise ModelError(
            f"{p.name} validates {got['matcher']} {got['matcher_version']} (model "
            f"{got['model_sha256']}), not the definition's {matcher} {matcher_version} (model "
            f"{model_sha256}): validate this matcher again (concilium validate-matcher)"
        )
    v = _validation(d)
    for k in ("pairs_sha256", "training_sha256"):
        if not re.fullmatch(r"[0-9a-f]{64}", str(d.get(k, ""))):
            raise ModelError(f"the validation record's {k} must be a SHA-256")
    if v.overlap < 0 or v.merged_pairs < 1 or v.true_pairs < 1:
        raise ModelError("the validation record's counts are malformed")
    from dataclasses import replace

    return replace(v, pairs_sha256=d["pairs_sha256"], training_sha256=d["training_sha256"])


def validate_matcher(
    definition: dict,
    records: str | Path,
    pairs: str | Path,
    *,
    labels: str,
    training: str | Path,
    out: str | Path,
    merge_at: float = MERGE_AT,
    set_name: str | None = None,
    base_dir=None,
) -> dict:
    """Compute another matcher's validation record and write it to ``out``: its precision and
    recall at ``merge_at`` on a **held-out labelled set** (``records``, with each record's true
    entity in the column ``labels``), from the pairs it gave on that set (``pairs``, a pairs
    table, see ``pair_columns``); recall is over every true pair of the set, so a pair the
    matcher never gave counts as missed. ``training`` is the records the matcher was trained or
    tuned on: a set that is the training file, or whose records mostly equal training records
    in every field the definition reads, is refused (more than ``VALIDATION_MAX_OVERLAP``).

    Returns the record and its SHA-256, to pin (``validation`` and ``validation_sha256``)."""
    import copy
    import warnings

    from .backend import DuckDBBackend, quote_ident
    from .config import EntityType, _ident
    from .engine import Engine

    d = copy.deepcopy(definition)
    pr = d.get("probabilistic")
    if not isinstance(pr, dict) or not pr.get("matcher"):
        raise ModelError(
            "validate-matcher is for a matcher whose pairs are passed in ([probabilistic] "
            "matcher); a Splink model is validated by concilium splink-train --validate"
        )
    for k in ("validation", "validation_sha256", "merge_at", "keep_below_ask"):
        pr.pop(k, None)
    labels = _ident(labels, "labels")
    try:
        merge_at = float(merge_at)
    except (TypeError, ValueError):
        raise ModelError("merge_at: a probability") from None
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        et = EntityType.from_dict(d, base_dir=base_dir)
        rules_only = copy.deepcopy(d)
        rules_only.pop("probabilistic")
        et_rules = EntityType.from_dict(rules_only, base_dir=base_dir)
    rule = et.probabilistic
    if not rule.ask_at <= merge_at < 1:
        raise ModelError(f"merge_at must be in [{rule.ask_at}, 1): the evidence starts at ask_at")
    for f in (records, pairs, training):
        if not Path(f).is_file():
            raise ModelError(f"no file {str(f)!r}")
    if sha256(records) == sha256(training):
        raise ModelError("the validation set is the training set: give held-out records")

    def staged(engine) -> list[tuple]:
        cols = ", ".join(f"CAST({quote_ident(c)} AS VARCHAR)" for c in et.compared_fields())
        return [
            tuple(r.values()) for r in engine.db.query(f"SELECT {cols} FROM {engine.t.records}")
        ]

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        trained = Engine(et_rules, DuckDBBackend(None))
        trained.load_batch(training)
        held = Engine(et, DuckDBBackend(None))
        held.load_batch(records, pairs=pairs)
    seen = set(staged(trained))
    mine = staged(held)
    overlap = sum(1 for r in mine if r in seen)
    if mine and overlap / len(mine) > VALIDATION_MAX_OVERLAP:
        raise ModelError(
            f"{overlap} of {len(mine)} validation records equal training records in every field "
            "the definition reads: validate on records not used for training"
        )
    src = held.db.source_relation(records, "tmp_labels")
    try:
        lab = {
            r["rid"]: r["lab"]
            for r in held.db.query(
                f"SELECT CAST(s.{et.record_id} AS VARCHAR) AS rid, "
                f"NULLIF(TRIM(CAST(s.{labels} AS VARCHAR)), '') AS lab FROM {src} s"
            )
        }
    except Exception:
        raise ModelError(f"the validation set has no column {labels!r}") from None
    merged_rows = held.db.query(
        f"SELECT a, b FROM {held.t.evidence} WHERE probability >= {merge_at!r}"
    )
    merged = len(merged_rows)
    right = sum(
        1 for r in merged_rows if lab.get(r["a"]) is not None and lab.get(r["a"]) == lab.get(r["b"])
    )
    sizes: dict[str, int] = {}
    for v in lab.values():
        if v is not None:
            sizes[v] = sizes.get(v, 0) + 1
    true_pairs = sum(n * (n - 1) // 2 for n in sizes.values())
    if not merged or not true_pairs:
        raise ModelError(
            f"the validation set has {true_pairs} true pairs and the matcher's pairs merge "
            f"{merged} at {merge_at}: nothing to measure"
        )
    record = {
        "format": VALIDATION_FORMAT,
        "matcher": rule.matcher,
        "matcher_version": rule.matcher_version,
        "model_sha256": rule.model_sha256,
        "set": set_name or Path(records).name,
        "set_sha256": sha256(records),
        "labels": labels,
        "pairs_sha256": sha256(pairs),
        "training_sha256": sha256(training),
        "merge_at": merge_at,
        "precision": float(f"{right / merged:.10g}"),
        "recall": float(f"{right / true_pairs:.10g}"),
        "true_pairs": int(true_pairs),
        "merged_pairs": merged,
        "overlap": overlap,
    }
    _validation(record)  # the engine can read what is written
    Path(out).write_text(
        json.dumps(record, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )
    return {"validation": record, "sha256": sha256(out)}
