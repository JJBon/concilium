"""Check a dbt project against the model it was generated from (phase 3, step 5b of the design).

    concilium model check model.toml --dbt DIR [--parse] [--tests]

dbt writes ``target/manifest.json`` when it parses the project (``dbt parse``, or any build),
and ``target/run_results.json`` after a run. ``manifest_graph`` maps the project's own models,
their columns, its sources and its data tests onto RDF (the small ``dbt:`` vocabulary in
``ontology/dbt.ttl``), each joined to the model element it implements through its
``meta.concilium`` IRI, and the last run's status and failure count of each node (counts, never
a row). ``check_dbt`` joins that graph with the model's own RDF form (``model.model_graph``, of
the elements a generation takes: ``model_dbt.plan``) and validates it with the shapes in
``ontology/dbt-shapes.ttl``: every hub, link, satellite and point-in-time table has its one dbt
model with its tests, every attribute its column in the contract type the model declares, every
check its tests, and every dbt node traces back to an element of the model. A hand edit that
drops a test or a column, or adds a model the model does not have, is named.

Nodes of other packages (datavault4dbt, the shim) are not the project's and are not mapped.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.namespace import RDF, XSD

from .datatypes import sql_type
from .model import MDL, Link, Model, _describe, model_graph

DBT = Namespace("https://w3id.org/concilium/dbt#")
SH = Namespace("http://www.w3.org/ns/shacl#")
# meta.concilium_time: the time kinds of ontology/model.ttl (their skos:notation)
TIME_KINDS = {
    "load_time": MDL.LoadTime,
    "business_time": MDL.BusinessTime,
    "processing_time": MDL.ProcessingTime,
}
_NODE = "urn:concilium:dbt:"


def _iri(unique_id: str, *more: str) -> URIRef:
    return URIRef(_NODE + "/".join(quote(x, safe="") for x in (unique_id, *more)))


def _meta(node: dict) -> dict:
    cfg = node.get("config") or {}
    return {**(node.get("meta") or {}), **(cfg.get("meta") or {})}


def _type(t: str | None) -> str | None:
    return " ".join(t.upper().replace(", ", ",").split()).replace(",", ", ") if t else None


def _instant(x: Any) -> str:
    """A deprecation date as one text: in UTC with its offset; one written without an offset
    (which dbt reads in the local time) says so."""
    from datetime import UTC, datetime

    try:
        d = datetime.fromisoformat(str(x))
    except ValueError:
        return str(x)
    if d.tzinfo is None:
        return d.isoformat() + " (no UTC offset: read in the local time)"
    return d.astimezone(UTC).isoformat()


def manifest_graph(manifest: dict, run_results: dict | None = None) -> Graph:
    """The project's models, columns, sources and tests as RDF (see the module text)."""
    g = Graph()
    g.bind("dbt", DBT)
    project = manifest.get("metadata", {}).get("project_name")
    nodes = {**manifest.get("nodes", {}), **manifest.get("sources", {})}
    mine = {
        uid: n
        for uid, n in nodes.items()
        if n.get("package_name") == project
        and n.get("resource_type") in ("model", "test", "source", "seed")
    }
    status = {}
    for r in (run_results or {}).get("results", []):
        status[r["unique_id"]] = (r.get("status"), r.get("failures"))

    def implements(subject: URIRef, meta: dict) -> None:
        if meta.get("concilium"):
            g.add((subject, DBT.implements, URIRef(str(meta["concilium"]))))
        if meta.get("concilium_role"):
            g.add((subject, DBT.role, Literal(str(meta["concilium_role"]))))
        if meta.get("concilium_time"):  # which time a history answers for (issue #34)
            kind = TIME_KINDS.get(str(meta["concilium_time"]))
            g.add((subject, DBT.timeKind, kind or Literal(str(meta["concilium_time"]))))

    for uid, n in sorted(mine.items()):
        s = _iri(uid)
        kind = n["resource_type"]
        g.add((s, RDF.type, {"model": DBT.Model, "test": DBT.Test, "source": DBT.Source,
                             "seed": DBT.Seed}[kind]))  # fmt: skip
        g.add((s, DBT.name, Literal(n["name"])))
        # dbt writes the path with backslashes on Windows: forward slashes, the same everywhere
        file = str(n.get("original_file_path", "")).replace("\\", "/")
        g.add((s, DBT.file, Literal(file)))
        implements(s, _meta(n))
        if uid in status:
            st, fails = status[uid]
            g.add((s, DBT.status, Literal(str(st))))
            if fails is not None:
                g.add((s, DBT.failures, Literal(int(fails), datatype=XSD.integer)))
        cfg = n.get("config") or {}
        if kind == "model":
            g.add((s, DBT.materialized, Literal(cfg.get("materialized", ""))))
            g.add((s, DBT.relation, Literal(str(n.get("alias") or n["name"]))))
            if n.get("version") is not None:  # a model version (an information mart's)
                g.add((s, DBT.version, Literal(str(n["version"]))))
                if n.get("latest_version") is not None:
                    g.add((s, DBT.latestVersion, Literal(str(n["latest_version"]))))
                if n.get("deprecation_date"):
                    g.add((s, DBT.deprecationDate, Literal(_instant(n["deprecation_date"]))))
            enforced = bool((cfg.get("contract") or {}).get("enforced"))
            g.add((s, DBT.contractEnforced, Literal(enforced)))
            for d in (n.get("depends_on") or {}).get("nodes", []):
                if d in mine:
                    g.add((s, DBT.dependsOn, _iri(d)))
            for cname, c in (n.get("columns") or {}).items():
                col = _iri(uid, "column", cname)
                g.add((col, RDF.type, DBT.Column))
                g.add((col, DBT.name, Literal(cname)))
                g.add((s, DBT.hasColumn, col))
                if _type(c.get("data_type")):
                    g.add((col, DBT.dataType, Literal(_type(c.get("data_type")))))
                implements(col, _meta(c))
        if kind == "test":
            tm = n.get("test_metadata") or {}
            g.add((s, DBT.testKind, Literal(tm.get("name") or "singular")))
            if tm.get("name") == "concilium_one_row_per":  # what it tests one row per
                cols = (tm.get("kwargs") or {}).get("columns") or []
                g.add((s, DBT.grainColumns, Literal(", ".join(str(c) for c in cols))))
            g.add((s, DBT.severity, Literal(str(cfg.get("severity", "")).lower())))
            on = n.get("attached_node")
            if on in mine:
                g.add((s, DBT.onModel, _iri(on)))
                if n.get("column_name"):
                    g.add((s, DBT.onColumn, _iri(on, "column", n["column_name"])))
            for d in (n.get("depends_on") or {}).get("nodes", []):
                if d in mine and d != on:
                    g.add((s, DBT.refTo, _iri(d)))
    return g


def _uid_by_relation(manifest: dict) -> dict[str, str]:
    """The project's models by the relation (alias) dbt builds them as."""
    project = manifest.get("metadata", {}).get("project_name")
    out = {}
    for uid, n in manifest.get("nodes", {}).items():
        if n.get("package_name") == project and n.get("resource_type") == "model":
            out[str(n.get("alias") or n["name"])] = uid
    return out


def semantic_graph(semantic: dict, manifest: dict | None = None) -> Graph:
    """MetricFlow's semantic models (their entities, dimensions and measures) and metrics, from
    ``target/semantic_manifest.json``, as RDF (``ontology/dbt.ttl``): each joined to the element
    it implements through its ``meta.concilium``, each semantic model to the dbt model it is on
    (``dbt:overModel``, by the relation it reads), and each entity, dimension and measure to
    the column of that model it reads (``dbt:readsColumn``, by its expression), each metric to
    its measure."""
    g = Graph()
    g.bind("dbt", DBT)
    manifest = manifest or {}
    models = _uid_by_relation(manifest)
    files = {
        n.get("name"): str(n.get("original_file_path", "")).replace("\\", "/")
        for n in [*manifest.get("semantic_models", {}).values(), *manifest.get("metrics", {}).values()]
    }  # fmt: skip

    def node(subject: URIRef, kind: URIRef, d: dict, file: str | None = None) -> None:
        g.add((subject, RDF.type, kind))
        g.add((subject, DBT.name, Literal(d["name"])))
        if file:
            g.add((subject, DBT.file, Literal(file)))
        meta = (d.get("config") or {}).get("meta") or {}
        if meta.get("concilium"):
            g.add((subject, DBT.implements, URIRef(str(meta["concilium"]))))
        if meta.get("concilium_role"):
            g.add((subject, DBT.role, Literal(str(meta["concilium_role"]))))

    measures: dict[str, URIRef] = {}
    nodes = manifest.get("nodes", {})
    for sm in semantic.get("semantic_models", []):
        s = _iri("semantic_model", sm["name"])
        node(s, DBT.SemanticModel, sm, files.get(sm["name"]))
        rel = (sm.get("node_relation") or {}).get("alias")
        columns: set[str] = set()
        if rel in models:
            g.add((s, DBT.overModel, _iri(models[rel])))
            columns = set((nodes.get(models[rel]) or {}).get("columns") or {})

        def reads(x: URIRef, expr: str, rel=rel, columns=columns) -> None:
            if expr in columns:  # a column of the model it is over, by name
                g.add((x, DBT.readsColumn, _iri(models[rel], "column", expr)))

        dims: dict[str, URIRef] = {}
        for e in sm.get("entities") or []:
            x = _iri("semantic_model", sm["name"], "entity", e["name"])
            node(x, DBT.Entity, e)
            g.add((x, DBT.entityType, Literal(str(e.get("type")))))
            g.add((x, DBT.expr, Literal(str(e.get("expr") or e["name"]))))
            reads(x, str(e.get("expr") or e["name"]))
            g.add((s, DBT.hasEntity, x))
        for d in sm.get("dimensions") or []:
            x = _iri("semantic_model", sm["name"], "dimension", d["name"])
            node(x, DBT.Dimension, d)
            g.add((x, DBT.dimensionType, Literal(str(d.get("type")))))
            g.add((x, DBT.expr, Literal(str(d.get("expr") or d["name"]))))
            reads(x, str(d.get("expr") or d["name"]))
            grain = (d.get("type_params") or {}).get("time_granularity")
            if grain:
                g.add((x, DBT.granularity, Literal(str(grain))))
            validity = (d.get("type_params") or {}).get("validity_params") or {}
            for which in ("start", "end"):
                if validity.get(f"is_{which}"):
                    g.add((x, DBT.validity, Literal(which)))
            g.add((s, DBT.hasDimension, x))
            dims[d["name"]] = x
        default_time = (sm.get("defaults") or {}).get("agg_time_dimension")
        for ms in sm.get("measures") or []:
            x = _iri("semantic_model", sm["name"], "measure", ms["name"])
            node(x, DBT.Measure, ms)
            g.add((x, DBT.aggregation, Literal(str(ms.get("agg")))))
            g.add((x, DBT.expr, Literal(str(ms.get("expr") or ms["name"]))))
            reads(x, str(ms.get("expr") or ms["name"]))
            t = ms.get("agg_time_dimension") or default_time
            if t in dims:
                g.add((x, DBT.aggTimeDimension, dims[t]))
            g.add((s, DBT.hasMeasure, x))
            measures[ms["name"]] = x
    for mt in semantic.get("metrics", []):
        x = _iri("metric", mt["name"])
        node(x, DBT.Metric, mt, files.get(mt["name"]))
        g.add((x, DBT.metricType, Literal(str(mt.get("type")))))
        if mt.get("time_granularity"):
            g.add((x, DBT.timeGranularity, Literal(str(mt["time_granularity"]))))
        for used in (mt.get("type_params") or {}).get("input_measures") or []:
            if used.get("name") in measures:
                g.add((x, DBT.usesMeasure, measures[used["name"]]))
    return g


def export_layers_on(manifest: dict) -> bool:
    """Whether the project was parsed with an export (``--vars '{concilium_export: FILE}'``):
    dbt then enables the export's source (``concilium``), which every layer built from an
    export reads. Then every one of those layers is checked, and any node of the project that
    is disabled is named (a hand edit: nothing the generator writes is off with an export)."""
    project = manifest.get("metadata", {}).get("project_name")
    return any(
        uid.startswith(f"source.{project}.concilium.") for uid in manifest.get("sources", {})
    )


_KINDS = {"model": "dbt model", "test": "dbt test", "seed": "dbt seed", "source": "dbt source",
          "semantic_model": "semantic model", "metric": "MetricFlow metric"}  # fmt: skip


def disabled_nodes(manifest: dict) -> list[str]:
    """The project's nodes that dbt lists as disabled (``enabled: false``), described."""
    project = manifest.get("metadata", {}).get("project_name")
    out = []
    for uid, entries in sorted((manifest.get("disabled") or {}).items()):
        kind = uid.split(".", 1)[0]
        for n in entries or [{}]:
            if n.get("package_name", project) != project or kind not in _KINDS:
                continue
            file = str(n.get("original_file_path", "")).replace("\\", "/")
            out.append(f"{_KINDS[kind]} {n.get('name') or uid.split('.')[-1]!r} ({file})")
    return out


# ---------------------------------------------------------------------------- semantic drift


def _v(x: Any) -> str:
    if x is None or x == {} or x == []:
        return "none"
    if isinstance(x, bool):
        return "true" if x else "false"
    if isinstance(x, dict | list):
        return json.dumps(x, sort_keys=True)
    return str(x)


def _ref_alias(model: Any) -> str | None:
    """The relation a semantic model's ``model: ref('x')`` names; ``ref('x', v=1)``, a version of
    an information mart, names ``x_v1``."""
    import re

    m = re.fullmatch(r"\s*ref\(\s*['\"]([^'\"]+)['\"]\s*(?:,\s*v(?:ersion)?\s*=\s*['\"]?"
                     r"([0-9]+)['\"]?\s*)?\)\s*", str(model or ""))  # fmt: skip
    if not m:
        return None
    return f"{m.group(1)}_v{m.group(2)}" if m.group(2) else m.group(1)


def yaml_semantics(data: dict) -> dict:
    """The generated ``_semantic_models.yml`` data in the semantic manifest's form (what dbt
    would write from it), for comparing with ``target/semantic_manifest.json``."""
    sms = []
    for sm in data.get("semantic_models") or []:
        x = dict(sm)
        x["node_relation"] = {"alias": _ref_alias(sm.get("model"))}
        sms.append(x)
    metrics = []
    for mt in data.get("metrics") or []:
        x = dict(mt)
        tp = dict(x.get("type_params") or {})
        if isinstance(tp.get("measure"), str):
            tp["measure"] = {"name": tp["measure"]}
        x["type_params"] = tp
        metrics.append(x)
    return {"semantic_models": sms, "metrics": metrics}


_METRIC_DONE = {"measure", "input_measures"}


def semantic_nodes(semantic: dict) -> list[tuple[str, str, str, dict[str, str]]]:
    """Every semantic node MetricFlow reads, as (key, kind, description, fields): each field
    that changes an answer, normalised, so that a generated node and a parsed one compare
    field by field. The key is the node's kind, its semantic model and its name."""
    out = []

    def meta(d: dict) -> dict[str, str]:
        m = (d.get("config") or {}).get("meta") or {}
        return {"implements": _v(m.get("concilium")), "role": _v(m.get("concilium_role"))}

    for sm in semantic.get("semantic_models") or []:
        n = sm["name"]
        out.append((f"semantic_model/{n}", "semantic_model", f"semantic model {n!r}", {
            "model": _v((sm.get("node_relation") or {}).get("alias")),
            "defaults": _v(sm.get("defaults")), "primary_entity": _v(sm.get("primary_entity")),
            **meta(sm)}))  # fmt: skip
        for e in sm.get("entities") or []:
            out.append((f"entity/{n}/{e['name']}", "entity",
                        f"entity {e['name']!r} of semantic model {n!r}", {
                "type": _v(e.get("type")), "expr": _v(e.get("expr") or e["name"]),
                "entity_role": _v(e.get("role")), **meta(e)}))  # fmt: skip
        for d in sm.get("dimensions") or []:
            tp = dict(d.get("type_params") or {})
            grain = tp.pop("time_granularity", None)
            out.append((f"dimension/{n}/{d['name']}", "dimension",
                        f"dimension {d['name']!r} of semantic model {n!r}", {
                "type": _v(d.get("type")), "expr": _v(d.get("expr") or d["name"]),
                "time_granularity": _v(grain),
                "type_params": _v({k: v for k, v in tp.items() if v not in (None, [], {}, False)}),
                "is_partition": _v(bool(d.get("is_partition"))), **meta(d)}))  # fmt: skip
        for ms in sm.get("measures") or []:
            out.append((f"measure/{n}/{ms['name']}", "measure",
                        f"measure {ms['name']!r} of semantic model {n!r}", {
                "agg": _v(ms.get("agg")), "expr": _v(ms.get("expr") or ms["name"]),
                "agg_time_dimension": _v(ms.get("agg_time_dimension")),
                "non_additive_dimension": _v(ms.get("non_additive_dimension")),
                "agg_params": _v(ms.get("agg_params")),
                "create_metric": _v(bool(ms.get("create_metric"))), **meta(ms)}))  # fmt: skip
    for mt in semantic.get("metrics") or []:
        tp = mt.get("type_params") or {}
        measure = tp.get("measure") or {}
        rest = {k: v for k, v in tp.items()
                if k not in _METRIC_DONE and v not in (None, [], {}, False)}  # fmt: skip
        out.append((f"metric/{mt['name']}", "metric", f"MetricFlow metric {mt['name']!r}", {
            "type": _v(mt.get("type")), "filter": _v(mt.get("filter")),
            "measure": _v(measure.get("name")), "measure_filter": _v(measure.get("filter")),
            "measure_alias": _v(measure.get("alias")),
            "measure_join_to_timespine": _v(bool(measure.get("join_to_timespine"))),
            "measure_fill_nulls_with": _v(measure.get("fill_nulls_with")),
            "type_params": _v(rest), "time_granularity": _v(mt.get("time_granularity")),
            **meta(mt)}))  # fmt: skip
    return out


def _found_iri(key: str) -> URIRef:
    kind, *rest = key.split("/")
    if kind == "semantic_model":
        return _iri("semantic_model", rest[0])
    if kind == "metric":
        return _iri("metric", rest[0])
    return _iri("semantic_model", rest[0], kind, rest[1])


SEMANTIC_MANIFEST = "the project's semantic manifest (removed, renamed or disabled)"
MANIFEST = "the project's manifest (removed, renamed or disabled)"
WAREHOUSE = "the warehouse (not built)"
GENERATE = "edit the model and generate again"
REBUILD = "build again (concilium build): the relation is not what the project builds"


def drift_graph(expected: dict, found: dict) -> Graph:
    """The generated semantic nodes (``dbt:ExpectedNode``) and the parsed ones
    (``dbt:FoundNode``, the IRIs of ``semantic_graph``), each with its key and fields, for the
    shapes that compare them (``dbtsh:GeneratedNodeShape``)."""
    found_nodes = [(_found_iri(k), k, f) for k, _kind, _d, f in semantic_nodes(found)]
    expected_nodes = [(k, d, f) for k, _kind, d, f in semantic_nodes(expected)]
    return node_graph(expected_nodes, found_nodes, SEMANTIC_MANIFEST)


def node_graph(expected: list[tuple[str, str, dict[str, str]]],
               found: list[tuple[URIRef, str, dict[str, str]]], where: str, *,
               found_in: str = "the project", remedy: str = GENERATE) -> Graph:  # fmt: skip
    """Nodes as the generator writes them (``dbt:ExpectedNode``: key, description, fields,
    where they are looked for, ``dbt:expectedIn``, and what to do when they differ,
    ``dbt:remedy``) and as the project has them (``dbt:FoundNode``: its IRI, key, fields and
    where it was found, ``dbt:foundIn``), for the shapes that compare them field by field: a
    node missing, added or changed is named (``dbtsh:GeneratedSemanticShape``)."""
    from rdflib import BNode

    g = Graph()

    def fields_of(node, fields: dict[str, str]) -> None:
        for f, v in fields.items():
            b = BNode()
            g.add((node, DBT.hasField, b))
            g.add((b, DBT.fieldName, Literal(f)))
            g.add((b, DBT.fieldValue, Literal(v)))

    for key, desc, fields in expected:
        node = URIRef("urn:concilium:expected:" + quote(key, safe="/"))
        g.add((node, RDF.type, DBT.ExpectedNode))
        g.add((node, DBT.describe, Literal(desc)))
        g.add((node, DBT.expectedIn, Literal(where)))
        g.add((node, DBT.remedy, Literal(remedy)))
        g.add((node, DBT.nodeKey, Literal(key)))
        fields_of(node, fields)
    for node, key, fields in found:
        g.add((node, RDF.type, DBT.FoundNode))
        g.add((node, DBT.nodeKey, Literal(key)))
        g.add((node, DBT.foundIn, Literal(found_in)))
        fields_of(node, fields)
    return g


# ---------------------------------------------------------------------------- information marts


def _args(kwargs: dict | None) -> str:
    return _v({k: v for k, v in (kwargs or {}).items() if k not in ("model", "column_name")})


def _mart_fields(cfg: dict, meta: dict, **more: str) -> dict[str, str]:
    return {**more, "materialized": _v(cfg.get("materialized")),
            "contract_enforced": _v(bool((cfg.get("contract") or {}).get("enforced"))),
            "implements": _v(meta.get("concilium")), "role": _v(meta.get("concilium_role")),
            "personal": _v(meta.get("concilium_personal"))}  # fmt: skip


def _part_fields(data_type: Any, position: int, meta: dict) -> dict[str, str]:
    return {"data_type": _v(_type(data_type)), "position": str(position),
            "implements": _v(meta.get("concilium")), "role": _v(meta.get("concilium_role")),
            "personal": _v(meta.get("concilium_personal"))}  # fmt: skip


def _test_fields(args: dict | None, severity: Any, meta: dict) -> dict[str, str]:
    return {"arguments": _args(args), "severity": _v(str(severity or "error").lower()),
            "implements": _v(meta.get("concilium")), "role": _v(meta.get("concilium_role"))}  # fmt: skip


def mart_nodes_expected(data: dict) -> list[tuple[str, str, dict[str, str]]]:
    """The information marts as the generator writes them (``models/marts/_marts.yml``'s data)
    and the key crosswalks (``<hub>_keys``, unversioned, in ``models/reconciled``): each
    version of each, its columns and its tests, as (key, description, fields)."""
    out = []
    for d in data.get("models") or []:
        name, cfg = d["name"], d.get("config") or {}
        meta = cfg.get("meta") or {}
        for ver in d.get("versions") or [{**d, "v": None}]:
            if ver["v"] is None:  # a key crosswalk
                n, rel, file = "-", name, f"models/reconciled/{name}.sql"
                what = f"the key crosswalk {name}"
            else:
                n = str(ver["v"])
                rel = f"{name}_v{n}"
                file, what = f"models/marts/{rel}.sql", f"version {n} of the information mart {name} ({rel})"  # fmt: skip
            date = _instant(ver["deprecation_date"]) if ver.get("deprecation_date") else None
            latest = None if d.get("latest_version") is None else str(d["latest_version"])
            out.append((f"mart/{name}/v{n}", what,
                        _mart_fields(cfg, meta, file=file, relation=rel, latest_version=_v(latest),
                                     deprecation_date=_v(date))))  # fmt: skip
            tests: list[tuple[str, str, dict]] = []
            for i, c in enumerate(ver.get("columns") or []):
                cm = (c.get("config") or {}).get("meta") or {}
                out.append((f"mart_column/{name}/v{n}/{c['name']}",
                            f"column {c['name']!r} of {rel}", _part_fields(c.get("data_type"), i, cm)))  # fmt: skip
                tests += [
                    (c["name"], k, v) for t in c.get("data_tests") or [] for k, v in t.items()
                ]
            tests += [("*", k, v) for t in ver.get("data_tests") or [] for k, v in t.items()]
            for col, kind, body in tests:
                tcfg = (body or {}).get("config") or {}
                on = rel if col == "*" else f"{rel}.{col}"
                out.append((f"mart_test/{name}/v{n}/{col}/{kind}", f"the {kind} test on {on}",
                            _test_fields((body or {}).get("arguments"), tcfg.get("severity"),
                                         tcfg.get("meta") or {})))  # fmt: skip
    return out


def _pit_fields(cfg: dict, meta: dict, **more: str) -> dict[str, str]:
    return {**more, "materialized": _v(cfg.get("materialized")),
            "implements": _v(meta.get("concilium")), "role": _v(meta.get("concilium_role")),
            "time": _v(meta.get("concilium_time"))}  # fmt: skip


def pit_nodes_expected(data: dict) -> list[tuple[str, str, dict[str, str]]]:
    """The point-in-time tables as the generator writes them (``models/business_vault/
    _business_vault.yml``'s data): each one's model (on load time and on business time, issue
    #34), its columns and its tests, as (key, description, fields)."""
    out = []
    for d in data.get("models") or []:
        cfg = d.get("config") or {}
        meta = cfg.get("meta") or {}
        if meta.get("concilium_role") != "pit":
            continue
        name = d["name"]
        out.append((f"pit/{name}", f"the point-in-time table {name}",
                    _pit_fields(cfg, meta, file=f"models/business_vault/{name}.sql")))  # fmt: skip
        for i, c in enumerate(d.get("columns") or []):
            cm = (c.get("config") or {}).get("meta") or {}
            out.append((f"pit_column/{name}/{c['name']}", f"column {c['name']!r} of {name}",
                        _part_fields(c.get("data_type"), i, cm)))  # fmt: skip
            for t in c.get("data_tests") or []:
                for kind, body in t.items():
                    tcfg = (body or {}).get("config") or {}
                    out.append((f"pit_test/{name}/{c['name']}/{kind}",
                                f"the {kind} test on {name}.{c['name']}",
                                _test_fields((body or {}).get("arguments"), tcfg.get("severity"),
                                             tcfg.get("meta") or {})))  # fmt: skip
    return out


def _is_pit(n: dict) -> bool:
    path = str(n.get("original_file_path", "")).replace("\\", "/")
    return path.startswith("models/business_vault/pit_") or _meta(n).get("concilium_role") == "pit"


def pit_nodes_found(manifest: dict) -> list[tuple[URIRef, str, dict[str, str]]]:
    """The point-in-time tables as dbt parsed them: every model of the project in
    ``models/business_vault/pit_*`` (or that says it is one), its columns and its tests."""
    project = manifest.get("metadata", {}).get("project_name")
    nodes = manifest.get("nodes", {})
    pits = {uid: n for uid, n in nodes.items() if n.get("package_name") == project
            and n.get("resource_type") == "model" and _is_pit(n)}  # fmt: skip
    out = []
    for uid, n in pits.items():
        name = n["name"]
        file = str(n.get("original_file_path", "")).replace("\\", "/")
        out.append((_iri(uid), f"pit/{name}", _pit_fields(n.get("config") or {}, _meta(n),
                                                           file=file)))  # fmt: skip
        for i, (cname, c) in enumerate((n.get("columns") or {}).items()):
            out.append((_iri(uid, "column", cname), f"pit_column/{name}/{cname}",
                        _part_fields(c.get("data_type"), i, _meta(c))))  # fmt: skip
    for uid, t in nodes.items():
        if t.get("resource_type") != "test" or t.get("attached_node") not in pits:
            continue
        on = pits[t["attached_node"]]
        tm = t.get("test_metadata") or {}
        col = t.get("column_name") or "*"
        key = f"pit_test/{on['name']}/{col}/{tm.get('name') or 'singular'}"
        out.append((_iri(uid), key, _test_fields(tm.get("kwargs"),
                                                 (t.get("config") or {}).get("severity"),
                                                 _meta(t))))  # fmt: skip
    return out


def _expected_pits(part: Model, directory: str | Path, marker: dict | None) -> dict:
    """The point-in-time tables the generator writes for the model (``_business_vault.yml``'s
    data)."""
    from .model_dbt import render

    marker = marker or {}
    _, w = render(part, Path(directory), allow_drafts=bool(marker.get("drafts")),
                  data_dir=marker.get("data_dir"), seed=bool(marker.get("seed")))  # fmt: skip
    return w.data.get("models/business_vault/_business_vault.yml") or {}


def _is_mart(n: dict) -> bool:
    path = str(n.get("original_file_path", "")).replace("\\", "/")
    return path.startswith("models/marts/") or _meta(n).get("concilium_role") in (
        "dimension",
        "fact",
        "key_crosswalk",
    )


def mart_nodes_found(manifest: dict) -> list[tuple[URIRef, str, dict[str, str]]]:
    """The information marts as dbt parsed them (``target/manifest.json``): every model of the
    project in ``models/marts`` (or that says it is a mart), its columns and its tests."""
    project = manifest.get("metadata", {}).get("project_name")
    nodes = manifest.get("nodes", {})
    marts = {uid: n for uid, n in nodes.items() if n.get("package_name") == project
             and n.get("resource_type") == "model" and _is_mart(n)}  # fmt: skip
    out = []
    for uid, n in marts.items():
        name = n["name"]
        v = "-" if n.get("version") is None else str(n["version"])
        latest = None if n.get("latest_version") is None else str(n["latest_version"])
        date = _instant(n["deprecation_date"]) if n.get("deprecation_date") else None
        out.append((_iri(uid), f"mart/{name}/v{v}", _mart_fields(
            n.get("config") or {}, _meta(n),
            file=str(n.get("original_file_path", "")).replace("\\", "/"),
            relation=str(n.get("alias") or name), latest_version=_v(latest),
            deprecation_date=_v(date))))  # fmt: skip
        for i, (cname, c) in enumerate((n.get("columns") or {}).items()):
            out.append((_iri(uid, "column", cname), f"mart_column/{name}/v{v}/{cname}",
                        _part_fields(c.get("data_type"), i, _meta(c))))  # fmt: skip
    for uid, t in nodes.items():
        if t.get("resource_type") != "test" or t.get("attached_node") not in marts:
            continue
        on = marts[t["attached_node"]]
        v = "-" if on.get("version") is None else str(on["version"])
        tm = t.get("test_metadata") or {}
        col = t.get("column_name") or "*"
        key = f"mart_test/{on['name']}/v{v}/{col}/{tm.get('name') or 'singular'}"
        out.append((_iri(uid), key, _test_fields(tm.get("kwargs"),
                                                 (t.get("config") or {}).get("severity"),
                                                 _meta(t))))  # fmt: skip
    return out


def built_marts(warehouse: str | Path, data: dict, *, require: bool
                ) -> tuple[list, list, list[str]]:  # fmt: skip
    """The columns and types each version of each mart has in the warehouse, against its
    contract: (expected nodes, found nodes, notes). A relation not built is a violation when
    ``require`` (after a build), a note otherwise (generated, not built yet)."""
    import duckdb

    expected, found, notes = [], [], []
    rels = {}
    for d in data.get("models") or []:
        for ver in d.get("versions") or []:  # the marts (a crosswalk has none)
            rel = f"{d['name']}_v{ver['v']}"
            rels[rel] = [[c["name"], _type(c.get("data_type"))] for c in ver.get("columns") or []]
    con = duckdb.connect(str(warehouse), read_only=True)
    try:
        for rel, cols in rels.items():
            got = con.execute(
                "SELECT column_name, data_type FROM information_schema.columns WHERE "
                "table_schema = 'main' AND table_name = ? ORDER BY ordinal_position", [rel]
            ).fetchall()  # fmt: skip
            if not got and not require:
                notes.append(f"{rel} is not in the warehouse yet: its built columns were not "
                             "compared (build, then check)")  # fmt: skip
                continue
            key = f"built/{rel}"
            expected.append((key, f"the relation {rel} as built",
                             {"columns and types": _v(cols)}))  # fmt: skip
            if got:
                found.append((URIRef(_NODE + "built/" + quote(rel, safe="")), key,
                              {"columns and types": _v([[c, _type(t)] for c, t in got])}))  # fmt: skip
    finally:
        con.close()
    return expected, found, notes


def _latest_contracts(part: Model, marker: dict | None) -> list[str]:
    """Where the latest version of a mart in the project is not what the model gives now (the
    model changed since it was generated): generate again, which adds a version."""
    from .model import Dimension
    from .model_dbt import GenerateRefused, mart_contract, mart_model

    have = (marker or {}).get("marts") or {}
    out = []
    for e in (*part.dimensions, *part.facts):
        name = mart_model(e)
        kind = "dimension" if isinstance(e, Dimension) else "fact"
        try:
            want = mart_contract(part, e)
        except GenerateRefused as x:
            out += x.reasons
            continue
        entry = have.get(name)
        if not isinstance(entry, dict):
            continue  # a project from before the marts: the expected nodes say what is missing
        latest = str(entry.get("latest"))
        got = ((entry.get("versions") or {}).get(latest) or {}).get("columns") or []
        if got != want:
            out.append(
                f"{kind} {e.name!r}: the model gives {name} the columns "
                f"{', '.join(f'{c} {t}' for c, t in want)}, and its latest version {latest} in "
                f"the project has {', '.join(f'{c} {t}' for c, t in got)}: generate again (a new "
                "version is added beside the old one, which stays until its deprecation date)"
            )
    return out


@dataclass
class DbtCheck:
    """``violations``: where the dbt project and the model disagree, in plain words."""

    violations: list[str]
    counts: dict[str, int] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def conforms(self) -> bool:
        return not self.violations


def _expected_types(g: Graph) -> None:
    """Each attribute's contract type (the one cast rule's SQL type), for the shapes."""
    for a, dt in list(g.subject_objects(MDL.datatype)):
        if (a, RDF.type, MDL.Attribute) in g:
            try:
                g.add((a, DBT.expectedType, Literal(sql_type(str(dt)))))
            except Exception:  # the model shapes report a datatype they do not know
                pass


def _expected_grains(g: Graph, model: Model) -> None:
    """What one row of each link and satellite is, as the generated test names it (for the
    shapes): its staging model, the columns it tests (``model_dbt.grain_columns``), and the
    names the model declares."""
    from .model_dbt import grain_columns

    base = model.base
    for e in (*model.links, *model.satellites):
        if not e.one_row_per:
            continue
        kind = "link" if isinstance(e, Link) else "satellite"
        node = URIRef(base + f"{kind}/" + quote(e.name, safe=""))
        g.add((node, DBT.expectedGrainModel, Literal(f"stg_{e.source}")))
        g.add((node, DBT.expectedGrainColumns, Literal(", ".join(grain_columns(model, e)))))
        g.add((node, DBT.declaredGrain, Literal(", ".join(e.one_row_per))))


def _expected_semantics(g: Graph, model: Model) -> None:
    """What the semantic layer must hold, from the model (for the shapes): the dimension type
    each attribute needs, and which links have reconciled rows (a semantic model)."""
    from .model_dbt import _reconciled_link

    for a, dt in list(g.subject_objects(MDL.datatype)):
        if (a, RDF.type, MDL.Attribute) in g:
            kind = "time" if str(dt) in ("date", "timestamp") else "categorical"
            g.add((a, DBT.expectedDimension, Literal(kind)))
    for lk in model.links:
        if _reconciled_link(model, lk):
            g.add((URIRef(model.base + "link/" + quote(lk.name, safe="")), DBT.reconciled,
                   Literal(True)))  # fmt: skip


_SEMANTIC_KINDS = {
    DBT.SemanticModel: "semantic model",
    DBT.Metric: "MetricFlow metric",
}
_PARTS = {DBT.Entity: ("entity", DBT.hasEntity), DBT.Dimension: ("dimension", DBT.hasDimension),
          DBT.Measure: ("measure", DBT.hasMeasure)}  # fmt: skip


def _describe_dbt(g: Graph, node) -> str:
    if (node, RDF.type, DBT.ExpectedNode) in g:
        return str(g.value(node, DBT.describe))
    for kind, what in _SEMANTIC_KINDS.items():
        if (node, RDF.type, kind) in g:
            return f"{what} {str(g.value(node, DBT.name))!r} ({g.value(node, DBT.file)})"
    for kind, (what, prop) in _PARTS.items():
        if (node, RDF.type, kind) in g:
            sm = g.value(predicate=prop, object=node)
            return f"{what} {str(g.value(node, DBT.name))!r} of {_describe_dbt(g, sm)}"
    if (node, RDF.type, DBT.Model) in g or (node, RDF.type, DBT.Test) in g:
        kind = "dbt model" if (node, RDF.type, DBT.Model) in g else "dbt test"
        return f"{kind} {str(g.value(node, DBT.name))!r} ({g.value(node, DBT.file)})"
    if (node, RDF.type, DBT.Seed) in g:
        return f"dbt seed {str(g.value(node, DBT.name))!r} ({g.value(node, DBT.file)})"
    if (node, RDF.type, DBT.Source) in g:
        return f"dbt source {str(g.value(node, DBT.name))!r} ({g.value(node, DBT.file)})"
    if (node, RDF.type, DBT.Column) in g:
        model = g.value(predicate=DBT.hasColumn, object=node)
        return f"column {str(g.value(node, DBT.name))!r} of {_describe_dbt(g, model)}"
    return _describe(g, node)


def _time_kinds(g: Graph) -> None:
    """Each column of a time role its time kind (``dbt:TimeRole`` in dbt.ttl: business time or
    processing time, issue #34), and the time kinds' names (model.ttl), for the shapes and
    MQ17."""
    from .ontology import _parse

    roles = _parse("dbt.ttl")
    kinds = {}
    for r in roles.subjects(RDF.type, DBT.TimeRole):
        kinds[str(roles.value(r, DBT.roleName))] = roles.value(r, DBT.timeKind)
    for col in list(g.subjects(RDF.type, DBT.Column)):
        k = kinds.get(str(g.value(col, DBT.role)))
        if k is not None:
            g.add((col, DBT.timeKind, k))
    vocab = _parse("model.ttl")
    for k in vocab.subjects(RDF.type, MDL.TimeKind):
        for p, o in vocab.predicate_objects(k):
            g.add((k, p, o))


def join(model: Model, dbt_g: Graph, *, export_layers: bool = True) -> Graph:
    """The model's graph (of the elements a generation takes) joined with the project's (its
    manifest's and its semantic manifest's). With ``export_layers`` the layers built from an
    export (golden satellites, reconciled, semantic) are expected."""
    g = model_graph(model)
    for t in dbt_g:
        g.add(t)
    g.add((URIRef(model.base), RDF.type, DBT.ModelAsWhole))  # the project's own helpers
    if export_layers:
        g.add((URIRef(model.base), RDF.type, DBT.ExportLayers))
    _expected_types(g)
    _expected_semantics(g, model)
    _expected_grains(g, model)
    _time_kinds(g)
    return g


def check_graphs(g: Graph) -> list[str]:
    """The dbt shapes' violations of a joined graph (``join``), in plain words."""
    from pyshacl import validate

    from .ontology import _parse

    _, report, _ = validate(
        g,
        shacl_graph=_parse("dbt-shapes.ttl"),
        ont_graph=_parse("dbt.ttl"),
        inference="none",
    )
    found = set()
    for rep in report.subjects(RDF.type, SH.ValidationReport):
        for r in report.objects(rep, SH.result):
            focus = report.value(r, SH.focusNode)
            msg = str(report.value(r, SH.resultMessage) or "does not conform")
            found.add(f"{_describe_dbt(g, focus)}: {msg}")
    return sorted(found)


def read_semantic(directory: str | Path, target: str | Path | None = None) -> dict:
    """MetricFlow's semantic manifest (``target/semantic_manifest.json``, written by dbt parse);
    none: no semantic model and no metric."""
    target = Path(target) if target else Path(directory) / "target"
    try:
        text = (target / "semantic_manifest.json").read_text(encoding="utf-8")
    except OSError:
        return {}
    return json.loads(text)


def project_graph(directory: str | Path, target: str | Path | None = None) -> tuple[Graph, dict]:
    """The project as RDF: its manifest (and last run) and its semantic manifest."""
    manifest, results = read_project(directory, target)
    g = manifest_graph(manifest, results)
    for t in semantic_graph(read_semantic(directory, target), manifest):
        g.add(t)
    return g, manifest


def read_project(
    directory: str | Path, target: str | Path | None = None
) -> tuple[dict, dict | None]:
    """The project's manifest and, if there is one, its last run's results (in ``target``,
    default the project's ``target/``)."""
    target = Path(target) if target else Path(directory) / "target"
    try:
        manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    except OSError:
        raise ValueError(
            f"{target / 'manifest.json'} is not there: run dbt parse in {directory} first "
            "(or give --parse)"
        ) from None
    try:
        results = json.loads((target / "run_results.json").read_text(encoding="utf-8"))
    except OSError:
        results = None
    return manifest, results


def generated_files(directory: str | Path, marker: dict) -> list[str] | None:
    """Where the project's files are not what was generated (a hand edit to any generated
    file, the SQL included): each file's content hash on disk, line ends aside, against the one
    its ``concilium-generated.json`` records; none when the marker records no hashes (a project
    from before they were recorded). That the generated files are still what the model
    generates is the rest of the check (the project as dbt parsed it, against the model);
    ``profiles.yml`` is the person's to adapt and is not recorded."""
    from .model_dbt import text_sha256

    hashes = marker.get("sha256")
    if not isinstance(hashes, dict):
        return None
    directory = Path(directory)
    out = []
    for rel, h in sorted(hashes.items()):
        f = directory / rel
        if not f.is_file():
            out.append(f"{rel}: generated, and no longer in the project: generate again")
        elif text_sha256(f.read_text(encoding="utf-8", errors="replace")) != h:
            out.append(f"{rel}: not what was generated (edited by hand): edit the model and "
                       "generate again")  # fmt: skip
    return out


def check_dbt(
    model: Model,
    directory: str | Path,
    *,
    allow_drafts: bool | None = None,
    target: str | Path | None = None,
    vault_only: bool = False,
    warehouse: str | Path | None = None,
    require_built: bool = False,
) -> DbtCheck:
    """Check the dbt project in ``directory`` (its ``target/manifest.json``, or the one in
    ``target``) against the part of ``model`` that a generation takes (``model_dbt.plan``; with
    the drafts too when the project was generated from them, as its ``concilium-generated.json``
    says): the generated files as they are on disk, and the project as dbt parsed it, through
    the ontology. A project parsed without an export has its golden satellites, reconciled and
    semantic layers off: that is a violation (they were not checked) unless ``vault_only``.
    Information marts are compared node by node (each version, column and test) with what the
    generator writes in the versions the project records; with a ``warehouse``, each version's
    built relation is compared with its contract too (one not built is a violation with
    ``require_built``, after a build)."""
    from .model_dbt import MARKER, GenerateRefused, plan

    notes = []
    marker = None
    try:
        marker = json.loads((Path(directory) / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        notes.append(f"{MARKER} is not in the project: checked against accepted elements")
    if allow_drafts is None:
        allow_drafts = bool(marker and marker.get("drafts"))
    if allow_drafts:
        notes.append("the project was generated from drafts: checked against every element")
    try:
        part = plan(model, allow_drafts=allow_drafts).model
    except GenerateRefused as e:
        return DbtCheck([f"the model cannot be generated: {r}" for r in e.reasons], notes=notes)
    dg, manifest = project_graph(directory, target)
    on = export_layers_on(manifest)
    files = generated_files(directory, marker) if marker else None
    if marker and files is None:
        notes.append(f"{MARKER} records no file hashes: the files were not compared (generate "
                     "again to record them)")  # fmt: skip
    violations = list(files or [])
    if on:
        violations += [
            f"{d}: disabled (enabled: false) by hand; the model generates it enabled: edit the "
            "model and generate again"
            for d in disabled_nodes(manifest)
        ]
        try:
            expected, marts = _expected_semantic(part, directory, marker)
        except GenerateRefused as e:
            return DbtCheck([f"the model cannot be generated: {r}" for r in e.reasons],
                            notes=notes)  # fmt: skip
        for t in drift_graph(expected, read_semantic(directory, target)):
            dg.add(t)
        violations += _latest_contracts(part, marker)
        for t in node_graph(mart_nodes_expected(marts), mart_nodes_found(manifest), MANIFEST):
            dg.add(t)
        if warehouse is not None and Path(warehouse).is_file():
            exp, got, more = built_marts(warehouse, marts, require=require_built)
            notes += more
            for t in node_graph(exp, got, WAREHOUSE, found_in="the warehouse", remedy=REBUILD):
                dg.add(t)
        elif marts.get("models"):
            notes.append("no warehouse: the marts' built columns were not compared")
    elif not vault_only:
        violations.append(
            "the project was parsed without an export: its golden satellites, reconciled and "
            "semantic layers are off and were not checked (parse it with --vars "
            "'{concilium_export: FILE}', as concilium build and model check --parse do, or "
            "check the vault alone with --vault-only)"
        )
    if part.pits:  # the point-in-time tables, node by node (issue #34)
        for t in node_graph(pit_nodes_expected(_expected_pits(part, directory, marker)),
                            pit_nodes_found(manifest), MANIFEST):  # fmt: skip
            dg.add(t)
    violations += check_graphs(join(part, dg, export_layers=on))
    counts = {
        "models": len(set(dg.subjects(RDF.type, DBT.Model))),
        "tests": len(set(dg.subjects(RDF.type, DBT.Test))),
        "columns": len(set(dg.subjects(RDF.type, DBT.Column))),
        "semantic_models": len(set(dg.subjects(RDF.type, DBT.SemanticModel))),
        "metrics": len(set(dg.subjects(RDF.type, DBT.Metric))),
    }
    if not on and vault_only:
        notes.append(
            "--vault-only: the golden satellites, the reconciled and the semantic layers were "
            "not checked"
        )
    t = Path(target) if target else Path(directory) / "target"
    if not (t / "run_results.json").is_file():
        notes.append("no target/run_results.json: no test has run yet")
    return DbtCheck(violations, counts, notes)


def _expected_semantic(part: Model, directory: str | Path, marker: dict | None
                       ) -> tuple[dict, dict]:  # fmt: skip
    """The semantic models and metrics the generator writes for the model, in the semantic
    manifest's form, and its information marts (``_marts.yml``'s data), in the versions the
    project records."""
    from .model_dbt import MARTS, render

    marker = marker or {}
    versions = marker.get("marts") if isinstance(marker.get("marts"), dict) else None
    _, w = render(part, Path(directory), allow_drafts=bool(marker.get("drafts")),
                  data_dir=marker.get("data_dir"), seed=bool(marker.get("seed")),
                  versions=versions)  # fmt: skip
    marts = w.data.get(f"{MARTS}/_marts.yml") or {}
    crosswalks = [d for d in (w.data.get("models/reconciled/_reconciled.yml") or {}).get("models", [])
                  if ((d.get("config") or {}).get("meta") or {}).get("concilium_role")
                  == "key_crosswalk"]  # fmt: skip
    return (yaml_semantics(w.data.get("models/semantic/_semantic_models.yml") or {}),
            {**marts, "models": [*(marts.get("models") or []), *crosswalks]})  # fmt: skip


def joined_graph(model: Model, directory: str | Path, *, allow_drafts: bool = False) -> Graph:
    """The model's graph joined with the project's (for MQ06 and MQ11)."""
    from .model_dbt import plan

    dg, manifest = project_graph(directory)
    return join(
        plan(model, allow_drafts=allow_drafts).model, dg, export_layers=export_layers_on(manifest)
    )


def data_tests(g: Graph) -> list[dict[str, Any]]:
    """MQ06 on the joined graph: per attribute, the data tests that apply to it and how many
    rows broke each at the last run (``ontology/queries/mq06.rq``)."""
    from .ontology import ontology_dir

    q = (ontology_dir() / "queries" / "mq06.rq").read_text(encoding="utf-8")
    out = []
    for r in g.query(q):
        out.append(
            {
                "attribute": str(r.attribute),
                "owner": str(r.owner),
                "test": str(r.test),
                "kind": str(r.kind),
                "status": None if r.status is None else str(r.status),
                "failures": None if r.failures is None else int(r.failures),
            }
        )
    return out


def format_dbt_check(model: Model, directory: str | Path, result: DbtCheck) -> str:
    lines = []
    c = result.counts
    if result.violations:
        lines.append(
            f"The dbt project in {directory} does not match the model {model.name!r} "
            f"({len(result.violations)}):"
        )
        lines += [f"  - {v}" for v in result.violations]
    else:
        lines.append(
            f"The dbt project in {directory} matches the model {model.name!r} "
            f"({c.get('models', 0)} models, {c.get('columns', 0)} columns, "
            f"{c.get('tests', 0)} tests"
            + (
                f", {c['semantic_models']} semantic models, {c.get('metrics', 0)} metrics"
                if c.get("semantic_models")
                else ""
            )
            + " checked)."
        )
    lines += [f"Note: {n}" for n in result.notes]
    return "\n".join(lines)


__all__ = [
    "DBT",
    "DbtCheck",
    "check_dbt",
    "format_dbt_check",
    "joined_graph",
    "manifest_graph",
    "semantic_graph",
    "data_tests",
    "join",
]
