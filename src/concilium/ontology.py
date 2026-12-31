"""Where the core ontology, shapes and queries live, and how to load them."""

from __future__ import annotations

from functools import cache
from pathlib import Path

from rdflib import Graph, Namespace

MDM = Namespace("https://w3id.org/concilium/core#")
MDL = Namespace("https://w3id.org/concilium/model#")
PROV = Namespace("http://www.w3.org/ns/prov#")


def ontology_dir() -> Path:
    """The ontology folder: inside the installed package, or at the repository root."""
    packaged = Path(__file__).parent / "ontology"
    if packaged.is_dir():
        return packaged
    return Path(__file__).resolve().parents[2] / "ontology"


@cache
def _parse(name: str) -> Graph:
    return Graph().parse(ontology_dir() / name, format="turtle")


def core_graph() -> Graph:
    """The core ontology (a copy; safe to modify)."""
    return _copy(_parse("core.ttl"))


def shapes_graph() -> Graph:
    """The SHACL shapes for the core ontology (a copy)."""
    return _copy(_parse("shapes.ttl"))


def model_vocabulary_graph() -> Graph:
    """The model module (``mdl:``, model.ttl): hubs, links, satellites, metrics (a copy)."""
    return _copy(_parse("model.ttl"))


def model_shapes_graph() -> Graph:
    """The SHACL shapes for a model's RDF form (model-shapes.ttl; a copy)."""
    return _copy(_parse("model-shapes.ttl"))


def query_text(cq_id: str) -> str:
    """The SPARQL text of a competency question, for example ``query_text("CQ06")`` or
    ``query_text("MQ01")``."""
    return (ontology_dir() / "queries" / f"{cq_id.lower()}.rq").read_text(encoding="utf-8")


def validate(data: Graph) -> tuple[bool, str]:
    """Validate a data graph against the core shapes. Returns (conforms, report text)."""
    from pyshacl import validate as shacl_validate

    conforms, _, text = shacl_validate(
        data, shacl_graph=_parse("shapes.ttl"), ont_graph=_parse("core.ttl"), inference="none"
    )
    return bool(conforms), str(text)


def _copy(g: Graph) -> Graph:
    out = Graph()
    for prefix, ns in g.namespaces():
        out.bind(prefix, ns)
    for t in g:
        out.add(t)
    return out
