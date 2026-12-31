"""concilium profile: per-column facts and suggestions with reasons, no values by default."""

import csv
import json
from pathlib import Path

import duckdb
import pytest

from concilium import cli
from concilium.profile import _read, format_profile, profile_file

ROOT = Path(__file__).resolve().parents[1]
TOWN = ROOT / "tutorial" / "data" / "records.csv"
PRODUCTS = ROOT / "tutorial" / "data" / "products" / "records.csv"


def col(p, name):
    return next(c for c in p["columns"] if c["column"] == name)


def picked(p, kind):
    return [s.get("column") or tuple(s["columns"]) for s in p["suggestions"][kind]]


def test_the_tutorial_data():
    p = profile_file(TOWN)
    assert (p["rows"], p["profiled_rows"], p["sample"], p["format"]) == (40, 40, None, "CSV")
    assert picked(p, "record_id")[0] == "record_id"
    assert picked(p, "source") == ["source"]
    assert picked(p, "observed_at") == ["updated_at"]
    assert picked(p, "business_keys") == ["registry_id"]
    assert ("name", "postcode") in picked(p, "match_pairs")
    assert picked(p, "status_like") == ["status"]
    assert col(p, "postcode")["patterns"][0] == {"pattern": "AA9 9AA", "count": 39}
    assert col(p, "registry_id")["fill_rate"] == 0.8
    assert col(p, "updated_at")["date_share"] == 1.0
    key = p["suggestions"]["business_keys"][0]["reason"]
    assert "ignoring case and punctuation" in key and "missing key" in key
    for kind, items in p["suggestions"].items():
        assert all(i["reason"] for i in items), kind


def test_the_product_data_shows_its_hazards():
    p = profile_file(PRODUCTS)
    assert picked(p, "business_keys") == ["part_no"]
    reason = p["suggestions"]["business_keys"][0]["reason"]
    assert "13 values found under two or more sources (13 of them only ignoring case" in reason
    assert [x["pattern"] for x in col(p, "part_no")["patterns"]] == ["AA-9999", "AA9999", "AA 9999"]
    pairs = {tuple(s["columns"]): s["reason"] for s in p["suggestions"]["match_pairs"]}
    assert ("name", "brand") in pairs
    assert "look-alikes" in pairs[("name", "pack_size")]  # two towels in the webshop


def test_no_values_are_shown_unless_asked():
    with open(TOWN, newline="", encoding="utf-8") as f:
        values = {v for r in csv.DictReader(f) for v in r.values() if v and len(v) > 3}
    p = profile_file(TOWN)
    text = json.dumps(p) + format_profile(p)
    for c in p["columns"]:  # a column's name is not a value ("registry_id" holds "registry")
        text = text.replace(c["column"], "")
    assert not [v for v in values if v in text]
    shown = profile_file(TOWN, examples=2)
    assert col(shown, "status")["examples"] == ["confirmed", "proposed"]
    assert "Most common values" in format_profile(shown)


def test_the_same_file_gives_the_same_profile_and_a_large_one_is_sampled(tmp_path):
    big = tmp_path / "big.csv"
    with open(big, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["record_id", "source", "code", "updated_at"])
        for i in range(3000):
            w.writerow([f"r{i}", ["a", "b", "c"][i % 3], f"K-{i // 3:04d}", "2026-01-01"])
    one, two = profile_file(big, sample=500), profile_file(big, sample=500)
    assert one == two
    assert (one["rows"], one["profiled_rows"]) == (3000, 500)
    assert "repeatable random sample" in one["sample"]["method"]
    assert "3000 rows; profiled 500" in format_profile(one)
    assert profile_file(big)["profiled_rows"] == 3000


def test_parquet_and_json_lines(tmp_path):
    rows = [{"record_id": f"r{i}", "source": "ab"[i % 2], "n": str(i)} for i in range(6)]
    jl = tmp_path / "x.jsonl"
    jl.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    pq = tmp_path / "x.parquet"
    con = duckdb.connect()
    con.execute(f"COPY (SELECT * FROM read_json_auto('{jl}')) TO '{pq}' (FORMAT parquet)")
    con.close()
    for f, fmt in ((jl, "JSON"), (pq, "Parquet")):
        p = profile_file(f)
        assert p["format"] == fmt and p["rows"] == 6 and picked(p, "record_id")[0] == "record_id"


def test_the_statistics_run_with_external_access_off(tmp_path):
    db, *_ = _read(TOWN, 100)
    try:
        assert db.con.execute("SELECT current_setting('enable_external_access')").fetchone() == (
            False,
        )
        with pytest.raises(duckdb.Error):
            db.con.execute(f"SELECT * FROM read_csv('{TOWN}')")
    finally:
        db.con.close()


def test_a_column_without_a_plain_name_is_not_profiled(tmp_path):
    f = tmp_path / "odd.csv"
    f.write_text('record_id,source,"x"") FROM t; --"\nr1,a,1\nr2,b,2\n', encoding="utf-8")
    p = profile_file(f)
    assert [c["column"] for c in p["columns"]] == ["record_id", "source"]
    assert p["skipped_columns"] == ['x") FROM t; --']
    assert "rename them" in p["notes"][0]


def test_notes_when_no_source_or_time(tmp_path):
    f = tmp_path / "bare.csv"
    f.write_text("id,name\n1,Alpha One\n2,Beta Two\n", encoding="utf-8")
    p = profile_file(f)
    assert any("no column looks like a source" in n for n in p["notes"])
    assert any("no column parses as dates" in n for n in p["notes"])


def test_the_cli(capsys):
    assert cli.main(["profile", str(TOWN), "--json"]) == 0
    p = json.loads(capsys.readouterr().out)
    assert p["suggestions"]["record_id"][0]["column"] == "record_id"
    assert cli.main(["profile", str(TOWN)]) == 0
    out = capsys.readouterr().out
    assert "40 rows, all profiled" in out and "business key:  registry_id" in out
    assert cli.main(["profile", "nowhere.csv"]) == 2
    assert "no file" in capsys.readouterr().err
    assert cli.main(["profile", str(ROOT / "README.md")]) == 2
    assert cli.main(["profile", str(TOWN), "--examples", "99"]) == 2
    assert "examples" in capsys.readouterr().err


def test_a_long_value_is_profiled_on_its_start_with_bounded_memory(tmp_path):
    """Review 2: profiling a 2 kB Parquet file of 400 values of 1 MB took 3.9 GB and 55 s."""
    from concilium.profile import MAX_VALUE_CHARS, measure

    f = tmp_path / "long.parquet"
    con = duckdb.connect()
    con.execute(
        "COPY (SELECT 'r' || i AS record_id, 'crm' AS source, "
        "CASE WHEN i < 300 THEN repeat('x', 1000000) ELSE 'short' END AS note "
        f"FROM range(400) t(i)) TO '{f}' (FORMAT parquet, COMPRESSION zstd)"
    )
    con.close()
    assert f.stat().st_size < 10_000
    out = profile_file(f)
    note = next(c for c in out["columns"] if c["column"] == "note")
    assert note["max_length"] == MAX_VALUE_CHARS and note["longer_values"] == 300
    assert any("longer than 1000 characters" in n for n in out["notes"])
    assert "1000+" in format_profile(out)
    with pytest.raises(ValueError, match="has 400 rows, more than the 399"):
        profile_file(f, max_rows=399)
    assert measure(f, ["note", "missing"]) == {"rows": 400, "longest": {"note": 1_000_000}}
