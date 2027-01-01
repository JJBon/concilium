"""The model shapes accept the library draft and refuse each kind of malformed model, in plain
words."""

import copy
import tomllib
from pathlib import Path

import pytest

from concilium import cli
from concilium.model import check_model, dump_model, parse_model

LIBRARY = Path(__file__).resolve().parents[1] / "examples" / "library"
DRAFT = tomllib.loads((LIBRARY / "model.toml").read_text(encoding="utf-8"))


def violations(fn):
    d = copy.deepcopy(DRAFT)
    fn(d)
    return check_model(parse_model(d, base_dir=LIBRARY)).violations


def test_the_draft_conforms():
    assert violations(lambda d: None) == []


def _hub(d, name):
    return next(h for h in d["hubs"] if h["name"] == name)


def _rename(link, old, new):
    """A hub renamed in a link's hubs, and in its one_row_per (the loader refuses a name there
    that the link does not have)."""
    link["hubs"] = [new if h == old else h for h in link["hubs"]]
    link["one_row_per"] = [new if h == old else h for h in link.get("one_row_per", [])]


def _remove_question_file(d):
    d["model"].pop("questions")


CASES = {
    "a hub with no business key": (
        lambda d: _hub(d, "item").__setitem__("business_key", []),
        "hub 'item': has no business key",
    ),
    "a hub from a source not in the model": (
        lambda d: _hub(d, "item").__setitem__("sources", ["catalogue"]),
        "hub 'item': names a source that is not in the model ('catalogue')",
    ),
    "a link to a hub that does not exist": (
        lambda d: _rename(d["links"][0], "item", "itme"),
        "reference 2 of link 'loan': joins a hub that is not in the model ('itme')",
    ),
    "a link that joins one hub": (
        lambda d: d["links"][0].update(
            hubs=["member"],
            **{"from": {"source": "loans", "columns": ["member_ref"]}},
            one_row_per=["member", "loaned_on"],
        ),
        "link 'loan': joins fewer than two hubs",
    ),
    "a link from a source not in the model": (
        lambda d: d["links"][0]["from"].__setitem__("source", "loanz"),
        "link 'loan': names a source that is not in the model ('loanz')",
    ),
    "a satellite whose parent does not exist": (
        lambda d: d["satellites"][0].update(parent="memer", one_row_per=["memer"]),
        "satellite 'member_members': has a parent that is not a hub or link of the model ('memer')",
    ),
    "a satellite with no attributes": (
        lambda d: d["satellites"][1].__setitem__("attributes", {}),
        "satellite 'member_events': has no attributes",
    ),
    "a metric measuring an undeclared column": (
        lambda d: d["metrics"][2]["measure"].__setitem__("column", "fee"),
        "metric 'late_fees': measures a column that is not a declared attribute of a "
        "transaction link or a satellite",
    ),
    "a metric on a link that is not a transaction link": (
        lambda d: d["links"][0].__setitem__("kind", "relationship"),
        "metric 'loans_per_month': measures a column that is not a declared attribute",
    ),
    "a metric answering a question not in the file": (
        lambda d: d["metrics"][0].__setitem__("question", "Q9"),
        "metric 'loans_per_month': answers a question that is not in the questions file ('Q9')",
    ),
    "metrics with no questions file": (
        _remove_question_file,
        "metric 'late_fees': answers a question that is not in the questions file ('Q4')",
    ),
    "a metric timed by a column that is not a date": (
        lambda d: d["metrics"][1].__setitem__("time", "days"),
        "metric 'average_loan_days': has a time that is not a date or timestamp attribute",
    ),
    "a metric grouped by an unknown hub": (
        lambda d: d["metrics"][2].__setitem__("by", ["borrower"]),
        "metric 'late_fees': is grouped by a hub that is not in the model ('borrower')",
    ),
    "an element with no evidence": (
        lambda d: d["satellites"][1].pop("why"),
        "satellite 'member_events': has no evidence: give a why",
    ),
    "a source with no evidence": (
        lambda d: d["sources"][2].__setitem__("why", " "),
        "source 'loans': has no evidence",
    ),
    "a check on an attribute that does not exist": (
        lambda d: d["checks"][0].__setitem__("target", "member_members.nickname"),
        "check 'member_members.nickname': tests an attribute that is not declared in the model",
    ),
    "a point-in-time over a hub that does not exist": (
        lambda d: d["business_vault"][0].__setitem__("pit", ["patron"]),
        "point-in-time 'pit_patron': is over a hub that is not in the model ('patron')",
    ),
    "a bridge through a link that does not exist": (
        lambda d: d["business_vault"][0].__setitem__(
            "bridges", [{"name": "b", "links": ["lend"], "why": "a metric crosses it"}]
        ),
        "bridge 'b': goes through a link that is not in the model ('lend')",
    ),
    # review 4, M4 (p10): a metric on a hub's satellite would measure the golden satellite's
    # current value of every entity, in time by when Concilium reconciled it
    "a metric on a hub's satellite": (
        lambda d: d["metrics"][1].update(
            measure={"satellite": "member_members", "column": "joined_on", "agg": "count"},
            time="joined_on",
        ),
        "metric 'average_loan_days': measures joined_on of the satellite member_members of the "
        "hub member: a metric on a hub's satellite is not generated",
    ),
    # review 4, S4 (p15): MetricFlow refuses these names, and the semantic layer is named
    # after the elements
    "an attribute MetricFlow cannot name": (
        lambda d: (
            d["satellites"][0].__setitem__(
                "attributes", {"Name": "text", "phone": "text", "joined_on": "date"}
            )
            or d["satellites"][0].pop("personal", None)
        ),
        "attribute 'Name' of satellite 'member_members': its name Name is not one MetricFlow takes",
    ),
    "a hub MetricFlow cannot name": (
        lambda d: [
            _hub(d, "item").__setitem__("name", "item__x"),
            _rename(d["links"][0], "item", "item__x"),
        ],
        "hub 'item__x': its name item__x is not one MetricFlow takes",
    ),
    "a link MetricFlow cannot name": (
        lambda d: [
            d["links"][0].__setitem__("name", "loan_"),
            [m["measure"].__setitem__("link", "loan_") for m in d["metrics"]],
        ],
        "link 'loan_': its name loan_ is not one MetricFlow takes",
    ),
}


def test_a_personal_attribute_must_be_one_of_the_satellites():
    from concilium.config import ConfigError

    d = copy.deepcopy(DRAFT)
    d["satellites"][0]["personal"] = ["mobile"]
    with pytest.raises(ConfigError, match="personal: 'mobile' is not one of its attributes"):
        parse_model(d, base_dir=LIBRARY)


def test_personal_round_trips_through_the_file_and_the_graph():
    from rdflib import RDF, Literal

    from concilium.model import model_graph
    from concilium.ontology import MDL

    m = parse_model(copy.deepcopy(DRAFT), base_dir=LIBRARY)
    assert m.satellites[0].personal == ("phone",)
    again = parse_model(tomllib.loads(dump_model(copy.deepcopy(DRAFT))), base_dir=LIBRARY)
    assert again.satellites[0].personal == ("phone",)
    g = model_graph(m)
    flagged = set(g.subjects(MDL.personal, Literal(True)))
    personal = {str(g.value(a, MDL.column)).rsplit("/", 3)[-3]
                for a in flagged if (a, RDF.type, MDL.Attribute) in g}  # fmt: skip
    assert personal == {"members", "events"}
    # the member hub's key (an email) is personal too, on its key part
    keys = {str(a) for a in flagged if (a, RDF.type, MDL.KeyPart) in g}
    assert keys == {m.base + "hub/member/key/email"}
    assert m.hubs[0].personal == ("email",) and again.hubs[0].personal == ("email",)


@pytest.mark.parametrize("case", sorted(CASES))
def test_a_malformed_model_is_refused(case):
    change, message = CASES[case]
    found = violations(change)
    assert any(v.startswith(message) for v in found), found


def test_cli_check_refuses_with_plain_words(tmp_path, capsys):
    d = copy.deepcopy(DRAFT)
    _rename(d["links"][0], "item", "itme")
    d["model"]["questions"] = str(LIBRARY / "questions.md")
    for s in d["sources"]:
        s["file"] = str(LIBRARY / s["file"])
    p = tmp_path / "model.toml"
    p.write_text(dump_model(d), encoding="utf-8")
    assert cli.main(["model", "check", str(p)]) == 1
    out = capsys.readouterr().out
    assert "is not well formed (2)" in out
    assert "joins a hub that is not in the model ('itme')" in out
    # the drafted fact loan names it too: its link joins a hub with no dimension
    assert "role 'itme' of fact 'loan': uses the hub itme, which has no dimension" in out
    p.write_text("[model]\nname = 'x'\n[[hubs]]\nname = 'h'\n", encoding="utf-8")
    assert cli.main(["model", "check", str(p)]) == 2
    assert "missing business_key" in capsys.readouterr().err


def test_accepted_elements_and_open_questions():
    d = copy.deepcopy(DRAFT)
    for section in (
        "sources",
        "hubs",
        "links",
        "satellites",
        "metrics",
        "checks",
        "business_vault",
        "dimensions",
        "facts",
    ):
        for e in d[section]:
            e["accepted_by"] = "a steward"
            e.pop("ask", None)
            e.pop("draft", None)
    r = check_model(parse_model(d, base_dir=LIBRARY))
    assert r.conforms and r.open == [] and r.not_accepted == []


def test_a_versions_column_other_than_observed_at_is_refused():
    """The loader refuses it in plain words; the shapes refuse a graph that says so too."""
    from rdflib import RDF, URIRef

    from concilium.model import check_graph, model_graph
    from concilium.ontology import MDL

    m = parse_model(copy.deepcopy(DRAFT), base_dir=LIBRARY)
    g = model_graph(m)
    assert check_graph(g) == []
    events = URIRef(m.base + "source/events")
    signed = URIRef(m.base + "source/events/column/signed_up_on")
    g.add((signed, RDF.type, MDL.Column))
    g.add((events, MDL.versionedBy, signed))
    got = check_graph(g)
    assert any("has a versions column that is not its observed_at column" in v for v in got), got
