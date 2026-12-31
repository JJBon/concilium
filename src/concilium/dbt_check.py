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
from .model import MDL, Model, _describe, model_graph

DBT = Namespace("https://w3id.org/concilium/dbt#")
SH = Namespace("http://www.w3.org/ns/shacl#")
_NODE = "urn:concilium:dbt:"


def _iri(unique_id: str, *more: str) -> URIRef:
    return URIRef(_NODE + "/".join(quote(x, safe="") for x in (unique_id, *more)))


def _meta(node: dict) -> dict:
    cfg = node.get("config") or {}
    return {**(node.get("meta") or {}), **(cfg.get("meta") or {})}


def _type(t: str | None) -> str | None:
    return " ".join(t.upper().replace(", ", ",").split()).replace(",", ", ") if t else None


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


def _describe_dbt(g: Graph, node) -> str:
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


def join(model: Model, dbt_g: Graph) -> Graph:
    """The model's graph (of the elements a generation takes) joined with the project's."""
    g = model_graph(model)
    for t in dbt_g:
        g.add(t)
    g.add((URIRef(model.base), RDF.type, DBT.ModelAsWhole))  # the project's own helpers
    _expected_types(g)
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


def read_project(directory: str | Path) -> tuple[dict, dict | None]:
    """The project's manifest and, if there is one, its last run's results."""
    target = Path(directory) / "target"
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


def check_dbt(model: Model, directory: str | Path, *, allow_drafts: bool | None = None) -> DbtCheck:
    """Check the dbt project in ``directory`` (its ``target/manifest.json``) against the part of
    ``model`` that a generation takes (``model_dbt.plan``; with the drafts too when the project
    was generated from them, as its ``concilium-generated.json`` says)."""
    from .model_dbt import MARKER, GenerateRefused, plan

    notes = []
    if allow_drafts is None:
        try:
            marker = json.loads((Path(directory) / MARKER).read_text(encoding="utf-8"))
            allow_drafts = bool(marker.get("drafts"))
        except (OSError, ValueError):
            allow_drafts = False
            notes.append(f"{MARKER} is not in the project: checked against accepted elements")
    if allow_drafts:
        notes.append("the project was generated from drafts: checked against every element")
    try:
        part = plan(model, allow_drafts=allow_drafts).model
    except GenerateRefused as e:
        return DbtCheck([f"the model cannot be generated: {r}" for r in e.reasons], notes=notes)
    manifest, results = read_project(directory)
    dg = manifest_graph(manifest, results)
    violations = check_graphs(join(part, dg))
    counts = {
        "models": len(set(dg.subjects(RDF.type, DBT.Model))),
        "tests": len(set(dg.subjects(RDF.type, DBT.Test))),
        "columns": len(set(dg.subjects(RDF.type, DBT.Column))),
    }
    if results is None:
        notes.append("no target/run_results.json: no test has run yet")
    return DbtCheck(violations, counts, notes)


def joined_graph(model: Model, directory: str | Path, *, allow_drafts: bool = False) -> Graph:
    """The model's graph joined with the project's (for MQ06 and MQ11)."""
    from .model_dbt import plan

    manifest, results = read_project(directory)
    return join(plan(model, allow_drafts=allow_drafts).model, manifest_graph(manifest, results))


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
            f"{c.get('tests', 0)} tests checked)."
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
    "data_tests",
    "join",
]
