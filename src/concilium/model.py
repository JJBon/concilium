"""The model file (``model.toml``): a Data Vault model of several sources, kept as code.

    concilium model suggest FILE... [--questions questions.md] [--out model.toml]
    concilium model check model.toml [--rdf model.ttl]

One file per subject area (see docs/modelling.md): ``[model]``, then ``[[sources]]``,
``[[hubs]]``, ``[[links]]``, ``[[satellites]]``, ``[[business_vault]]``, ``[[metrics]]`` and
``[[checks]]``. Every element carries ``why``: the measured fact or the question that supports
it (MQ05). ``ask`` is an open question for the person; ``draft = true`` marks a metric drafted
from a question, whose meaning no profile can measure; ``accepted_by`` is typed by the person who
accepted the element.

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
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

from rdflib import BNode, Graph, Literal, Namespace, URIRef
from rdflib.namespace import RDF, RDFS, SKOS, XSD

from .config import IDENT, ConfigError
from .ontology import MDL, MDM, PROV

DATATYPE = re.compile(
    r"^(text|integer|bigint|double|boolean|date|timestamp|decimal\([1-9][0-9]?,[0-9][0-9]?\))$"
)
AGGREGATIONS = ("count", "count_distinct", "sum", "average", "min", "max", "median", "sum_boolean")
LINK_KINDS = ("relationship", "transaction")
GRAINS = ("day", "week", "month", "quarter", "year")
SECTIONS = (
    "model",
    "sources",
    "hubs",
    "links",
    "satellites",
    "business_vault",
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


@dataclass(frozen=True, kw_only=True)
class Hub(Element):
    business_key: tuple[str, ...]
    sources: tuple[str, ...] = ()
    key_columns: dict[str, tuple[str, ...]] = field(default_factory=dict)
    when_key_missing: tuple[str, ...] = ()
    entity: str | None = None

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


@dataclass(frozen=True, kw_only=True)
class Satellite(Element):
    parent: str
    source: str
    attributes: dict[str, str]


@dataclass(frozen=True, kw_only=True)
class PointInTime(Element):
    hub: str


@dataclass(frozen=True, kw_only=True)
class Bridge(Element):
    links: tuple[str, ...]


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

    def elements(self) -> list[tuple[str, Element]]:
        out: list[tuple[str, Element]] = []
        for kind, items in (
            ("source", self.sources),
            ("hub", self.hubs),
            ("link", self.links),
            ("satellite", self.satellites),
            ("point-in-time", self.pits),
            ("bridge", self.bridges),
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
            questions = parse_questions(qp.read_text(encoding="utf-8"))
        except OSError:
            raise ConfigError(f"[model] questions: cannot read {qfile!r}") from None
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
    _keys(d, w, {"name", "file", "record_id"}, {"observed_at"} | _COMMON)
    return Source(
        file=_str(d["file"], f"{w} file"),
        record_id=_names(d["record_id"], f"{w} record_id"),
        observed_at=_name(d["observed_at"], f"{w} observed_at") if "observed_at" in d else None,
        **_common(d, w),
    )


def _hub(d: dict, i: int) -> Hub:
    w = _where("hubs", d, i)
    _keys(
        d,
        w,
        {"name", "business_key"},
        {"sources", "key_columns", "when_key_missing", "entity"} | _COMMON,
    )
    kc = d.get("key_columns", {})
    if not isinstance(kc, dict):
        raise ConfigError(f"{w} key_columns: a table, source = [columns]")
    return Hub(
        business_key=_names(d["business_key"], f"{w} business_key"),
        sources=_names(d.get("sources", []), f"{w} sources"),
        key_columns={
            _name(k, f"{w} key_columns"): _names(v, f"{w} key_columns.{k}") for k, v in kc.items()
        },
        when_key_missing=_names(d.get("when_key_missing", []), f"{w} when_key_missing"),
        entity=_str(d["entity"], f"{w} entity") if "entity" in d else None,
        **_common(d, w),
    )


def _datatypes(v: Any, where: str) -> dict[str, str]:
    if not isinstance(v, dict):
        raise ConfigError(f'{where}: a table, column = "datatype"')
    return {_name(k, where): _str(t, f"{where}.{k}").strip() for k, t in v.items()}


def _link(d: dict, i: int) -> Link:
    w = _where("links", d, i)
    _keys(d, w, {"name", "hubs", "from"}, {"kind", "payload", "refers_to"} | _COMMON)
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
    return Link(
        hubs=hubs,
        kind=kind,
        source=_name(fr["source"], f"{w} from.source"),
        columns=cols,
        refers_to=refers,
        payload=_datatypes(d.get("payload", {}), f"{w} payload"),
        **_common(d, w),
    )


def _satellite(d: dict, i: int) -> Satellite:
    w = _where("satellites", d, i)
    _keys(d, w, {"name", "parent", "source", "attributes"}, _COMMON)
    return Satellite(
        parent=_name(d["parent"], f"{w} parent"),
        source=_name(d["source"], f"{w} source"),
        attributes=_datatypes(d["attributes"], f"{w} attributes"),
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
        datatype=_str(d["datatype"], f"{w} datatype").strip() if "datatype" in d else None,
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

    def attributes(node: URIRef, kind: str, owner: str, source: str, attrs: dict[str, str]):
        for a, dt in attrs.items():
            an = iri.attribute(kind, owner, a)
            g.add((an, RDF.type, MDL.Attribute))
            g.add((an, RDFS.label, Literal(a)))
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
        if s.observed_at:
            g.add((n, MDL.observedAt, column(s.name, s.observed_at)))

    for h in model.hubs:
        n = iri.hub(h.name)
        g.add((n, RDF.type, MDL.Hub))
        common(n, h)
        for k in h.business_key:
            g.add((n, MDL.businessKey, Literal(k)))
        for s in h.sources:
            g.add((n, MDL.source, iri.source(s)))
            for c in h.columns_in(s):
                g.add((n, MDL.keyColumn, column(s, c)))
        for c in h.when_key_missing:
            g.add((n, MDL.whenKeyMissing, Literal(c)))
        if h.entity:
            g.add((n, MDL.entityDefinition, Literal(h.entity)))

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
            g.add((n, MDL.hasReference, r))
        attributes(n, "link", lk.name, lk.source, lk.payload)

    for s in model.satellites:
        n = iri.satellite(s.name)
        g.add((n, RDF.type, MDL.Satellite))
        common(n, s)
        g.add((n, MDL.parent, iri.parent(s.parent)))
        g.add((n, MDL.source, iri.source(s.source)))
        attributes(n, "satellite", s.name, s.source, s.attributes)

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
    MDL.Attribute: "attribute",
    MDL.Reference: "reference",
    MDL.Column: "column",
}


@dataclass
class CheckResult:
    """``violations``: what makes the model malformed, in plain words; ``open``: what the person
    still has to answer (asks, drafts) or accept."""

    violations: list[str]
    open: list[str]
    not_accepted: list[str]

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
    if kind == "column":
        src = g.value(node, MDL.inSource)
        name = src.rstrip("/").rsplit("/", 1)[-1] if src else "?"
        return f"column {str(label)!r} of source {name!r}"
    return f"{kind} {str(label)!r}"


def check_model(model: Model) -> CheckResult:
    """Validate the model's RDF form against the model shapes (see the module text)."""
    from pyshacl import validate as shacl_validate

    from .ontology import model_shapes_graph, model_vocabulary_graph

    g = model_graph(model)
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
    return CheckResult(sorted(found), open_, not_accepted)


def format_check(model: Model, result: CheckResult) -> str:
    lines = []
    if result.violations:
        lines.append(f"The model {model.name!r} is not well formed ({len(result.violations)}):")
        lines += [f"  - {v}" for v in result.violations]
    else:
        lines.append(f"The model {model.name!r} is well formed (the model shapes hold).")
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
