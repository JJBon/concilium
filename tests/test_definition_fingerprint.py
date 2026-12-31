"""A store remembers the definition it was built with (review 2, item 2).

Records used to be inserted by position, so a definition with its attributes in another order
wrote each value into another column, silently; and a definition with other rules or
normalisers was used on a store built with the old ones. Now records go in by column name, and
a store opened with a changed definition is refused with what changed and how to rebuild it.
Synthetic, invented records only.
"""

import json
import re
import subprocess
import sys
import warnings

import pytest

from concilium import DefinitionChanged, Engine, EntityType, Person
from concilium.backend import DuckDBBackend
from concilium.cli import main


def definition(attrs=("city", "phone"), **extra):
    d = {
        "entity": {"name": "org"},
        "fields": {"record_id": "record_id", "source": "source", "observed_at": "updated_at"},
        "key": {"fields": ["reg"]},
        "match_rules": [{"name": "exact-key", "kind": "exact", "fields": ["reg"]}],
        "attributes": {a: {"survivorship": ["most_recent"]} for a in attrs},
        "views": [{"name": "current"}],
    }
    d.update(extra)
    return d


def toml(d) -> str:
    """A small TOML writer for the definitions above."""
    out = []
    tables = {k: v for k, v in d.items() if isinstance(v, dict)}
    arrays = {k: v for k, v in d.items() if isinstance(v, list)}

    def val(x):
        return json.dumps(x)

    def table(name, t):
        plain = {k: v for k, v in t.items() if not isinstance(v, dict)}
        out.append(f"[{name}]")
        out.extend(f"{k} = {val(v)}" for k, v in plain.items())
        for k, v in t.items():
            if isinstance(v, dict):
                table(f"{name}.{k}", v)

    for k, t in tables.items():
        table(k, t)
    for k, items in arrays.items():
        for it in items:
            out.append(f"[[{k}]]")
            out.extend(f"{a} = {val(b)}" for a, b in it.items())
    return "\n".join(out) + "\n"


def rec(rid, reg, city, phone, when="2026-01-01", source="a"):
    return {
        "record_id": rid,
        "source": source,
        "reg": reg,
        "city": city,
        "phone": phone,
        "updated_at": when,
    }


def test_a_reordered_definition_writes_each_value_into_its_own_column(tmp_path):
    db = tmp_path / "s.duckdb"
    e = Engine(EntityType.from_dict(definition(("city", "phone"))), DuckDBBackend(db))
    e.add_record(rec("r1", "K1", "Easton", "0100 1"))
    e.db.con.close()
    e2 = Engine(EntityType.from_dict(definition(("phone", "city"))), DuckDBBackend(db))
    e2.add_record(rec("r2", "K2", "Weston", "0100 2"))
    rows = e2.db.query(f"SELECT record_id, city, phone FROM {e2.t.records} ORDER BY 1")
    assert rows == [
        {"record_id": "r1", "city": "Easton", "phone": "0100 1"},
        {"record_id": "r2", "city": "Weston", "phone": "0100 2"},
    ]
    got = {r["attribute"]: r["value"] for r in e2.view("current", e2.entity_of("r2"))}
    assert got == {"city": "Weston", "phone": "0100 2"}


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (
            {"attributes": {"city": {"survivorship": ["source_precedence"]}}},
            "attributes: changed city; removed phone",
        ),
        (
            {
                "match_rules": [
                    {"name": "exact-key", "kind": "normalised", "fields": ["reg"]},
                ]
            },
            "match rules: changed exact-key",
        ),
        (
            {"normalise": {"fields": {"city": ["nfkc", "fold_accents", "casefold"]}}},
            "normalisers: changed city",
        ),
        ({"key": {"fields": ["phone"]}}, "key: changed fields"),
        ({"views": [{"name": "current"}, {"name": "checked", "only_confirmed": True}]}, "views"),
    ],
)
def test_a_changed_definition_is_refused_with_what_changed(tmp_path, change, said):
    db = tmp_path / "s.duckdb"
    e = Engine(EntityType.from_dict(definition()), DuckDBBackend(db))
    e.add_record(rec("r1", "K1", "Easton", "0100 1"))
    e.db.con.close()
    with pytest.raises(DefinitionChanged) as caught:
        Engine(EntityType.from_dict(definition(**change)), DuckDBBackend(db))
    msg = str(caught.value)
    assert said in msg
    assert "concilium reload" in msg and "fresh database" in msg
    again = Engine(EntityType.from_dict(definition()), DuckDBBackend(db))  # the old one opens
    assert again.stats()["records"] == 1


def test_rebuild_mode_refuses_writes_until_a_reload_rebuilds_the_store(tmp_path):
    warnings.simplefilter("ignore")
    db = tmp_path / "s.duckdb"
    old = definition(attributes={"city": {"survivorship": ["most_recent"]}})
    e = Engine(EntityType.from_dict(old), DuckDBBackend(db))
    e.add_records([rec("r1", "K1", "Easton", None), rec("r2", "K1", "Weston", None, source="b")])
    (item,) = e.steward_queue()
    e.resolve(item["item_id"], value="Easton", decided_by=Person("p1"), question="Which?")
    e.db.con.close()

    new = old | {"match_rules": [{"name": "exact-key", "kind": "normalised", "fields": ["reg"]}]}
    later = Engine(EntityType.from_dict(new), DuckDBBackend(db), definition_changed="rebuild")
    with pytest.raises(DefinitionChanged, match="adding records is refused until"):
        later.add_record(rec("r3", "K3", "Northam", None))
    later.reload()
    later.add_record(rec("r3", "K3", "Northam", None))  # rebuilt: it is the store's definition
    later.db.con.close()
    reopened = Engine(EntityType.from_dict(new), DuckDBBackend(db))
    assert reopened.stats()["records"] == 3
    city = [
        r for r in reopened.view("current", reopened.entity_of("r1")) if r["attribute"] == "city"
    ]
    assert city[0]["value"] == "Easton" and city[0]["status"] == "decided"  # the decision kept


def test_reload_cannot_add_a_field_the_store_never_read(tmp_path):
    db = tmp_path / "s.duckdb"
    e = Engine(
        EntityType.from_dict(definition(attributes={"city": {"survivorship": []}})),
        DuckDBBackend(db),
    )
    e.add_record(rec("r1", "K1", "Easton", "0100 1"))
    e.db.con.close()
    later = Engine(
        EntityType.from_dict(definition()), DuckDBBackend(db), definition_changed="rebuild"
    )
    with pytest.raises(DefinitionChanged, match="the stored records have no phone"):
        later.reload()


def test_a_batch_load_rebuilds_the_store_with_the_new_definition(tmp_path):
    db = tmp_path / "s.duckdb"
    f = tmp_path / "r.csv"
    f.write_text(
        "record_id,source,reg,city,phone,updated_at\nr1,a,K1,Easton,0100 1,2026-01-01\n",
        encoding="utf-8",
    )
    old, new = tmp_path / "old.toml", tmp_path / "new.toml"
    old.write_text(toml(definition(("city",))), encoding="utf-8")
    new.write_text(toml(definition(("city", "phone"))), encoding="utf-8")
    assert main(["run", str(old), str(f), "--db", str(db)]) == 0
    assert main(["run", str(new), str(f), "--db", str(db)]) == 0  # run replaces every record
    e = Engine(EntityType.from_toml(new), DuckDBBackend(db))
    assert {r["attribute"] for r in e.view("current")} == {"city", "phone"}


def test_reload_command_rebuilds_with_a_changed_definition(tmp_path):
    db = tmp_path / "s.duckdb"
    old, new = tmp_path / "old.toml", tmp_path / "new.toml"
    old.write_text(toml(definition()), encoding="utf-8")
    d = definition()
    d["match_rules"] = [{"name": "exact-key", "kind": "normalised", "fields": ["reg"]}]
    new.write_text(toml(d), encoding="utf-8")
    e = Engine(EntityType.from_toml(old), DuckDBBackend(db))
    e.add_records([rec("r1", "K-1", "Easton", "1"), rec("r2", "k 1", "Easton", "1")])
    assert e.entity_of("r1") != e.entity_of("r2")
    e.db.con.close()
    with pytest.raises(
        DefinitionChanged,
        match=re.escape(f"concilium reload {new.as_posix()} --db {db.as_posix()}"),
    ):
        Engine(EntityType.from_toml(new), DuckDBBackend(db))
    assert main(["reload", str(new), "--db", str(db)]) == 0
    e = Engine(EntityType.from_toml(new), DuckDBBackend(db))
    assert e.entity_of("r1") == e.entity_of("r2")  # matched under the new rule


def test_ingest_refuses_a_changed_definition(tmp_path):
    db = tmp_path / "s.duckdb"
    old, new = tmp_path / "old.toml", tmp_path / "new.toml"
    old.write_text(toml(definition()), encoding="utf-8")
    new.write_text(toml(definition(("city",))), encoding="utf-8")
    Engine(EntityType.from_toml(old), DuckDBBackend(db)).db.con.close()
    line = json.dumps(rec("r1", "K1", "Easton", "0100 1"))
    p = subprocess.run(
        [sys.executable, "-m", "concilium.cli", "ingest", "--entity", str(new), "--db", str(db),
         "--jsonl", "-"],
        input=line + "\n", capture_output=True, text=True,
    )  # fmt: skip
    assert p.returncode == 2
    assert "not the one this database was built with" in p.stderr
    assert "attributes: removed phone" in p.stderr


def test_a_store_built_before_the_fingerprint_is_kept_when_its_layout_matches(tmp_path):
    db = tmp_path / "s.duckdb"
    et = EntityType.from_dict(definition())
    e = Engine(et, DuckDBBackend(db))
    e.add_record(rec("r1", "K1", "Easton", "0100 1"))
    e.db.con.execute(f"DROP TABLE {e.t.definition}")  # as a store from before
    e.db.con.close()
    again = Engine(et, DuckDBBackend(db))
    assert again.db.has_table(again.t.definition)
    again.db.con.close()
    with pytest.raises(DefinitionChanged):
        Engine(EntityType.from_dict(definition(("city",))), DuckDBBackend(db))


def test_the_record_layout_is_what_staging_makes():
    from concilium import sql

    e = Engine(EntityType.from_dict(definition()))
    assert e._stored_layout() == sql.record_columns(e.et)
