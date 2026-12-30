"""The export for a warehouse: the golden satellites, references and id registry of every type
in a store, to a separate DuckDB file or Parquet files, with their column types."""

import json
import warnings

import duckdb
import pytest
from test_references import loan, loans_type
from test_several_types import MEMBERS, member_type

from concilium import DuckDBBackend, Engine, cli
from concilium.export import export


@pytest.fixture
def store(tmp_path):
    warnings.simplefilter("ignore")
    path = tmp_path / "library.duckdb"
    db = DuckDBBackend(path)
    attrs = {"name": {"survivorship": ["most_recent"]},
             "phone": {"survivorship": ["most_recent"]},
             "joined_on": {"survivorship": ["most_recent"], "datatype": "date"}}  # fmt: skip
    m = Engine(member_type(attributes=attrs), db)
    m.add_records([{**r, "joined_on": "2025-04-01"} for r in MEMBERS])
    ln = Engine(loans_type(), db)
    ln.add_records([loan("1", ref="1", email="ada@example.org"), loan("2", ref="77")])
    return path, db, m, ln


def rows(con, table):
    return con.execute(f"SELECT * FROM {table} ORDER BY ALL").fetchall()


def test_a_duckdb_export_holds_every_output_with_its_types(store, tmp_path):
    path, db, m, ln = store
    out = tmp_path / "warehouse" / "concilium.duckdb"
    counts = export(db, out)
    assert set(counts) == {
        "loan__golden_current", "loan__references", "loan__entities", "loan__aliases",
        "loan__entity_ids", "member__golden_current", "member__entities", "member__aliases",
        "member__entity_ids",
    }  # fmt: skip
    con = duckdb.connect(str(out), read_only=True)
    assert rows(con, "member__golden_current") == rows(db.con, "member__golden_current")
    assert rows(con, "loan__references") == rows(db.con, "loan__references")
    types = {r[0]: r[1] for r in con.execute("DESCRIBE member__golden_current").fetchall()}
    assert types["joined_on"] == "DATE" and types["name__records"] == "VARCHAR[]"
    manifest = con.execute("SELECT table_name, entity_type, rows FROM concilium_export").fetchall()
    assert ("loan__references", "loan", 3) in manifest
    assert counts["loan__references"] == 3  # loan 1 by record id and by key, loan 2 by record id
    # nothing else of the store: no claims, decisions or questions
    tables = {
        r[0] for r in con.execute("SELECT table_name FROM information_schema.tables").fetchall()
    }
    assert not {t for t in tables if t.endswith(("__decisions", "__claims", "__records"))}
    con.close()
    export(db, out)  # again: the file is replaced whole


def test_a_parquet_export_and_one_type(store, tmp_path):
    path, db, m, ln = store
    out = tmp_path / "parquet"
    counts = export(db, out, types=["member"])
    assert all(t.startswith("member__") for t in counts)
    got = duckdb.connect()
    p = out / "member__golden_current.parquet"
    assert rows(got, f"read_parquet('{p}')") == rows(db.con, "member__golden_current")
    assert (out / "concilium_export.parquet").is_file()
    assert not list(out.glob(".*part"))
    with pytest.raises(ValueError, match="no entity type"):
        export(db, out, types=["book"])
    with pytest.raises(ValueError, match="separate file"):
        export(db, path)


def test_the_command_exports_a_closed_store(store, tmp_path, capsys):
    path, db, m, ln = store
    db.con.close()
    out = tmp_path / "w.duckdb"
    assert cli.main(["export", "--db", str(path), "--out", str(out)]) == 0
    counts = json.loads(capsys.readouterr().out)
    assert counts["member__golden_current"] == 3  # 1 and 2 are one member, 3 and 4 another
