"""An observed_at that does not parse is visible: counted, listed by record id, warned about
(no values), in batch and incremental runs alike. It is still kept empty (the record never wins
most_recent), as before."""

import csv
import warnings

import pytest

from concilium import DuckDBBackend, Engine, EntityType
from concilium.engine import IntakeWarning


def org() -> EntityType:
    return EntityType.from_dict(
        {
            "entity": {"name": "org"},
            "fields": {"record_id": "id", "source": "src", "observed_at": "updated_at"},
            "key": {"fields": ["reg"]},
            "match_rules": [{"name": "key", "kind": "exact", "fields": ["reg"]}],
            "attributes": {"name": {"survivorship": ["most_recent"]}},
            "views": [{"name": "current"}],
        }
    )


RECORDS = [
    {"id": "a1", "src": "s", "reg": "K1", "name": "Alder", "updated_at": "2026-01-02"},
    {"id": "a2", "src": "s", "reg": "K1", "name": "Alder Ltd", "updated_at": "02/01/2026"},
    {"id": "a3", "src": "s", "reg": "K2", "name": "Birch", "updated_at": None},
    {"id": "a4", "src": "s", "reg": "K2", "name": "Birch Co", "updated_at": "yesterday"},
]


def test_unparsed_times_are_listed_by_record_id_in_both_modes(tmp_path):
    f = tmp_path / "r.csv"
    with open(f, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, ["id", "src", "reg", "name", "updated_at"])
        w.writeheader()
        w.writerows(RECORDS)
    batch = Engine(org())
    with pytest.warns(IntakeWarning, match=r"2 record\(s\) have a updated_at .* first: a2") as got:
        batch.load_batch(str(f))
    assert "02/01/2026" not in str(got[0].message) and "yesterday" not in str(got[0].message)
    inc = Engine(org())
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for r in RECORDS:
            inc.add_records([r])
    for e in (batch, inc):
        assert [(i["record_id"], i["field"]) for i in e.intake_issues()] == [
            ("a2", "updated_at"),
            ("a4", "updated_at"),
        ]  # a missing time (a3) is not an issue: nothing was given
        assert e.stats()["unparsed_observed_at"] == 2
    assert batch.snapshot() == inc.snapshot()
    # a reload starts the list again from the records it loads
    batch.load_batch(str(f))
    assert batch.stats()["unparsed_observed_at"] == 2


def test_a_store_made_before_the_list_opens_read_only(tmp_path):
    path = tmp_path / "s.duckdb"
    e = Engine(org(), DuckDBBackend(path))
    e.add_records(RECORDS[:1])
    e.db.con.execute("DROP TABLE org__intake_issues")
    e.db.con.close()
    ro = Engine(org(), DuckDBBackend(path, read_only=True))
    assert ro.intake_issues() == [] and ro.stats()["records"] == 1


def test_observed_at_is_iso_8601_converted_to_utc():
    """An offset is converted to UTC, no offset is UTC; infinity, epoch, 24:00 and other forms
    do not parse: counted and listed, as any unparseable time."""
    warnings.simplefilter("ignore")
    e = Engine(org())
    times = {"b1": "2026-03-01T12:00:00+05:00", "b2": "2026-03-01 09:00", "b3": "infinity",
             "b4": "epoch", "b5": "2026-03-01 24:00:00", "b6": "2026-03-01 10:00 UTC"}  # fmt: skip
    e.add_records(
        [
            {"id": i, "src": "s", "reg": f"R{i}", "name": "x", "updated_at": t}
            for i, t in times.items()
        ]
    )
    got = {r["record_id"]: r["observed_at"] for r in e.db.query("SELECT * FROM org__records")}
    assert str(got["b1"]) == "2026-03-01 07:00:00" and str(got["b2"]) == "2026-03-01 09:00:00"
    assert [i["record_id"] for i in e.intake_issues()] == ["b3", "b4", "b5", "b6"]
    assert all(got[i] is None for i in ("b3", "b4", "b5", "b6"))
