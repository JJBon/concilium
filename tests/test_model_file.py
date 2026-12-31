"""The model file: its form (ConfigError with clear messages) and its RDF form."""

import copy
import tomllib
from pathlib import Path

import pytest
from rdflib import Literal, URIRef
from rdflib.namespace import RDF, RDFS

from concilium.config import ConfigError
from concilium.model import (
    dump_model,
    load_model,
    model_graph,
    parse_model,
    parse_questions,
)
from concilium.ontology import MDL, MDM

LIBRARY = Path(__file__).resolve().parents[1] / "examples" / "library"
DRAFT = tomllib.loads((LIBRARY / "model.toml").read_text(encoding="utf-8"))


def parse(d):
    return parse_model(d, base_dir=LIBRARY)


def changed(fn):
    d = copy.deepcopy(DRAFT)
    fn(d)
    return d


def test_the_draft_loads():
    m = load_model(LIBRARY / "model.toml")
    assert m.name == "library" and set(m.questions) == {"Q1", "Q2", "Q3", "Q4"}
    assert [h.name for h in m.hubs] == ["member", "item"]
    assert m.links[0].refers_to == {"member_ref": ("members.member_no", "events.attendee_id")}
    assert m.metrics[0].of_kind == "link" and m.metrics[0].grain == "month"
    assert [p.hub for p in m.pits] == ["member"]
    assert m.hubs[0].columns_in("events") == ("email",)
    # members has one row per version of a record, ordered by updated_at
    assert [(x.name, x.versions) for x in m.sources] == [
        ("members", "updated_at"),
        ("events", None),
        ("loans", None),
    ]


def test_dump_and_parse_round_trip():
    text = dump_model(DRAFT, ["a header"])
    assert text.startswith("# a header\n")
    assert tomllib.loads(text) == DRAFT


def test_questions_file_format():
    q = parse_questions("# Questions\nQ1: Who?\n- **Q2** How many?\nq3) Which?\nQ1: again\n")
    assert q == {"Q1": "Who?", "Q2": "How many?", "Q3": "Which?"}


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda d: d.pop("model"), r"\[model\] is required"),
        (lambda d: d.__setitem__("hub", []), "unknown section"),
        (lambda d: d["model"].__setitem__("name", "my model"), "not a plain name"),
        (
            lambda d: d["model"].__setitem__("questions", "nope.md"),
            "cannot read the questions file nope.md",
        ),
        (lambda d: d["hubs"][0].__setitem__("bussiness_key", ["x"]), "unknown key.*bussiness_key"),
        (lambda d: d["hubs"][0].pop("business_key"), r"'member': missing business_key"),
        (lambda d: d["links"][0].__setitem__("kind", "event"), "kind: 'event'; one of"),
        (lambda d: d["links"][0]["from"]["columns"].pop(), "1 column.s. for 2 hub"),
        (lambda d: d["links"][0]["refers_to"].__setitem__("other", ["a.b"]), "not one of"),
        (
            lambda d: d["links"][0]["refers_to"].__setitem__("member_ref", ["members"]),
            "element.column",
        ),
        (lambda d: d["satellites"][0].__setitem__("attributes", ["name"]), "a table"),
        (lambda d: d["metrics"][0]["measure"].__setitem__("agg", "avg"), "'avg'; one of"),
        (lambda d: d["metrics"][0]["measure"].__setitem__("satellite", "x"), "one link or one"),
        (lambda d: d["metrics"][0].__setitem__("grain", "hour"), "grain: 'hour'"),
        (lambda d: d["checks"][0].__setitem__("required", "yes"), "true or false"),
        (lambda d: d["sources"].append(dict(d["sources"][0])), "two sources are named 'members'"),
        (lambda d: d["hubs"][0].__setitem__("why", 3), "a string, not int"),
        (
            lambda d: d["sources"][1].__setitem__("versions", "signed_up_on"),
            "versions: 'signed_up_on' is not the source's observed_at .'updated_at'.",
        ),
        (
            lambda d: d["sources"][0].__setitem__("record_id", ["member_no", "updated_at"]),
            "versions: 'updated_at' is part of the record id",
        ),
    ],
)
def test_form_errors_are_clear(change, message):
    with pytest.raises(ConfigError, match=message):
        parse(changed(change))


def test_not_toml(tmp_path):
    p = tmp_path / "m.toml"
    p.write_text("[model\nname=", encoding="utf-8")
    with pytest.raises(ConfigError, match="not valid TOML"):
        load_model(p)
    with pytest.raises(ConfigError, match="cannot read the model file"):
        load_model(tmp_path / "missing.toml")


def test_the_rdf_form_is_one_to_one():
    m = parse(DRAFT)
    g = model_graph(m)
    base = m.base
    hub = URIRef(base + "hub/member")
    assert (hub, RDF.type, MDL.Hub) in g
    assert (hub, MDL.businessKey, Literal("email")) in g
    assert set(g.objects(hub, MDL.whenKeyMissing)) == {Literal("name"), Literal("phone")}
    src = URIRef(base + "source/members")
    assert (src, RDF.type, MDM.Source) in g
    assert (src, MDL.recordId, URIRef(base + "source/members/column/member_no")) in g
    updated = URIRef(base + "source/members/column/updated_at")
    assert (src, MDL.versionedBy, updated) in g and (src, MDL.observedAt, updated) in g
    assert not list(g.objects(URIRef(base + "source/events"), MDL.versionedBy))
    link = URIRef(base + "link/loan")
    assert (link, RDF.type, MDL.TransactionLink) in g
    refs = sorted(g.objects(link, MDL.hasReference))
    assert len(refs) == 2
    metric = URIRef(base + "metric/late_fees")
    assert (metric, MDL.measure, URIRef(base + "link/loan/attribute/late_fee")) in g
    assert (metric, MDL.groupBy, hub) in g
    assert (metric, MDL.draft, Literal(True)) in g
    q4 = URIRef(base + "question/Q4")
    assert (metric, MDL.answers, q4) in g and (q4, RDF.type, MDL.Question) in g
    sat = URIRef(base + "satellite/member_members")
    attrs = {
        str(g.value(a, RDFS.label)): str(g.value(a, MDL.datatype))
        for a in g.objects(sat, MDL.hasAttribute)
    }
    assert attrs == {"name": "text", "phone": "text", "joined_on": "date"}
    every = [e for _, e in m.elements()]
    assert all(e.why for e in every)
    assert len(list(g.subjects(MDL.evidence, None))) == len(every)


def test_a_base_iri_can_be_given():
    m = parse(changed(lambda d: d["model"].__setitem__("base", "https://example.org/lib")))
    assert m.base == "https://example.org/lib/"
    assert (URIRef("https://example.org/lib/hub/item"), RDF.type, MDL.Hub) in model_graph(m)
