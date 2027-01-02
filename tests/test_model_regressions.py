"""Regressions from review 3 of the modelling phase 1, each built from the reviewer's probe
(made-up data only)."""

import copy
import csv
import random
import shutil
import time
import tomllib
from pathlib import Path

import duckdb
import pytest
from cast_table import ROWS

from concilium import cli
from concilium.config import ConfigError
from concilium.crossprofile import profile_files
from concilium.model import check_model, dump_model, load_model, model_graph, parse_model
from concilium.model_suggest import suggest_model
from concilium.ontology import query_text

LIBRARY = Path(__file__).resolve().parents[1] / "examples" / "library"
DRAFT = tomllib.loads((LIBRARY / "model.toml").read_text(encoding="utf-8"))


def write(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)
    return path


def link(s, name="loan"):
    return next(lk for lk in s["model"]["links"] if lk["name"] == name)


# ------------------------------------------------------------------ S4: bounded comparisons


def _wide(d, name, ncols, nrows, rng):
    header = ["id"] + [f"c{i}" for i in range(ncols)]
    rows = [
        [f"R{r:05d}"] + [f"AB{rng.randint(0, 400):04d}X" for _ in range(ncols)]
        for r in range(nrows)
    ]
    return write(d / name, header, rows)


def test_s4_wide_files_are_compared_in_bounded_time(tmp_path):
    """p07: 3 files of 40 code columns and 500 rows took 80 s (one query per column pair)."""
    rng = random.Random(1)
    files = [_wide(tmp_path, f"f{k}.csv", 40, 500, rng) for k in range(3)]
    t = time.perf_counter()
    p = profile_files(files)
    took = time.perf_counter() - t
    # p07 took 80 s. A shared CI runner on the oldest supported DuckDB (1.1) needs 5 to 6
    # times this machine's time and varies widely (21 s, 28 s and 57.6 s seen, against 16 s
    # locally beside 3 other workers), so it gets more room; p07's way would take some
    # 400 s there. The exact guard against planning the full identifier form per column is
    # the counting test below, which does not depend on the machine.
    bound = 20 if tuple(int(x) for x in duckdb.__version__.split(".")[:2]) >= (1, 3) else 90
    assert took < bound, took
    c = p["comparisons"]
    assert c["column_pairs"] <= c["max_column_pairs"]
    # a few per pair of files (normal form, as written, identifier form), not one per pair of
    # columns
    assert c["queries"] <= 3 * 6 + 6


def test_s4_the_full_identifier_form_is_planned_only_for_text_other_than_ascii(
    tmp_path, monkeypatch
):
    """The full identifier form (``sql.ident_sql``) takes some 60 ms to plan in each query
    that holds it; once per column made the wide files 7 times slower (18.9 s against 2.6 s).
    ASCII values take the plain form: the full one is planned once per column with other text
    and once per file whose id-like values have some, whatever the width."""
    from concilium import crossprofile

    calls = []
    full = crossprofile.ident_sql
    monkeypatch.setattr(crossprofile, "ident_sql", lambda e: calls.append(e) or full(e))
    rng = random.Random(1)
    files = [_wide(tmp_path, f"f{k}.csv", 40, 100, rng) for k in range(3)]
    profile_files(files)
    assert calls == []
    rows = [[f"R{r:05d}", f"ÅB-{r:04d}", f"AB{r:04d}X"] for r in range(100)]
    profile_files([*files, write(tmp_path / "other.csv", ["id", "c0", "c1"], rows)])
    assert len(calls) == 2  # c0's lengths, and other.csv's identifier forms


def test_s4_identifier_lengths_count_ascii_and_other_text_alike():
    from concilium.backend import DuckDBBackend
    from concilium.crossprofile import _extras

    db = DuckDBBackend(None)
    db.con.execute(
        "CREATE TABLE t AS SELECT * FROM (VALUES ('AB-1'), ('ＡＢ１２３'), ('-'), (NULL)) v(c)"
    )
    x = _extras(db, "t", "c")
    assert (x["id_min_length"], x["id_max_length"]) == (3, 5)
    db.con.execute("CREATE TABLE u AS SELECT * FROM (VALUES ('ÅB-12'), ('Ø')) v(c)")
    x = _extras(db, "u", "c")
    assert (x["id_min_length"], x["id_max_length"]) == (1, 4)


def test_s4_the_cap_is_reported(tmp_path, monkeypatch):
    from concilium import crossprofile

    monkeypatch.setattr(crossprofile, "MAX_COLUMN_PAIRS", 50)
    rng = random.Random(1)
    files = [_wide(tmp_path, f"f{k}.csv", 12, 50, rng) for k in range(3)]
    p = profile_files(files)
    c = p["comparisons"]
    assert c["column_pairs"] <= 50 and c["skipped_column_pairs"] > 0
    assert any("not compared" in n for n in p["notes"])


# ------------------------------------------------------------------ S5: full value sets


def _members_loans(d, n=3000, seed=2):
    rng = random.Random(seed)
    write(
        d / "members.csv",
        ["member_no", "name", "email", "updated_at"],
        [
            [f"M{i:05d}", f"Person {chr(65 + i % 26)}{chr(65 + i // 26 % 26)} Oak",
             f"p{i}@example.org", "2026-01-01 10:00:00"]
            for i in range(n)
        ],
    )  # fmt: skip
    write(
        d / "loans.csv",
        ["loan_id", "member_ref", "item_code", "loaned_on", "days"],
        [
            [f"L{i:05d}", f"M{rng.randrange(n):05d}", f"BK-{rng.randrange(300):04d}",
             "2026-02-01", rng.choice([7, 14, 21])]
            for i in range(n)
        ],
    )  # fmt: skip
    return [d / "members.csv", d / "loans.csv"]


def test_s5_inclusions_use_all_values_not_the_sample(tmp_path):
    """p08: with sample=1000, member_ref was found for 31% of loans, and the link was lost."""
    s = suggest_model(_members_loans(tmp_path), sample=1000)
    inc = next(
        i
        for i in s["profile"]["inclusions"]
        if i["from"]["column"] == "member_ref" and i["to"]["column"] == "member_no"
    )
    assert inc["rows_share"] == 1.0 and inc["rows"] == 3000
    assert link(s)["hubs"] == ["member", "item"]
    assert "member_ref" not in link(s)["payload"]


def test_s5_a_weak_reference_is_kept_with_an_ask(tmp_path):
    """Found for 30% of rows: below 50%, still a reference, and the person is asked."""
    write(
        tmp_path / "customers.csv",
        ["customer_no", "name", "email"],
        [[f"C{i:04d}", f"Person {chr(65 + i % 26)}{i}", f"p{i}@example.org"] for i in range(30)],
    )
    rows = []
    for k in range(100):
        cust = f"C{k % 30:04d}" if k % 10 < 3 else f"X{k % 40:04d}"
        rows.append([f"O{k:05d}", cust, f"P-{100 + k % 9}", "2026-03-01", str(1 + k % 4)])
    write(
        tmp_path / "orders.csv",
        ["order_id", "customer_ref", "product_code", "ordered_on", "qty"],
        rows,
    )
    s = suggest_model([tmp_path / "customers.csv", tmp_path / "orders.csv"])
    lk = link(s, "order")
    assert lk["hubs"][0] == "customer"
    assert "Only 30% of orders.customer_ref" in lk["ask"]


# ------------------------------------------------------------------ S6: header names


def test_s6_columns_with_spaces_are_kept_under_a_plain_name(tmp_path):
    """p17: `Member No` was dropped, and the why said no column was unique."""
    write(
        tmp_path / "members.csv",
        ["Member No", "Full Name", "E-mail", "updated_at"],
        [[f"M{i:04d}", f"Ann Oak{i}", f"a{i}@x.org", "2026-01-01 10:00:00"] for i in range(40)],
    )
    write(
        tmp_path / "loans.csv",
        ["loan_id", "Member No", "Item Code", "loaned_on", "days"],
        [[f"L{i:04d}", f"M{i % 40:04d}", f"BK-{i % 7}", "2026-02-01", 7] for i in range(80)],
    )
    s = suggest_model([tmp_path / "members.csv", tmp_path / "loans.csv"], relative_to=tmp_path)
    src = s["model"]["sources"][0]
    assert src["record_id"] == "member_no"
    assert src["columns"] == {
        "member_no": "Member No",
        "full_name": "Full Name",
        "e_mail": "E-mail",
    }
    assert "'Member No' as member_no" in src["why"]
    assert "unique" in src["why"] and "no column" not in src["why"]
    assert link(s)["hubs"] == ["member", "item"]
    assert link(s)["from"]["columns"] == ["member_no", "item_code"]
    m = parse_model(tomllib.loads(s["toml"]), base_dir=tmp_path)
    assert m.sources[0].columns == {
        "member_no": "Member No",
        "full_name": "Full Name",
        "e_mail": "E-mail",
    }
    r = check_model(m, data=True)
    assert r.conforms, r.violations


# ------------------------------------------------------------------ S7: small integer ids


def test_s7_small_integer_ids_are_compared(tmp_path):
    """p18: member_id 1..300 in both files gave no inclusion and no link."""
    rng = random.Random(3)
    write(
        tmp_path / "members.csv",
        ["member_id", "name", "email", "updated_at"],
        [[i, f"Ann Oak{i}", f"a{i}@x.org", "2026-01-01 10:00:00"] for i in range(1, 301)],
    )
    write(
        tmp_path / "loans.csv",
        ["loan_id", "member_id", "item_code", "loaned_on", "days"],
        [
            [f"L{i:05d}", rng.randint(1, 300), f"BK-{rng.randrange(80):03d}", "2026-02-01", 7]
            for i in range(900)
        ],
    )
    s = suggest_model([tmp_path / "members.csv", tmp_path / "loans.csv"])
    incs = [
        i
        for i in s["profile"]["inclusions"]
        if i["from"] == {"file": "loans", "column": "member_id"}
    ]
    assert incs and incs[0]["to"] == {"file": "members", "column": "member_id"}
    assert link(s)["hubs"] == ["member", "item"]


def test_s7_small_numbers_that_are_not_ids_are_still_not_compared(tmp_path):
    write(tmp_path / "a.csv", ["code", "days"], [[f"A{i:03d}", i % 30] for i in range(100)])
    write(tmp_path / "b.csv", ["ref", "qty"], [[f"B{i:03d}", i % 30] for i in range(100)])
    p = profile_files([tmp_path / "a.csv", tmp_path / "b.csv"])
    assert not [i for i in p["inclusions"] if i["from"]["column"] in ("days", "qty")]


# ------------------------------------------------------------------ S8: strict casts


@pytest.mark.parametrize("datatype, value, expected", ROWS)
def test_s8_strict_casts(value, datatype, expected):
    """The profiler's cast is the engine's (issue #5): the one cast table."""
    from concilium.datatypes import strict_sql

    con = duckdb.connect()
    sql = f"SELECT CAST({strict_sql('v', datatype)} AS VARCHAR) FROM (SELECT ? AS v)"
    got = con.execute(sql, [value]).fetchone()[0]
    assert got == expected


def test_s8_suggested_datatypes_cast_strictly(tmp_path):
    """p13: 2026-1-5 was suggested as a date ("100% parse as dates"), and 25 decimals as
    decimal(28,25)."""
    from concilium.datatypes import parse_datatype

    write(
        tmp_path / "members.csv",
        ["member_no", "joined_on", "ratio", "fee", "last_visit", "updated_at"],
        [
            [f"M{i:04d}", f"2026-{1 + i % 9}-{1 + i % 9}", f"0.{i:02d}31415926535897932384626",
             f"{i}.5{i % 10}", f"2026-01-0{1 + i % 9}T10:00:00+01:00", "2026-01-01 10:00:00"]
            for i in range(40)
        ],
    )  # fmt: skip
    write(
        tmp_path / "loans.csv",
        ["loan_id", "member_ref", "loaned_on", "days"],
        [[f"L{i:04d}", f"M{i % 40:04d}", "2026-02-01", 7] for i in range(80)],
    )
    s = suggest_model([tmp_path / "members.csv", tmp_path / "loans.csv"])
    checks = {c["target"].split(".")[1]: c for c in s["model"]["checks"]}
    assert checks["joined_on"]["datatype"] == "text"
    assert "0% as ISO 8601 dates" in checks["joined_on"]["why"]
    # 25 digits after the point: more than the engine keeps (18), so text, and said
    assert checks["ratio"]["datatype"] == "text"
    assert "25 after it" in checks["ratio"]["why"]
    assert checks["fee"]["datatype"] == parse_datatype("decimal(8,2)")
    assert "100% cast strictly as decimal(8,2)" in checks["fee"]["why"]
    assert checks["last_visit"]["datatype"] == "timestamp"
    assert "100% cast strictly" in checks["last_visit"]["why"]


def test_s8_a_decimal_too_long_for_38_digits_stays_text(tmp_path):
    write(
        tmp_path / "a.csv",
        ["id", "x"],
        [[f"A{i:03d}", "1" * 30 + "." + "2" * 10] for i in range(5)],
    )
    p = profile_files([tmp_path / "a.csv"])
    assert p["files"][0]["columns"]["column_x"]["datatype"] == "text"  # a name MetricFlow takes


# ------------------------------------------------------------------ S9: model check


def test_s9_the_loader_refuses_datatypes_outside_the_list():
    for bad in ("bigint", "double", "decimal(5,9)", "decimal(0,0)", "decimal(39,2)", "int"):
        d = copy.deepcopy(DRAFT)
        d["satellites"][0]["attributes"]["phone"] = bad
        with pytest.raises(ConfigError, match="datatype"):
            parse_model(d, base_dir=LIBRARY)
    d = copy.deepcopy(DRAFT)
    d["checks"][0]["datatype"] = "bigint"
    with pytest.raises(ConfigError, match="datatype"):
        parse_model(d, base_dir=LIBRARY)


def test_s9_the_shapes_refuse_datatypes_outside_the_list():
    from rdflib import Literal

    from concilium.model import check_graph
    from concilium.ontology import MDL

    g = model_graph(parse_model(DRAFT, base_dir=LIBRARY))
    attrs = [a for a in g.subjects(MDL.datatype, Literal("date")) if "joined_on" in str(a)]
    for bad in ("bigint", "decimal(5,9)", "decimal(99,99)"):
        g2 = copy.deepcopy(g)
        g2.set((attrs[0], MDL.datatype, Literal(bad)))
        found = check_graph(g2)
        assert any("datatype the model does not know" in v for v in found), (bad, found)


def _library_copy(tmp_path):
    for name in ("members.csv", "events.csv", "loans.csv", "questions.md", "model.toml"):
        shutil.copy(LIBRARY / name, tmp_path / name)
    return tmp_path / "model.toml"


def test_s9_model_check_reads_the_headers(tmp_path, capsys):
    """p10: a record id, a business key and an attribute no file has passed as well formed."""
    p = _library_copy(tmp_path)
    text = p.read_text(encoding="utf-8")
    text = text.replace('record_id = "member_no"', 'record_id = "membr_no"', 1)
    text = text.replace('business_key = ["email"]', 'business_key = ["no_such_column"]', 1)
    text = text.replace('personal = ["email"]', 'personal = ["no_such_column"]', 1)
    text = text.replace(
        'attributes = { name = "text", phone', 'attributes = { nmae = "text", phone', 1
    )
    text = text.replace('target = "member_members.name"', 'target = "member_members.nmae"', 1)
    p.write_text(text, encoding="utf-8")
    assert cli.main(["model", "check", str(p)]) == 1
    out = capsys.readouterr().out
    assert (
        "source 'members': has a record id that is not a column of its file ('membr_no' in members.csv)"
        in out
    )
    assert "names a key column that is not a column of its file" in out
    assert "no_such_column" in out
    assert "attribute 'nmae' of satellite 'member_members'" in out
    # without the files, the headers cannot be read: said, not silently passed
    for name in ("members.csv", "events.csv", "loans.csv"):
        (tmp_path / name).unlink()
    assert cli.main(["model", "check", str(p)]) == 0
    assert "not found, so its columns were not checked" in capsys.readouterr().out


def test_s9_data_dir_option(tmp_path, capsys):
    model = tmp_path / "m" / "model.toml"
    model.parent.mkdir()
    shutil.copy(LIBRARY / "questions.md", model.parent / "questions.md")
    shutil.copy(LIBRARY / "model.toml", model)
    assert cli.main(["model", "check", str(model), "--data", str(LIBRARY)]) == 0
    assert "not found" not in capsys.readouterr().out


# ------------------------------------------------------------------ minor findings


def test_m1_mq01_pairs_each_key_part_with_its_columns(tmp_path):
    """p22: every key column was attributed to every part of a composite key."""
    d = {
        "model": {"name": "m"},
        "sources": [
            {"name": "people", "file": "people.csv", "record_id": "pid", "why": "w"},
            {"name": "crm", "file": "crm.csv", "record_id": "cid", "why": "w"},
        ],
        "hubs": [
            {
                "name": "person",
                "business_key": ["national_id", "country"],
                "sources": ["people", "crm"],
                "key_columns": {"crm": ["nid", "ctry"]},
                "why": "w",
            }
        ],
    }
    g = model_graph(parse_model(d))
    got = sorted(
        (str(r.hub), str(r.key), sorted(str(r.sources).split(", ")))
        for r in g.query(query_text("MQ01"))
    )
    assert got == [
        ("person", "country", ["crm.ctry", "people.country"]),
        ("person", "national_id", ["crm.nid", "people.national_id"]),
    ]


@pytest.mark.parametrize("base", ["urn:x:> <urn:x:hub/evil> a", "not an iri", "relative/path/", ""])
def test_m2_the_base_must_be_an_absolute_iri(base):
    d = copy.deepcopy(DRAFT)
    d["model"]["base"] = base
    with pytest.raises(ConfigError, match="absolute IRI"):
        parse_model(d, base_dir=LIBRARY)


def test_m2_rdf_is_written_whole_or_not_at_all(tmp_path, monkeypatch):
    """--rdf wrote straight to the file: a failure left it half written."""
    from rdflib import Graph

    p = _library_copy(tmp_path)
    out = tmp_path / "model.ttl"
    out.write_text("the earlier export\n", encoding="utf-8")

    def broken(self, destination=None, format=None, **kw):
        Path(destination).write_text("@prefix half", encoding="utf-8")
        raise RuntimeError("serializer failed")

    monkeypatch.setattr(Graph, "serialize", broken)
    assert cli.main(["model", "check", str(p), "--rdf", str(out)]) == 2
    assert out.read_text(encoding="utf-8") == "the earlier export\n"
    assert sorted(x.name for x in tmp_path.iterdir() if x.name.startswith(".")) == []
    monkeypatch.undo()
    assert cli.main(["model", "check", str(p), "--rdf", str(out)]) == 0
    assert out.read_text(encoding="utf-8").startswith("@prefix")


def test_m6_the_same_file_twice_is_refused(tmp_path, monkeypatch, capsys):
    """p28: loans.csv and ./loans.csv were profiled against each other."""
    shutil.copy(LIBRARY / "loans.csv", tmp_path / "loans.csv")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match="named twice"):
        profile_files(["loans.csv", "./loans.csv"])
    assert cli.main(["model", "suggest", "loans.csv", "./loans.csv"]) == 2
    assert "named twice" in capsys.readouterr().err
    assert cli.main(["profile", "loans.csv", str(tmp_path / "loans.csv")]) == 2


def test_m7_the_questions_file_is_read_once_and_bounded(tmp_path):
    from concilium.model_suggest import read_questions

    q = tmp_path / "q.md"
    q.write_text("Q1: How many loans each month?\n", encoding="utf-8")
    assert read_questions(q) == {"Q1": "How many loans each month?"}
    big = tmp_path / "big.md"
    big.write_text("Q1: x\n" + "y" * 70_000, encoding="utf-8")
    with pytest.raises(ValueError, match="larger than"):
        read_questions(big, max_bytes=64 * 1024)
    with pytest.raises(ValueError, match="not a regular file"):
        read_questions(tmp_path)
    with pytest.raises(ValueError, match="only .md"):
        read_questions(write(tmp_path / "q.csv", ["a"], []), suffixes=(".md", ".txt"))


def test_dump_keeps_renamed_columns_round_trip(tmp_path):
    d = copy.deepcopy(DRAFT)
    d["sources"][0]["columns"] = {"member_no": "Member No"}
    assert tomllib.loads(dump_model(d)) == d
    assert load_model  # imported for the module's API


# ------------------------------------------------------------------ review 4: S4, S6


def test_review4_s4_suggest_drafts_names_metricflow_takes(tmp_path):
    """p15: a header MetricFlow cannot take as a name (upper case, a trailing underscore, one
    letter, a double underscore) is drafted under one it takes, and the draft checks."""
    write(
        tmp_path / "members.csv",
        ["member_no", "Signed_Up_On", "tier_", "x", "late__fee", "updated_at"],
        [
            [f"M{i:04d}", "2026-01-01", f"t{i % 3}", "a", "1.5", "2026-01-01 10:00:00"]
            for i in range(40)
        ],  # fmt: skip
    )
    s = suggest_model([tmp_path / "members.csv"], relative_to=tmp_path)
    cols = s["model"]["sources"][0]["columns"]
    assert cols == {"signed_up_on": "Signed_Up_On", "tier": "tier_", "column_x": "x",
                    "late_fee": "late__fee"}  # fmt: skip
    m = parse_model(tomllib.loads(s["toml"]), base_dir=tmp_path)
    r = check_model(m)
    assert r.conforms, r.violations


def test_review4_s6_suggest_drafts_contact_columns_as_personal(tmp_path):
    """S6: a phone, an email or a person's name is drafted personal, with the reason in the
    why, so the semantic layer never lists it; a plain `name` (of anything) is not."""
    write(
        tmp_path / "members.csv",
        ["member_no", "name", "full_name", "email", "mobile_phone", "tier", "updated_at"],
        [
            [
                f"M{i:04d}",
                f"Oak {i}",
                f"Ann Oak{i}",
                f"a{i}@x.org",
                f"555-01{i:02d}",
                f"t{i % 3}",
                "2026-01-01 10:00:00",
            ]
            for i in range(40)
        ],  # fmt: skip
    )
    write(
        tmp_path / "loans.csv",
        ["loan_id", "member_no", "item_code", "loaned_on", "days"],
        [[f"L{i:04d}", f"M{i % 40:04d}", f"BK-{i % 7}", "2026-02-01", 7] for i in range(80)],
    )
    s = suggest_model([tmp_path / "members.csv", tmp_path / "loans.csv"], relative_to=tmp_path)
    sat = next(x for x in s["model"]["satellites"] if x["source"] == "members")
    assert sat["personal"] == ["full_name", "email", "mobile_phone"]
    assert "look personal (contact or identity)" in sat["why"]
    m = parse_model(tomllib.loads(s["toml"]), base_dir=tmp_path)
    assert check_model(m).conforms
