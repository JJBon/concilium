"""Entity type definitions, declared in TOML and kept in git.

An entity type names the business key, the match rules, the compared attributes and the
survivorship rules for each attribute. Every name that ends up in SQL is checked to be a plain
identifier, so a definition cannot inject SQL.
"""

from __future__ import annotations

import re
import tomllib
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
RULE_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")

SURVIVORSHIP_RULES = (
    "correction_supersedes",
    "confirmed_beats_proposed",
    "source_precedence",
    "most_recent",
    "most_sources",
    "ranked_sources",
)
NORM_PREFIX = "norm__"  # staged columns holding normalised comparison keys
AGREEMENT = "agreement"  # pseudo-rule: every remaining candidate gives the same value
KEY_GUARD = "key-guard"  # raises a candidate where a shared key alone would have merged
KEYLESS_BRIDGE = "keyless-bridge"  # raises a candidate where a keyless record links two keys
LOOKALIKE = "lookalike-guard"  # raises a candidate where names disagree but contact details agree
DEFAULT_MAX_BLOCK_SIZE = 200  # [blocking] max_block_size: 19,900 comparisons per block at most
# [blocking] max_comparisons: the most pairs a Splink model's blocking may give Splink to score in
# one operation (an upper bound counted before predicting; see Scorer.check_blocking). Ten
# million: Febrl 4 (10,000 records) makes 0.39 million and its whole batch load takes 1.2 s on a
# laptop, so ten million is about half a minute of scoring; Splink's prediction keeps every
# compared pair until the engine has read those above ask_at, so memory grows with it as well
DEFAULT_MAX_COMPARISONS = 10_000_000
CANNOT_LINK = (
    "cannot-link"  # raises a candidate where a link would join records a person kept apart
)
CORRECTS = "corrects"  # links a correction record to the record it names (fields.corrects)
CORRECTION = "correction"  # raises a candidate where a correction's key differs from its target's
BUILT_IN_RULES = (KEY_GUARD, KEYLESS_BRIDGE, LOOKALIKE, CANNOT_LINK, CORRECTS, CORRECTION)
MATCH_KINDS = ("exact", "normalised")
GUARD_MEASURES = ("best", "words", "chars", "exact")
RESERVED = {
    "record_id",
    "source",
    "observed_at",
    "confirmed",
    "corrects",
    "key_raw",
    "key_norm",
    "entity_id",
}
# the golden satellites' own columns (valid_from, valid_to: processing time, when Concilium held
# the row; business_from, business_to: business time, when it was true at the sources), and the
# suffixes of an attribute's columns there
GOLDEN_COLUMNS = ("entity_id", "valid_from", "valid_to", "business_from", "business_to")
GOLDEN_SUFFIXES = ("__text", "__status", "__rule", "__decision_id", "__records")
RESERVED |= set(GOLDEN_COLUMNS)


class ConfigError(ValueError):
    """The entity type definition is not valid."""


def _replace_words(x: object) -> str:
    """A word replacement as the built-in normal form compares it: NFC, lower case."""
    return unicodedata.normalize("NFC", str(x)).lower()


def _is_words(x: str, *, allow_empty: bool) -> bool:
    if not x:
        return allow_empty
    words = x.split(" ")
    return all(
        w and all(c.isalnum() or unicodedata.category(c).startswith("M") for c in w) for w in words
    )


def _ident(name: str, what: str) -> str:
    if not isinstance(name, str) or not IDENT.match(name):
        raise ConfigError(f"{what} must be a plain identifier, got {name!r}")
    return name


@dataclass(frozen=True)
class MatchRule:
    name: str
    kind: str  # exact | normalised
    fields: tuple[str, ...]
    when_key_missing: bool = False  # only pairs where at least one record has no business key
    normalise: tuple[tuple[str, str], ...] = ()  # (field, normaliser) where not the field's own

    def normaliser_for(self, field: str) -> str | None:
        return dict(self.normalise).get(field)


@dataclass(frozen=True)
class KeyGuard:
    """Do not merge on a shared key alone when the other identifying fields strongly disagree.

    For a pair that a guarded rule would merge, each guard field present on both records is
    compared: the two normalised values agree when they are equal, or close under the field's
    measure: ``words`` (Jaccard over words at least ``agree_at``), ``chars`` (one minus the
    edit distance over the longer length at least ``chars_at``), ``exact``, or by default
    ``best``, either of words and chars, so that one typo in a one-word name is not a
    disagreement. The two thresholds differ because the scales do: half the words in common is
    a lot, half the letters in common is not. A field may be a group
    of fields (``["given_name", "surname"]``), compared as the words of all of them together,
    so that values entered in each other's field still agree. The guard acts when at least
    ``min_compared`` fields were compared and at most ``max_agreeing`` of them agree: the pair is
    then not merged by that rule, and goes to the steward queue as a candidate instead, with the
    disagreement as its question.

    By default (``models = true``) the guard also holds the probabilistic tier's merges: a pair
    sharing the key whose other fields strongly disagree is not merged by the model either,
    whatever its probability, and goes to the steward queue as a key-guard candidate. With
    ``models = false`` the model may merge such a pair (a guarded rule still raises its own
    question).
    """

    rules: tuple[str, ...]
    fields: tuple[tuple[str, ...], ...]  # each a field, or a group compared as one text
    agree_at: float = 0.5
    chars_at: float = 0.8
    min_compared: int = 2
    max_agreeing: int = 0
    measures: tuple[tuple[str, str], ...] = ()  # (field, measure) where not the default
    models: bool = True  # also hold the probabilistic tier's merges

    def measure(self, label: str) -> str:
        return dict(self.measures).get(label, "best")

    @property
    def labels(self) -> tuple[str, ...]:
        return tuple("+".join(g) for g in self.fields)

    @property
    def flat_fields(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(f for g in self.fields for f in g))


@dataclass(frozen=True)
class LookalikeGuard:
    """Do not merge two records whose names strongly disagree while their contact details agree:
    different things at one address behind one phone (a business centre, a parent and its
    subsidiary, a successor on the premises) look alike on everything but the name. A person is
    asked instead, with the evidence; neither a model nor a rule merges the pair.

    ``names`` are the fields that name the thing, each a field or a group compared as one text
    (as in ``[key_guard]``). Two names agree when equal after normalisation, or close under the
    field's measure, with the key guard's similarity: ``words`` (Jaccard over words at least
    ``agree_at``), ``chars`` (one minus edit distance over the longer length at least
    ``chars_at``), ``exact``, or by default ``best`` (either). ``contact`` are the shared contact
    details, each a field or alternatives written ``"street|postcode"`` (any one of them
    agreeing counts); every entry must agree, by default exactly in normal form. Each field is
    compared in its own normal form, or under the normaliser ``normalise`` names for it (as a
    rule may: for names, one that drops legal forms keeps "Birch Tools Ltd" and "Brich Tools"
    agreeing). The guard acts when at least one name field is on both records, none of them
    agrees, and every contact entry agrees.

    It holds the merges of the match rules in ``rules`` (by default every match rule that does
    not compare the business key: pairs that share a key are the key rules' and the key
    guard's) and, with ``models = true`` (the default), the probabilistic tier's merges of pairs
    that do not share the key. Held pairs go to the steward queue as ``lookalike-guard``
    candidates, in batch and incremental runs alike.
    """

    names: tuple[tuple[str, ...], ...]
    contact: tuple[tuple[str, ...], ...]  # each entry: alternatives, any of which may agree
    rules: tuple[str, ...]
    agree_at: float = 0.5
    chars_at: float = 0.8
    measures: tuple[tuple[str, str], ...] = ()  # (name label or contact field, measure)
    models: bool = True
    normalise: tuple[tuple[str, str], ...] = ()  # (field, normaliser) where not the field's own

    def measure(self, label: str, default: str = "best") -> str:
        return dict(self.measures).get(label, default)

    def normaliser_for(self, field: str) -> str | None:
        return dict(self.normalise).get(field)

    @property
    def name_labels(self) -> tuple[str, ...]:
        return tuple("+".join(g) for g in self.names)

    @property
    def contact_labels(self) -> tuple[str, ...]:
        return tuple("|".join(c) for c in self.contact)

    @property
    def flat_fields(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(f for g in self.names + self.contact for f in g))


@dataclass(frozen=True)
class ProbabilisticRule:
    """The probabilistic tier: pairs from a matcher (see concilium.matching), merged at or above
    ``merge_at``, asked about at or above ``ask_at``. Defaults: ``ask_at`` 0.5; ``merge_at``
    0.99, or the lower threshold a labelled validation was made at: one a Splink model file
    records, or another matcher's validation record (``validation``, a sidecar file pinned by
    ``validation_sha256``, written by ``concilium validate-matcher``). An explicit ``merge_at``
    below that is allowed with a warning (``UnvalidatedThreshold``).

    The matcher is a Splink model run by the adapter (``model``, pinned by ``model_sha256``),
    or another matcher whose pairs the caller passes in (``matcher`` and ``matcher_version``,
    and ``model_sha256`` where it has a model or settings file).

    Term-frequency adjustments (Splink models) are on when the model makes them and a frequency
    table exists for it: the one the definition pins (``term_frequencies = "<file>"`` with its
    SHA-256), or else the one the model file records next to it. They are off when there is
    none, or with ``term_frequencies = false``; ``term_frequencies = true`` refuses a model
    without a table.
    """

    name: str
    matcher: str  # "splink", or the name of the matcher whose pairs the caller passes in
    merge_at: float
    ask_at: float
    when_key_missing: bool = False
    model: object = None  # concilium.matching.Model: a Splink model the adapter runs
    term_frequencies: object = None  # concilium.matching.TermFrequencies, pinned
    merge_at_explicit: bool = False  # set in the definition rather than defaulted
    matcher_version: str | None = None  # another matcher's version (Splink's: at run time)
    model_sha256: str | None = None  # the model or settings file's hash, where there is one
    # keep every pair the matcher gives in the evidence (for explanations), not only those at
    # or above ask_at; the pairs below ask_at are never read by matching or the queue
    keep_below_ask: bool = False
    # another matcher's validation record (concilium.matching.Validation), from a sidecar file
    # pinned by hash; a Splink model's is in its file (model.validation)
    validation: object = None
    validation_file: str | None = None

    @property
    def external(self) -> bool:
        """The caller passes the pairs in (not a Splink model the engine runs)."""
        return self.model is None


DATATYPES = ("text", "integer", "decimal", "date", "timestamp", "boolean")
_DECIMAL = re.compile(r"^decimal\(\s*(\d+)\s*,\s*(\d+)\s*\)$")
# the typed columns of the view values (one per kind of datatype, so one table holds them all):
# a declared decimal(p, s) fits DECIMAL(38, 18) exactly, as s <= 18 and p - s <= 20 are required
DECIMAL_SCALE_MAX, DECIMAL_DIGITS_MAX = 18, 20


def parse_datatype(spec: object) -> str:
    """A declared datatype in its canonical text: ``text``, ``integer``, ``decimal(p,s)``,
    ``date``, ``timestamp`` or ``boolean``."""
    if not isinstance(spec, str):
        raise ConfigError(f"datatype: one of {DATATYPES} (decimal as decimal(p,s)), got {spec!r}")
    s = spec.strip().lower()
    m = _DECIMAL.match(s)
    if m:
        p, sc = int(m.group(1)), int(m.group(2))
        if not (
            1 <= p <= 38 and sc <= p and sc <= DECIMAL_SCALE_MAX and p - sc <= DECIMAL_DIGITS_MAX
        ):
            raise ConfigError(
                f"datatype {spec!r}: decimal(p,s) with 1 <= p <= 38, s <= p, at most "
                f"{DECIMAL_SCALE_MAX} digits after the point and {DECIMAL_DIGITS_MAX} before it"
            )
        return f"decimal({p},{sc})"
    if s in DATATYPES and s != "decimal":
        return s
    raise ConfigError(f"datatype: one of {DATATYPES} (decimal as decimal(p,s)), got {spec!r}")


def datatype_kind(datatype: str) -> str:
    """``decimal(8,2)`` -> ``decimal``; the others are their own kind."""
    return datatype.split("(", 1)[0]


@dataclass(frozen=True)
class Attribute:
    name: str
    survivorship: tuple[str, ...]
    # the value's type next to its text (the text is what is matched, chosen and shown)
    datatype: str = "text"


REFERENCE_BY = ("record_id", "key", "entity_id")
# by record id: the normal form both sides are compared in (``normalise``); as written otherwise
REFERENCE_NORMALISE = ("id",)


@dataclass(frozen=True)
class Reference:
    """A field whose value names a thing of another entity type in the same store (or of this
    one): by the referenced type's record id, by its business key (compared in normal form, so
    both types must normalise it the same way), or by a stable entity id it issued (an old id
    is followed through its aliases). The engine resolves it to the referenced type's stable
    entity id (``<type>__references``). By record id, ``normalise = "id"`` compares the two
    in the identifier normal form (``sql.ident_sql``): a record id written ``FV-00017`` is
    found from ``fv 00017``; two record ids of one normal form in two entities are ambiguous."""

    field: str
    type: str
    by: str = "record_id"
    normalise: str | None = None


@dataclass(frozen=True)
class View:
    name: str
    only_confirmed: bool = False


@dataclass(frozen=True)
class EntityType:
    name: str
    record_id: str
    source: str
    observed_at: str
    key_fields: tuple[str, ...]
    attributes: tuple[Attribute, ...]
    match_rules: tuple[MatchRule, ...]
    candidate_rules: tuple[MatchRule, ...] = ()
    status: str | None = None
    confirmed_values: tuple[str, ...] = ("confirmed",)
    corrects: str | None = None
    source_precedence: tuple[str, ...] = ()
    # most_sources: weight of each source's vote (decimal text); "ranking" uses the ranking's
    # trust; empty means one vote per source
    source_trust: tuple[tuple[str, str], ...] = ()
    trust_from_ranking: bool = False
    # ranked_sources: (source, rank, trust) from a ranking file pinned by its SHA-256
    source_ranking: tuple[tuple[str, int, str], ...] = ()
    ranking_file: str | None = None
    replacements: tuple[tuple[str, str], ...] = ()
    key_guard: KeyGuard | None = None
    lookalike_guard: LookalikeGuard | None = None
    # "ask": a record with no key that the rules for missing keys link to records of two or more
    # different keys merges with none of them; each link is a candidate for a person instead
    keyless_bridges: str = "ask"
    # a block (records with equal values on the columns a rule or the model's blocking compares)
    # bigger than this is not compared pairwise: it is reported, counted and warned about
    max_block_size: int = DEFAULT_MAX_BLOCK_SIZE
    # the most comparisons a Splink model's blocking may make in one operation (refused above)
    max_comparisons: int = DEFAULT_MAX_COMPARISONS
    probabilistic: ProbabilisticRule | None = None
    model_fields: tuple[str, ...] = ()  # fields the model (or its training spec) reads
    model_normalise: tuple[tuple[str, str], ...] = ()  # field -> normaliser, for the model only
    normalisers: tuple[tuple[str, tuple[str, ...]], ...] = ()  # name -> steps
    field_normalisers: tuple[tuple[str, str], ...] = ()  # field -> normaliser name
    vocab_files: tuple[tuple[str, str], ...] = ()  # extra vocabulary name -> file path
    views: tuple[View, ...] = (View("current"), View("confirmed_only", only_confirmed=True))
    references: tuple[Reference, ...] = ()
    # [intake] versions: a record with a stored record id and a later observed_at is a new
    # version of it (kept in <type>__record_versions; the latest is the record), not refused
    versions: bool = False
    extra: dict = field(default_factory=dict, compare=False)
    definition_path: str | None = field(default=None, compare=False)  # the TOML file, if any

    @property
    def attribute_names(self) -> tuple[str, ...]:
        return tuple(a.name for a in self.attributes)

    def datatype_of(self, attribute: str) -> str:
        for a in self.attributes:
            if a.name == attribute:
                return a.datatype
        raise ValueError(
            f"{self.name} has no attribute {attribute!r}; its attributes are "
            f"{', '.join(self.attribute_names)}"
        )

    @property
    def typed_attributes(self) -> tuple[Attribute, ...]:
        """The attributes with a datatype other than text."""
        return tuple(a for a in self.attributes if a.datatype != "text")

    def table(self, what: str) -> str:
        """The name of one of this entity type's persistent tables: prefixed by the type's
        name, so that several entity types share one database."""
        return f"{self.name}__{what}"

    def input_columns(self) -> list[str]:
        """Columns read from a source table, in a stable order, without duplicates."""
        cols = [self.record_id, self.source, self.observed_at]
        cols += [c for c in (self.status, self.corrects) if c]
        cols += list(self.key_fields)
        for rule in self.match_rules + self.candidate_rules:
            cols += list(rule.fields)
        cols += list(self.attribute_names)
        if self.key_guard:
            cols += list(self.key_guard.flat_fields)
        if self.lookalike_guard:
            cols += list(self.lookalike_guard.flat_fields)
        cols += list(self.model_fields)
        cols += [r.field for r in self.references]
        return list(dict.fromkeys(cols))

    def compared_fields(self) -> list[str]:
        """Input columns kept on each record besides the bookkeeping ones."""
        skip = {self.record_id, self.source, self.observed_at, self.status, self.corrects}
        return [c for c in self.input_columns() if c not in skip]

    def normaliser_of(self, field: str) -> str | None:
        """The declared normaliser of a field, or None for the built-in text normal form."""
        return dict(self.field_normalisers).get(field)

    def steps_of(self, normaliser: str) -> tuple[str, ...]:
        return dict(self.normalisers)[normaliser]

    def norm_column(self, field: str, normaliser: str | None = None) -> str:
        """The staged column holding a field's normal form (under a rule's own normaliser)."""
        if normaliser and normaliser != self.normaliser_of(field):
            return f"{NORM_PREFIX}{field}__{normaliser}"
        return f"{NORM_PREFIX}{field}"

    def norm_columns(self) -> list[tuple[str, str, str | None]]:
        """(column, field, normaliser) for every normal form staged with a record: the fields
        compared in normal form by a rule or the key guard, the key fields, and every attribute."""
        out: dict[str, tuple[str, str | None]] = {}
        fields = list(self.key_fields) + self.normalised_fields() + list(self.attribute_names)
        fields += [r.field for r in self.references if r.by == "key"]
        for f in fields:
            out.setdefault(self.norm_column(f), (f, self.normaliser_of(f)))
        for r in self.match_rules + self.candidate_rules:
            if r.kind == "normalised":
                for f, n in r.normalise:
                    out.setdefault(self.norm_column(f, n), (f, n))
        for f, n in self.model_normalise:
            out.setdefault(self.norm_column(f, n), (f, n))
        if self.lookalike_guard:
            for f, n in self.lookalike_guard.normalise:
                out.setdefault(self.norm_column(f, n), (f, n))
        return [(c, f, n) for c, (f, n) in out.items()]

    def model_column(self, field: str) -> str:
        """The staged column the probabilistic model reads for a field."""
        return self.norm_column(field, dict(self.model_normalise).get(field))

    def vocab_paths(self) -> dict[str, Path]:
        return {k: Path(v) for k, v in self.vocab_files}

    def normalised_fields(self) -> list[str]:
        """Fields compared in normalised form by some match or candidate rule."""
        out = [
            f
            for r in self.match_rules + self.candidate_rules
            if r.kind == "normalised"
            for f in r.fields
        ]
        if self.key_guard:
            out += list(self.key_guard.flat_fields)
        if self.lookalike_guard:
            out += list(self.lookalike_guard.flat_fields)
        out += list(self.model_fields)
        return list(dict.fromkeys(out))

    @classmethod
    def from_toml(cls, path: str | Path) -> EntityType:
        from dataclasses import replace

        with open(path, "rb") as f:
            et = cls.from_dict(tomllib.load(f), base_dir=Path(path).parent)
        return replace(et, definition_path=str(path))

    @classmethod
    def from_dict(cls, d: dict, base_dir: str | Path | None = None) -> EntityType:
        try:
            entity = d["entity"]
            fields_ = d["fields"]
        except KeyError as e:
            raise ConfigError(f"missing section {e}") from None

        def rules(items, what) -> tuple[MatchRule, ...]:
            out = []
            for r in items:
                name = r.get("name", "")
                if not RULE_NAME.match(name):
                    raise ConfigError(f"{what} needs a simple name, got {name!r}")
                if name in BUILT_IN_RULES or name == _prob_name(d):
                    raise ConfigError(f"{what} name {name!r} is reserved")
                kind = r.get("kind", "exact")
                if kind not in MATCH_KINDS:
                    raise ConfigError(f"{what} {name}: kind must be one of {MATCH_KINDS}")
                flds = tuple(_ident(x, f"{what} {name} field") for x in r.get("fields", []))
                if not flds:
                    raise ConfigError(f"{what} {name} has no fields")
                over = r.get("normalise", {})
                if not isinstance(over, dict) or (over and kind != "normalised"):
                    raise ConfigError(f"{what} {name}: normalise is a table, on normalised rules")
                for f in over:
                    if f not in flds:
                        raise ConfigError(f"{what} {name}: normalise names a field not in the rule")
                out.append(
                    MatchRule(
                        name,
                        kind,
                        flds,
                        bool(r.get("when_key_missing", False)),
                        tuple(sorted(over.items())),
                    )
                )
            return tuple(out)

        attributes = []
        for name, spec in d.get("attributes", {}).items():
            _ident(name, "attribute name")
            if name.lower() in RESERVED:  # DuckDB compares column names in any case
                raise ConfigError(
                    f"attribute name {name!r} is reserved (in any case): the engine's own "
                    f"columns are {', '.join(sorted(RESERVED))}"
                )
            if "__" in name:
                raise ConfigError(
                    f"attribute name {name!r}: no double underscore (the golden satellites name "
                    f"an attribute's columns <attribute>{', <attribute>'.join(GOLDEN_SUFFIXES)})"
                )
            unknown = sorted(set(spec) - {"survivorship", "datatype"})
            if unknown:
                raise ConfigError(f"attribute {name}: unknown settings {unknown}")
            surv = tuple(spec.get("survivorship", []))
            for rule in surv:
                if rule not in SURVIVORSHIP_RULES:
                    raise ConfigError(
                        f"attribute {name}: unknown survivorship rule {rule!r}; "
                        f"known: {SURVIVORSHIP_RULES}"
                    )
            attributes.append(Attribute(name, surv, parse_datatype(spec.get("datatype", "text"))))
        if not attributes:
            raise ConfigError("an entity type needs at least one attribute")

        views = tuple(
            View(_ident(v["name"], "view name"), bool(v.get("only_confirmed", False)))
            for v in d.get("views", [])
        ) or (View("current"), View("confirmed_only", only_confirmed=True))

        repl = tuple(
            (_replace_words(k), _replace_words(v))
            for k, v in d.get("normalise", {}).get("replace", {}).items()
        )
        for k, v in repl:
            if not _is_words(k, allow_empty=False) or not _is_words(v, allow_empty=True):
                raise ConfigError(
                    "normalise.replace keys and values are words (letters, marks and digits of "
                    "any script) separated by single spaces"
                )

        normalisers, field_norms, vocab_files = _normalisers(d, base_dir)
        match_rules = rules(d.get("match_rules", []), "match rule")
        key_fields = tuple(_ident(k, "key field") for k in d.get("key", {}).get("fields", []))
        key_guard = _key_guard(d.get("key_guard"), match_rules, key_fields)
        lookalike = _lookalike_guard(d.get("lookalike_guard"), match_rules, key_fields)

        et = cls(
            name=_entity_name(entity["name"]),
            record_id=_ident(fields_["record_id"], "fields.record_id"),
            source=_ident(fields_["source"], "fields.source"),
            observed_at=_ident(fields_["observed_at"], "fields.observed_at"),
            status=_ident(fields_["status"], "fields.status") if fields_.get("status") else None,
            corrects=(
                _ident(fields_["corrects"], "fields.corrects") if fields_.get("corrects") else None
            ),
            confirmed_values=tuple(d.get("status_values", {}).get("confirmed", ["confirmed"])),
            key_fields=key_fields,
            attributes=tuple(attributes),
            match_rules=match_rules,
            candidate_rules=rules(d.get("candidate_rules", []), "candidate rule"),
            source_precedence=tuple(d.get("sources", {}).get("precedence", [])),
            **_sources(d.get("sources", {}), base_dir),
            replacements=repl,
            key_guard=key_guard,
            lookalike_guard=lookalike,
            keyless_bridges=_keyless(d.get("keyless", {})),
            **_blocking(d.get("blocking", {})),
            **_probabilistic(d.get("probabilistic"), match_rules, base_dir),
            normalisers=normalisers,
            field_normalisers=field_norms,
            vocab_files=vocab_files,
            views=views,
            references=_references(d.get("references", {})),
            versions=_intake(d.get("intake", {})),
        )
        if any(c.startswith(NORM_PREFIX) for c in et.input_columns()):
            raise ConfigError(f"field names may not start with {NORM_PREFIX!r}")
        _no_bookkeeping_overlap(et)
        if not et.key_fields:
            raise ConfigError("an entity type needs a business key (key.fields)")
        if not et.match_rules:
            raise ConfigError("an entity type needs at least one match rule")
        # DuckDB's names ignore case: two names that differ only in case would share a table
        # (a view's golden satellite) or a column (an attribute's)
        for what, names in (
            ("view", [v.name for v in et.views]),
            ("attribute", et.attribute_names),
        ):
            seen: dict[str, str] = {}
            for n in names:
                if n.lower() in seen:
                    same = (
                        ""
                        if seen[n.lower()] == n
                        else f" ({seen[n.lower()]!r} and {n!r} differ only in case)"
                    )
                    raise ConfigError(f"{what} names must be unique, in any case{same}")
                seen[n.lower()] = n
        used = {r for a in et.attributes for r in a.survivorship}
        if "ranked_sources" in used and not et.source_ranking:
            raise ConfigError("ranked_sources needs sources.ranking (from concilium rank-sources)")
        known = dict(normalisers)
        for f, _ in field_norms:
            if f not in et.input_columns():
                raise ConfigError(f"normalise.fields: {f!r} is not a field the entity type reads")
        for r in et.match_rules + et.candidate_rules:
            for _, n in r.normalise:
                if n not in known:
                    raise ConfigError(f"rule {r.name}: unknown normaliser {n!r}")
        for _f, n in et.lookalike_guard.normalise if et.lookalike_guard else ():
            if n not in known:
                raise ConfigError(f"lookalike_guard.normalise: unknown normaliser {n!r}")
        for f, n in et.model_normalise:
            if n not in known:
                raise ConfigError(f"probabilistic: unknown normaliser {n!r}")
            if f not in et.model_fields:
                raise ConfigError(f"probabilistic.normalise: the model does not read {f!r}")
        if et.versions and et.probabilistic:
            raise ConfigError(
                "intake.versions with a probabilistic matcher is not supported yet: a new "
                "version would need the matcher's pairs of the record scored again"
            )
        if lookalike and not lookalike.rules and not (lookalike.models and et.probabilistic):
            raise ConfigError("lookalike_guard: no match rule to hold, and no model")
        if et.probabilistic:
            from .matching import ModelError, check_identities

            try:
                if et.probabilistic.model:
                    check_identities(et, et.probabilistic.model, et.probabilistic.term_frequencies)
            except ModelError as e:
                raise ConfigError(f"probabilistic: {e}") from None
        return et


def _entity_name(name) -> str:
    """An identifier with no double underscore (it separates the name from a table's own name)."""
    _ident(name, "entity name")
    if "__" in name or name.startswith("tmp_") or len(name) > 40:
        raise ConfigError(
            "entity name: no double underscore, not starting with tmp_, at most 40 characters"
        )
    return name


def _intake(spec) -> bool:
    if not isinstance(spec, dict) or set(spec) - {"versions"}:
        raise ConfigError("intake: a table with one setting, versions")
    v = spec.get("versions", False)
    if not isinstance(v, bool):
        raise ConfigError("intake.versions is true or false")
    return v


def _references(spec) -> tuple[Reference, ...]:
    """``[references.<field>]``: ``type`` (the referenced entity type), ``by`` (record_id,
    key or entity_id; record_id by default) and, by record id, ``normalise`` (``"id"``)."""
    if not isinstance(spec, dict):
        raise ConfigError("references: a table of field = {type, by}")
    out = []
    for f, r in sorted(spec.items()):
        _ident(f, "references field")
        if not isinstance(r, dict) or set(r) - {"type", "by", "normalise"} or "type" not in r:
            raise ConfigError(f"references.{f}: a table with type, by and normalise")
        try:
            target = _entity_name(r["type"])
        except ConfigError:
            raise ConfigError(f"references.{f}.type: the name of an entity type") from None
        by = r.get("by", "record_id")
        if by not in REFERENCE_BY:
            raise ConfigError(f"references.{f}.by: one of {REFERENCE_BY}")
        norm = r.get("normalise")
        if norm is not None and (by != "record_id" or norm not in REFERENCE_NORMALISE):
            raise ConfigError(
                f"references.{f}.normalise: {', '.join(REFERENCE_NORMALISE)}, for a reference by "
                "record_id (a reference by key is compared in the key's normal form)"
            )
        out.append(Reference(f, target, by, norm))
    return tuple(out)


def _key_guard(spec, match_rules, key_fields) -> KeyGuard | None:
    if spec is None:
        return None
    if not isinstance(spec, dict):
        raise ConfigError("key_guard must be a table")
    names = {r.name for r in match_rules}
    if "rules" in spec:
        guarded = tuple(spec["rules"])
    else:  # by default, the rules that compare the business key and nothing else
        guarded = tuple(r.name for r in match_rules if set(r.fields) == set(key_fields))
    for g in guarded:
        if g not in names:
            raise ConfigError(f"key_guard: {g!r} is not a match rule")
    if not guarded:
        raise ConfigError("key_guard: no match rule to guard")
    flds = tuple(
        tuple(_ident(x, "key_guard field") for x in ([f] if isinstance(f, str) else f))
        for f in spec.get("fields", [])
    )
    if not flds or not all(flds):
        raise ConfigError("key_guard needs fields to compare")
    labels = ["+".join(g) for g in flds]
    if {x for g in flds for x in g} & set(key_fields):
        raise ConfigError("key_guard fields are the other identifying fields, not the key")
    try:
        agree_at = float(spec.get("agree_at", 0.5))
        chars_at = float(spec.get("chars_at", 0.8))
        min_compared = int(spec.get("min_compared", 2))
        max_agreeing = int(spec.get("max_agreeing", 0))
    except (TypeError, ValueError):
        raise ConfigError("key_guard thresholds must be numbers") from None
    if not 0 < agree_at <= 1 or not 0 < chars_at <= 1:
        raise ConfigError("key_guard.agree_at and chars_at must be in (0, 1]")
    if not 1 <= min_compared <= len(flds):
        raise ConfigError("key_guard.min_compared must be between 1 and the number of fields")
    if not 0 <= max_agreeing < min_compared:
        raise ConfigError("key_guard.max_agreeing must be at least 0 and below min_compared")
    measures = spec.get("measure", {})
    if not isinstance(measures, dict):
        raise ConfigError("key_guard.measure is a table of field = measure")
    for f, m in measures.items():
        if f not in labels:
            raise ConfigError(f"key_guard.measure: {f!r} is not a key_guard field")
        if m not in GUARD_MEASURES:
            raise ConfigError(f"key_guard.measure {f}: one of {GUARD_MEASURES}")
    models = spec.get("models", True)
    if not isinstance(models, bool):
        raise ConfigError("key_guard.models is true or false")
    return KeyGuard(
        guarded,
        flds,
        agree_at,
        chars_at,
        min_compared,
        max_agreeing,
        tuple(sorted(measures.items())),
        models,
    )


def _lookalike_guard(spec, match_rules, key_fields) -> LookalikeGuard | None:
    if spec is None:
        return None
    if not isinstance(spec, dict):
        raise ConfigError("lookalike_guard must be a table")
    known = {"names", "contact", "rules", "agree_at", "chars_at", "measure", "models", "normalise"}
    if set(spec) - known:
        raise ConfigError(f"lookalike_guard: unknown settings {sorted(set(spec) - known)}")
    names = tuple(
        tuple(_ident(x, "lookalike_guard name field") for x in ([f] if isinstance(f, str) else f))
        for f in spec.get("names", [])
    )
    contact = []
    for c in spec.get("contact", []):
        if not isinstance(c, str):
            raise ConfigError('lookalike_guard.contact: fields, or alternatives as "a|b"')
        contact.append(
            tuple(_ident(x.strip(), "lookalike_guard contact field") for x in c.split("|"))
        )
    contact = tuple(contact)
    if not names or not all(names):
        raise ConfigError("lookalike_guard needs names: the fields that name the thing")
    if not contact:
        raise ConfigError("lookalike_guard needs contact: the shared contact details")
    flat_names = {x for g in names for x in g}
    flat_contact = {x for g in contact for x in g}
    if flat_names & flat_contact:
        raise ConfigError("lookalike_guard: a field is either a name or a contact detail")
    if (flat_names | flat_contact) & set(key_fields):
        raise ConfigError("lookalike_guard compares fields other than the business key")
    rule_names = {r.name for r in match_rules}
    if "rules" in spec:
        held = tuple(spec["rules"])
    else:  # every match rule that does not compare the key: shared keys are the key guard's
        held = tuple(r.name for r in match_rules if not set(key_fields) <= set(r.fields))
    for r in held:
        if r not in rule_names:
            raise ConfigError(f"lookalike_guard: {r!r} is not a match rule")
    try:
        agree_at = float(spec.get("agree_at", 0.5))
        chars_at = float(spec.get("chars_at", 0.8))
    except (TypeError, ValueError):
        raise ConfigError("lookalike_guard thresholds must be numbers") from None
    if not 0 < agree_at <= 1 or not 0 < chars_at <= 1:
        raise ConfigError("lookalike_guard.agree_at and chars_at must be in (0, 1]")
    measures = spec.get("measure", {})
    if not isinstance(measures, dict):
        raise ConfigError("lookalike_guard.measure is a table of field = measure")
    labels = {"+".join(g) for g in names} | flat_contact
    for f, m in measures.items():
        if f not in labels:
            raise ConfigError(f"lookalike_guard.measure: {f!r} is not a name or contact field")
        if m not in GUARD_MEASURES:
            raise ConfigError(f"lookalike_guard.measure {f}: one of {GUARD_MEASURES}")
    models = spec.get("models", True)
    if not isinstance(models, bool):
        raise ConfigError("lookalike_guard.models is true or false")
    over = spec.get("normalise", {})
    if not isinstance(over, dict) or not all(isinstance(v, str) for v in over.values()):
        raise ConfigError("lookalike_guard.normalise maps fields to normaliser names")
    for f in over:
        if f not in flat_names | flat_contact:
            raise ConfigError(f"lookalike_guard.normalise: {f!r} is not a name or contact field")
    return LookalikeGuard(
        names,
        contact,
        held,
        agree_at,
        chars_at,
        tuple(sorted(measures.items())),
        models,
        tuple(sorted(over.items())),
    )


def _normalisers(d: dict, base_dir) -> tuple[tuple, tuple, tuple]:
    """Named normalisers ([normalisers]), per-field choices ([normalise.fields]) and extra
    vocabulary files ([normalise] vocab = [...], relative to the definition)."""
    from .normalise import NormaliserError, build

    base = Path(base_dir) if base_dir else Path.cwd()
    vocab = {}
    for f in d.get("normalise", {}).get("vocab", []):
        path = (base / f).resolve()
        if not path.is_file():
            raise ConfigError(f"normalise.vocab: no file {f!r}")
        vocab[path.stem] = str(path)
    named: dict[str, tuple[str, ...]] = {}
    for name, steps in d.get("normalisers", {}).items():
        _ident(name, "normaliser name")
        if not isinstance(steps, list) or not all(isinstance(x, str) for x in steps):
            raise ConfigError(f"normaliser {name}: a list of step names")
        named[name] = tuple(steps)
    fields: dict[str, str] = {}
    for fname, spec in d.get("normalise", {}).get("fields", {}).items():
        _ident(fname, "normalise.fields field")
        if isinstance(spec, str):
            if spec not in named:
                raise ConfigError(f"normalise.fields {fname}: unknown normaliser {spec!r}")
            fields[fname] = spec
        elif isinstance(spec, list) and all(isinstance(x, str) for x in spec):
            inline = f"f_{fname}"
            named[inline] = tuple(spec)
            fields[fname] = inline
        else:
            raise ConfigError(f"normalise.fields {fname}: a normaliser name or a list of steps")
    paths = {k: Path(v) for k, v in vocab.items()}
    for name, steps in named.items():
        if not steps:
            raise ConfigError(f"normaliser {name} has no steps")
        try:
            build(steps, paths)
        except NormaliserError as e:
            raise ConfigError(f"normaliser {name}: {e}") from None
    return (
        tuple(sorted(named.items())),
        tuple(sorted(fields.items())),
        tuple(sorted(vocab.items())),
    )


def _keyless(spec) -> str:
    if not isinstance(spec, dict) or set(spec) - {"bridges"}:
        raise ConfigError("keyless: a table with one setting, bridges")
    v = spec.get("bridges", "ask")
    if v not in ("merge", "ask"):
        raise ConfigError("keyless.bridges is 'merge' or 'ask'")
    return v


def _blocking(spec) -> dict:
    if not isinstance(spec, dict) or set(spec) - {"max_block_size", "max_comparisons"}:
        raise ConfigError("blocking: a table with max_block_size and max_comparisons")
    v = spec.get("max_block_size", DEFAULT_MAX_BLOCK_SIZE)
    if isinstance(v, bool) or not isinstance(v, int) or v < 2:
        raise ConfigError("blocking.max_block_size is a whole number of at least 2")
    c = spec.get("max_comparisons", DEFAULT_MAX_COMPARISONS)
    if isinstance(c, bool) or not isinstance(c, int) or c < 1:
        raise ConfigError("blocking.max_comparisons is a whole number of at least 1")
    return {"max_block_size": v, "max_comparisons": c}


def _sources(spec: dict, base_dir) -> dict:
    """Source trust weights and the pinned source ranking."""
    from decimal import Decimal, InvalidOperation

    from .trust import RankingError, read

    out: dict = {}
    ranking = spec.get("ranking")
    if ranking:
        path = (Path(base_dir) if base_dir else Path.cwd()) / ranking
        try:
            out["source_ranking"] = read(path, spec.get("ranking_sha256"))
        except RankingError as e:
            raise ConfigError(f"sources.ranking: {e}") from None
        out["ranking_file"] = str(path)
    trust = spec.get("trust")
    if trust == "ranking":
        if not ranking:
            raise ConfigError('sources.trust = "ranking" needs sources.ranking')
        out["trust_from_ranking"] = True
    elif isinstance(trust, dict):
        weights = []
        for src, w in trust.items():
            try:
                d = Decimal(str(w))
            except InvalidOperation:
                raise ConfigError(f"sources.trust {src}: a number") from None
            if not d.is_finite() or d < 0 or d > 1_000_000:
                raise ConfigError(f"sources.trust {src}: a number from 0 to 1000000")
            weights.append((str(src), f"{d:.6f}"))
        out["source_trust"] = tuple(sorted(weights))
    elif trust is not None:
        raise ConfigError('sources.trust is a table of source = weight, or "ranking"')
    return out


def _prob_name(d: dict) -> str | None:
    spec = d.get("probabilistic")
    return spec.get("name") if isinstance(spec, dict) else None


def _probabilistic(spec, match_rules, base_dir) -> dict:
    """The probabilistic tier: a matcher (a pinned Splink model and its frequency table, if any,
    or another matcher's name and version) and two thresholds (defaults: ask_at 0.5; merge_at
    0.99, or the lower one a Splink model file records a labelled validation at)."""
    if spec is None:
        return {}
    import logging
    import warnings

    from .matching import (
        ASK_AT,
        MERGE_AT,
        SPLINK,
        ModelError,
        UnvalidatedThreshold,
        load,
        load_validation,
        training_columns,
    )

    if not isinstance(spec, dict):
        raise ConfigError("probabilistic must be a table")
    spec = dict(spec)
    name = spec.get("name", "")
    if not RULE_NAME.match(name) or name in {r.name for r in match_rules} | set(BUILT_IN_RULES):
        raise ConfigError("probabilistic needs a simple name of its own")
    known = {
        "name", "model", "model_sha256", "matcher", "matcher_version", "ask_at", "merge_at",
        "when_key_missing", "normalise", "training", "term_frequencies",
        "term_frequencies_sha256", "keep_below_ask", "validation", "validation_sha256",
    }  # fmt: skip
    unknown = sorted(set(spec) - known)
    if unknown:
        raise ConfigError(f"probabilistic: unknown settings {unknown}")
    columns = [_ident(c, "probabilistic training field") for c in
               training_columns(spec.get("training", {}))]  # fmt: skip
    over = spec.get("normalise", {})
    if not isinstance(over, dict) or not all(isinstance(v, str) for v in over.values()):
        raise ConfigError("probabilistic.normalise maps fields to normaliser names")
    over = tuple((_ident(f, "probabilistic.normalise field"), n) for f, n in over.items())
    matcher = spec.get("matcher")
    if matcher is not None and "model" in spec:
        raise ConfigError(
            "probabilistic: either model (a Splink model the engine runs) or matcher (another "
            "matcher, whose pairs are passed in), not both"
        )
    if matcher is None and "model" not in spec:  # a definition being trained
        return {"model_fields": tuple(columns), "model_normalise": over}
    model, tf, version, digest = None, None, None, spec.get("model_sha256")
    validation, validation_file = None, None
    keep = spec.get("keep_below_ask", False)
    if not isinstance(keep, bool):
        raise ConfigError("probabilistic.keep_below_ask is true or false")
    if matcher is not None:
        if not isinstance(matcher, str) or not RULE_NAME.match(matcher) or matcher == SPLINK:
            raise ConfigError(
                "probabilistic.matcher: a simple name for the matcher whose pairs are passed in "
                f"(not {SPLINK!r}: a Splink model the engine runs is given as model)"
            )
        version = spec.get("matcher_version")
        if not isinstance(version, str) or not version.strip():
            raise ConfigError("probabilistic.matcher_version: the matcher's version, as text")
        if digest is not None and not (isinstance(digest, str) and len(digest) <= 128):
            raise ConfigError("probabilistic.model_sha256: the hash of the matcher's model")
        bad = [k for k in ("term_frequencies", "term_frequencies_sha256", "normalise") if k in spec]
        if bad:
            raise ConfigError(f"probabilistic: {bad} are for a Splink model the engine runs")
        default_merge_at, why = MERGE_AT, "the matcher has no validation record"
        if "validation" in spec or "validation_sha256" in spec:
            vfile = spec.get("validation")
            if not isinstance(vfile, str) or not vfile:
                raise ConfigError("probabilistic.validation: the validation record's file name")
            vpath = (Path(base_dir) if base_dir else Path.cwd()) / vfile
            try:
                validation = load_validation(
                    vpath,
                    spec.get("validation_sha256"),
                    matcher=matcher,
                    matcher_version=version,
                    model_sha256=digest,
                )
            except ModelError as e:
                raise ConfigError(f"probabilistic.validation: {e}") from None
            validation_file = str(vpath)
            default_merge_at = min(validation.merge_at, MERGE_AT)
            why = f"the matcher's validation record is at {validation.merge_at} only"
    else:
        if "validation" in spec or "validation_sha256" in spec:
            raise ConfigError(
                "probabilistic.validation is for a matcher whose pairs are passed in; a Splink "
                "model records its validation in its file (concilium splink-train --validate)"
            )
        path = (Path(base_dir) if base_dir else Path.cwd()) / spec["model"]
        try:
            model = load(path, digest)
        except ModelError as e:
            raise ConfigError(f"probabilistic.model: {e}") from None
        default_merge_at = model.default_merge_at
        v = model.validation
        why = (
            f"the model file records a labelled validation at {v.merge_at} only"
            if v
            else "the model file records no labelled validation"
        )
        tf = _tf_table(spec, model, base_dir)
        if not tf and model.tf_columns:  # scored without its adjustments (the adapter drops them)
            from dataclasses import replace

            model = replace(model, tf_columns=())
        matcher = SPLINK
    try:
        merge_at = float(spec.get("merge_at", default_merge_at))
        ask_at = float(spec.get("ask_at", ASK_AT))
    except (TypeError, ValueError):
        raise ConfigError("probabilistic: merge_at and ask_at are probabilities") from None
    if not 0 < ask_at <= merge_at < 1:
        raise ConfigError("probabilistic: 0 < ask_at <= merge_at < 1")
    if merge_at < default_merge_at:
        msg = (
            f"probabilistic {name}: merge_at {merge_at} is below {default_merge_at} and "
            f"{why}: merges between {merge_at} and {default_merge_at} were never checked "
            "on held-out labelled data (validate a Splink model with concilium splink-train "
            "--validate, another matcher with concilium validate-matcher)"
        )
        logging.getLogger("concilium").warning(msg)
        warnings.warn(msg, UnvalidatedThreshold, stacklevel=2)
    rule = ProbabilisticRule(
        name,
        matcher,
        merge_at,
        ask_at,
        bool(spec.get("when_key_missing", False)),
        model,
        tf,
        "merge_at" in spec,
        version,
        digest,
        keep,
        validation,
        validation_file,
    )
    return {
        "probabilistic": rule,
        "model_fields": tuple(model.columns) if model else (),
        "model_normalise": over,
    }


def _tf_table(spec: dict, model, base_dir):
    """The model's frequency table: the one the definition pins, else the one the model file
    records next to it; none with ``term_frequencies = false`` (see ProbabilisticRule)."""
    import logging

    from .matching import ModelError, load_term_frequencies

    setting = spec.get("term_frequencies")
    if setting is False:
        return None
    if isinstance(setting, str):
        if not model.tf_columns:
            raise ConfigError(
                "probabilistic.term_frequencies: the model makes no term-frequency adjustments"
            )
        path = (Path(base_dir) if base_dir else Path.cwd()) / setting
        pin, what = spec.get("term_frequencies_sha256"), "probabilistic.term_frequencies"
    elif setting not in (None, True):
        raise ConfigError("probabilistic.term_frequencies is a file name, true or false")
    elif model.tf_table:
        path = Path(model.path).parent / model.tf_table[0]
        pin, what = model.tf_table[1], "the model's term-frequency table"
        if not path.is_file():
            if setting is True:
                raise ConfigError(f"{what}: no file {str(path)!r}")
            logging.getLogger("concilium").warning(
                "%s %s is missing: scoring without term-frequency adjustments", what, path.name
            )
            return None
    else:
        if setting is True and model.tf_columns:
            raise ConfigError(
                f"probabilistic: term_frequencies = true, but the model's table for "
                f'{list(model.tf_columns)} is neither pinned (term_frequencies = "<file>", '
                "term_frequencies_sha256) nor recorded in the model file"
            )
        if setting is True:
            raise ConfigError(
                "probabilistic: term_frequencies = true, but the model makes no adjustments"
            )
        if model.tf_columns:
            logging.getLogger("concilium").info(
                "probabilistic: no term-frequency table for %s: scoring without adjustments",
                list(model.tf_columns),
            )
        return None
    try:
        tf = load_term_frequencies(path, pin)
    except ModelError as e:
        raise ConfigError(f"{what}: {e}") from None
    missing = [c for c in model.tf_columns if c not in {f for f, *_ in tf.fields}]
    if missing:
        raise ConfigError(f"{what}: no frequencies for {missing}")
    return tf


def _no_bookkeeping_overlap(et: EntityType) -> None:
    """The record id, source, observed_at, status and corrects columns are the engine's
    bookkeeping: it reads them as such, not as values to compare or choose. A key field, a rule
    or guard field, a model field or an attribute that is also one of them is refused (a
    ``status`` attribute with the values active and closed needs its own column)."""
    roles = {
        et.record_id: "fields.record_id",
        et.source: "fields.source",
        et.observed_at: "fields.observed_at",
    }
    if et.status:
        roles.setdefault(et.status, "fields.status")
    if et.corrects:
        roles.setdefault(et.corrects, "fields.corrects")
    if len({et.record_id, et.source, et.observed_at, et.status, et.corrects} - {None}) < len(
        [c for c in (et.record_id, et.source, et.observed_at, et.status, et.corrects) if c]
    ):
        raise ConfigError(
            "fields: record_id, source, observed_at, status and corrects are different columns"
        )
    uses = [(f, "a key field") for f in et.key_fields]
    uses += [(a, "an attribute") for a in et.attribute_names]
    for r in et.match_rules + et.candidate_rules:
        uses += [(f, f"a field of rule {r.name}") for f in r.fields]
    for g, what in ((et.key_guard, "key_guard"), (et.lookalike_guard, "lookalike_guard")):
        if g:
            uses += [(f, f"a {what} field") for f in g.flat_fields]
    uses += [(f, "a model field") for f in et.model_fields]
    uses += [(r.field, "a reference field") for r in et.references]
    for f, what in uses:
        if f in roles:
            raise ConfigError(
                f"{f!r} is {roles[f]} and also {what}: the engine reads {roles[f]} as "
                "bookkeeping only, so a value to compare or choose needs a column of its own"
            )
