"""Key normalisers in the model (issue #16): a hub key, a ``refers_to`` column or a source's
record id can say it is compared in the identifier normal form (``normalise = "id"``: letters
and digits, upper case, so ``999.000.013``, ``999 000 013`` and ``999000013`` are one key).

The setting round-trips through the loader, the TOML and the RDF form, the shapes refuse what
cannot work, ``model suggest`` proposes it from measured evidence (counts in its ``why``), the
derived entity definitions use it, and on the invoices example every invoice finds its
customer. Made-up data only; nothing prints a value.
"""

import csv
import re
import tomllib
import warnings
from pathlib import Path

import pytest
from rdflib import URIRef

from concilium.backend import DuckDBBackend
from concilium.config import ConfigError
from concilium.model import MDL, check_model, dump_model, model_graph, parse_model
from concilium.model_store import entity_definitions, load
from concilium.model_suggest import suggest_model

INVOICES = Path(__file__).resolve().parents[1] / "examples" / "invoices"


def rows(name):
    with open(INVOICES / name, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def model_data():
    """Customers keyed by tax id, invoices and credit notes pointing to them; credit notes
    refer to an invoice by its record id, compared in the identifier normal form."""
    return {
        "model": {"name": "keys"},
        "sources": [
            {"name": "customers", "file": "customers.csv", "record_id": ["customer_no"],
             "why": "w"},
            {"name": "invoices", "file": "invoices.csv", "record_id": ["invoice_no"],
             "normalise": {"invoice_no": "id"}, "why": "w"},
            {"name": "credit_notes", "file": "credit_notes.csv", "record_id": ["credit_note_no"],
             "why": "w"},
        ],
        "hubs": [
            {"name": "customer", "business_key": ["tax_id"], "sources": ["customers"],
             "normalise": {"tax_id": "id"}, "why": "w"},
            {"name": "invoice", "business_key": ["invoice"], "sources": ["invoices"],
             "key_columns": {"invoices": ["invoice_no"]}, "why": "w"},
        ],
        "links": [
            {"name": "billed", "hubs": ["invoice", "customer"], "kind": "transaction",
             "from": {"source": "invoices", "columns": ["invoice_no", "customer_tax_id"]},
             "payload": {"invoice_no": "text", "issued_on": "date"}, "why": "w"},
            {"name": "credited", "hubs": ["invoice", "customer"], "kind": "transaction",
             "from": {"source": "credit_notes", "columns": ["invoice_no", "customer_tax_id"]},
             "refers_to": {"invoice_no": ["invoices.invoice_no"]},
             "normalise": {"invoice_no": "id"}, "payload": {"amount": "decimal(10,2)"},
             "why": "w"},
        ],
    }  # fmt: skip


def parse(d):
    return parse_model(d, base_dir=INVOICES)


# ------------------------------------------------------------------ the model file


def test_the_setting_loads_and_round_trips():
    d = model_data()
    m = parse(d)
    assert next(h for h in m.hubs if h.name == "customer").normalise == {"tax_id": "id"}
    assert next(s for s in m.sources if s.name == "invoices").normalise == {"invoice_no": "id"}
    assert next(lk for lk in m.links if lk.name == "credited").normalise == {"invoice_no": "id"}
    assert tomllib.loads(dump_model(d)) == d


def test_the_rdf_form_names_the_normaliser():
    m = parse(model_data())
    g = model_graph(m)
    part = URIRef(m.base + "hub/customer/key/tax_id")
    assert (part, MDL.normalisedBy, MDL.IdentifierNormalForm) in g
    rid = URIRef(m.base + "source/invoices/column/invoice_no")
    assert (rid, MDL.normalisedBy, MDL.IdentifierNormalForm) in g
    ref = URIRef(m.base + "link/credited/reference/1")
    assert (ref, MDL.normalisedBy, MDL.IdentifierNormalForm) in g
    # the default (the engine's text normal form) is not written
    assert not list(g.objects(URIRef(m.base + "hub/invoice/key/invoice"), MDL.normalisedBy))
    assert check_model(m).violations == []


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda d: d["hubs"][0]["normalise"].update(tax_id=["ident"]), "normalise.tax_id"),
        (lambda d: d["hubs"][0]["normalise"].update(name="id"), "not a part of the business key"),
        (lambda d: d["sources"][1]["normalise"].update(total="id"), "not a record id column"),
        (lambda d: d["links"][1]["normalise"].update(amount="id"), "not one of from.columns"),
    ],
)
def test_form_errors_are_plain(change, message):
    d = model_data()
    change(d)
    with pytest.raises(ConfigError, match=message):
        parse(d)


def test_the_shapes_refuse_an_unknown_normaliser():
    d = model_data()
    d["hubs"][0]["normalise"]["tax_id"] = "phonetic"
    v = check_model(parse(d)).violations
    assert any("key part 'tax_id'" in x and "normaliser the model does not know" in x for x in v), v


def test_the_shapes_refuse_a_reference_normalised_unlike_its_record_ids():
    d = model_data()
    d["sources"][1].pop("normalise")
    v = check_model(parse(d)).violations
    assert any(
        "reference 1 of link 'credited'" in x and "record ids it refers to" in x for x in v
    ), v


def test_the_shapes_refuse_a_normaliser_on_a_reference_by_key():
    d = model_data()
    d["links"][0]["normalise"] = {"customer_tax_id": "id"}
    v = check_model(parse(d)).violations
    assert any("reference 2 of link 'billed'" in x and "by the hub's key" in x for x in v), v


# ------------------------------------------------------------------ the entity definitions


def test_the_definitions_use_the_normaliser():
    defs = entity_definitions(parse(model_data()))
    c = defs["customer"]
    assert c["normalisers"] == {"id": ["id"]}
    assert c["normalise"] == {"fields": {"tax_id": "id"}}
    # a link column that points to the hub by its key is compared as the hub's key is
    b = defs["billed"]
    assert b["normalise"] == {"fields": {"customer_tax_id": "id"}}
    assert defs["invoice"].get("normalise") is None


def test_every_invoice_and_credit_note_finds_its_customer(tmp_path):
    warnings.simplefilter("ignore")
    db = DuckDBBackend(tmp_path / "s.duckdb")
    engines = load(parse(model_data()), db)
    customers, invoices = rows("customers.csv"), rows("invoices.csv")
    written = {r["customer_tax_id"] for r in invoices}
    assert any("." in t for t in written) and any(" " in t for t in written)
    assert any(t.isdigit() for t in written)  # three ways of writing one tax id
    assert summary_entities(engines["customer"]) == len(customers)
    for t in ("billed", "credited"):
        refs = [r for r in engines[t].references() if r["field"] == "customer_tax_id"]
        assert refs and {r["status"] for r in refs} == {"resolved"}, t
    # credit notes find their invoice by its record id, lower case or not; one names an
    # invoice that does not exist
    credited = [r for r in engines["credited"].references() if r["field"] == "invoice_no"]
    statuses = sorted(r["status"] for r in credited)
    assert statuses.count("not_found") == 1
    assert statuses.count("resolved") == len(rows("credit_notes.csv")) - 1


def summary_entities(e):
    return e.db.query(f"SELECT count(DISTINCT entity_id) AS n FROM {e.t.entities}")[0]["n"]


# ------------------------------------------------------------------ model suggest


def test_suggest_proposes_the_identifier_normal_form_with_counts():
    files = [INVOICES / "customers.csv", INVOICES / "invoices.csv"]
    s = suggest_model(files, relative_to=INVOICES)
    hub = next(h for h in s["model"]["hubs"] if h["name"] == "customer")
    assert hub["business_key"] == ["tax_id"]
    assert hub["normalise"] == {"tax_id": "id"}
    invoices = rows("invoices.csv")
    as_text = len({re.sub(r"[^\w]+", " ", r["customer_tax_id"].lower()).strip() for r in invoices})
    as_id = len({re.sub(r"[^0-9A-Z]", "", r["customer_tax_id"].upper()) for r in invoices})
    assert as_text > as_id
    assert (
        f"the {as_text} values of invoices.customer_tax_id are {as_id} once separators are "
        "removed" in hub["why"]
    ), hub["why"]
    # the invoices point to it by key: the link compares them as the hub compares its key
    link = next(lk for lk in s["model"]["links"] if lk["from"]["source"] == "invoices")
    assert "normalise" not in link


# ------------------------------------------------------------------ the dbt project


@pytest.mark.dbt
def test_the_vault_keys_every_invoice_to_its_customer(packages, tmp_path):
    """The generated staging applies the same normal forms in SQL: no invoice or credit note
    hashes to datavault4dbt's unknown key, but the credit note whose invoice does not exist."""
    import shutil

    import duckdb
    from dbt_run import dbt, place_packages

    from concilium.model_dbt import ERROR_KEY, UNKNOWN_KEY, generate

    data = tmp_path / "data"
    data.mkdir()
    for f in ("customers.csv", "invoices.csv", "credit_notes.csv"):
        shutil.copy(INVOICES / f, data / f)
    out = tmp_path / "dbt"
    generate(parse_model(model_data(), base_dir=data), out, allow_drafts=True)
    place_packages(out, packages)
    done = dbt(out, "build")
    assert done.returncode == 0, done.stdout[-3000:]
    con = duckdb.connect(str(out / "warehouse.duckdb"), read_only=True)

    def n(sql):
        return con.execute(sql).fetchone()[0]

    ghosts = f"('{UNKNOWN_KEY}', '{ERROR_KEY}')"
    assert n(f"SELECT count(*) FROM hub_customer WHERE hk_customer_h NOT IN {ghosts}") == len(
        rows("customers.csv")
    )
    for link in ("billed", "credited"):  # the link's own rows, not datavault4dbt's ghost row
        real = f"FROM nhl_{link} WHERE hk_{link}_l NOT IN {ghosts}"
        assert n(f"SELECT count(*) {real}") == len(
            rows("invoices.csv" if link == "billed" else "credit_notes.csv")
        )
        assert n(f"SELECT count(*) {real} AND hk_customer_h = '{UNKNOWN_KEY}'") == 0
    real = f"FROM nhl_credited WHERE hk_credited_l NOT IN {ghosts}"
    assert n(f"SELECT count(*) {real} AND hk_invoice_h = '{UNKNOWN_KEY}'") == 1
