"""Columns named like SQL keywords (review 2, item 6).

A CSV with a column named ``order`` or ``group`` could not be loaded or profiled, even when the
definition did not read it, because column names reached the SQL unquoted. Every column name
from a file or a definition is now quoted. Synthetic, invented records only.
"""

import csv
import warnings

import pytest

from concilium import Engine, EntityType, Person
from concilium.profile import profile_file

KEYWORDS = ["order", "group", "select", "from", "table", "end", "default", "to"]


def _csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return path


def test_a_file_with_keyword_columns_loads_and_profiles(tmp_path):
    rows = [
        {"record_id": f"r{i}", "source": "s1" if i % 2 else "s2", "reg": f"K{i % 3}",
         "name": f"Alder {i % 3}", "updated_at": "2026-01-01",
         **{k: f"{k} {i}" for k in KEYWORDS}}
        for i in range(6)
    ]  # fmt: skip
    f = _csv(tmp_path / "reserved.csv", rows)
    et = EntityType.from_dict(
        {
            "entity": {"name": "org"},
            "fields": {"record_id": "record_id", "source": "source", "observed_at": "updated_at"},
            "key": {"fields": ["reg"]},
            "match_rules": [{"name": "exact-key", "kind": "exact", "fields": ["reg"]}],
            "attributes": {"name": {"survivorship": ["most_recent"]}},
            "views": [{"name": "current"}],
        }
    )
    assert Engine(et).load_batch(str(f))["records"] == 6
    out = profile_file(f, examples=2)
    assert {c["column"] for c in out["columns"]} >= set(KEYWORDS)


def _keyword_type(**extra):
    d = {
        "entity": {"name": "org"},
        "fields": {
            "record_id": "select",
            "source": "from",
            "observed_at": "end",
            "status": "default",
            "corrects": "to",
        },
        "status_values": {"confirmed": ["confirmed"]},
        "key": {"fields": ["order"]},
        "match_rules": [
            {"name": "exact-key", "kind": "exact", "fields": ["order"]},
            {
                "name": "name-table",
                "kind": "normalised",
                "fields": ["group", "table"],
                "when_key_missing": True,
            },
        ],  # fmt: skip
        "candidate_rules": [{"name": "same-name", "kind": "normalised", "fields": ["group"]}],
        "key_guard": {"fields": ["group", "table"], "rules": ["exact-key"]},
        "attributes": {
            "group": {"survivorship": ["correction_supersedes", "most_recent"]},
            "table": {"survivorship": ["confirmed_beats_proposed"]},
            "where": {"survivorship": ["most_sources"]},
        },
        "views": [{"name": "current"}, {"name": "checked", "only_confirmed": True}],
    }
    d.update(extra)
    return EntityType.from_dict(d)


def _rec(rid, src, key, group, table, where, when="2026-01-01", status="confirmed", to=None):
    return {"select": rid, "from": src, "order": key, "group": group, "table": table,
            "where": where, "end": when, "default": status, "to": to}  # fmt: skip


def test_a_definition_with_keyword_fields_runs_end_to_end(tmp_path):
    warnings.simplefilter("ignore")
    recs = [
        _rec("a", "s1", "K1", "Alder Bakery", "North", "1998"),
        _rec("b", "s2", "K1", "Alder Bakery", "South", "1999", "2026-01-02"),
        _rec("c", "s3", None, "Alder Bakery", "North", "1998", "2026-01-03", "proposed"),
        _rec("d", "s1", "K2", "Birch Ltd", "East", "2004", to="a"),
    ]
    et = _keyword_type()
    inc = Engine(et)
    inc.add_records(recs)
    batch = Engine(et)
    batch.load_batch(str(_csv(tmp_path / "k.csv", recs)))
    assert batch.snapshot(canonical=True) == inc.snapshot(canonical=True)
    queue = inc.steward_queue()
    assert queue
    from concilium.steward import question_for

    for item in queue:
        ref = item["item_id"] if item["kind"] != "candidate_group" else item["pairs"][0]["item_id"]
        assert question_for(inc, ref).text
    conflict = next((i for i in queue if i["kind"] == "conflict"), None)
    if conflict:
        inc.resolve(
            conflict["item_id"],
            value=conflict["claims"][0]["value"],
            decided_by=Person("p1"),
            question="Which?",
        )
    inc.reload()
    from concilium.ontology import validate

    assert validate(inc.to_rdf())[0]


@pytest.mark.parametrize("name", ["order", "group"])
def test_the_mcp_records_view_reads_keyword_fields(tmp_path, name):
    e = Engine(_keyword_type())
    e.add_records([_rec("a", "s1", "K1", "Alder", "North", "1998")])
    from concilium.steward import _record_line

    assert "Alder" in _record_line(e, "a")


def test_a_file_without_a_column_the_definition_reads_gets_a_clear_error(tmp_path):
    f = _csv(tmp_path / "short.csv", [{"record_id": "r1", "source": "s1", "reg": "K1"}])
    et = EntityType.from_dict(
        {
            "entity": {"name": "org"},
            "fields": {"record_id": "record_id", "source": "source", "observed_at": "updated_at"},
            "key": {"fields": ["reg"]},
            "match_rules": [{"name": "exact-key", "kind": "exact", "fields": ["reg"]}],
            "attributes": {"order": {"survivorship": []}},
        }
    )
    with pytest.raises(ValueError, match="no column 'updated_at', 'order', which the definition"):
        Engine(et).load_batch(str(f))
