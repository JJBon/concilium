"""concilium ingest: JSON lines in micro-batches, one transaction per batch, bad lines reported
with their line numbers, and the writer lock respected."""

import csv
import io
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from concilium import DuckDBBackend, Engine, EntityType, cli
from concilium.ingest import ingest, parse_line

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "tutorial" / "data" / "products"
ENTITY = DATA / "entity.toml"


def rows():
    with open(DATA / "records.csv", newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def jsonl(records) -> str:
    return "".join(json.dumps(r) + "\n" for r in records)


def start(tmp_path, records) -> Path:
    """A database holding ``records``, loaded in batch mode."""
    src = tmp_path / "first.csv"
    with open(src, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(records[0]))
        w.writeheader()
        w.writerows(records)
    db = tmp_path / "state.duckdb"
    e = Engine(EntityType.from_toml(ENTITY), DuckDBBackend(db))
    e.load_batch(src)
    e.db.con.close()
    return db


def run(db, text, **kw):
    out, err = io.StringIO(), io.StringIO()
    code = ingest(ENTITY, db, io.StringIO(text), out=out, err=err, **kw)
    return code, out.getvalue(), err.getvalue()


def opened(db) -> Engine:
    return Engine(EntityType.from_toml(ENTITY), DuckDBBackend(db))


def test_micro_batches_give_the_same_state_as_one_batch_load(tmp_path):
    rs = rows()
    db = start(tmp_path, rs[:30])
    code, out, err = run(db, jsonl(rs[30:]), batch_size=5)
    assert code == 0, err
    lines = out.splitlines()
    assert lines[0].startswith("batch 1 (lines 1 to 5): 5 records added, ")
    assert "entities touched, queue" in lines[0] and "possible duplicate" in lines[0]
    assert lines[-1] == "done: 14 lines read, 14 records added in 3 batches"
    whole = Engine(EntityType.from_toml(ENTITY))
    whole.load_batch(DATA / "records.csv")
    e = opened(db)
    assert e.snapshot(canonical=True) == whole.snapshot(canonical=True)


def test_a_bad_line_stops_there_by_default(tmp_path):
    rs = rows()
    db = start(tmp_path, rs[:30])
    text = jsonl(rs[30:33]) + '{"record_id": "x1", "source": \n' + jsonl(rs[33:])
    code, out, err = run(db, text, batch_size=100)
    assert code == 1
    assert "line 4: not valid JSON" in err and "resume from line 4" in err
    assert '"x1"' not in err  # the line's content is never shown
    assert "3 records added" in out
    assert opened(db).stats()["records"] == 33


def test_skip_counts_and_reports_bad_lines_and_goes_on(tmp_path):
    rs = rows()
    db = start(tmp_path, rs[:30])
    bad = [
        "[1, 2]",
        json.dumps({"record_id": "z1", "source": "webshop", "name": {"nested": 1}}),
        json.dumps({"source": "webshop", "name": "No Id"}),
        json.dumps({"record_id": "z2", "name": "No Source"}),
        json.dumps(rs[0]),  # stored already
        json.dumps(rs[31]),  # appears twice in this input
        "",  # blank: ignored
    ]
    text = jsonl(rs[30:32]) + "\n".join(bad) + "\n" + jsonl(rs[32:])
    code, out, err = run(db, text, batch_size=4, on_error="skip")
    assert code == 0
    for n, why in [
        (3, "not a JSON object"),
        (4, "field 'name' is not a plain value"),
        (5, "no record id"),
        (6, "no source"),
        (7, "this record id is stored already"),
        (8, "this record id appeared earlier in the input"),
    ]:
        assert f"line {n}: {why}" in err, err
    assert "Nested" not in err and "No Source" not in err
    assert out.splitlines()[-1] == "done: 21 lines read, 14 records added in 4 batches, 6 bad lines"
    assert opened(db).stats()["records"] == 44


def test_a_stored_record_stops_the_batch_at_its_line(tmp_path):
    rs = rows()
    db = start(tmp_path, rs[:30])
    code, out, err = run(db, jsonl([rs[30], rs[31], rs[0], rs[32]]), batch_size=10)
    assert code == 1 and "line 3: this record id is stored already" in err
    assert opened(db).stats()["records"] == 32  # the two before it, not the one after


def test_fields_the_definition_does_not_read_are_named_once_and_ignored(tmp_path):
    rs = rows()
    db = start(tmp_path, rs[:30])
    code, _, err = run(db, jsonl(rs[30:]))
    assert code == 0
    assert err.count("ignored: ['bin', 'rating']") == 1


def test_a_partial_batch_is_added_after_max_wait(tmp_path):
    rs = rows()
    db = start(tmp_path, rs[:30])
    out, err = io.StringIO(), io.StringIO()
    waited = []

    def stream():  # one line, then nothing until the first batch is out
        yield json.dumps(rs[30]) + "\n"
        t = time.monotonic()
        while "batch 1" not in out.getvalue() and time.monotonic() - t < 10:
            time.sleep(0.01)
        waited.append(time.monotonic() - t)
        yield json.dumps(rs[31]) + "\n"

    code = ingest(ENTITY, db, stream(), batch_size=50, max_wait=0.2, out=out, err=err)
    assert code == 0, err.getvalue()
    assert waited[0] < 10
    assert "batch 1 (line 1): 1 record added" in out.getvalue()
    assert "batch 2 (line 2): 1 record added" in out.getvalue()


def test_a_busy_writer_is_waited_for(tmp_path):
    rs = rows()
    db = start(tmp_path, rs[:30])
    other = DuckDBBackend(db)
    held, release = threading.Event(), threading.Event()

    def hold():
        with other.writer():
            held.set()
            release.wait(10)

    t = threading.Thread(target=hold)
    t.start()
    held.wait(5)
    threading.Timer(0.3, release.set).start()
    code, out, err = run(db, jsonl(rs[30:32]), busy_timeout=10)
    t.join()
    other.con.close()
    assert code == 0, err
    assert "2 records added" in out


def test_a_writer_that_stays_busy_stops_ingest_and_nothing_is_added(tmp_path):
    rs = rows()
    db = start(tmp_path, rs[:30])
    other = DuckDBBackend(db)
    held, release = threading.Event(), threading.Event()

    def hold():
        with other.writer():
            held.set()
            release.wait(10)

    t = threading.Thread(target=hold)
    t.start()
    held.wait(5)
    try:
        code, out, err = run(db, jsonl(rs[30:32]), busy_timeout=0.3)
    finally:
        release.set()
        t.join()
    other.con.close()
    assert code == 3 and "stayed busy" in err
    assert opened(db).stats()["records"] == 30


def test_another_process_holding_the_file_stops_ingest(tmp_path):
    rs = rows()
    db = start(tmp_path, rs[:30])
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import duckdb, sys, time; c = duckdb.connect(sys.argv[1]); print('ready', "
            "flush=True); time.sleep(20)",
            str(db),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "ready"
        code, _, err = run(db, jsonl(rs[30:32]), busy_timeout=0.5)
    finally:
        holder.kill()
        holder.wait()
    assert code == 3 and "is open in another program" in err


def test_a_matcher_whose_pairs_are_passed_in_is_refused(tmp_path):
    text = ENTITY.read_text(encoding="utf-8") + (
        '\n[probabilistic]\nname = "acme"\nmatcher = "acme-matcher"\nmatcher_version = "1"\n'
    )
    entity = tmp_path / "e.toml"
    entity.write_text(text, encoding="utf-8")
    err = io.StringIO()
    code = ingest(entity, tmp_path / "s.duckdb", io.StringIO(""), out=io.StringIO(), err=err)
    assert code == 2 and "ingest takes no pairs" in err.getvalue()


def test_parse_line():
    et = EntityType.from_toml(ENTITY)
    rec, _ = parse_line('{"record_id": "a", "source": "b", "weight_g": 12, "x": true}', et)
    assert rec == {"record_id": "a", "source": "b", "weight_g": "12", "x": "true"}
    assert parse_line(b"\xff\xfe", et) == (None, "not UTF-8 text")
    assert parse_line('{"record_id": " ", "source": "b"}', et)[1] == "no record id ('record_id')"


@pytest.mark.parametrize("how", ["stdin", "file"])
def test_the_cli(tmp_path, monkeypatch, capsys, how):
    rs = rows()
    db = start(tmp_path, rs[:30])
    f = tmp_path / "new.jsonl"
    f.write_text(jsonl(rs[30:]), encoding="utf-8")
    if how == "stdin":
        monkeypatch.setattr(
            sys, "stdin", io.TextIOWrapper(io.BytesIO(f.read_bytes()), encoding="utf-8")
        )
    args = ["ingest", "--entity", str(ENTITY), "--db", str(db), "--batch-size", "7"]
    args += ["--jsonl", "-" if how == "stdin" else str(f)]
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "done: 14 lines read, 14 records added in 2 batches" in out
    assert cli.main([*args[:-2], "--jsonl", str(tmp_path / "missing.jsonl")]) == 2
    assert cli.main([*args, "--batch-size", "0"]) == 2


def test_a_replay_with_untrimmed_record_ids_skips_what_is_stored(tmp_path):
    """Review 2, item 10: a record id with a trailing tab is stored trimmed; on a replay with
    --on-error skip it is a stored record and skipped, not a refused batch (exit 2)."""
    rs = rows()
    db = start(tmp_path, rs[:5])
    tabbed = [dict(r, record_id=r["record_id"] + "\t") for r in rs[5:8]]
    assert run(db, jsonl(tabbed), on_error="skip")[0] == 0
    code, out, err = run(db, jsonl([*tabbed, rs[8]]), on_error="skip")
    assert code == 0, err
    assert "1 record added" in out and err.count("stored already") == 3
    e = opened(db)
    assert len(e.db.query(f"SELECT record_id FROM {e.t.records}")) == 9


def test_a_byte_order_mark_on_the_first_line_is_skipped(tmp_path):
    rs = rows()
    db = start(tmp_path, rs[:5])
    code, out, err = run(db, "\ufeff" + jsonl(rs[5:7]))
    assert code == 0 and "2 records added" in out, err
    et = EntityType.from_toml(ENTITY)
    line = ("\ufeff" + json.dumps(rs[0])).encode()
    assert parse_line(line, et, first=True)[0]["record_id"] == rs[0]["record_id"]
    assert parse_line(line, et)[1].startswith("not valid JSON")  # only on the first line


def test_an_interrupt_inside_a_batch_says_that_batch_was_rolled_back(tmp_path, monkeypatch):
    rs = rows()
    db = start(tmp_path, rs[:5])
    calls = {"n": 0}
    add = Engine.add_records

    def interrupted(self, *a, **k):
        calls["n"] += 1
        if calls["n"] == 2:
            raise KeyboardInterrupt
        return add(self, *a, **k)

    monkeypatch.setattr(Engine, "add_records", interrupted)
    code, _, err = run(db, jsonl(rs[5:11]), batch_size=3)
    assert code == 130
    assert "the batch of lines 4 to 6 was being added and was rolled back" in err
    assert "resume from line 4" in err
    e = opened(db)
    assert len(e.db.query(f"SELECT record_id FROM {e.t.records}")) == 8
