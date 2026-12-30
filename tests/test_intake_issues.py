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
    with open(f, "w", newline="") as fh:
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
