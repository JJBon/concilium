"""Profiling several files together: shapes, row ids, versions, inclusions; counts only."""

import csv
import json
from pathlib import Path

import pytest

from concilium import cli
from concilium.crossprofile import format_profiles, profile_files

LIBRARY = Path(__file__).resolve().parents[1] / "examples" / "library"
FILES = [LIBRARY / "members.csv", LIBRARY / "events.csv", LIBRARY / "loans.csv"]


@pytest.fixture(scope="module")
def cp():
    return profile_files(FILES)


def file_(cp, name):
    return next(f for f in cp["files"] if f["name"] == name)


def inclusion(cp, a, x, b, y):
    return next(
        i
        for i in cp["inclusions"]
        if (i["from"]["file"], i["from"]["column"], i["to"]["file"], i["to"]["column"])
        == (a, x, b, y)
    )


def test_shapes_and_datatypes(cp):
    loans = file_(cp, "loans")["columns"]
    assert {c: i["datatype"] for c, i in loans.items()} == {
        "loan_id": "text",
        "member_ref": "text",
        "item_code": "text",
        "loaned_on": "date",
        "days": "integer",
        "late_fee": "decimal(8,2)",
    }
    members = file_(cp, "members")["columns"]
    assert members["email"]["shape"] == "email"
    assert members["name"]["shape"] == "name"
    assert members["updated_at"]["datatype"] == "timestamp"
    assert file_(cp, "loans")["dates"] == ["loaned_on"]
    assert file_(cp, "loans")["numbers"] == ["days", "late_fee"]


def test_unique_row_ids_and_versions(cp):
    members = file_(cp, "members")
    # a phone is unique on every row here by chance: a single row id must look like an id
    assert members["row_ids"][0]["columns"] == ["member_no", "updated_at"]
    assert (members["record_key"], members["version_time"]) == (["member_no"], "updated_at")
    v = members["versions"]
    assert (v["records"], v["records_with_versions"]) == (57, 3)
    assert v["changed"] == {"name": 0, "email": 0, "phone": 3, "joined_on": 0}
    assert v["together"] == [["phone"]]
    assert file_(cp, "loans")["row_ids"][0]["columns"] == ["loan_id"]
    assert file_(cp, "loans")["versions"] is None


def test_inclusions_in_the_normal_form(cp):
    ref = inclusion(cp, "loans", "member_ref", "members", "member_no")
    assert (ref["rows_found"], ref["rows"], ref["rows_share"]) == (284, 300, 0.947)
    ev = inclusion(cp, "loans", "member_ref", "events", "attendee_id")
    assert ev["rows_found"] == 16
    both = next(a for a in cp["found_in_any"] if a["from"]["column"] == "member_ref")
    assert both["rows_share"] == 1.0
    email = inclusion(cp, "events", "email", "members", "email")
    assert (email["found"], email["distinct"], email["found_only_normalised"]) == (20, 35, 1)
    # item codes are found nowhere else; dates, small numbers and decimals are not compared
    assert not [i for i in cp["inclusions"] if i["from"]["column"] == "item_code"]
    assert not [i for i in cp["inclusions"] if i["from"]["column"] in ("days", "late_fee")]


def test_per_record_uniqueness(cp):
    members = file_(cp, "members")["columns"]
    assert members["name"]["values_shared"] == 1  # two members share a name
    assert members["email"]["values_shared"] == 0  # versions of one member are one record
    assert file_(cp, "events")["columns"]["phone"]["values_shared"] == 1  # a household phone


def test_pairs_found_together(cp):
    t = next(
        t
        for t in cp["together"]
        if t["files"] == ["members", "events"] and t["columns"][0] == ["name", "phone"]
    )
    assert (t["found"], t["shared_by_records"]) == (25, 0)


def test_no_values_unless_asked(cp):
    values = set()
    for f in FILES:
        with open(f, newline="", encoding="utf-8") as fh:
            values |= {v for r in csv.DictReader(fh) for v in r.values() if v and len(v) > 3}
    names = {c for f in cp["files"] for c in f["columns"]} | {f["name"] for f in cp["files"]}
    text = json.dumps(cp) + format_profiles(cp)
    leaked = [v for v in values if v in text and v not in names]
    assert not leaked, leaked[:5]
    assert profile_files(FILES[:1] * 1 + FILES[2:], examples=2)["values_shown"]


def test_deterministic():
    assert json.dumps(profile_files(FILES)) == json.dumps(profile_files(FILES))


def test_the_cli_profiles_several_files(capsys):
    assert cli.main(["profile", *map(str, FILES)]) == 0
    out = capsys.readouterr().out
    assert "Across the files" in out
    assert "loans.member_ref in members.member_no: 57 of 61 values" in out
    assert cli.main(["profile", str(FILES[0]), str(FILES[2]), "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["files"]) == 2


def test_limits(tmp_path):
    with pytest.raises(ValueError, match="no files"):
        profile_files([])
    with pytest.raises(ValueError, match="at most 20"):
        profile_files([FILES[0]] * 21)


def test_same_stem_gets_its_own_name(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "members.csv").write_bytes(FILES[0].read_bytes())
    cp = profile_files([FILES[0], tmp_path / "a" / "members.csv"])
    assert [f["name"] for f in cp["files"]] == ["members", "members_2"]
