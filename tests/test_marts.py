"""Information marts in the model file (issue #41, piece 1): ``[[dimensions]]`` and ``[[facts]]``
are loaded, mapped onto RDF (``mdl:Dimension``, ``mdl:Fact``, ``mdl:DimensionRole``) and checked
by the model shapes: they only project the model's columns, never a personal one; a hub has one
dimension per golden view, which every fact that uses the hub uses (conformed), under a role; a
fact's grain is its link's. MQ13 and MQ14 answer them from the model alone. Nothing is generated
for them yet, so ``model generate`` writes the same project with or without them.

The marts are the ones ``model suggest`` drafts in the committed made-up examples (piece 2,
tests/test_marts_suggest.py), and, for the invoices, a fixture (tests/fixtures/invoices-marts.toml)
with a type 2 dimension. Nothing prints a value."""

import copy
import json
import tomllib
from pathlib import Path

import pytest
from library_accepted import LIBRARY, PERSON, accept
from rdflib import Graph, Literal, URIRef

from concilium.config import ConfigError
from concilium.model import (
    Dimension,
    Fact,
    check_model,
    dump_model,
    fact_roles,
    load_model,
    model_graph,
    parse_model,
)
from concilium.ontology import MDL, MDM, query_text

ROOT = Path(__file__).resolve().parents[1]
INVOICES = ROOT / "examples" / "invoices"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
ANSWERS = json.loads((LIBRARY / "answers.json").read_text(encoding="utf-8"))


def with_marts(example: Path = LIBRARY, fixture: str | None = None) -> dict:
    """The example's draft model (TOML data), with its drafted marts or the fixture's."""
    data = tomllib.loads((example / "model.toml").read_text(encoding="utf-8"))
    if fixture:
        data.update(tomllib.loads((FIXTURES / fixture).read_text(encoding="utf-8")))
    return data


def violations(change=None, example: Path = LIBRARY, fixture: str | None = None):
    d = with_marts(example, fixture)
    if change:
        change(d)
    return check_model(parse_model(d, base_dir=example)).violations


def dimension(d: dict, name: str) -> dict:
    return next(x for x in d["dimensions"] if x["name"] == name)


def fact(d: dict, name: str = "loan") -> dict:
    return next(x for x in d["facts"] if x["name"] == name)


def rows(graph, cq: str, **bindings) -> list[tuple]:
    out = graph.query(query_text(cq), initBindings=bindings)
    return [tuple(None if v is None else str(v) for v in r) for r in out]


# ---------------------------------------------------------------------------- the examples


def test_the_marts_of_the_examples_and_the_fixture_are_drafts_nobody_accepted():
    for path in (LIBRARY / "model.toml", INVOICES / "model.toml",
                 FIXTURES / "invoices-marts.toml"):  # fmt: skip
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        assert data["dimensions"] and data["facts"]
        for item in data["dimensions"] + data["facts"]:
            assert "accepted_by" not in item and item["why"]


# ---------------------------------------------------------------------------- the model file


def test_marts_load_with_their_defaults_and_round_trip_through_the_file():
    m = parse_model(tomllib.loads(dump_model(with_marts())), base_dir=LIBRARY)
    assert m.dimensions == (
        Dimension(name="member", hub="member", view="current",
                  columns=("name", "joined_on", "signed_up_on"), history="type1",
                  why=m.dimensions[0].why),
        Dimension(name="item", hub="item", view="current", columns=(), history="type1",
                  why=m.dimensions[1].why),
    )  # fmt: skip
    assert m.facts == (
        Fact(name="loan", link="loan", columns=("loan_id", "loaned_on", "days", "late_fee"),
             why=m.facts[0].why),
    )  # fmt: skip
    # written after the business vault, before the metrics
    text = dump_model(with_marts())
    assert text.index("[[business_vault]]") < text.index("[[dimensions]]")
    assert text.index("[[dimensions]]") < text.index("[[facts]]") < text.index("[[metrics]]")
    assert [kind for kind, _ in m.elements()].count("dimension") == 2
    assert ("fact", m.facts[0]) in m.elements()


LOADER_ERRORS = {
    "an expression": (
        lambda d: fact(d)["columns"].append("days * 2"),
        "[[facts]] 'loan' columns: 'days * 2' is not a column name: a mart only projects the "
        "model's columns (no expression, no computed column; measures stay in the semantic "
        "layer)",
    ),
    "a measure": (
        lambda d: fact(d).__setitem__("measure", {"column": "late_fee", "agg": "sum"}),
        "[[facts]] 'loan': unknown key(s) measure",
    ),
    "a dimension column by satellite": (
        lambda d: dimension(d, "member")["columns"].append("member_members.name"),
        "[[dimensions]] 'member' columns: 'member_members.name' names a satellite: a "
        "dimension's columns are its hub's reconciled attributes, one value per name whatever "
        "satellite it came from (MQ14 says which), so name the attribute alone",
    ),
    "a column twice": (
        lambda d: fact(d)["columns"].append("days"),
        "[[facts]] 'loan' columns: 'days' gives the column 'days' twice",
    ),
    "columns not a list": (
        lambda d: dimension(d, "member").__setitem__("columns", "name"),
        "[[dimensions]] 'member' columns: a list of column names (empty for none)",
    ),
    "no columns key": (
        lambda d: fact(d).pop("columns"),
        "[[facts]] 'loan': missing columns",
    ),
    "a history the model does not know": (
        lambda d: dimension(d, "member").__setitem__("history", "type3"),
        "[[dimensions]] 'member' history: 'type3'; one of type1, type2",
    ),
    "a fact's own grain": (
        lambda d: fact(d).__setitem__("one_row_per", ["member", "item"]),
        "[[facts]] 'loan' one_row_per: one row of a fact is one row of its link, so the fact "
        "declares none: the link's one_row_per says what it is (MQ12)",
    ),
    "a dimension's grain": (
        lambda d: dimension(d, "member").__setitem__("one_row_per", ["member"]),
        "[[dimensions]] 'member' one_row_per: one row of a dimension is one entity of its hub",
    ),
    "two dimensions of one name": (
        lambda d: d["dimensions"].append(copy.deepcopy(dimension(d, "item"))),
        "two dimensions are named 'item'",
    ),
    "a view that is not a name": (
        lambda d: dimension(d, "member").__setitem__("view", "current view"),
        "[[dimensions]] 'member' view: 'current view' is not a plain name",
    ),
}


@pytest.mark.parametrize("case", sorted(LOADER_ERRORS))
def test_the_loader_refuses_a_mart_it_cannot_read(case):
    change, message = LOADER_ERRORS[case]
    d = with_marts()
    change(d)
    with pytest.raises(ConfigError) as e:
        parse_model(d, base_dir=LIBRARY)
    assert str(e.value).startswith(message), str(e.value)


# ---------------------------------------------------------------------------- RDF


def test_marts_map_onto_rdf_and_round_trip_through_turtle():
    m = parse_model(with_marts(), base_dir=LIBRARY)
    g = model_graph(m)
    b = m.base

    def iri(path: str) -> URIRef:
        return URIRef(b + path)

    dim, f = iri("dimension/member"), iri("fact/loan")
    assert (dim, MDL.dimensionOf, iri("hub/member")) in g
    assert (dim, MDL.goldenView, iri("hub/member/view/current")) in g
    assert (iri("hub/member"), MDL.goldenView, iri("hub/member/view/current")) in g
    assert (iri("hub/member/view/current"), None, MDM.View) in g
    assert (dim, MDL.history, Literal("type1")) in g
    # name is in both satellites of member: the golden view reconciles them into one column
    assert sorted(str(o).removeprefix(b) for o in g.objects(dim, MDL.projects)) == [
        f"satellite/{a}" for a in ("member_events/attribute/name",
                                   "member_events/attribute/signed_up_on",
                                   "member_members/attribute/joined_on",
                                   "member_members/attribute/name")]  # fmt: skip
    assert (f, MDL.factOf, iri("link/loan")) in g
    assert sorted(str(o).removeprefix(b) for o in g.objects(f, MDL.projects)) == [
        f"link/loan/attribute/{c}" for c in ("days", "late_fee", "loan_id", "loaned_on")]  # fmt: skip
    uses = {str(g.value(u, MDL.role)): u for u in g.objects(f, MDL.usesDimension)}
    assert sorted(uses) == ["item", "member"]
    assert g.value(uses["member"], MDL.reference) == iri("link/loan/reference/1")
    assert g.value(uses["member"], MDL.dimension) == dim
    assert g.value(uses["item"], MDL.dimension) == iri("dimension/item")
    # a fact's grain is its link's: the fact itself declares none
    assert (f, MDL.oneRowPer, None) not in g
    assert check_model(m).violations == []
    back = Graph().parse(data=g.serialize(format="turtle"), format="turtle")
    assert len(back) == len(g)
    assert check_model(m, graph=back).violations == []
    assert rows(back, "MQ13") == rows(g, "MQ13")


def test_the_roles_of_a_hub_joined_twice_are_the_link_columns():
    """A link that joins one hub twice (made up: the loan's item column read as a second
    member) gives each its ``from`` column as the role; both use the one dimension member."""

    def twice(d):
        lk = d["links"][0]
        lk["hubs"] = ["member", "member"]
        lk["one_row_per"] = ["member_ref", "item_code", "loaned_on"]
        d["dimensions"] = [dimension(d, "member")]

    d = with_marts()
    twice(d)
    m = parse_model(d, base_dir=LIBRARY)
    assert [(r.role, r.hub, r.column, r.dimensions) for r in fact_roles(m, m.facts[0])] == [
        ("member_ref", "member", "member_ref", ("member",)),
        ("item_code", "member", "item_code", ("member",)),
    ]
    assert check_model(m).violations == []
    assert rows(model_graph(m), "MQ13") == [
        ("loan", "loan", "item_code", "member", "item_code", "member", "current"),
        ("loan", "loan", "member_ref", "member", "member_ref", "member", "current"),
    ]


# ---------------------------------------------------------------------------- the shapes


def _second_member_dimension(d):
    other = copy.deepcopy(dimension(d, "member"))
    other["name"] = "member_again"
    d["dimensions"].append(other)


def _personal_fee(d):
    d["links"][0]["personal"] = ["late_fee"]


SHAPE_REFUSALS = {
    "projection only: a dimension column no satellite of its hub has": (
        lambda d: dimension(d, "member")["columns"].append("late_fee"),
        ["dimension 'member': projects late_fee, which is not an attribute of a satellite of the "
         "hub member: a dimension's columns are its hub's satellites' attributes, unchanged"],
    ),
    "projection only: a fact column its link does not have": (
        lambda d: fact(d)["columns"].append("name"),
        ["fact 'loan': projects name, which is not a payload column of the link loan or an "
         "attribute of one of its satellites: a fact's columns are its link's, unchanged"],
    ),
    "projection only: a fact column of another element's satellite": (
        lambda d: fact(d)["columns"].append("member_members.joined_on"),
        ["fact 'loan': projects joined_on, which is not a payload column of the link loan or an "
         "attribute of one of its satellites: a fact's columns are its link's, unchanged "
         "(attribute 'joined_on' of satellite 'member_members')"],
    ),
    "no personal attribute in a dimension": (
        lambda d: dimension(d, "member")["columns"].append("phone"),
        [f"dimension 'member': projects phone, which {s} marks personal: a personal attribute "
         "is never a column of a mart (it stays in the vault and the golden satellite)"
         for s in ("member_events", "member_members")],
    ),
    "no personal attribute in a fact": (
        _personal_fee,
        ["fact 'loan': projects late_fee, which loan marks personal: a personal attribute is "
         "never a column of a mart (it stays in the vault and the golden satellite)",
         "metric 'late_fees': measures late_fee, which is personal: a personal column is never "
         "in a mart, so no metric measures it; measure another column"],
    ),
    "fact references: a hub with no dimension": (
        lambda d: d["dimensions"].remove(dimension(d, "item")),
        ["role 'item' of fact 'loan': uses the hub item, which has no dimension in the model: "
         "every hub a fact's link joins needs one (a [[dimensions]] with hub = item)"],
    ),
    "conformance: two dimensions of one hub on one view": (
        _second_member_dimension,
        ["dimension 'member': is one of two dimensions of the hub member on the golden view "
         "current (the other is member_again): facts that use a hub use one dimension of it "
         "(conformed dimensions), so keep one",
         "dimension 'member_again': is one of two dimensions of the hub member on the golden "
         "view current (the other is member): facts that use a hub use one dimension of it "
         "(conformed dimensions), so keep one",
         "role 'member' of fact 'loan': could use two dimensions of the hub member (member and "
         "member_again): a fact uses the one dimension of each hub, so keep one"],
    ),
    "a golden view the hub does not have": (
        lambda d: dimension(d, "member").__setitem__("view", "confirmed_only"),
        ["dimension 'member': projects the golden view confirmed_only, which Concilium does not "
         "keep of the hub member: every hub of a model has one golden view, current"],
    ),
    "a dimension of a link": (
        lambda d: dimension(d, "item").__setitem__("hub", "loan"),
        ["dimension 'item': is a dimension of something that is not a hub of the model (hub = "
         "...) ('loan')",
         "role 'item' of fact 'loan': uses the hub item, which has no dimension in the model: "
         "every hub a fact's link joins needs one (a [[dimensions]] with hub = item)"],
    ),
    "a fact of a hub": (
        lambda d: fact(d).__setitem__("link", "member"),
        ["fact 'loan': is a fact of something that is not a link of the model (link = ...) "
         "('member')",
         *(f"metric {m!r}: measures {c} of the link loan, and no fact of loan projects it: "
           "metrics are computed from the information marts; add " + c + " to the columns of a "
           "fact of loan, or a [[facts]] of it (model suggest drafts one)"
           for m, c in (("average_loan_days", "days"), ("late_fees", "late_fee"),
                        ("loans_per_month", "loan_id")))],
    ),
    "a mart with no evidence": (
        lambda d: dimension(d, "item").pop("why"),
        ["dimension 'item': has no evidence: give a why (the measured fact or the question "
         "behind it)"],
    ),
}  # fmt: skip


@pytest.mark.parametrize("case", sorted(SHAPE_REFUSALS))
def test_the_shapes_refuse_a_mart_by_name(case):
    change, expected = SHAPE_REFUSALS[case]
    assert violations(change) == expected


def test_a_fact_column_in_two_satellites_of_its_link_is_named_by_satellite():
    """Two satellites of the link (made up: notes on loans from two files) with one attribute:
    a plain name is refused, ``satellite.attribute`` names the one it is."""

    def sats(d):
        for name in ("loan_desk", "loan_web"):
            d["satellites"].append({"name": name, "parent": "loan", "source": "loans",
                                    "attributes": {"note": "text"}, "why": "made up"})  # fmt: skip
        fact(d)["columns"].append("note")

    assert violations(sats) == [
        "fact 'loan': projects note from more than one satellite of its link (loan_desk and "
        "loan_web): name the one it is (satellite.column)"
    ]

    def qualified(d):
        sats(d)
        fact(d)["columns"][-1] = "loan_web.note"

    assert violations(qualified) == []


def test_conformed_dimensions_across_the_invoice_facts():
    """The invoices' four facts use the dimension invoice, two use customer: one dimension per
    hub, so every fact that uses a hub uses the same one."""
    assert violations(example=INVOICES, fixture="invoices-marts.toml") == []
    m = parse_model(with_marts(INVOICES, "invoices-marts.toml"), base_dir=INVOICES)
    got = rows(model_graph(m), "MQ13")
    by_dimension: dict[str, set[str]] = {}
    for f, _link, _role, _hub, _col, dim, view in got:
        assert view == "current"
        by_dimension.setdefault(dim, set()).add(f)
    assert by_dimension == {
        "invoice": {"invoice_customer", "invoice_line", "credit_note", "accrual"},
        "customer": {"invoice_customer", "credit_note", "accrual"},
        "item": {"invoice_line"},
    }
    # type 2 history on a hub with no satellite: every golden satellite keeps its history
    assert next(d for d in m.dimensions if d.name == "item").history == "type2"


def test_the_shapes_refuse_an_rdf_form_not_from_the_loader():
    """A graph edited by hand: a fact that declares its own grain, a history the model does not
    know, one role for two hubs, a hub of the link the fact does not use, a dimension of another
    hub, and a role for another link's reference."""
    m = parse_model(with_marts(), base_dir=LIBRARY)
    g = model_graph(m)
    b = m.base
    f, u1 = URIRef(b + "fact/loan"), URIRef(b + "fact/loan/reference/1")
    u2 = URIRef(b + "fact/loan/reference/2")
    g.add((f, MDL.oneRowPer, URIRef(b + "link/loan/reference/1")))
    g.set((URIRef(b + "dimension/member"), MDL.history, Literal("type3")))
    g.set((u2, MDL.role, Literal("member")))
    found = check_model(m, graph=g).violations
    assert "fact 'loan': declares what one row is (one_row_per), and only a link or a " \
           "satellite can" in found  # fmt: skip
    assert "dimension 'member': has no known history (type1 or type2) ('type3')" in found
    assert ("fact 'loan': uses two of its link's hubs under one role member (a role is the "
            "hub's name, or the link's column for a hub it joins more than once): roles must "
            "differ, so rename one of the link's columns") in found  # fmt: skip

    g = model_graph(m)
    g.remove((f, MDL.usesDimension, u2))
    g.set((u1, MDL.dimension, URIRef(b + "dimension/item")))
    found = check_model(m, graph=g).violations
    assert ("fact 'loan': does not use the hub item its link joins (reference 2): a fact uses a "
            "dimension for every hub its link joins") in found  # fmt: skip
    assert ("role 'member' of fact 'loan': uses the dimension item, which is not of the hub "
            "member its reference joins") in found  # fmt: skip

    g = model_graph(m)
    g.set((u1, MDL.reference, URIRef(b + "link/other/reference/1")))
    g.add((URIRef(b + "link/other/reference/1"), MDL.hub, URIRef(b + "hub/member")))
    g.add((URIRef(b + "link/other/reference/1"), MDL.position, Literal(1)))
    found = check_model(m, graph=g).violations
    assert "role 'member' of fact 'loan': is for a reference that is not one of its fact's " \
           "link" in found  # fmt: skip


# ---------------------------------------------------------------------------- questions


def test_mq13_and_mq14_answer_the_library_marts():
    g = model_graph(parse_model(with_marts(), base_dir=LIBRARY))
    keys13 = ("fact", "link", "role", "hub", "column", "dimension", "view")
    assert rows(g, "MQ13") == [tuple(a[k] for k in keys13) for a in ANSWERS["MQ13"]["rows"]]
    assert rows(g, "MQ13", fact=Literal("loan")) == rows(g, "MQ13")
    assert rows(g, "MQ13", fact=Literal("member")) == []
    keys14 = ("mart", "kind", "of", "column", "from", "from_kind", "source")
    want = [tuple(a[k] for k in keys14) + (str(a["personal"]).lower(),)
            for a in ANSWERS["MQ14"]["rows"]]  # fmt: skip
    assert rows(g, "MQ14") == want
    assert rows(g, "MQ14", mart=Literal("member")) == want[:4]


def test_mq14_says_a_personal_column_is_personal():
    d = with_marts()
    dimension(d, "member")["columns"].append("phone")
    g = model_graph(parse_model(d, base_dir=LIBRARY))
    got = [r for r in rows(g, "MQ14") if r[3] == "phone"]
    assert [(r[4], r[-1]) for r in got] == [("member_events", "true"), ("member_members", "true")]


def test_mq05_lists_the_marts_with_their_evidence():
    g = model_graph(parse_model(with_marts(), base_dir=LIBRARY))
    got = {(str(r.kind), str(r.element)) for r in g.query(query_text("MQ05"))}
    assert {("dimension", "member"), ("dimension", "item"), ("fact", "loan")} <= got


# ---------------------------------------------------------------------------- accepted


def without_marts(path: Path, metrics: bool = False) -> Path:
    """The model at ``path`` with its marts taken out, and its metrics (computed from the marts,
    piece 4: without a fact a metric is refused) unless ``metrics``."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    data.pop("dimensions", None)
    data.pop("facts", None)
    if not metrics:
        data.pop("metrics", None)
    path.write_text(dump_model(data), encoding="utf-8")
    return path


def without_metrics(path: Path) -> Path:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    data.pop("metrics", None)
    path.write_text(dump_model(data), encoding="utf-8")
    return path


def test_marts_are_elements_a_person_accepts(tmp_path):
    m = parse_model(with_marts(), base_dir=LIBRARY)
    assert {"dimension 'member'", "dimension 'item'", "fact 'loan'"} <= set(
        check_model(m).not_accepted
    )
    m = load_model(accept(tmp_path / "lib"))
    assert check_model(m).not_accepted == [] and check_model(m).violations == []
    assert {e.accepted_by for e in m.dimensions + m.facts} == {PERSON}


def test_model_generate_adds_the_marts_and_changes_nothing_else(tmp_path):
    """The marts are generated (issue #41): their own files and MetricFlow's semantic models on
    them (piece 4), and nothing else changes (the key crosswalks are there with or without
    marts); nothing is left out. Both without metrics: a metric is computed from a fact. The member key (email)
    is personal, so dim_member shows no key; were it not, the survivor each entity shows would
    be a model of its own (member_business_key: the hub has satellites, so its key is no
    golden value)."""
    from concilium.model_dbt import MARKER, generate

    plain = load_model(without_marts(accept(tmp_path / "plain")))
    marts = load_model(without_metrics(accept(tmp_path / "marts")))
    assert plain.dimensions == () and len(marts.dimensions + marts.facts) == 3
    a = generate(plain, tmp_path / "dbt-plain", data_dir=tmp_path / "plain")
    b = generate(marts, tmp_path / "dbt-marts", data_dir=tmp_path / "plain")
    assert b["left_out"] == a["left_out"] == []
    assert b["models"] == a["models"] + 3  # dim_member, dim_item, fct_loan
    assert b["marts"] == {"dim_member": 1, "dim_item": 1, "fct_loan": 1} and a["marts"] == {}
    ma = json.loads((tmp_path / "dbt-plain" / MARKER).read_text(encoding="utf-8"))
    mb = json.loads((tmp_path / "dbt-marts" / MARKER).read_text(encoding="utf-8"))
    assert {"models/reconciled/member_keys.sql", "models/reconciled/item_keys.sql"} <= set(
        ma["files"])  # fmt: skip
    added = set(mb["files"]) - set(ma["files"])
    assert added == {
        "models/marts/_marts.yml",
        "models/marts/dim_member_v1.sql",
        "models/marts/dim_item_v1.sql",
        "models/marts/fct_loan_v1.sql",
        "models/semantic/_semantic_models.yml",
    }
    assert set(ma["files"]) <= set(mb["files"])
    assert {f for f in ma["sha256"] if ma["sha256"][f] != mb["sha256"][f]} == set()
    # a key that is not personal: the dimension shows the survivor, from member_business_key
    path = accept(tmp_path / "shown")
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    next(h for h in data["hubs"] if h["name"] == "member").pop("personal")
    path.write_text(dump_model(data), encoding="utf-8")
    c = generate(load_model(path), tmp_path / "dbt-shown")
    assert c["models"] == b["models"] + 1
    assert (tmp_path / "dbt-shown" / "models/reconciled/member_business_key.sql").is_file()


def test_a_mart_that_breaks_a_shape_blocks_generate(tmp_path):
    from concilium.model_dbt import GenerateRefused, plan

    path = accept(tmp_path / "lib")
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    dimension(data, "member")["columns"].append("phone")
    path.write_text(dump_model(data), encoding="utf-8")
    with pytest.raises(GenerateRefused) as e:
        plan(load_model(path))
    assert any("projects phone, which member_members marks personal" in r for r in e.value.reasons)
