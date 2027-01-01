"""The model file (``model.toml``): a Data Vault model of several sources, kept as code.

    concilium model suggest FILE... [--questions questions.md] [--out model.toml]
    concilium model check model.toml [--rdf model.ttl]

One file per subject area (see docs/modelling.md): ``[model]``, then ``[[sources]]``,
``[[hubs]]``, ``[[links]]``, ``[[satellites]]``, ``[[business_vault]]``, ``[[dimensions]]``,
``[[facts]]``, ``[[metrics]]`` and ``[[checks]]``. Every element carries ``why``: the measured
fact or the question that supports it (MQ05). ``ask`` is an open question for the person;
``draft = true`` marks a metric drafted from a question, whose meaning no profile can measure;
``accepted_by`` is typed by the person who accepted the element. ``one_row_per`` on a link or
satellite says what one row of it is (the hubs it joins, its parent, its own columns): not a
metric's time ``grain``; the generated dbt project tests it, and MQ12 answers it from the model
alone (issue #40). ``[[dimensions]]`` and
``[[facts]]`` declare information marts (issue #41): a dimension projects a golden view of one hub
(its satellites' reconciled attributes), a fact projects one link (its payload, its satellites'
attributes) at the link's grain, using a dimension for each hub the link joins. They only
project: no expression, no personal attribute. MQ13 and MQ14 answer them from the model alone;
nothing is generated for them yet.

Two layers of checks:

- **the form** (``load_model``): the TOML parses, every table has only known keys of the right
  types, names are plain identifiers; a problem is a ``ConfigError`` naming the element and key;
- **the model** (``check_model``): the model is mapped one to one onto RDF (``model_graph``,
  the ``mdl:`` vocabulary in ``ontology/model.ttl``) and validated by the SHACL shapes in
  ``ontology/model-shapes.ttl``: every hub has a business key, every link joins two or more hubs
  that exist, every satellite has one parent that exists, every attribute has a datatype, every
  metric has a measure from a declared transaction link or satellite column and answers a
  question, every element has evidence. Violations come back in plain words.
"""

from __future__ import annotations

import json
import os
import re
import stat
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

from rdflib import BNode, Graph, Literal, Namespace, URIRef
from rdflib.namespace import RDF, RDFS, SKOS, XSD

from .config import IDENT, ConfigError
from .datatypes import parse_datatype
from .ontology import MDL, MDM, PROV

# an absolute IRI, with nothing that would end it in Turtle or N-Triples
_ABSOLUTE_IRI = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:[^\s<>\"{}|\\^`]+$")
MAX_QUESTIONS_BYTES = 64 * 1024
AGGREGATIONS = ("count", "count_distinct", "sum", "average", "min", "max", "median", "sum_boolean")
LINK_KINDS = ("relationship", "transaction")
# the normal forms a key, a record id or a reference can be compared in (``normalise``), each
# with its normaliser steps (concilium.normalise) and its term in the model vocabulary; without
# ``normalise`` a key is compared in the engine's text normal form and a record id as written
KEY_NORMALISERS = {"id": ("id",)}
_NORMALISER_TERMS = {"id": "IdentifierNormalForm"}
GRAINS = ("day", "week", "month", "quarter", "year")
# how a dimension keeps its hub's changes: type1, the current golden row of each entity; type2,
# every golden row (valid_from, valid_to: when Concilium's view changed, not business time)
HISTORIES = ("type1", "type2")
# how a mart is built (issue #41): a view (the default: nothing to update) or a table rebuilt in
# full at each build; incremental marts wait for the engine's change set (issue #32)
MATERIALIZATIONS = ("view", "table")
# the golden views of a model's hubs: every type the model derives has one view, current
# (concilium.model_store)
GOLDEN_VIEWS = ("current",)
SECTIONS = (
    "model",
    "sources",
    "hubs",
    "links",
    "satellites",
    "business_vault",
    "dimensions",
    "facts",
    "metrics",
    "checks",
)
_COMMON = {"why", "answers", "accepted_by", "ask", "draft"}
_QUESTION = re.compile(
    r"^\s*(?:[-*]\s*)?\**\s*(Q\d+)\s*\**\s*[:.)-]?\s*\**\s*(?P<text>\S.*?)\s*$", re.I
)


@dataclass(frozen=True, kw_only=True)
class Element:
    """What every element of the model carries."""

    name: str
    why: str = ""
    answers: tuple[str, ...] = ()
    accepted_by: str | None = None
    ask: str | None = None
    draft: bool = False


@dataclass(frozen=True, kw_only=True)
class Source(Element):
    file: str
    record_id: tuple[str, ...]
    observed_at: str | None = None
    # the column that orders a record's versions, for a source whose record id repeats (one
    # row per version): the entity definition then keeps versions ([intake] versions = true),
    # which the engine orders by observed_at, so it is that column
    versions: str | None = None
    # plain name: the file's own column name, for a column whose name is not plain
    columns: dict[str, str] = field(default_factory=dict)
    # record id column: the normal form references to it are compared in (KEY_NORMALISERS);
    # as written (trimmed) by default
    normalise: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, kw_only=True)
class Hub(Element):
    business_key: tuple[str, ...]
    sources: tuple[str, ...] = ()
    key_columns: dict[str, tuple[str, ...]] = field(default_factory=dict)
    when_key_missing: tuple[str, ...] = ()
    entity: str | None = None
    # business key part: its normal form (KEY_NORMALISERS); the engine's text normal form by
    # default
    normalise: dict[str, str] = field(default_factory=dict)
    # parts of the business key about a person (an email, a phone): the key stays in the vault
    # and the key crosswalk (<hub>_keys, marked personal), never a column of a mart
    personal: tuple[str, ...] = ()

    def columns_in(self, source: str) -> tuple[str, ...]:
        """The key's columns in one of the hub's sources."""
        return self.key_columns.get(source, self.business_key)


@dataclass(frozen=True, kw_only=True)
class Link(Element):
    hubs: tuple[str, ...]
    kind: str = "relationship"
    source: str
    columns: tuple[str, ...]
    refers_to: dict[str, tuple[str, ...]] = field(default_factory=dict)  # column: source.column
    payload: dict[str, str] = field(default_factory=dict)
    # payload columns about a person: never a dimension of the semantic layer
    personal: tuple[str, ...] = ()
    # what one row is (the row grain, not a metric's time grain): hubs it joins (or, for a hub
    # it joins twice, the column), and payload columns (degenerate keys); ``row_grain`` resolves
    one_row_per: tuple[str, ...] = ()
    # a refers_to column: the normal form it is compared to the record ids in (that of their
    # sources' normalise); a column that holds a hub's key is compared as the hub's key is
    normalise: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, kw_only=True)
class Satellite(Element):
    parent: str
    source: str
    attributes: dict[str, str]
    # attributes about a person (a phone, an email): never a dimension of the semantic layer,
    # so MetricFlow cannot list them; they stay in the vault and the golden satellite
    personal: tuple[str, ...] = ()
    # what one row is (the row grain): its parent, and attributes (a multi-active key)
    one_row_per: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class PointInTime(Element):
    hub: str


@dataclass(frozen=True, kw_only=True)
class Bridge(Element):
    links: tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class Dimension(Element):
    """An information mart's dimension: one golden view of one hub, projected. Its rows are the
    hub's entities (by stable entity id); its columns are attributes of the hub's satellites, as
    the golden view reconciles them (one value per attribute name, whatever satellite it came
    from). No expression, no personal attribute (the shapes' check)."""

    hub: str
    view: str = "current"
    columns: tuple[str, ...] = ()
    history: str = "type1"
    materialized: str = "view"  # MATERIALIZATIONS


@dataclass(frozen=True, kw_only=True)
class Fact(Element):
    """An information mart's fact: one link, projected at the link's grain (one row of the
    fact is one row of the link: its one_row_per). Its columns are the link's payload columns or
    its satellites' attributes (``satellite.attribute`` where a name is in more than one); it
    uses a dimension for each hub the link joins, under a role (``fact_roles``)."""

    link: str
    columns: tuple[str, ...] = ()
    materialized: str = "view"  # MATERIALIZATIONS


@dataclass(frozen=True, kw_only=True)
class Metric(Element):
    question: str
    of_kind: str  # "link" or "satellite"
    of: str
    column: str
    agg: str
    time: str | None = None
    grain: str | None = None
    by: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class Check(Element):
    target: str  # element.attribute
    datatype: str | None = None
    required: bool | None = None
    unique: bool | None = None
    values: tuple[str, ...] = ()


@dataclass(frozen=True)
class Model:
    name: str
    base: str
    questions_file: str | None
    questions: dict[str, str]
    sources: tuple[Source, ...]
    hubs: tuple[Hub, ...]
    links: tuple[Link, ...]
    satellites: tuple[Satellite, ...]
    pits: tuple[PointInTime, ...]
    bridges: tuple[Bridge, ...]
    metrics: tuple[Metric, ...]
    checks: tuple[Check, ...]
    path: Path | None = None
    base_dir: Path | None = None  # where the model's relative file paths start
    dimensions: tuple[Dimension, ...] = ()
    facts: tuple[Fact, ...] = ()

    def source_path(self, source: Source) -> Path:
        p = Path(source.file)
        if p.is_absolute():
            return p
        return (self.base_dir or (self.path.parent if self.path else Path.cwd())) / p

    def elements(self) -> list[tuple[str, Element]]:
        out: list[tuple[str, Element]] = []
        for kind, items in (
            ("source", self.sources),
            ("hub", self.hubs),
            ("link", self.links),
            ("satellite", self.satellites),
            ("point-in-time", self.pits),
            ("bridge", self.bridges),
            ("dimension", self.dimensions),
            ("fact", self.facts),
            ("metric", self.metrics),
            ("check", self.checks),
        ):
            out += [(kind, e) for e in items]
        return out


# ---------------------------------------------------------------------------- questions


def parse_questions(text: str) -> dict[str, str]:
    """The numbered questions of a questions.md: lines like ``Q2: How many ...?`` (also
    ``- **Q2** ...``). The first text given for an id is kept."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        m = _QUESTION.match(line)
        if m:
            qid = m.group(1).upper()
            out.setdefault(qid, m.group("text").strip("* ").strip())
    return out


def read_questions(
    path: str | Path,
    *,
    max_bytes: int = MAX_QUESTIONS_BYTES,
    suffixes: tuple[str, ...] | None = None,
) -> dict[str, str]:
    """The numbered questions of a questions file, read once (``ValueError`` if it cannot be):
    the file is opened at its real path (a link at the end refused), then its kind and size are
    checked on what was opened, and at most ``max_bytes`` are read."""
    name = Path(path).name
    real = os.path.realpath(path)
    if suffixes is not None and Path(real).suffix.lower() not in suffixes:
        raise ValueError(f"{name}: only {', '.join(suffixes)} files are read")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(real, flags)
    except OSError as e:
        if os.path.exists(real) and not os.path.isfile(real):  # Windows: a folder is EACCES
            raise ValueError(f"{name} is not a regular file") from None
        raise ValueError(f"cannot read the questions file {name}: {e.strerror}") from None
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        os.close(fd)
        raise ValueError(f"{name} is not a regular file")
    with os.fdopen(fd, "rb") as f:
        if st.st_size > max_bytes:
            raise ValueError(f"{name} is larger than {max_bytes // 1024} kB")
        data = f.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"{name} is larger than {max_bytes // 1024} kB")
    try:
        return parse_questions(data.decode("utf-8"))
    except UnicodeDecodeError:
        raise ValueError(f"{name} is not UTF-8 text") from None


# ---------------------------------------------------------------------------- the form


def load_model(path: str | Path) -> Model:
    """Read and check the form of a model file (``ConfigError`` naming what is wrong). The
    model's well-formedness is ``check_model``'s."""
    p = Path(path)
    try:
        with open(p, "rb") as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{p.name}: not valid TOML: {e}") from None
    except OSError as e:
        raise ConfigError(f"cannot read the model file {str(p)!r}: {e.strerror}") from None
    return parse_model(data, base_dir=p.parent, path=p)


def parse_model(data: dict[str, Any], *, base_dir: Path | None = None, path=None) -> Model:
    """A model from its TOML data (see ``load_model``)."""
    if not isinstance(data, dict):
        raise ConfigError("the model file must be a TOML document")
    unknown = sorted(set(data) - set(SECTIONS))
    if unknown:
        raise ConfigError(f"unknown section(s) {', '.join(unknown)}; known: {', '.join(SECTIONS)}")
    m = data.get("model")
    if not isinstance(m, dict):
        raise ConfigError('[model] is required, with at least name = "..."')
    _keys(m, "[model]", {"name"}, {"questions", "base"})
    name = _name(m["name"], "[model] name")
    base = _str(m.get("base", f"urn:concilium:model:{name}/"), "[model] base")
    if not _ABSOLUTE_IRI.match(base):
        raise ConfigError(
            f"[model] base: {base!r} is not an absolute IRI (a scheme, a colon, and no spaces "
            'or <>"{}|\\^` characters), like "https://example.org/model/"'
        )
    if not base.endswith(("/", "#", ":")):
        base += "/"
    qfile = m.get("questions")
    questions: dict[str, str] = {}
    if qfile is not None:
        qfile = _str(qfile, "[model] questions")
        qp = Path(qfile)
        if not qp.is_absolute() and base_dir is not None:
            qp = base_dir / qp
        try:
            questions = read_questions(qp)
        except ValueError as e:
            raise ConfigError(f"[model] questions: {e}") from None
        if not questions:
            raise ConfigError(f"[model] questions: {qfile!r} has no numbered questions (Q1: ...)")

    def items(section: str) -> list[dict[str, Any]]:
        v = data.get(section, [])
        if not isinstance(v, list) or not all(isinstance(x, dict) for x in v):
            raise ConfigError(f"[[{section}]] must be an array of tables")
        return v

    sources = tuple(_source(d, i) for i, d in enumerate(items("sources")))
    hubs = tuple(_hub(d, i) for i, d in enumerate(items("hubs")))
    links = tuple(_link(d, i) for i, d in enumerate(items("links")))
    sats = tuple(_satellite(d, i) for i, d in enumerate(items("satellites")))
    pits: list[PointInTime] = []
    bridges: list[Bridge] = []
    for i, d in enumerate(items("business_vault")):
        where = f"[[business_vault]] {i + 1}"
        _keys(d, where, set(), {"pit", "bridges"} | _COMMON)
        common = _common(d, where)
        common.pop("name", None)
        for h in _names(d.get("pit", []), f"{where} pit"):
            pits.append(PointInTime(name=f"pit_{h}", hub=h, **common))
        for j, b in enumerate(d.get("bridges", []) or []):
            bw = f"{where} bridges {j + 1}"
            if not isinstance(b, dict):
                raise ConfigError(f"{bw}: a table {{ name = ..., links = [...] }}")
            _keys(b, bw, {"name", "links"}, _COMMON)
            bc = _common(b, bw)
            bc.setdefault("why", common.get("why", ""))
            bridges.append(Bridge(links=_names(b["links"], f"{bw} links"), **bc))
    dimensions = tuple(_dimension(d, i) for i, d in enumerate(items("dimensions")))
    facts = tuple(_fact(d, i) for i, d in enumerate(items("facts")))
    metrics = tuple(_metric(d, i) for i, d in enumerate(items("metrics")))
    checks = tuple(_check(d, i) for i, d in enumerate(items("checks")))
    for kind, group in (
        ("source", sources),
        ("hub", hubs),
        ("link", links),
        ("satellite", sats),
        ("metric", metrics),
        ("check", checks),
        ("point-in-time", pits),
        ("bridge", bridges),
        ("dimension", dimensions),
        ("fact", facts),
    ):
        seen: set[str] = set()
        for e in group:
            if e.name in seen:
                raise ConfigError(f"two {kind}s are named {e.name!r}")
            seen.add(e.name)
    both = {h.name for h in hubs} & {lk.name for lk in links}
    if both:
        raise ConfigError(f"a hub and a link share the name {sorted(both)[0]!r}")
    return Model(
        name=name,
        base=base,
        questions_file=qfile,
        questions=questions,
        sources=sources,
        hubs=hubs,
        links=links,
        satellites=sats,
        pits=tuple(pits),
        bridges=tuple(bridges),
        metrics=metrics,
        checks=checks,
        path=Path(path) if path else None,
        base_dir=base_dir,
        dimensions=dimensions,
        facts=facts,
    )


def _keys(d: dict, where: str, required: set[str], optional: set[str]) -> None:
    missing = sorted(required - set(d))
    if missing:
        raise ConfigError(f"{where}: missing {', '.join(missing)}")
    unknown = sorted(set(d) - required - optional)
    if unknown:
        raise ConfigError(
            f"{where}: unknown key(s) {', '.join(unknown)}; known: "
            + ", ".join(sorted(required | optional))
        )


def _str(v: Any, where: str) -> str:
    if not isinstance(v, str):
        raise ConfigError(f"{where}: a string, not {type(v).__name__}")
    return v


def _name(v: Any, where: str) -> str:
    s = _str(v, where)
    if not IDENT.match(s):
        raise ConfigError(f"{where}: {s!r} is not a plain name (letters, digits, underscores)")
    return s


def _names(v: Any, where: str) -> tuple[str, ...]:
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list):
        raise ConfigError(f"{where}: a list of names")
    return tuple(_name(x, where) for x in v)


def _qualified(v: Any, where: str) -> str:
    s = _str(v, where)
    parts = s.split(".")
    if len(parts) != 2 or not all(IDENT.match(x) for x in parts):
        raise ConfigError(f"{where}: {s!r} is not of the form element.column")
    return s


def _common(d: dict, where: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if "name" in d:
        out["name"] = _name(d["name"], f"{where} name")
    out["why"] = _str(d.get("why", ""), f"{where} why").strip()
    if "answers" in d:
        out["answers"] = tuple(
            _str(q, f"{where} answers").strip().upper() for q in _list(d["answers"], where)
        )
    if d.get("accepted_by") is not None:
        out["accepted_by"] = _str(d["accepted_by"], f"{where} accepted_by").strip() or None
    if d.get("ask") is not None:
        out["ask"] = _str(d["ask"], f"{where} ask").strip() or None
    if "draft" in d:
        if not isinstance(d["draft"], bool):
            raise ConfigError(f"{where} draft: true or false")
        out["draft"] = d["draft"]
    return out


def _list(v: Any, where: str) -> list:
    if isinstance(v, str):
        return [v]
    if not isinstance(v, list):
        raise ConfigError(f"{where}: a list")
    return v


def _where(section: str, d: dict, i: int) -> str:
    n = d.get("name")
    return f"[[{section}]] {n!r}" if isinstance(n, str) else f"[[{section}]] {i + 1}"


def _source(d: dict, i: int) -> Source:
    w = _where("sources", d, i)
    _keys(
        d,
        w,
        {"name", "file", "record_id"},
        {"observed_at", "versions", "columns", "normalise"} | _COMMON,
    )
    cols = d.get("columns", {})
    if not isinstance(cols, dict):
        raise ConfigError(f'{w} columns: a table, plain_name = "the file\'s column name"')
    columns = {_name(k, f"{w} columns"): _str(v, f"{w} columns.{k}") for k, v in cols.items()}
    if len(set(columns.values())) != len(columns):
        raise ConfigError(f"{w} columns: two plain names for one column of the file")
    record_id = _names(d["record_id"], f"{w} record_id")
    observed_at = _name(d["observed_at"], f"{w} observed_at") if "observed_at" in d else None
    versions = _name(d["versions"], f"{w} versions") if "versions" in d else None
    if versions is not None:
        if versions != observed_at:
            raise ConfigError(
                f"{w} versions: {versions!r} is not the source's observed_at "
                f"({observed_at!r}); a record's versions are ordered by its observed_at, so "
                "versions names that column"
            )
        if versions in record_id:
            raise ConfigError(f"{w} versions: {versions!r} is part of the record id")
    normalise = _normalise(d, w, record_id, "a record id column")
    return Source(
        file=_str(d["file"], f"{w} file"),
        record_id=record_id,
        observed_at=observed_at,
        versions=versions,
        columns=columns,
        normalise=normalise,
        **_common(d, w),
    )


def _hub(d: dict, i: int) -> Hub:
    w = _where("hubs", d, i)
    _keys(
        d,
        w,
        {"name", "business_key"},
        {"sources", "key_columns", "when_key_missing", "entity", "normalise", "personal"} | _COMMON,
    )
    kc = d.get("key_columns", {})
    if not isinstance(kc, dict):
        raise ConfigError(f"{w} key_columns: a table, source = [columns]")
    business_key = _names(d["business_key"], f"{w} business_key")
    key_columns = {
        _name(k, f"{w} key_columns"): _names(v, f"{w} key_columns.{k}") for k, v in kc.items()
    }
    for src, cols in key_columns.items():
        if len(cols) != len(business_key):
            raise ConfigError(
                f"{w} key_columns.{src}: {len(cols)} column(s) for a business key of "
                f"{len(business_key)}; one column per part, in the key's order"
            )
    return Hub(
        business_key=business_key,
        sources=_names(d.get("sources", []), f"{w} sources"),
        key_columns=key_columns,
        when_key_missing=_names(d.get("when_key_missing", []), f"{w} when_key_missing"),
        entity=_str(d["entity"], f"{w} entity") if "entity" in d else None,
        normalise=_normalise(d, w, business_key, "a part of the business key"),
        personal=_personal(d, w, dict.fromkeys(business_key, "text"), "business key's parts"),
        **_common(d, w),
    )


def _normalise(d: dict, w: str, allowed: tuple[str, ...], what: str) -> dict[str, str]:
    """``normalise = { column = "id" }``: the normal form a key, a record id or a reference is
    compared in. Which names the model knows is the shapes' check (KEY_NORMALISERS)."""
    v = d.get("normalise", {})
    if not isinstance(v, dict):
        raise ConfigError(f'{w} normalise: a table, column = "id"')
    out = {}
    for k, n in v.items():
        k = _name(k, f"{w} normalise")
        if k not in allowed:
            raise ConfigError(f"{w} normalise: {k!r} is not {what}")
        out[k] = _str(n, f"{w} normalise.{k}")
    return out


def _datatypes(v: Any, where: str) -> dict[str, str]:
    if not isinstance(v, dict):
        raise ConfigError(f'{where}: a table, column = "datatype"')
    out = {}
    for k, t in v.items():
        try:
            out[_name(k, where)] = parse_datatype(_str(t, f"{where}.{k}"))
        except ConfigError as e:
            raise ConfigError(f"{where}.{k}: {e}") from None
    return out


def _link(d: dict, i: int) -> Link:
    w = _where("links", d, i)
    _keys(d, w, {"name", "hubs", "from"},
          {"kind", "payload", "refers_to", "normalise", "personal", "one_row_per"}
          | _COMMON)  # fmt: skip
    kind = _str(d.get("kind", "relationship"), f"{w} kind")
    if kind not in LINK_KINDS:
        raise ConfigError(f"{w} kind: {kind!r}; one of {', '.join(LINK_KINDS)}")
    fr = d["from"]
    if not isinstance(fr, dict):
        raise ConfigError(f"{w} from: a table {{ source = ..., columns = [...] }}")
    _keys(fr, f"{w} from", {"source", "columns"}, set())
    hubs = _names(d["hubs"], f"{w} hubs")
    cols = _names(fr["columns"], f"{w} from.columns")
    if len(cols) != len(hubs):
        raise ConfigError(
            f"{w}: from.columns has {len(cols)} column(s) for {len(hubs)} hub(s); give one "
            "column per hub, in the same order"
        )
    rt = d.get("refers_to", {})
    if not isinstance(rt, dict):
        raise ConfigError(f'{w} refers_to: a table, column = ["source.column", ...]')
    refers = {}
    for k, v in rt.items():
        k = _name(k, f"{w} refers_to")
        if k not in cols:
            raise ConfigError(f"{w} refers_to: {k!r} is not one of from.columns")
        refers[k] = tuple(_qualified(x, f"{w} refers_to.{k}") for x in _list(v, w))
    payload = _datatypes(d.get("payload", {}), f"{w} payload")
    return Link(
        hubs=hubs,
        kind=kind,
        source=_name(fr["source"], f"{w} from.source"),
        columns=cols,
        refers_to=refers,
        payload=payload,
        personal=_personal(d, w, payload, "payload"),
        one_row_per=_link_grain(d, w, hubs, cols, payload),
        normalise=_normalise(d, w, cols, "one of from.columns"),
        **_common(d, w),
    )


def _personal(d: dict, w: str, attrs: dict[str, str], what: str) -> tuple[str, ...]:
    names = _names(d.get("personal", []), f"{w} personal")
    for n in names:
        if attrs and n not in attrs:  # none at all: the shapes say so
            raise ConfigError(f"{w} personal: {n!r} is not one of its {what}")
    return names


def _grain_names(d: dict, w: str, what: str) -> tuple[str, ...]:
    """``one_row_per``: what one row is (the row grain; a metric's time grain is its
    ``grain``)."""
    if "one_row_per" not in d:
        return ()
    v = d["one_row_per"]
    if not isinstance(v, list) or not v:
        raise ConfigError(
            f"{w} one_row_per: a list of at least one name, what one row is ({what}); a "
            "metric's time grain is the metric's grain"
        )
    return _names(v, f"{w} one_row_per")


@dataclass(frozen=True)
class GrainPart:
    """One name of an element's ``one_row_per``, resolved: a ``reference`` of a link (its
    position among the link's hubs, 1-based), the ``parent`` of a satellite, or a ``column``
    (a payload column of a link, an attribute of a satellite: a degenerate key)."""

    name: str
    kind: str
    position: int = 0


def _link_part(n: str, hubs: tuple[str, ...], cols: tuple[str, ...], payload) -> GrainPart | str:
    """A name of a link's one_row_per resolved, or why it cannot be: a column of from.columns
    or a hub the link joins once is that reference (before a payload column of that name)."""
    if n in cols:
        return GrainPart(n, "reference", cols.index(n) + 1)
    if n in hubs:
        if hubs.count(n) > 1:
            twice = [c for c, h in zip(cols, hubs, strict=True) if h == n]
            return (
                f"{n!r} is a hub it joins {hubs.count(n)} times ({', '.join(twice)}): name the "
                "column of the reference instead"
            )
        return GrainPart(n, "reference", hubs.index(n) + 1)
    if n in payload:
        return GrainPart(n, "column")
    return f"{n!r} is not a hub it joins, one of from.columns or a payload column"


def _link_grain(d, w, hubs, cols, payload) -> tuple[str, ...]:
    names = _grain_names(d, w, "the hubs it joins and its payload columns")
    _distinct_parts(w, names, [_link_part(n, hubs, cols, payload) for n in names])
    return names


def _satellite_part(n: str, parent: str, attributes) -> GrainPart | str:
    if n == parent:
        return GrainPart(n, "parent")
    if n in attributes:
        return GrainPart(n, "column")
    return f"{n!r} is not its parent ({parent!r}) or one of its attributes"


def _distinct_parts(w: str, names, parts) -> None:
    seen: dict[tuple[str, Any], str] = {}
    for n, p in zip(names, parts, strict=True):
        if isinstance(p, str):
            raise ConfigError(f"{w} one_row_per: {p}")
        key = (p.kind, p.position if p.kind == "reference" else p.name)
        if key in seen:
            raise ConfigError(f"{w} one_row_per: {n!r} names what {seen[key]!r} names already")
        seen[key] = n


def row_grain(e: Link | Satellite) -> list[GrainPart]:
    """What one row of a link or satellite is (its ``one_row_per``), resolved; empty when it
    declares none. The names are the loader's (``load_model`` refuses one it cannot resolve)."""
    if isinstance(e, Link):
        parts = [_link_part(n, e.hubs, e.columns, e.payload) for n in e.one_row_per]
    else:
        parts = [_satellite_part(n, e.parent, e.attributes) for n in e.one_row_per]
    return [p for p in parts if isinstance(p, GrainPart)]


def _satellite(d: dict, i: int) -> Satellite:
    w = _where("satellites", d, i)
    _keys(d, w, {"name", "parent", "source", "attributes"}, {"personal", "one_row_per"} | _COMMON)
    attributes = _datatypes(d["attributes"], f"{w} attributes")
    parent = _name(d["parent"], f"{w} parent")
    names = _grain_names(d, w, "its parent and its attributes")
    _distinct_parts(w, names, [_satellite_part(n, parent, attributes) for n in names])
    return Satellite(
        parent=parent,
        source=_name(d["source"], f"{w} source"),
        attributes=attributes,
        personal=_personal(d, w, attributes, "attributes"),
        one_row_per=names,
        **_common(d, w),
    )


def _metric(d: dict, i: int) -> Metric:
    w = _where("metrics", d, i)
    _keys(d, w, {"name", "question", "measure"}, {"time", "grain", "by"} | _COMMON)
    ms = d["measure"]
    if not isinstance(ms, dict):
        raise ConfigError(f"{w} measure: a table {{ link = ..., column = ..., agg = ... }}")
    of = [k for k in ("link", "satellite") if k in ms]
    if len(of) != 1:
        raise ConfigError(
            f"{w} measure: name one link or one satellite (link = ... or satellite = ...)"
        )
    _keys(ms, f"{w} measure", {of[0], "column", "agg"}, set())
    agg = _str(ms["agg"], f"{w} measure.agg")
    if agg not in AGGREGATIONS:
        raise ConfigError(f"{w} measure.agg: {agg!r}; one of {', '.join(AGGREGATIONS)}")
    grain = d.get("grain")
    if grain is not None and grain not in GRAINS:
        raise ConfigError(f"{w} grain: {grain!r}; one of {', '.join(GRAINS)}")
    common = _common(d, w)
    q = _str(d["question"], f"{w} question").strip().upper()
    return Metric(
        question=q,
        of_kind=of[0],
        of=_name(ms[of[0]], f"{w} measure.{of[0]}"),
        column=_name(ms["column"], f"{w} measure.column"),
        agg=agg,
        time=_name(d["time"], f"{w} time") if "time" in d else None,
        grain=grain,
        by=_names(d.get("by", []), f"{w} by"),
        **common,
    )


_PROJECTION_ONLY = (
    "a mart only projects the model's columns (no expression, no computed column; measures "
    "stay in the semantic layer)"
)


def _mart_columns(d: dict, w: str, qualified: bool) -> tuple[str, ...]:
    """A mart's ``columns``: names, each once (a fact's may be ``satellite.attribute``)."""
    v = d["columns"]
    if not isinstance(v, list):
        raise ConfigError(f"{w} columns: a list of column names (empty for none)")
    out: list[str] = []
    seen: dict[str, str] = {}
    for x in v:
        s = _str(x, f"{w} columns")
        parts = s.split(".")
        if not all(IDENT.match(p) for p in parts) or len(parts) > 2:
            raise ConfigError(f"{w} columns: {s!r} is not a column name: {_PROJECTION_ONLY}")
        if len(parts) == 2 and not qualified:
            raise ConfigError(
                f"{w} columns: {s!r} names a satellite: a dimension's columns are its hub's "
                "reconciled attributes, one value per name whatever satellite it came from "
                "(MQ14 says which), so name the attribute alone"
            )
        if parts[-1] in seen:
            raise ConfigError(f"{w} columns: {s!r} gives the column {parts[-1]!r} twice")
        seen[parts[-1]] = s
        out.append(s)
    return tuple(out)


def _materialized(d: dict, w: str) -> str:
    """A mart's ``materialized``: a view (the default) or a table rebuilt in full at each build.
    Incremental marts are refused: they need the engine's change set (issue #32), since a load
    date misses a steward's merge, split or revised decision."""
    how = _str(d.get("materialized", "view"), f"{w} materialized")
    if how == "incremental":
        raise ConfigError(
            f"{w} materialized: 'incremental' is not supported yet: an incremental mart needs "
            "the engine's change set (the entities a merge, split or decision changed, issue "
            "#32), since a load date misses them; use view (the default) or table (rebuilt in "
            "full at each build)"
        )
    if how not in MATERIALIZATIONS:
        raise ConfigError(f"{w} materialized: {how!r}; one of {', '.join(MATERIALIZATIONS)}")
    return how


def _dimension(d: dict, i: int) -> Dimension:
    w = _where("dimensions", d, i)
    if "one_row_per" in d or "grain" in d:
        raise ConfigError(
            f"{w} {'one_row_per' if 'one_row_per' in d else 'grain'}: one row of a dimension is "
            "one entity of its hub (by stable entity id; with type2 history, one golden row), so "
            "the dimension declares none"
        )
    _keys(d, w, {"name", "hub", "columns"}, {"view", "history", "materialized"} | _COMMON)
    history = _str(d.get("history", "type1"), f"{w} history")
    if history not in HISTORIES:
        raise ConfigError(f"{w} history: {history!r}; one of {', '.join(HISTORIES)}")
    return Dimension(
        hub=_name(d["hub"], f"{w} hub"),
        view=_name(d.get("view", "current"), f"{w} view"),
        columns=_mart_columns(d, w, qualified=False),
        history=history,
        materialized=_materialized(d, w),
        **_common(d, w),
    )


def _fact(d: dict, i: int) -> Fact:
    w = _where("facts", d, i)
    if "one_row_per" in d or "grain" in d:
        raise ConfigError(
            f"{w} {'one_row_per' if 'one_row_per' in d else 'grain'}: one row of a fact is one "
            "row of its link, so the fact declares none: the link's one_row_per says what it is "
            "(MQ12)"
        )
    _keys(d, w, {"name", "link", "columns"}, {"materialized"} | _COMMON)
    return Fact(
        link=_name(d["link"], f"{w} link"),
        columns=_mart_columns(d, w, qualified=True),
        materialized=_materialized(d, w),
        **_common(d, w),
    )


@dataclass(frozen=True)
class FactRole:
    """One hub a fact's link joins, as the fact uses it: the ``role`` (the hub's name when the
    link joins it once; the link's ``from`` column when it joins it more than once), the hub,
    the column and its ``position`` among the link's hubs (1-based), and the model's
    dimensions of that hub (one, when the model is well formed)."""

    role: str
    hub: str
    column: str
    position: int
    dimensions: tuple[str, ...]


def fact_roles(model: Model, fact: Fact) -> list[FactRole]:
    """The hubs a fact's link joins, each with its role and the dimensions it can use (none
    when the link is not in the model)."""
    link = next((lk for lk in model.links if lk.name == fact.link), None)
    if link is None:
        return []
    out = []
    for i, (h, c) in enumerate(zip(link.hubs, link.columns, strict=True), start=1):
        role = h if link.hubs.count(h) == 1 else c
        dims = tuple(dm.name for dm in model.dimensions if dm.hub == h)
        out.append(FactRole(role, h, c, i, dims))
    return out


def _check_datatype(d: dict, w: str) -> str | None:
    if "datatype" not in d:
        return None
    try:
        return parse_datatype(_str(d["datatype"], f"{w} datatype"))
    except ConfigError as e:
        raise ConfigError(f"{w}: {e}") from None


def _check(d: dict, i: int) -> Check:
    w = f"[[checks]] {d['target']!r}" if isinstance(d.get("target"), str) else f"[[checks]] {i + 1}"
    _keys(d, w, {"target"}, {"datatype", "required", "unique", "values"} | _COMMON - {"name"})
    for k in ("required", "unique"):
        if k in d and not isinstance(d[k], bool):
            raise ConfigError(f"{w} {k}: true or false")
    common = _common(d, w)
    target = _qualified(d["target"], f"{w} target")
    return Check(
        name=target,
        target=target,
        datatype=_check_datatype(d, w),
        required=d.get("required"),
        unique=d.get("unique"),
        values=tuple(_str(x, f"{w} values") for x in _list(d.get("values", []), w)),
        **common,
    )


# ---------------------------------------------------------------------------- writing TOML


def _toml_key(k: str) -> str:
    return k if re.fullmatch(r"[A-Za-z0-9_-]+", k) else json.dumps(k, ensure_ascii=False)


def _toml_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int | float):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, list | tuple):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    if isinstance(v, dict):
        if not v:
            return "{}"
        return "{ " + ", ".join(f"{_toml_key(k)} = {_toml_value(x)}" for k, x in v.items()) + " }"
    raise TypeError(f"cannot write {type(v).__name__} as TOML")


def dump_model(data: dict[str, Any], header: list[str] | None = None) -> str:
    """A model's TOML data as text, in the order of SECTIONS (``[model]`` a table, the rest
    arrays of tables); ``header`` lines are written first as comments."""
    lines = [f"# {h}".rstrip() for h in header or []]
    if lines:
        lines.append("")
    if "model" in data:
        lines.append("[model]")
        lines += [f"{_toml_key(k)} = {_toml_value(v)}" for k, v in data["model"].items()]
        lines.append("")
    for section in SECTIONS[1:]:
        for item in data.get(section, []):
            lines.append(f"[[{section}]]")
            lines += [f"{_toml_key(k)} = {_toml_value(v)}" for k, v in item.items()]
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------------------- RDF


class _Iris:
    def __init__(self, model: Model):
        self.base = model.base
        self.hubs = {h.name for h in model.hubs}
        self.links = {lk.name for lk in model.links}
        self.sats = {s.name for s in model.satellites}

    def __call__(self, *parts: str) -> URIRef:
        return URIRef(self.base + "/".join(quote(p, safe="") for p in parts))

    def source(self, s: str) -> URIRef:
        return self("source", s)

    def column(self, source: str, col: str) -> URIRef:
        return self("source", source, "column", col)

    def hub(self, h: str) -> URIRef:
        return self("hub", h)

    def link(self, lk: str) -> URIRef:
        return self("link", lk)

    def satellite(self, s: str) -> URIRef:
        return self("satellite", s)

    def parent(self, name: str) -> URIRef:
        """A satellite's parent: the hub or link of that name (a hub if neither exists)."""
        return self.link(name) if name in self.links and name not in self.hubs else self.hub(name)

    def attribute(self, kind: str, owner: str, attr: str) -> URIRef:
        return self(kind, owner, "attribute", attr)

    def target(self, qualified: str) -> URIRef:
        owner, attr = qualified.split(".")
        if owner in self.links and owner not in self.sats:
            return self.attribute("link", owner, attr)
        return self.attribute("satellite", owner, attr)

    def question(self, q: str) -> URIRef:
        return self("question", q)

    def person(self, p: str) -> URIRef:
        return self("person", p)


def model_graph(model: Model) -> Graph:
    """The model as RDF, one to one (the ``mdl:`` vocabulary, ``ontology/model.ttl``). A name
    that refers to nothing declared becomes an IRI with no type, which the shapes refuse."""
    g = Graph()
    g.bind("mdl", MDL)
    g.bind("mdm", MDM)
    g.bind("prov", PROV)
    g.bind("skos", SKOS)
    iri = _Iris(model)

    def column(source: str, col: str) -> URIRef:
        c = iri.column(source, col)
        g.add((c, RDF.type, MDL.Column))
        g.add((c, RDFS.label, Literal(col)))
        g.add((c, MDL.inSource, iri.source(source)))
        return c

    def normalised(node: URIRef, name: str | None) -> None:
        """A normaliser the model knows is its term; another name an IRI with no type."""
        if name is None:
            return
        term = _NORMALISER_TERMS.get(name)
        target = MDL[term] if term else iri("normaliser", name)
        if term:  # its type, as the vocabulary states it (the shapes read the model's graph)
            g.add((target, RDF.type, MDL.Normaliser))
        g.add((node, MDL.normalisedBy, target))

    def common(node: URIRef, e: Element) -> None:
        g.add((node, RDFS.label, Literal(e.name)))
        if e.why:
            g.add((node, MDL.evidence, Literal(e.why)))
        for q in e.answers:
            g.add((node, MDL.answers, iri.question(q)))
        if e.accepted_by:
            p = iri.person(e.accepted_by)
            g.add((p, RDF.type, PROV.Person))
            g.add((p, RDFS.label, Literal(e.accepted_by)))
            g.add((node, MDL.acceptedBy, p))
        if e.ask:
            g.add((node, MDL.openQuestion, Literal(e.ask)))
        if e.draft:
            g.add((node, MDL.draft, Literal(True)))

    def attributes(node: URIRef, kind: str, owner: str, source: str, attrs: dict[str, str],
                   personal: tuple[str, ...] = ()):  # fmt: skip
        for a, dt in attrs.items():
            an = iri.attribute(kind, owner, a)
            g.add((an, RDF.type, MDL.Attribute))
            g.add((an, RDFS.label, Literal(a)))
            if a in personal:
                g.add((an, MDL.personal, Literal(True)))
            if dt:
                g.add((an, MDL.datatype, Literal(dt)))
            g.add((an, MDL.column, column(source, a)))
            g.add((node, MDL.hasAttribute, an))

    for qid, text in model.questions.items():
        q = iri.question(qid)
        g.add((q, RDF.type, MDL.Question))
        g.add((q, SKOS.notation, Literal(qid)))
        g.add((q, RDFS.label, Literal(text)))

    for s in model.sources:
        n = iri.source(s.name)
        g.add((n, RDF.type, MDM.Source))
        common(n, s)
        g.add((n, MDL.file, Literal(s.file)))
        for c in s.record_id:
            g.add((n, MDL.recordId, column(s.name, c)))
            normalised(iri.column(s.name, c), s.normalise.get(c))
        if s.observed_at:
            g.add((n, MDL.observedAt, column(s.name, s.observed_at)))
        if s.versions:
            g.add((n, MDL.versionedBy, column(s.name, s.versions)))

    for h in model.hubs:
        n = iri.hub(h.name)
        g.add((n, RDF.type, MDL.Hub))
        common(n, h)
        parts = []
        for i, k in enumerate(h.business_key, start=1):
            g.add((n, MDL.businessKey, Literal(k)))
            part = iri("hub", h.name, "key", k)
            g.add((part, RDF.type, MDL.KeyPart))
            g.add((part, RDFS.label, Literal(k)))
            g.add((part, MDL.position, Literal(i, datatype=XSD.integer)))
            g.add((n, MDL.hasKeyPart, part))
            if k in h.personal:
                g.add((part, MDL.personal, Literal(True)))
            normalised(part, h.normalise.get(k))
            parts.append(part)
        for s in h.sources:
            g.add((n, MDL.source, iri.source(s)))
            # the key's columns in this source, in the key's order: one per part
            for part, c in zip(parts, h.columns_in(s), strict=False):
                col = column(s, c)
                g.add((n, MDL.keyColumn, col))
                g.add((part, MDL.partColumn, col))
        for c in h.when_key_missing:
            g.add((n, MDL.whenKeyMissing, Literal(c)))
        if h.entity:
            g.add((n, MDL.entityDefinition, Literal(h.entity)))
        for v in GOLDEN_VIEWS:  # the golden views Concilium keeps of the hub
            view = iri("hub", h.name, "view", v)
            g.add((view, RDF.type, MDM.View))
            g.add((view, RDFS.label, Literal(v)))
            g.add((n, MDL.goldenView, view))

    for lk in model.links:
        n = iri.link(lk.name)
        g.add((n, RDF.type, MDL.TransactionLink if lk.kind == "transaction" else MDL.Link))
        common(n, lk)
        g.add((n, MDL.source, iri.source(lk.source)))
        for i, (h, c) in enumerate(zip(lk.hubs, lk.columns, strict=True), start=1):
            r = iri("link", lk.name, "reference", str(i))
            g.add((r, RDF.type, MDL.Reference))
            g.add((r, MDL.position, Literal(i, datatype=XSD.integer)))
            g.add((r, MDL.hub, iri.hub(h)))
            g.add((r, MDL.column, column(lk.source, c)))
            for t in lk.refers_to.get(c, ()):
                ts, tc = t.split(".")
                g.add((r, MDL.refersTo, column(ts, tc)))
            normalised(r, lk.normalise.get(c))
            g.add((n, MDL.hasReference, r))
        attributes(n, "link", lk.name, lk.source, lk.payload, lk.personal)
        for part in row_grain(lk):
            if part.kind == "reference":
                g.add((n, MDL.oneRowPer, iri("link", lk.name, "reference", str(part.position))))
            else:
                g.add((n, MDL.oneRowPer, iri.attribute("link", lk.name, part.name)))

    for s in model.satellites:
        n = iri.satellite(s.name)
        g.add((n, RDF.type, MDL.Satellite))
        common(n, s)
        g.add((n, MDL.parent, iri.parent(s.parent)))
        g.add((n, MDL.source, iri.source(s.source)))
        attributes(n, "satellite", s.name, s.source, s.attributes, s.personal)
        for part in row_grain(s):
            if part.kind == "parent":
                g.add((n, MDL.oneRowPer, iri.parent(s.parent)))
            else:
                g.add((n, MDL.oneRowPer, iri.attribute("satellite", s.name, part.name)))

    for p in model.pits:
        n = iri("pit", p.hub)
        g.add((n, RDF.type, MDL.PointInTime))
        common(n, p)
        g.add((n, MDL.hub, iri.hub(p.hub)))

    for b in model.bridges:
        n = iri("bridge", b.name)
        g.add((n, RDF.type, MDL.Bridge))
        common(n, b)
        for lk in b.links:
            g.add((n, MDL.throughLink, iri.link(lk)))

    sats_of: dict[str, list[Satellite]] = {}
    for s in model.satellites:
        sats_of.setdefault(s.parent, []).append(s)

    def satellite_attributes(owner: str, col: str) -> list[URIRef]:
        return [iri.attribute("satellite", s.name, col) for s in sats_of.get(owner, [])
                if col in s.attributes]  # fmt: skip

    for dm in model.dimensions:
        n = iri("dimension", dm.name)
        g.add((n, RDF.type, MDL.Dimension))
        common(n, dm)
        g.add((n, MDL.dimensionOf, iri.hub(dm.hub)))
        g.add((n, MDL.goldenView, iri("hub", dm.hub, "view", dm.view)))
        g.add((n, MDL.history, Literal(dm.history)))
        g.add((n, MDL.materialized, Literal(dm.materialized)))
        # a column is every satellite attribute of the hub of that name, as the golden view
        # reconciles them; of none, an IRI with no type (the shapes refuse it)
        for c in dm.columns:
            for a in satellite_attributes(dm.hub, c) or [iri("hub", dm.hub, "attribute", c)]:
                g.add((n, MDL.projects, a))

    links = {lk.name: lk for lk in model.links}
    for f in model.facts:
        n = iri("fact", f.name)
        g.add((n, RDF.type, MDL.Fact))
        common(n, f)
        g.add((n, MDL.factOf, iri.link(f.link)))
        g.add((n, MDL.materialized, Literal(f.materialized)))
        lk = links.get(f.link)
        # a column is the link's payload column of that name, else its satellites' attribute
        # (``satellite.attribute``: that satellite's); of none, an IRI with no type
        for c in f.columns:
            owner, _, col = c.rpartition(".")
            if owner:
                found = [iri.attribute("satellite", owner, col)]
            elif lk is not None and col in lk.payload:
                found = [iri.attribute("link", f.link, col)]
            else:
                found = satellite_attributes(f.link, col) or [iri.attribute("link", f.link, col)]
            for a in found:
                g.add((n, MDL.projects, a))
        for r in fact_roles(model, f):
            u = iri("fact", f.name, "reference", str(r.position))
            g.add((u, RDF.type, MDL.DimensionRole))
            g.add((u, MDL.role, Literal(r.role)))
            g.add((u, MDL.reference, iri("link", f.link, "reference", str(r.position))))
            for dname in r.dimensions:
                g.add((u, MDL.dimension, iri("dimension", dname)))
            g.add((n, MDL.usesDimension, u))

    for m in model.metrics:
        n = iri("metric", m.name)
        g.add((n, RDF.type, MDL.Metric))
        common(n, m)
        g.add((n, MDL.answers, iri.question(m.question)))
        g.add((n, MDL.measure, iri.attribute(m.of_kind, m.of, m.column)))
        g.add((n, MDL.aggregation, Literal(m.agg)))
        if m.time:
            g.add((n, MDL.timeDimension, iri.attribute(m.of_kind, m.of, m.time)))
        if m.grain:
            g.add((n, MDL.timeGrain, Literal(m.grain)))
        for h in m.by:
            g.add((n, MDL.groupBy, iri.hub(h)))

    for c in model.checks:
        n = iri("check", c.target)
        g.add((n, RDF.type, MDL.Check))
        common(n, c)
        g.add((n, MDL.target, iri.target(c.target)))
        if c.datatype is not None:
            g.add((n, MDL.datatype, Literal(c.datatype)))
        if c.required is not None:
            g.add((n, MDL.required, Literal(c.required)))
        if c.unique is not None:
            g.add((n, MDL.unique, Literal(c.unique)))
        for v in c.values:
            g.add((n, MDL.allowedValue, Literal(v)))
    return g


# ---------------------------------------------------------------------------- checking

_KIND = {
    MDM.Source: "source",
    MDL.Hub: "hub",
    MDL.Link: "link",
    MDL.TransactionLink: "link",
    MDL.Satellite: "satellite",
    MDL.PointInTime: "point-in-time",
    MDL.Bridge: "bridge",
    MDL.Metric: "metric",
    MDL.Check: "check",
    MDL.Dimension: "dimension",
    MDL.Fact: "fact",
    MDL.DimensionRole: "role",
    MDL.Attribute: "attribute",
    MDL.Reference: "reference",
    MDL.KeyPart: "key part",
    MDL.Column: "column",
}


@dataclass
class CheckResult:
    """``violations``: what makes the model malformed, in plain words; ``open``: what the person
    still has to answer (asks, drafts) or accept."""

    violations: list[str]
    open: list[str]
    not_accepted: list[str]
    notes: list[str] = field(default_factory=list)  # what was not checked, and why

    @property
    def conforms(self) -> bool:
        return not self.violations


def _describe(g: Graph, node) -> str:
    """A node in words: "hub 'member'", "attribute 'phone' of satellite 'member_members'"."""
    if isinstance(node, Literal):
        return repr(str(node))
    label = g.value(node, RDFS.label)
    kinds = [_KIND[t] for t in g.objects(node, RDF.type) if t in _KIND]
    if not kinds:
        return repr(label or str(node).rstrip("/").rsplit("/", 1)[-1])
    kind = kinds[0]
    if kind == "attribute":
        owner = g.value(predicate=MDL.hasAttribute, object=node)
        return (
            f"attribute {str(label)!r} of {_describe(g, owner)}"
            if owner
            else f"attribute {str(label)!r}"
        )
    if kind == "reference":
        owner = g.value(predicate=MDL.hasReference, object=node)
        pos = g.value(node, MDL.position)
        return f"reference {pos} of {_describe(g, owner)}"
    if kind == "role":
        owner = g.value(predicate=MDL.usesDimension, object=node)
        return f"role {str(g.value(node, MDL.role))!r} of {_describe(g, owner)}"
    if kind == "column":
        src = g.value(node, MDL.inSource)
        name = src.rstrip("/").rsplit("/", 1)[-1] if src else "?"
        return f"column {str(label)!r} of source {name!r}"
    return f"{kind} {str(label)!r}"


def check_graph(g: Graph) -> list[str]:
    """The model shapes' violations of a model's RDF form, in plain words."""
    from pyshacl import validate as shacl_validate

    from .ontology import model_shapes_graph, model_vocabulary_graph

    _, report, _ = shacl_validate(
        g,
        shacl_graph=model_shapes_graph(),
        ont_graph=model_vocabulary_graph(),
        inference="none",
    )
    sh = Namespace("http://www.w3.org/ns/shacl#")
    found = set()
    # the report's own results only: a nested shape's details (sh:detail) repeat them
    reports = list(report.subjects(RDF.type, sh.ValidationReport))
    for r in (x for rep in reports for x in report.objects(rep, sh.result)):
        focus = report.value(r, sh.focusNode)
        msg = str(report.value(r, sh.resultMessage) or "does not conform")
        value = report.value(r, sh.value)
        text = f"{_describe(g, focus)}: {msg}"
        if value is not None and value != focus and not isinstance(value, BNode):
            text += f" ({_describe(g, value)})"
        found.add(text)
    return sorted(found)


def _used_columns(model: Model) -> dict[str, list[tuple[str, str]]]:
    """Per source, the columns the model names in it: (column, what names it)."""
    used: dict[str, list[tuple[str, str]]] = {s.name: [] for s in model.sources}

    def add(src: str, col: str, what: str) -> None:
        used.setdefault(src, []).append((col, what))

    for s in model.sources:
        for c in s.record_id:
            add(s.name, c, f"source {s.name!r}: has a record id that is not a column of its file")
        if s.observed_at:
            add(
                s.name,
                s.observed_at,
                f"source {s.name!r}: has an observed_at that is not a column of its file",
            )
    for h in model.hubs:
        for src in h.sources:
            for c in h.columns_in(src):
                add(src, c, f"hub {h.name!r}: names a key column that is not a column of its file")
            for c in h.when_key_missing:
                add(
                    src,
                    c,
                    f"hub {h.name!r}: names a column for a missing key that is not a column of "
                    "its file",
                )
    for lk in model.links:
        for c in lk.columns:
            add(lk.source, c, f"link {lk.name!r}: names a column that is not a column of its file")
        for c in lk.payload:
            add(
                lk.source,
                c,
                f"attribute {c!r} of link {lk.name!r}: is not a column of its source's file",
            )
        for targets in lk.refers_to.values():
            for t in targets:
                src, _, c = t.partition(".")
                add(src, c, f"link {lk.name!r}: refers to a column that is not in its file")
    for sat in model.satellites:
        for c in sat.attributes:
            add(
                sat.source,
                c,
                f"attribute {c!r} of satellite {sat.name!r}: is not a column of its source's file",
            )
    return used


def check_columns(model: Model, data_dir: str | Path | None = None) -> tuple[list[str], list[str]]:
    """The columns the model names that its source files do not have (only their headers are
    read: no value), and notes on the files that could not be read. Each source's file is its
    path in the model (relative to the model file), or, with ``data_dir``, the file of that
    name in ``data_dir``. A column whose name is not plain is named through the source's
    ``columns`` table."""
    from .profile import _PLAIN, header_names

    used = _used_columns(model)
    violations, notes = [], []
    for s in model.sources:
        path = Path(data_dir) / Path(s.file).name if data_dir else model.source_path(s)
        try:
            headers = header_names(path)
        except (ValueError, OSError):
            notes.append(
                f"source {s.name!r}: its file {path} was not found, so its columns were not "
                "checked" + ("" if data_dir else " (--data DIR names where the files are)")
            )
            continue
        have = {h for h in headers if _PLAIN.match(h)}
        for plain, original in s.columns.items():
            if original in headers:
                have.add(plain)
            else:
                violations.append(
                    f"source {s.name!r}: maps {plain} to {original!r}, which its file does not have"
                )
        for col, what in used.get(s.name, []):
            if col not in have:
                violations.append(f"{what} ({col!r} in {Path(s.file).name})")
    return sorted(set(violations)), notes


def check_model(
    model: Model, *, data: bool | str | Path | None = None, graph: Graph | None = None
) -> CheckResult:
    """Validate the model's RDF form against the model shapes (see the module text), and the
    names its generated project would give (``model_dbt.name_collisions``: no two elements may
    give one dbt or MetricFlow name). With ``data`` (True: the files at the model's paths; a
    directory: the files of those names in it), also the columns it names against the files'
    headers (``check_columns``)."""
    from .model_dbt import name_collisions

    g = graph if graph is not None else model_graph(model)
    found = set(check_graph(g))
    # the names the generated project would give: two elements must not give one (issue #35)
    found |= set(name_collisions(model))
    notes: list[str] = []
    if data:
        bad, notes = check_columns(model, None if data is True else data)
        found |= set(bad)
    open_: list[str] = []
    not_accepted: list[str] = []
    for kind, e in model.elements():
        if e.ask:
            open_.append(f"{kind} {e.name!r}: {e.ask}")
        if e.draft:
            open_.append(
                f"{kind} {e.name!r} is a draft: the person confirms it answers what was asked "
                "(then removes draft = true)"
            )
        if not e.accepted_by:
            not_accepted.append(f"{kind} {e.name!r}")
    return CheckResult(sorted(found), open_, not_accepted, notes)


def format_check(model: Model, result: CheckResult) -> str:
    lines = []
    if result.violations:
        lines.append(f"The model {model.name!r} is not well formed ({len(result.violations)}):")
        lines += [f"  - {v}" for v in result.violations]
    else:
        lines.append(f"The model {model.name!r} is well formed (the model shapes hold).")
    if result.notes:
        lines += [f"Note: {n}" for n in result.notes]
    if result.open:
        lines.append(f"Open questions for the person ({len(result.open)}):")
        lines += [f"  - {o}" for o in result.open]
    if result.not_accepted:
        n = len(model.elements())
        lines.append(
            f"Not yet accepted by a person: {len(result.not_accepted)} of {n} elements "
            "(the person sets accepted_by on each one they accept)."
        )
    return "\n".join(lines)
