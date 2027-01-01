"""The model's entity types, and loading its source files into one Concilium store.

Each hub of the model (``model.toml``) is an entity type that Concilium reconciles, and each
link is one too: a type whose records are the link's rows, each its own entity, with a
reference from each of its columns to the hub it points to. The definitions are derived from
the model, so they cannot drift from it; ``concilium model entities`` writes them as
``<type>.entity.toml`` files (``entity = "..."`` on a hub names another file), and a test
checks that the files in ``examples/library`` are the derivation.

How a hub becomes a type:

- its records are the rows of each of its sources (of a transaction source, the source of a
  transaction link that joins the hub: one record per distinct key, ``<source>:<key>``, so an
  item on 500 invoice lines is one record), under one layout: ``record_id`` (the
  source's record id), ``source`` (the source's name), ``observed_at`` (the source's), the
  business key (each source's key columns, named as the key), the columns of
  ``when_key_missing`` and every satellite attribute of the hub (empty for a source whose
  satellite does not have it);
- it matches on the business key in the engine's normal form (``kind = "normalised"``; a key
  part with ``normalise = "id"`` in the identifier normal form, the normaliser step ``id``), and on
  the ``when_key_missing`` columns for a record that has no key; the same columns raise a
  possible duplicate for a person when both records have keys that differ (a candidate rule):
  the model's evidence that they identify a record is a reason to ask, never to merge;
- its attributes are its satellites' (``source_precedence`` in the hub's order of sources, then
  ``most_recent``), with their datatypes; a hub with no satellite keeps its business key as its
  one attribute (an entity type needs one);
- it keeps versions (``[intake] versions = true``) when one of its sources does (``versions``).

How a link becomes a type: its records are its source's rows; the record id column is its key
(each row its own entity); its payload are its attributes (``most_recent``); and each of its
columns refers to the hub it points to, by record id when ``refers_to`` names record id columns
of that hub's sources (in the identifier normal form when the link's ``normalise`` says so), by
business key otherwise (the column compared as the hub's key is). Its ``<type>__references`` view then says, for
each row, which entity of the hub it points to, or why it points to none.

Every type has one view, ``current``.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

from .backend import DuckDBBackend, quote_ident, quote_literal
from .config import ConfigError, EntityType
from .model import GOLDEN_VIEWS, KEY_NORMALISERS, Hub, Link, Model, _toml_key, _toml_value

FIELDS = {"record_id": "record_id", "source": "source", "observed_at": "observed_at"}
HEADER = (
    "Generated from {model} by `concilium model entities`: do not edit it here; edit the model",
    "and generate it again (a test checks that the two agree). See docs/modelling.md.",
)


def _source(model: Model, name: str):
    return next(s for s in model.sources if s.name == name)


def _one_record_id(model: Model, source: str, what: str) -> str:
    s = _source(model, source)
    if len(s.record_id) != 1:
        raise ConfigError(
            f"{what}: source {source!r} has a record id of {len(s.record_id)} columns; an "
            "entity type needs one"
        )
    return s.record_id[0]


def _normalisers(fields: dict[str, str]) -> dict[str, Any]:
    """The ``[normalisers]`` and ``[normalise.fields]`` of a definition whose fields are
    compared in a normal form the model names (``KEY_NORMALISERS``); none for the defaults."""
    if not fields:
        return {}
    unknown = sorted(set(fields.values()) - set(KEY_NORMALISERS))
    if unknown:
        raise ConfigError(
            f"normalise: {', '.join(map(repr, unknown))}; the model knows "
            f"{', '.join(KEY_NORMALISERS)}"
        )
    return {
        "normalisers": {n: list(KEY_NORMALISERS[n]) for n in sorted(set(fields.values()))},
        "normalise": {"fields": dict(fields)},
    }


def _hub_definition(model: Model, hub: Hub) -> dict[str, Any]:
    if not hub.sources:
        raise ConfigError(f"hub {hub.name!r}: names no source, so it has no records")
    for s in hub.sources:
        _one_record_id(model, s, f"hub {hub.name!r}")
    attrs: dict[str, dict[str, Any]] = {}
    types: dict[str, str] = {}
    for sat in model.satellites:
        if sat.parent != hub.name:
            continue
        for a, dt in sat.attributes.items():
            if a in types and types[a] != dt:
                raise ConfigError(
                    f"hub {hub.name!r}: attribute {a!r} is {types[a]} in one satellite and {dt} "
                    f"in {sat.name!r}"
                )
            types[a] = dt
            spec: dict[str, Any] = {"survivorship": ["source_precedence", "most_recent"]}
            if dt != "text":
                spec["datatype"] = dt
            attrs.setdefault(a, spec)
    if not attrs:  # no satellite yet: the key is what the type shows
        attrs = {k: {"survivorship": ["most_recent"]} for k in hub.business_key}
    key = list(hub.business_key)
    d: dict[str, Any] = {
        "entity": {"name": hub.name},
        "fields": dict(FIELDS),
        "key": {"fields": key},
        "sources": {"precedence": list(hub.sources)},
        **_normalisers({k: hub.normalise[k] for k in key if k in hub.normalise}),
        "match_rules": [{"name": "-".join(key), "kind": "normalised", "fields": key}],
    }
    if hub.when_key_missing:
        cols = list(hub.when_key_missing)
        rule = "-".join(cols)
        d["match_rules"].append(
            {"name": rule, "kind": "normalised", "fields": cols, "when_key_missing": True}
        )
        d["candidate_rules"] = [{"name": f"same-{rule}", "kind": "normalised", "fields": cols}]
    d["attributes"] = attrs
    if any(_source(model, s).versions for s in hub.sources):
        d["intake"] = {"versions": True}
    d["views"] = [{"name": v} for v in GOLDEN_VIEWS]  # what a dimension projects
    return d


def _reference_by(model: Model, link: Link, column: str, hub: Hub) -> str:
    targets = link.refers_to.get(column, ())
    if not targets:
        if len(hub.business_key) != 1:
            raise ConfigError(
                f"link {link.name!r}: column {column!r} points to hub {hub.name!r}, whose key "
                f"has {len(hub.business_key)} columns; give refers_to"
            )
        return "key"
    for t in targets:
        src, col = t.split(".")
        if src not in hub.sources or _source(model, src).record_id != (col,):
            raise ConfigError(
                f"link {link.name!r}: refers_to {t!r} is not the record id of a source of hub "
                f"{hub.name!r} ({', '.join(hub.sources)})"
            )
    return "record_id"


def _link_definition(model: Model, link: Link) -> dict[str, Any]:
    rid = _one_record_id(model, link.source, f"link {link.name!r}")
    hubs = {h.name: h for h in model.hubs}
    attrs: dict[str, dict[str, Any]] = {}
    for a, dt in link.payload.items():
        spec: dict[str, Any] = {"survivorship": ["most_recent"]}
        if dt != "text":
            spec["datatype"] = dt
        attrs[a] = spec
    if not attrs:
        attrs = {rid: {"survivorship": ["most_recent"]}}
    refs: dict[str, dict[str, Any]] = {}
    fields: dict[str, str] = {}  # a column that holds a hub's key: compared as that key is
    for col, hub in zip(link.columns, link.hubs, strict=True):
        by = _reference_by(model, link, col, hubs[hub])
        refs[col] = {"type": hub, "by": by}
        if by == "key" and hubs[hub].normalise.get(hubs[hub].business_key[0]):
            fields[col] = hubs[hub].normalise[hubs[hub].business_key[0]]
        elif by == "record_id" and link.normalise.get(col):
            refs[col]["normalise"] = link.normalise[col]
    d: dict[str, Any] = {
        "entity": {"name": link.name},
        "fields": dict(FIELDS),
        "key": {"fields": [rid]},
        "sources": {"precedence": [link.source]},
        **_normalisers(fields),
        "match_rules": [{"name": rid, "kind": "exact", "fields": [rid]}],
        "attributes": attrs,
        "references": refs,
    }
    if _source(model, link.source).versions:
        d["intake"] = {"versions": True}
    d["views"] = [{"name": "current"}]
    return d


def entity_definitions(model: Model) -> dict[str, dict[str, Any]]:
    """Each hub's and link's entity type definition (``EntityType.from_dict`` data), hubs
    first, in the model's order. Each is checked by ``EntityType.from_dict``."""
    out: dict[str, dict[str, Any]] = {}
    for h in model.hubs:
        out[h.name] = _hub_definition(model, h)
    for lk in model.links:
        if lk.name in out:
            raise ConfigError(f"link {lk.name!r} has the name of a hub")
        out[lk.name] = _link_definition(model, lk)
    for d in out.values():
        EntityType.from_dict(d)
    return out


def definition_files(model: Model) -> dict[str, str]:
    """Per type, its file name (relative to the model's directory) and its TOML text."""
    hubs = {h.name: h for h in model.hubs}
    name = model.path.name if model.path else "the model"
    out = {}
    for t, d in entity_definitions(model).items():
        file = hubs[t].entity if t in hubs and hubs[t].entity else f"{t}.entity.toml"
        out[file] = dump_entity(d, [h.format(model=name) for h in HEADER])
    return out


def dump_entity(d: dict[str, Any], header: Iterable[str] = ()) -> str:
    """An entity definition as TOML: tables, ``[attributes.<name>]`` and
    ``[references.<field>]`` tables, and arrays of tables for the rules and views."""
    lines = [f"# {h}".rstrip() for h in header]
    if lines:
        lines.append("")
    for section, v in d.items():
        if isinstance(v, list):
            for item in v:
                lines.append(f"[[{section}]]")
                lines += [f"{_toml_key(k)} = {_toml_value(x)}" for k, x in item.items()]
                lines.append("")
        elif section in ("attributes", "references"):
            for name, spec in v.items():
                lines.append(f"[{section}.{_toml_key(name)}]")
                lines += [f"{_toml_key(k)} = {_toml_value(x)}" for k, x in spec.items()]
                lines.append("")
        else:
            lines.append(f"[{section}]")
            lines += [f"{_toml_key(k)} = {_toml_value(x)}" for k, x in v.items()]
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------------------- loading


def transaction_source(model: Model, hub: Hub, source: str) -> bool:
    """A source of the hub that is not its master file: the source of a transaction link that
    joins the hub, whose rows are events (each names a key, many rows one key), its key not
    the source's record id."""
    s = _source(model, source)
    if hub.columns_in(source) == s.record_id:
        return False
    return any(
        lk.kind == "transaction" and lk.source == source and hub.name in lk.hubs
        for lk in model.links
    )


def _select(model: Model, t: str, et: EntityType, source: str, relation: str, have: set[str]):
    """One source's rows in the type's layout (each column once; NULL where the source does
    not give it). A hub's transaction source (``transaction_source``) gives one record per
    distinct key instead: record id ``<source>:<key>``, its latest observed_at, and each other
    column as on its latest row."""
    s = _source(model, source)
    hubs = {h.name: h for h in model.hubs}

    def col(c: str | None) -> str:
        if c is None:
            return "CAST(NULL AS VARCHAR)"
        real = s.columns.get(c, c)  # a plain name for a column whose name is not plain
        if real not in have:
            raise ConfigError(f"type {t!r}: the file of source {source!r} has no column {c!r}")
        return f"CAST({quote_ident(real)} AS VARCHAR)"

    out: dict[str, str] = {
        "record_id": col(s.record_id[0]),
        "source": quote_literal(source),
        "observed_at": col(s.observed_at),
    }
    if t in hubs:
        h = hubs[t]
        for k, c in zip(h.business_key, h.columns_in(source), strict=True):
            out[k] = col(c)
        own = set(h.when_key_missing)
        for sat in model.satellites:
            if sat.parent == t and sat.source == source:
                own |= set(sat.attributes)
    else:
        own = set(et.input_columns())
    for c in et.input_columns():
        if c not in out:
            out[c] = col(c) if c in own else "CAST(NULL AS VARCHAR)"
    if t in hubs and transaction_source(model, hubs[t], source):
        return _distinct_keys(source, hubs[t].business_key, out, relation)
    cols = ", ".join(f"{v} AS {quote_ident(k)}" for k, v in out.items())
    return f"SELECT {cols} FROM {relation}"


def _distinct_keys(source: str, key: tuple[str, ...], out: dict[str, str], relation: str) -> str:
    """One record per distinct key of a transaction source (rows without the key name no
    record of the hub): its record id ``<source>:<key>``, its latest observed_at, each other
    column from its latest row (then the greatest record id)."""
    clean = {k: f"NULLIF(TRIM({out[k]}), '')" for k in key}
    rows = ", ".join(
        [f"{v} AS {quote_ident(k)}" for k, v in out.items() if k not in clean]
        + [f"{v} AS {quote_ident(k)}" for k, v in clean.items()]
    )
    keys = ", ".join(quote_ident(k) for k in key)
    rid = f"{quote_literal(source + ':')} || CONCAT_WS('|', {keys})"
    order = "[r.observed_at, r.record_id]"
    cols = [f"{rid} AS record_id", f"{quote_literal(source)} AS source"]
    cols.append("MAX(r.observed_at) AS observed_at")
    for k in out:
        if k in ("record_id", "source", "observed_at"):
            continue
        q = f"r.{quote_ident(k)}"
        cols.append(
            f"{q} AS {quote_ident(k)}"
            if k in clean
            else f"ARG_MAX({q}, {order}) AS {quote_ident(k)}"
        )
    present = " AND ".join(f"{quote_ident(k)} IS NOT NULL" for k in key)
    return (
        f"SELECT {', '.join(cols)} FROM (SELECT {rows} FROM {relation}) r WHERE {present} "
        f"GROUP BY {keys}"
    )


def load(
    model: Model,
    db: DuckDBBackend,
    *,
    definition_changed: str = "refuse",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Load every source file of the model into one store: each hub's and link's type, hubs
    first (so that the links' references find them), each with ``load_batch`` (it replaces the
    type's records and keeps people's decisions). Every type's records are read and checked
    (a record id that two sources of a type use is refused) before anything is written.
    Returns the engines, by type."""
    from .engine import Engine

    base = model.base_dir or Path(".")
    relations: dict[str, tuple[str, set[str]]] = {}
    engines: dict[str, Any] = {}
    try:
        for i, s in enumerate(model.sources):
            rel = db.source_relation(base / s.file, name=f"tmp_model_source_{i}")
            relations[s.name] = (rel, set(db.columns(rel)))
        plans = []  # every type is checked before anything is written
        for t, d in entity_definitions(model).items():
            et = EntityType.from_dict(d)
            sources = d["sources"]["precedence"]
            union = " UNION ALL ".join(_select(model, t, et, s, *relations[s]) for s in sources)
            if db.query(
                f"SELECT record_id FROM ({union}) u GROUP BY record_id HAVING "
                "COUNT(DISTINCT source) > 1 LIMIT 1"
            ):
                raise ConfigError(
                    f"type {t!r}: a record id is used by two of its sources "
                    f"({', '.join(sources)}); record ids must differ between them"
                )
            plans.append((t, et, union))
        for t, et, union in plans:
            e = Engine(et, db, definition_changed=definition_changed)
            table = f"tmp_model_{t}"
            db.create_table(table, union, temp=True)
            try:
                e.load_batch(table, now=now)
            finally:
                db.drop_table(table)
            engines[t] = e
    finally:
        for rel, _ in relations.values():
            db.drop_table(rel)
    return engines


def summary(engines: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Counts per type, and the references that resolve to no entity, by status (no values)."""
    out: dict[str, dict[str, Any]] = {}
    for t, e in engines.items():
        st = e.stats()
        row = {k: st[k] for k in ("records", "entities", "open_conflicts", "open_candidates")}
        if e.et.versions:
            row["record_versions"] = len(e.record_versions())
        if e.et.references:
            refs = e.references()
            row["references"] = len(refs)
            bad: dict[str, int] = {}
            for r in refs:
                if r["status"] != "resolved":
                    bad[r["status"]] = bad.get(r["status"], 0) + 1
            row["unresolved_references"] = bad
        out[t] = row
    return out
