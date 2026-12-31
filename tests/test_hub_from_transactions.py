"""Hubs fed by transaction files (issue #17).

A hub source that is not the hub's own master file (it is the source of a transaction link that
joins the hub) contributes one record per distinct key, not one per row: an item on 500 invoice
lines is one record of that source and one entity, in the store and in the vault. And the
engine never drops an exact business-key match for block size: a key shared by more records
than ``max_block_size`` still makes one entity (each record linked to one record of the block),
in batch and incremental runs alike. Made-up data only; nothing prints a value.
"""

import csv
import shutil
import warnings
from collections import Counter
from pathlib import Path

import pytest

from concilium.backend import DuckDBBackend
from concilium.config import EntityType
from concilium.engine import Engine
from concilium.model import load_model, parse_model
from concilium.model_store import load, summary

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
INVOICES = EXAMPLES / "invoices"
BUSY = "SKU-4242"


def rows(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def lines_model(base):
    return parse_model(
        {
            "model": {"name": "lines"},
            "sources": [
                {"name": "invoices", "file": "invoices.csv", "record_id": ["invoice_no"],
                 "why": "w"},
                {"name": "invoice_lines", "file": "invoice_lines.csv", "record_id": ["line_id"],
                 "why": "w"},
            ],
            "hubs": [
                {"name": "invoice", "business_key": ["invoice"], "sources": ["invoices"],
                 "key_columns": {"invoices": ["invoice_no"]}, "why": "w"},
                {"name": "item", "business_key": ["item_code"], "sources": ["invoice_lines"],
                 "why": "w"},
            ],
            "links": [
                {"name": "line", "hubs": ["invoice", "item"], "kind": "transaction",
                 "from": {"source": "invoice_lines", "columns": ["invoice_no", "item_code"]},
                 "payload": {"line_id": "text", "amount": "decimal(10,2)"}, "why": "w"},
            ],
        },
        base_dir=base,
    )  # fmt: skip


# ------------------------------------------------------------------ the store


def test_an_item_on_500_lines_is_one_record_and_one_entity(tmp_path):
    warnings.simplefilter("ignore")
    lines = rows(INVOICES / "invoice_lines.csv")
    counts = Counter(r["item_code"] for r in lines)
    assert counts[BUSY] == 500
    db = DuckDBBackend(tmp_path / "s.duckdb")
    e = load(lines_model(INVOICES), db)
    s = summary(e)
    assert s["item"]["records"] == s["item"]["entities"] == len(counts)
    item = e["item"]
    busy = [r["record_id"] for r in db.query("SELECT record_id, item_code FROM item__records")
            if r["item_code"] == BUSY]  # fmt: skip
    assert len(busy) == 1
    assert item.oversized_blocks() == []
    # every line points to its item and its invoice
    refs = e["line"].references()
    assert len(refs) == 2 * len(lines) and {r["status"] for r in refs} == {"resolved"}
    on_busy = {r["entity_id"] for r in refs if r["field"] == "item_code"
               and r["record_id"] in {x["line_id"] for x in lines if x["item_code"] == BUSY}}  # fmt: skip
    assert on_busy == {item.entity_of(busy[0])}


def test_the_library_items_are_one_record_per_code(tmp_path):
    warnings.simplefilter("ignore")
    db = DuckDBBackend(tmp_path / "s.duckdb")
    e = load(load_model(EXAMPLES / "library" / "model.toml"), db)
    codes = {r["item_code"] for r in rows(EXAMPLES / "library" / "loans.csv")}
    s = summary(e)
    assert s["item"]["records"] == s["item"]["entities"] == len(codes)


# ------------------------------------------------------------------ the engine


def _type(max_block=5):
    return EntityType.from_dict(
        {
            "entity": {"name": "thing"},
            "fields": {"record_id": "record_id", "source": "source", "observed_at": "seen"},
            "key": {"fields": ["code"]},
            "sources": {"precedence": ["a"]},
            "blocking": {"max_block_size": max_block},
            "match_rules": [
                {"name": "code", "kind": "normalised", "fields": ["code"]},
                {"name": "name", "kind": "normalised", "fields": ["name"]},
            ],
            "attributes": {"name": {"survivorship": ["most_recent"]}},
        }
    )


RECORDS = (
    [{"record_id": f"r{i:02d}", "source": "a", "code": "K-1", "name": f"n{i}"} for i in range(12)]
    + [{"record_id": f"s{i}", "source": "a", "code": "K-2", "name": "same"} for i in range(3)]
    + [{"record_id": f"t{i}", "source": "a", "code": f"T-{i}", "name": "same"} for i in range(8)]
)


def _entities(e):
    out = {}
    for r in e.db.query(f"SELECT record_id, entity_id FROM {e.t.entities}"):
        out.setdefault(r["entity_id"], set()).add(r["record_id"])
    return sorted(sorted(x) for x in out.values())


def test_a_key_shared_by_more_records_than_a_block_holds_is_one_entity():
    warnings.simplefilter("ignore")
    db = DuckDBBackend(None)
    e = Engine(_type(), db)
    db.con.execute(
        "CREATE TABLE src (record_id VARCHAR, source VARCHAR, seen VARCHAR, code VARCHAR, "
        "name VARCHAR)"
    )
    db.insert_rows(
        "src",
        ["record_id", "source", "seen", "code", "name"],
        [[r["record_id"], "a", None, r["code"], r["name"]] for r in RECORDS],
    )
    e.load_batch("src")
    ents = _entities(e)
    assert [f"r{i:02d}" for i in range(12)] in ents
    # the name rule still skips its oversized block (11 records named "same"): they are not
    # merged by it, and the block is reported
    blocks = {(b["block_id"], b["size"]) for b in e.oversized_blocks()}
    assert ("__norm_name", 11) in blocks or any(s == 11 for _, s in blocks)
    assert [f"s{i}" for i in range(3)] in ents
    assert all([f"t{i}"] in ents for i in range(8))
    # incremental: the same entities, one record at a time
    db2 = DuckDBBackend(None)
    e2 = Engine(_type(), db2)
    for r in RECORDS:
        e2.add_records([{**r, "seen": None}])
    assert _entities(e2) == ents


@pytest.mark.dbt
def test_the_vault_holds_the_busy_item_once(packages, tmp_path):
    import duckdb
    from dbt_run import dbt, place_packages

    from concilium.model_dbt import ERROR_KEY, UNKNOWN_KEY, generate

    data = tmp_path / "data"
    data.mkdir()
    for f in ("invoices.csv", "invoice_lines.csv"):
        shutil.copy(INVOICES / f, data / f)
    out = tmp_path / "dbt"
    generate(lines_model(data), out, allow_drafts=True)
    place_packages(out, packages)
    done = dbt(out, "build")
    assert done.returncode == 0, done.stdout[-3000:]
    con = duckdb.connect(str(out / "warehouse.duckdb"), read_only=True)
    ghosts = f"('{UNKNOWN_KEY}', '{ERROR_KEY}')"
    codes = {r["item_code"] for r in rows(INVOICES / "invoice_lines.csv")}
    n = con.execute(f"SELECT count(*) FROM hub_item WHERE hk_item_h NOT IN {ghosts}").fetchone()
    assert n[0] == len(codes)
    busy = con.execute("SELECT count(*) FROM hub_item WHERE item_code = 'sku 4242'").fetchone()
    assert busy[0] == 1
