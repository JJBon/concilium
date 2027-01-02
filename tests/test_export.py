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
    # 1 and 2 are one member, 3 and 4 another, 5 a third: a current row each, and the first's
    # earlier business period (record 1 alone, before record 2 was observed)
    assert counts["member__golden_current"] == 4


def test_the_export_holds_only_the_allowed_tables_and_columns(tmp_path):
    """No source record, version, claim, question or decision text leaves the store: every
    exported table and column is on this list."""
    warnings.simplefilter("ignore")
    db = DuckDBBackend(tmp_path / "s.duckdb")
    attrs = {"name": {"survivorship": ["most_recent"]},
             "phone": {"survivorship": ["source_precedence"]},
             "joined_on": {"survivorship": ["most_recent"], "datatype": "date"}}  # fmt: skip
    m = Engine(member_type(attributes=attrs, intake={"versions": True},
                           views=[{"name": "current"}, {"name": "confirmed_only",
                                                        "only_confirmed": True}]), db)  # fmt: skip
    m.add_records([{**r, "joined_on": "2025-04-01"} for r in MEMBERS])
    m.add_records([{**MEMBERS[0], "phone": "555 0999", "updated_at": "2026-06-01"}])
    assert len(m.record_versions(MEMBERS[0]["member_no"])) == 2
    Engine(loans_type(), db).add_records([loan("1", ref="1", email="ada@example.org")])
    out = tmp_path / "w.duckdb"
    export(db, out)
    con = duckdb.connect(str(out), read_only=True)
    got = {}
    for t, c in con.execute(
        "SELECT table_name, column_name FROM information_schema.columns ORDER BY table_name, "
        "ordinal_position"
    ).fetchall():
        got.setdefault(t, []).append(c)
    con.close()

    def golden(attributes):
        cols = ["entity_id", "valid_from", "valid_to", "business_from", "business_to"]
        for a, typed in attributes:
            cols += [a] + ([f"{a}__text"] if typed else [])
            cols += [f"{a}__{x}" for x in ("status", "rule", "decision_id", "records")]
        return cols

    registry = {
        "entities": ["record_id", "entity_id"],
        "aliases": ["alias_id", "entity_id", "since"],
        "entity_ids": ["entity_id", "seq", "first_record", "origin", "parent", "created_at"],
    }
    member_golden = golden([("name", False), ("phone", False), ("joined_on", True)])
    loan_golden = golden([(a, False) for a in loans_type().attribute_names])
    want = {
        "member__golden_current": member_golden,
        "member__golden_confirmed_only": member_golden,
        "loan__golden_current": loan_golden,
        "loan__references": ["record_id", "field", "referenced_type", "entity_id",
                             "resolved_by", "status"],
        **{f"{t}__{k}": v for t in ("member", "loan") for k, v in registry.items()},
        "concilium_export": ["table_name", "entity_type", "rows", "exported_at"],
    }  # fmt: skip
    assert {t: sorted(c) for t, c in got.items()} == {t: sorted(c) for t, c in want.items()}


HOLD = """
import sys, time, warnings
warnings.simplefilter("ignore")
sys.path[:0] = sys.argv[3:]
from test_several_types import MEMBERS, member_type
from concilium import DuckDBBackend, Engine
e = Engine(member_type(), DuckDBBackend(sys.argv[1]))
e.add_records(MEMBERS)
open(sys.argv[1] + ".ready", "w").close()
time.sleep(float(sys.argv[2]))
"""


def hold(path, seconds):
    """Another process that keeps the store open for writing for ``seconds``."""
    import subprocess
    import sys
    import time
    from pathlib import Path

    import concilium

    paths = [str(Path(concilium.__file__).parents[1]), str(Path(__file__).parent)]
    p = subprocess.Popen([sys.executable, "-c", HOLD, str(path), str(seconds), *paths])
    ready = Path(f"{path}.ready")
    for _ in range(600):
        if ready.exists() or p.poll() is not None:
            break
        time.sleep(0.05)
    assert ready.exists(), "the holding process did not start"
    return p


def test_export_while_another_process_holds_the_store(tmp_path, capsys):
    """Review 3 (p06): the command failed with a traceback. It waits for the store, then says
    in plain words that it stayed busy and how to export (exit 3)."""
    from concilium.backend import WriterBusy
    from concilium.export import export_file

    path = tmp_path / "s.duckdb"
    p = hold(path, 30)
    try:
        with pytest.raises(WriterBusy):
            export_file(path, tmp_path / "w.duckdb", busy_timeout=0.2)
        code = cli.main(["export", "--db", str(path), "--out", str(tmp_path / "w.duckdb"),
                         "--busy-timeout", "0.2"])  # fmt: skip
        err = capsys.readouterr().err
        assert code == 3 and "Traceback" not in err
        assert err.startswith("error: ") and "Engine.export" in err
    finally:
        p.kill()
        p.wait()


def test_export_waits_for_the_store_to_be_free(tmp_path):
    from concilium.export import export_file

    path = tmp_path / "s.duckdb"
    p = hold(path, 1.5)
    try:
        counts = export_file(path, tmp_path / "w.duckdb", busy_timeout=60)
    finally:
        p.wait()
    assert counts["member__golden_current"] == 4


def test_an_engine_exports_through_its_own_connection(store, tmp_path):
    path, db, m, ln = store
    counts = m.export(tmp_path / "w.duckdb")
    assert counts["member__golden_current"] == 4 and "loan__references" in counts


def test_a_parquet_export_replaces_the_whole_directory(store, tmp_path):
    """Review 3 (p21): files of tables not in the new export stayed, older than its manifest."""
    path, db, m, ln = store
    out = tmp_path / "wh"
    export(db, out, format="parquet")
    assert (out / "loan__golden_current.parquet").is_file()
    export(db, out, format="parquet", types=["member"])
    names = sorted(f.name for f in out.iterdir())
    assert names == sorted([f"{t}.parquet" for t in export(db, tmp_path / "x", types=["member"])]
                           + ["concilium_export.parquet"])  # fmt: skip
    assert not [f for f in tmp_path.iterdir() if f.name.startswith(".")]  # nothing left over
    # a directory that holds anything else is not replaced
    other = tmp_path / "notes"
    other.mkdir()
    (other / "readme.txt").write_text("mine")
    with pytest.raises(ValueError, match="not a directory of an earlier export"):
        export(db, other, format="parquet")
    assert (other / "readme.txt").read_text() == "mine"
