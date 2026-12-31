"""Transactions, isolation and one writer at a time (review B3 and B4, probes 3 and 4).

Each public operation runs in one transaction under the database's writer lock; working tables
are TEMP tables of the operation; every persistent table carries the entity type's name.
"""

import subprocess
import sys
import textwrap
import threading

import pytest
from conftest import ORG_RECORDS, ROOT, read_records

from concilium import DuckDBBackend, Engine, EntityType, Person
from concilium.backend import WriterBusy

TUTORIAL = ROOT / "tutorial" / "data"
R10 = {
    "record_id": "r10",
    "source": "web",
    "registry_id": "REG-004",
    "name": "Dogwood Tools",
    "updated_at": "2026-04-01",
}


def fail_on(e: Engine, table: str):
    """Make the next insert into ``table`` fail, as a full disk or a crash would."""
    orig = e.db.insert_select

    def boom(name, select_sql, columns=None):
        if name == table:
            e.db.insert_select = orig
            raise RuntimeError("disk full / interrupted")
        return orig(name, select_sql, columns)

    e.db.insert_select = boom


def test_probe3_a_failed_add_changes_nothing_and_the_retry_works(engine):
    before = engine.snapshot()
    fail_on(engine, engine.t.lineage)
    with pytest.raises(RuntimeError, match="disk full"):
        engine.add_record(R10)
    assert engine.snapshot() == before
    assert engine.stats()["records"] == 9
    assert engine.entity_of("r10") is None
    engine.add_record(R10)  # the retry is not refused
    clean = Engine(engine.et)
    clean.load_batch(ORG_RECORDS)
    clean.add_record(R10)
    assert engine.snapshot() == clean.snapshot()
    assert engine.lineage("current", engine.entity_of("r09"), "name") == ["r09", "r10"]


def test_a_failed_batch_load_keeps_the_previous_state(engine, tmp_path):
    before = engine.snapshot()
    fail_on(engine, engine.t.candidates)
    with pytest.raises(RuntimeError):
        engine.load_batch(ORG_RECORDS)
    assert engine.snapshot() == before


def test_a_failed_resolve_records_no_decision(engine):
    item = next(i for i in engine.steward_queue() if i["kind"] == "conflict")
    fail_on(engine, engine.t.values)
    with pytest.raises(RuntimeError):
        engine.resolve(item["item_id"], value=item["claims"][0]["value"], decided_by=Person("s"),
                       question="?")  # fmt: skip
    assert engine.decisions() == []
    assert item["item_id"] in {c["conflict_id"] for c in engine.open_conflicts()}


def test_probe3_two_entity_types_share_one_database():
    db = DuckDBBackend()
    org = Engine(EntityType.from_toml(ROOT / "examples" / "organisations" / "entity.toml"), db)
    org.load_batch(ORG_RECORDS)
    before = (org.stats(), org.snapshot())
    biz = Engine(EntityType.from_toml(TUTORIAL / "entity.toml"), db)
    biz.load_batch(TUTORIAL / "records.csv")
    assert (org.stats(), org.snapshot()) == before
    assert biz.stats()["records"] == 40
    assert org.t.records != biz.t.records


def test_every_persistent_table_carries_the_type_name_and_working_tables_are_gone(engine):
    engine.add_record(R10)
    tables = {
        r["table_name"] for r in engine.db.query("SELECT table_name FROM information_schema.tables")
    }
    assert tables and all(t.startswith("organisation__") for t in tables)


def test_probe4_two_writers_take_turns(tmp_path):
    path = tmp_path / "shared.duckdb"
    et = EntityType.from_toml(ROOT / "examples" / "organisations" / "entity.toml")
    Engine(et, DuckDBBackend(path)).load_batch(ORG_RECORDS)
    errors = []

    def worker(prefix):
        e = Engine(et, DuckDBBackend(path))
        for i in range(25):
            try:
                e.add_record(
                    {
                        "record_id": f"{prefix}{i:03d}",
                        "source": "web",
                        "registry_id": f"{prefix}-{i % 7}",
                        "name": f"Org {prefix}{i % 7}",
                        "updated_at": "2026-04-01",
                    }
                )
            except Exception as ex:  # pragma: no cover - the test fails on any
                errors.append(f"{type(ex).__name__}: {ex}")

    threads = [threading.Thread(target=worker, args=(p,)) for p in ("x", "y")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    e = Engine(et, DuckDBBackend(path))
    assert e.stats()["records"] == 59
    (orphans,) = e.db.query(
        f"SELECT COUNT(*) AS n FROM {e.t.records} WHERE record_id NOT IN "
        f"(SELECT record_id FROM {e.t.entities})"
    )
    assert orphans["n"] == 0
    serial = Engine(et)
    serial.load_batch(ORG_RECORDS)
    for r in e.db.query(f"SELECT * FROM {e.t.records} WHERE source = 'web' ORDER BY record_id"):
        if r["record_id"][0] in "xy":
            serial.add_record({**r, "updated_at": "2026-04-01"})
    assert e.snapshot(canonical=True) == serial.snapshot(canonical=True)


def test_a_writer_that_waits_too_long_fails_cleanly(tmp_path):
    path = tmp_path / "busy.duckdb"
    et = EntityType.from_toml(ROOT / "examples" / "organisations" / "entity.toml")
    first = Engine(et, DuckDBBackend(path))
    first.load_batch(ORG_RECORDS)
    before = first.snapshot()
    held, release = threading.Event(), threading.Event()

    def hold():
        with first.db.writer():
            held.set()
            release.wait(10)

    t = threading.Thread(target=hold)
    t.start()
    held.wait(10)
    try:
        other = Engine(et, DuckDBBackend(path, lock_timeout=0.2))
    except WriterBusy:  # setting up writes too
        other = None
    try:
        with pytest.raises(WriterBusy, match="another writer"):
            (other or Engine(et, DuckDBBackend(path, lock_timeout=0.2))).add_record(R10)
    finally:
        release.set()
        t.join()
    assert first.snapshot() == before


def test_a_second_process_is_refused_clearly(tmp_path):
    path = tmp_path / "proc.duckdb"
    et = EntityType.from_toml(ROOT / "examples" / "organisations" / "entity.toml")
    e = Engine(et, DuckDBBackend(path))
    e.load_batch(ORG_RECORDS)
    script = textwrap.dedent(
        f"""
        import sys
        sys.path.insert(0, {str(ROOT / "src")!r})
        from concilium.backend import DuckDBBackend, WriterBusy
        try:
            DuckDBBackend({str(path)!r})
        except WriterBusy as e:
            print("busy:", e)
        """
    )
    out = subprocess.run([sys.executable, "-I", "-c", script], capture_output=True, text=True)
    assert "busy:" in out.stdout and "is open in another program" in out.stdout, out.stderr
    assert e.stats()["records"] == len(read_records())
