"""Export the engine's lineage as RDF, using the core ontology (PROV-O based).

The export is checked against ontology/shapes.ttl by ``concilium.ontology.validate``.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING
from urllib.parse import quote

from rdflib import RDF, XSD, Graph, Literal, URIRef
from rdflib.namespace import SKOS

from .config import (
    AGREEMENT,
    CANNOT_LINK,
    CORRECTION,
    CORRECTS,
    KEY_GUARD,
    KEYLESS_BRIDGE,
    LOOKALIKE,
    SURVIVORSHIP_RULES,
    datatype_kind,
)
from .ontology import MDM, PROV

if TYPE_CHECKING:  # pragma: no cover
    from .engine import Engine


def export(engine: Engine, base: str = "urn:concilium:") -> Graph:
    et, db, t = engine.et, engine.db, engine.t
    g = Graph()
    g.bind("mdm", MDM)
    g.bind("prov", PROV)
    g.bind("skos", SKOS)

    def iri(kind: str, ident: str) -> URIRef:
        return URIRef(f"{base}{et.name}/{kind}/{quote(str(ident), safe='')}")

    def label(node, text):
        g.add((node, SKOS.prefLabel, Literal(text)))

    # rules and views, from the entity type definition
    for r in (*et.match_rules, *et.candidate_rules):
        node = iri("rule", r.name)
        g.add((node, RDF.type, MDM.MatchRule))
        label(node, r.name)
    if et.corrects:  # built in: a correction is linked to the record it corrects
        node = iri("rule", CORRECTS)
        g.add((node, RDF.type, MDM.MatchRule))
        label(node, CORRECTS)
    for r in (KEY_GUARD, KEYLESS_BRIDGE, LOOKALIKE, CANNOT_LINK, CORRECTION):  # they hold pairs
        node = iri("rule", r)
        g.add((node, RDF.type, MDM.Rule))
        label(node, r)
    pr = et.probabilistic
    if pr:
        node = iri("rule", pr.name)
        g.add((node, RDF.type, MDM.ProbabilisticMatchRule))
        g.add((node, MDM.matcher, Literal(pr.matcher)))
        if pr.model_sha256 or pr.model:
            g.add((node, MDM.modelHash, Literal(pr.model.sha256 if pr.model else pr.model_sha256)))
        label(node, pr.name)
    for r in (*SURVIVORSHIP_RULES, AGREEMENT):
        node = iri("rule", r)
        g.add((node, RDF.type, MDM.SurvivorshipRule))
        label(node, r)
    for v in et.views:
        node = iri("view", v.name)
        g.add((node, RDF.type, MDM.View))
        label(node, v.name)

    # records, sources, entities
    rows = db.query(
        f"SELECT r.record_id, r.source, r.key_raw, r.corrects, e.entity_id FROM {t.records} r "
        f"LEFT JOIN {t.entities} e ON e.record_id = r.record_id"
    )
    known = {row["record_id"] for row in rows}
    for row in rows:
        rec = iri("record", row["record_id"])
        src = iri("source", row["source"])
        g.add((rec, RDF.type, MDM.SourceRecord))
        g.add((src, RDF.type, MDM.Source))
        label(src, row["source"])
        g.add((rec, MDM.fromSource, src))
        if row["key_raw"]:
            g.add((rec, MDM.businessKey, Literal(row["key_raw"])))
        if row["entity_id"]:
            ent = iri("entity", row["entity_id"])
            g.add((ent, RDF.type, MDM.Entity))
            g.add((rec, MDM.resolvesTo, ent))
        if row["corrects"] and row["corrects"] in known:
            g.add((rec, MDM.corrects, iri("record", row["corrects"])))

    # match decisions by rule
    for row in db.query(
        f"SELECT a, b, rule, probability, model_sha256, merge_at, matcher_version FROM {t.pairs}"
    ):
        d = iri("match", f"{row['a']}|{row['b']}")
        g.add((d, RDF.type, MDM.MatchDecision))
        g.add((d, MDM.deciderKind, MDM.byRule))
        g.add((d, MDM.usedRule, iri("rule", row["rule"])))
        g.add((d, MDM.aboutRecord, iri("record", row["a"])))
        g.add((d, MDM.aboutRecord, iri("record", row["b"])))
        g.add((d, MDM.sameEntity, Literal(True)))
        if row["probability"] is not None:
            g.add((d, MDM.matchProbability, Literal(row["probability"], datatype=XSD.double)))
            if row["model_sha256"]:
                g.add((d, MDM.modelHash, Literal(row["model_sha256"])))
            g.add((d, MDM.matcherVersion, Literal(row["matcher_version"])))
            g.add((d, MDM.mergeThreshold, Literal(row["merge_at"], datatype=XSD.double)))

    # possible duplicates
    for row in db.query(
        f"SELECT candidate_id, a, b, rule, probability, explanation FROM {t.candidates}"
    ):
        c = iri("candidate", row["candidate_id"])
        g.add((c, RDF.type, MDM.MatchCandidate))
        g.add((c, MDM.raisedBy, iri("rule", row["rule"])))
        if row["probability"] is not None:
            g.add((c, MDM.matchProbability, Literal(row["probability"], datatype=XSD.double)))
            g.add((c, MDM.explanation, Literal(row["explanation"])))
        g.add((c, MDM.aboutRecord, iri("record", row["a"])))
        g.add((c, MDM.aboutRecord, iri("record", row["b"])))

    # conflicts and their claims
    for row in db.query(f"SELECT conflict_id, view, entity_id, attribute FROM {t.conflicts}"):
        c = iri("conflict", row["conflict_id"])
        g.add((c, RDF.type, MDM.Conflict))
        g.add((c, MDM.aboutEntity, iri("entity", row["entity_id"])))
        g.add((c, MDM.attribute, Literal(row["attribute"])))
        g.add((c, MDM.inView, iri("view", row["view"])))
    for row in db.query(f"SELECT conflict_id, record_id, value FROM {t.claims}"):
        claim = iri("claim", f"{row['conflict_id']}|{row['record_id']}")
        attr = g.value(iri("conflict", row["conflict_id"]), MDM.attribute)
        g.add((claim, RDF.type, MDM.Claim))
        g.add((claim, PROV.wasDerivedFrom, iri("record", row["record_id"])))
        g.add((claim, MDM.attribute, attr))
        g.add((claim, RDF.value, Literal(row["value"])))
        g.add((iri("conflict", row["conflict_id"]), MDM.hasClaim, claim))

    # decisions by people, proposals by models
    for row in db.query(f"SELECT * FROM {t.decisions}"):
        d = iri("decision", row["decision_id"])
        item = iri(row["item_type"], row["item_id"])
        g.add((d, RDF.type, MDM.StewardDecision))
        if row["decided_at"]:
            g.add((d, PROV.endedAtTime, _ts(row["decided_at"])))
        if row["kind"] == "person":
            agent = iri("person", row["decided_by"])
            g.add((agent, RDF.type, PROV.Person))
            g.add((d, MDM.deciderKind, MDM.byPerson))
            g.add((d, MDM.resolves, item))
            g.add((d, MDM.questionShown, Literal(row["question"])))
            if row["accepts"]:
                g.add((d, MDM.acceptsProposal, iri("decision", row["accepts"])))
            if row.get("supersedes"):  # a revision: both decisions are kept
                g.add((d, MDM.supersedes, iri("decision", row["supersedes"])))
        else:
            agent = iri("model", row["decided_by"])
            g.add((agent, RDF.type, PROV.SoftwareAgent))
            g.add((d, MDM.deciderKind, MDM.byModel))
            g.add((d, MDM.proposesFor, item))
            g.add((d, MDM.reason, Literal(row["reason"])))
        g.add((d, MDM.decidedBy, agent))
        if row["item_type"] == "conflict":
            g.add((d, MDM.chosenValue, Literal(row["value"])))
        else:
            if row["kind"] == "person":
                g.add((d, RDF.type, MDM.MatchDecision))
                g.add((d, MDM.aboutRecord, iri("record", row["rec_a"])))
                g.add((d, MDM.aboutRecord, iri("record", row["rec_b"])))
            g.add((d, MDM.sameEntity, Literal(row["value"] == "same")))

    # view values with lineage, and their typed form where the attribute declares a datatype
    from .sql import TYPED_COLUMNS

    # a store made before the typed columns, opened read-only, has none of them
    have = {c.lower() for c in db.columns(t.values)}
    typed_cols = ", ".join(
        c if c in have else f"CAST(NULL AS {typ}) AS {c}" for c, typ in TYPED_COLUMNS.values()
    )
    kind_of = {a.name: datatype_kind(a.datatype) for a in et.typed_attributes}
    for row in db.query(
        "SELECT view, entity_id, attribute, value, rule, decision_id, changed_at, "
        f"{typed_cols} FROM {t.values} WHERE value IS NOT NULL"
    ):
        v = iri("value", f"{row['view']}|{row['entity_id']}|{row['attribute']}")
        g.add((v, RDF.type, MDM.ViewValue))
        g.add((v, MDM.aboutEntity, iri("entity", row["entity_id"])))
        g.add((v, MDM.inView, iri("view", row["view"])))
        g.add((v, MDM.attribute, Literal(row["attribute"])))
        g.add((v, RDF.value, Literal(row["value"])))
        kind = kind_of.get(row["attribute"])
        typed = row[TYPED_COLUMNS[kind][0]] if kind else None
        if typed is not None:
            g.add((v, MDM.typedValue, _typed(typed, et.datatype_of(row["attribute"]))))
        g.add((v, PROV.generatedAtTime, _ts(row["changed_at"])))
        if row["decision_id"]:
            g.add((v, MDM.selectedBy, iri("decision", row["decision_id"])))
        else:
            g.add((v, MDM.selectedBy, iri("rule", row["rule"])))
    for row in db.query(f"SELECT view, entity_id, attribute, record_id FROM {t.lineage}"):
        v = iri("value", f"{row['view']}|{row['entity_id']}|{row['attribute']}")
        g.add((v, PROV.wasDerivedFrom, iri("record", row["record_id"])))

    # references to entities of other types (or this one), as resolved now
    for row in engine.references():
        ref = iri("reference", f"{row['record_id']}|{row['field']}")
        g.add((ref, RDF.type, MDM.Reference))
        g.add((ref, MDM.fromRecord, iri("record", row["record_id"])))
        g.add((ref, MDM.referenceField, Literal(row["field"])))
        g.add((ref, MDM.referencedType, Literal(row["referenced_type"])))
        how = row["resolved_by"] if row["status"] == "resolved" else row["status"]
        g.add((ref, MDM.resolution, RESOLUTION[how]))
        if row["entity_id"] is not None:
            target = URIRef(
                f"{base}{row['referenced_type']}/entity/{quote(str(row['entity_id']), safe='')}"
            )
            g.add((target, RDF.type, MDM.Entity))
            g.add((ref, MDM.refersTo, target))
    return g


RESOLUTION = {
    "record_id": MDM.byRecordId,
    "key": MDM.byBusinessKey,
    "entity_id": MDM.byEntityId,
    "alias": MDM.byAlias,
    "not_found": MDM.notFound,
    "ambiguous": MDM.ambiguousKey,
    "type_missing": MDM.typeMissing,
    "incomparable": MDM.incomparableKey,
}


def _typed(value, datatype: str) -> Literal:
    """A typed value as an XSD literal; a decimal with its declared scale."""
    if isinstance(value, Decimal):
        scale = int(datatype[:-1].split(",")[1])
        return Literal(value.quantize(Decimal(1).scaleb(-scale)), datatype=XSD.decimal)
    if isinstance(value, bool):
        return Literal(value, datatype=XSD.boolean)
    if isinstance(value, int):
        return Literal(value, datatype=XSD.integer)
    if isinstance(value, datetime):
        return Literal(value.isoformat(), datatype=XSD.dateTime)
    return Literal(value.isoformat(), datatype=XSD.date)


def _ts(value: datetime) -> Literal:
    return Literal(value.isoformat(), datatype=XSD.dateTime)
