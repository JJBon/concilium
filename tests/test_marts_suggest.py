"""``model suggest`` drafts information marts (issue #41, piece 2): a dimension per hub (its
golden view current, type 1, its satellites' attributes by name, never a personal one) and a fact
per link (its payload and its satellites' attributes, never a hub reference or a personal one),
each with a why that says where its columns come from and asks the person whether they are the
ones consumers need. A person accepts them; nothing is generated for them yet.

Made-up data only (the library and invoices examples, and small files written here); nothing
prints a value."""

import csv
import json
import tomllib
from pathlib import Path

import pytest
from library_accepted import LIBRARY, PERSON, accept
from rdflib import Literal

from concilium.model import check_model, load_model, model_graph, parse_model
from concilium.model_suggest import _Suggester, format_suggestion, suggest_model
from concilium.ontology import query_text

ROOT = Path(__file__).resolve().parents[1]
INVOICES = ROOT / "examples" / "invoices"
LIBRARY_FILES = ("members.csv", "events.csv", "loans.csv")
INVOICE_FILES = ("customers.csv", "invoices.csv", "invoice_lines.csv", "credit_notes.csv",
                 "accruals.csv")  # fmt: skip
ANSWERS = json.loads((LIBRARY / "answers.json").read_text(encoding="utf-8"))


def suggested(example: Path, files) -> dict:
    s = suggest_model([example / f for f in files], questions=example / "questions.md",
                      relative_to=example)  # fmt: skip
    return s


@pytest.fixture(scope="module")
def library():
    return suggested(LIBRARY, LIBRARY_FILES)


@pytest.fixture(scope="module")
def invoices():
    return suggested(INVOICES, INVOICE_FILES)


def marts(s: dict) -> tuple[dict, dict]:
    d = s["model"]
    return ({x["name"]: x for x in d["dimensions"]}, {x["name"]: x for x in d["facts"]})


def contains_all(text: str, facts: list[str]) -> None:
    for f in facts:
        assert f in text, (f, text)


def rows(graph, cq: str, **bindings) -> list[tuple]:
    out = graph.query(query_text(cq), initBindings=bindings)
    return [tuple(None if v is None else str(v) for v in r) for r in out]


# ---------------------------------------------------------------------------- the examples


def test_the_library_draft_has_a_dimension_per_hub_and_a_fact_per_link(library):
    dims, facts = marts(library)
    assert [(d["name"], d["hub"], d["view"], d["columns"], d["history"])
            for d in dims.values()] == [
        ("member", "member", "current", ["name", "joined_on", "signed_up_on"], "type1"),
        ("item", "item", "current", [], "type1"),
    ]  # fmt: skip
    assert [(f["name"], f["link"], f["columns"]) for f in facts.values()] == [
        ("loan", "loan", ["loan_id", "loaned_on", "days", "late_fee"]),
    ]
    for kind, by_name in (("dimension", dims), ("fact", facts)):
        for name, want in ANSWERS["marts_evidence"][kind].items():
            contains_all(by_name[name]["why"], want)


def test_the_invoices_draft_conforms_its_dimensions_across_four_facts(invoices):
    dims, facts = marts(invoices)
    assert {n: d["columns"] for n, d in dims.items()} == {
        "customer": ["name", "city"], "invoice": [], "item": []}  # fmt: skip
    assert {n: f["columns"] for n, f in facts.items()} == {
        "invoice_customer": ["issued_on", "due_on", "total"],
        "invoice_line": ["line_id", "quantity", "unit_price", "amount"],
        "credit_note": ["credit_note_no", "issued_on", "amount"],
        "accrual": ["accrual_id", "period_end", "amount"],
    }
    # invoice_no is the invoices' row id and the link's reference to the hub invoice: the fact
    # uses it through the dimension invoice, not as a column of its own
    contains_all(facts["invoice_customer"]["why"], [
        "one row per invoice (the link's one_row_per)",
        "invoice_no is left out: it is the link's reference to the hub invoice"])  # fmt: skip
    contains_all(dims["invoice"]["why"], ["has no satellite", "used by the facts invoice_customer, "
                                          "invoice_line, credit_note and accrual"])  # fmt: skip
    m = parse_model(tomllib.loads(invoices["toml"]), base_dir=INVOICES)
    by_dimension: dict[str, set[str]] = {}
    for f, _link, _role, _hub, _col, dim, _view in rows(model_graph(m), "MQ13"):
        by_dimension.setdefault(dim, set()).add(f)
    assert by_dimension == {
        "invoice": {"invoice_customer", "invoice_line", "credit_note", "accrual"},
        "customer": {"invoice_customer", "credit_note", "accrual"},
        "item": {"invoice_line"},
    }


@pytest.mark.parametrize("example, files", [(LIBRARY, LIBRARY_FILES), (INVOICES, INVOICE_FILES)])
def test_the_drafted_marts_pass_the_shapes_and_nobody_accepted_them(example, files):
    s = suggested(example, files)
    m = parse_model(tomllib.loads(s["toml"]), base_dir=example)
    r = check_model(m)
    assert r.violations == []
    marts_ = [f"dimension {d.name!r}" for d in m.dimensions] + [f"fact {f.name!r}" for f in m.facts]
    assert marts_ and set(marts_) <= set(r.not_accepted)
    assert all(e.accepted_by is None and e.ask is None for e in m.dimensions + m.facts)
    # the committed example is this draft, marts included
    assert (example / "model.toml").read_text(encoding="utf-8") == s["toml"]


def test_mq13_and_mq14_answer_the_committed_library_draft():
    g = model_graph(load_model(LIBRARY / "model.toml"))
    keys13 = ("fact", "link", "role", "hub", "column", "dimension", "view")
    assert rows(g, "MQ13") == [tuple(a[k] for k in keys13) for a in ANSWERS["MQ13"]["rows"]]
    keys14 = ("mart", "kind", "of", "column", "from", "from_kind", "source")
    assert rows(g, "MQ14") == [tuple(a[k] for k in keys14) + (str(a["personal"]).lower(),)
                               for a in ANSWERS["MQ14"]["rows"]]  # fmt: skip
    assert all(r[-1] == "false" for r in rows(g, "MQ14"))
    assert rows(g, "MQ14", mart=Literal("item")) == []  # a key-only dimension projects nothing


def test_the_summary_lists_the_marts(library):
    text = format_suggestion(library)
    assert "  dimension member of member: name, joined_on, signed_up_on" in text
    assert "  dimension item of item: its stable entity ids and key item_code" in text
    assert "  fact loan of loan: loan_id, loaned_on, days, late_fee" in text


# ---------------------------------------------------------------------------- the rules


def _write(path: Path, rows_: list[dict]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows_[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows_)


@pytest.fixture(scope="module")
def transfers(tmp_path_factory):
    """Made up: shops, and transfers from one shop to another (both customers), each with a
    contact phone of its own (personal payload)."""
    d = tmp_path_factory.mktemp("transfers")
    cities = ["Northby", "Southam", "Eastwick"]
    shops = [{"customer_no": f"C{i:03d}", "tax_id": f"TX{1000 + i}", "name": f"Shop {i}",
              "city": cities[i % 3], "phone": f"555-01{i:02d}"} for i in range(40)]  # fmt: skip
    _write(d / "customers.csv", shops)
    _write(d / "transfers.csv", [
        {"transfer_id": f"T{i:04d}", "paid_on": f"2026-{i % 12 + 1:02d}-{i % 28 + 1:02d}",
         "payer_tax_id": shops[i % 40]["tax_id"], "payee_tax_id": shops[(i * 7 + 3) % 40]["tax_id"],
         "amount": f"{i % 900 + 10}.{i % 100:02d}", "contact_phone": f"555-9{i:04d}"}
        for i in range(200)])  # fmt: skip
    s = suggest_model([d / "customers.csv", d / "transfers.csv"], relative_to=d)
    return d, s


def test_a_repeating_phone_is_not_drafted_as_a_hub(tmp_path):
    """Issue #49, made up: transfers between shops whose contact phone repeats (several
    transfers from one contact). A column that repeats looks like a reference to a thing, but
    a phone is a person's contact: no hub is keyed on it; it stays in the link's payload,
    drafted as personal, and the why says so."""
    cities = ["Northby", "Southam", "Eastwick"]
    shops = [{"customer_no": f"C{i:03d}", "tax_id": f"TX{1000 + i}", "name": f"Shop {i}",
              "city": cities[i % 3]} for i in range(40)]  # fmt: skip
    _write(tmp_path / "customers.csv", shops)
    _write(tmp_path / "transfers.csv", [
        {"transfer_id": f"T{i:04d}", "paid_on": f"2026-{i % 12 + 1:02d}-{i % 28 + 1:02d}",
         "payer_tax_id": shops[i % 40]["tax_id"], "payee_tax_id": shops[(i * 7 + 3) % 40]["tax_id"],
         "amount": f"{i % 900 + 10}.{i % 100:02d}", "contact_phone": f"555-90{i % 25:02d}"}
        for i in range(200)])  # fmt: skip
    s = suggest_model([tmp_path / "customers.csv", tmp_path / "transfers.csv"],
                      relative_to=tmp_path)  # fmt: skip
    d = s["model"]
    assert all("contact_phone" not in h["business_key"] for h in d["hubs"])
    assert all(h["name"] != "contact_phone" for h in d["hubs"])
    (lk,) = d["links"]
    assert "contact_phone" in lk["payload"] and "contact_phone" in lk["personal"]
    assert "contact_phone repeats (8.0 rows per value) but looks personal (contact or " \
           "identity): not drafted as a hub" in lk["why"]  # fmt: skip
    m = parse_model(tomllib.loads(s["toml"]), base_dir=tmp_path)
    assert check_model(m).violations == []


def test_a_personal_looking_key_is_drafted_personal():
    """A hub keyed on an email (the library's member): its key part is personal, the why says
    so, and the dimension of the hub shows no key."""
    from concilium.model_suggest import suggest_model

    s = suggest_model([LIBRARY / f for f in ("members.csv", "events.csv", "loans.csv")],
                      relative_to=LIBRARY)  # fmt: skip
    hubs = {h["name"]: h for h in s["model"]["hubs"]}
    assert hubs["member"]["personal"] == ["email"] and "personal" not in hubs["item"]
    contains_all(hubs["member"]["why"], ["its key email looks personal (contact or identity)",
                                         "the key crosswalk member_keys"])  # fmt: skip
    dims = {x["name"]: x for x in s["model"]["dimensions"]}
    assert "its business key (email) is personal" in dims["member"]["why"]


def test_a_hub_joined_twice_gives_the_fact_two_roles_of_one_dimension(transfers):
    d, s = transfers
    dims, facts = marts(s)
    assert list(dims) == ["customer"] and dims["customer"]["columns"] == ["name", "city"]
    f = facts["transfer"]
    assert f["columns"] == ["transfer_id", "paid_on", "amount"]
    contains_all(f["why"], ["customer as payer_tax_id (through payer_tax_id)",
                            "customer as payee_tax_id (through payee_tax_id)",
                            "1 personal column left out (contact_phone)"])  # fmt: skip
    m = parse_model(tomllib.loads(s["toml"]), base_dir=d)
    assert check_model(m, data=True).violations == []
    assert [(r[2], r[3], r[5]) for r in rows(model_graph(m), "MQ13")] == [
        ("payee_tax_id", "customer", "customer"), ("payer_tax_id", "customer", "customer")]  # fmt: skip


def test_personal_attributes_are_never_drafted_as_columns(transfers):
    d, s = transfers
    dims, facts = marts(s)
    assert "phone" not in dims["customer"]["columns"]
    assert "1 personal attribute left out (phone)" in dims["customer"]["why"]
    assert "contact_phone" not in facts["transfer"]["columns"]
    g = model_graph(parse_model(tomllib.loads(s["toml"]), base_dir=d))
    assert {r[3] for r in rows(g, "MQ14")} == {"name", "city", "transfer_id", "paid_on", "amount"}
    assert all(r[-1] == "false" for r in rows(g, "MQ14"))


def test_a_name_personal_in_one_satellite_is_left_out_of_the_dimension():
    """The golden view reconciles an attribute by name across the hub's satellites, so a name
    one of them marks personal would show that satellite's value: it is left out (the shape
    MartPersonal refuses it)."""
    sats = [
        {"name": "shop_a", "attributes": {"name": "text", "contact": "text"}, "personal": []},
        {"name": "shop_b", "attributes": {"contact": "text", "opened_on": "date"},
         "personal": ["contact"]},
    ]  # fmt: skip
    dm = _Suggester.dimension({"name": "shop", "business_key": ["shop_code"]}, sats, ["sale"])
    assert dm["columns"] == ["name", "opened_on"]
    contains_all(dm["why"], ["name (from shop_a)", "opened_on (from shop_b)",
                             "1 personal attribute left out (contact)", "used by the fact sale"])  # fmt: skip


def test_a_link_satellite_attribute_is_named_by_satellite_where_two_have_it():
    """Made up: two satellites of the library's link loan. The fact passes the shapes: a name
    is one column (the payload's first, then the first satellite's, qualified where two have
    it), never a personal one."""
    data = tomllib.loads((LIBRARY / "model.toml").read_text(encoding="utf-8"))
    lk = data["links"][0]
    lk["personal"] = ["late_fee"]
    sats = [
        {"name": "loan_desk", "parent": "loan", "source": "loans",
         "attributes": {"note": "text", "days": "integer", "late_fee": "text"}, "why": "made up"},
        {"name": "loan_web", "parent": "loan", "source": "loans",
         "attributes": {"note": "text", "channel": "text"}, "personal": ["channel"],
         "why": "made up"},
    ]  # fmt: skip
    f = _Suggester.fact(lk, sats)
    # days and late_fee are the payload's (late_fee personal there, so out, and not taken
    # from loan_desk under the payload's name); note is in both satellites: the first, qualified
    assert f["columns"] == ["loan_id", "loaned_on", "days", "loan_desk.note"]
    contains_all(f["why"], ["2 personal columns left out (late_fee, loan_web.channel)"])
    data["satellites"] += sats
    data["facts"] = [f]
    # the metric on late_fee is refused now (piece 4: no metric on a personal column), the rest pass
    assert check_model(parse_model(data, base_dir=LIBRARY)).violations == [
        "metric 'late_fees': measures late_fee, which is personal: a personal column is never in "
        "a mart, so no metric measures it; measure another column"
    ]


def test_a_draft_without_one_row_per_says_the_fact_has_the_links_rows():
    lk = {"name": "visit", "kind": "transaction", "hubs": ["member", "room"],
          "from": {"source": "visits", "columns": ["member_ref", "room_code"]},
          "payload": {"visit_id": "text"}}  # fmt: skip
    f = _Suggester.fact(lk, [])
    assert (
        "one row of the fact is one row of the link, which declares no one_row_per yet" in f["why"]
    )


# ---------------------------------------------------------------------------- accepted


def test_a_person_accepts_the_drafted_marts_and_generate_takes_them(tmp_path):
    from concilium.model_dbt import plan

    m = load_model(accept(tmp_path / "lib"))
    assert check_model(m).violations == [] and check_model(m).not_accepted == []
    assert {e.accepted_by for e in m.dimensions + m.facts} == {PERSON}
    p = plan(m)
    assert p.left_out == []
    assert [d.name for d in p.model.dimensions] == ["member", "item"]
    assert [f.name for f in p.model.facts] == ["loan"]
    inv = load_model(accept(tmp_path / "inv", example=INVOICES))
    assert check_model(inv).violations == []
    p = plan(inv)
    assert p.left_out == [] and len(p.model.dimensions + p.model.facts) == 7
