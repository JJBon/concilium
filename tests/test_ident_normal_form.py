"""The identifier normal form (normaliser step ``id``, the model's ``normalise = "id"``) is one
rule in three places (issue #16): the Python normaliser the engine applies to keys, the engine's
SQL (``sql.ident_sql``: the model's store and the cross-file profile), and the dbt macro the
generated project keys its vault with. One table of cases (tests/fixtures/ident-cases.csv) checks
that the three agree, and that each gives the normal form the table states. Made-up values.
"""

import csv
import os
import shutil
import subprocess
import sys
from pathlib import Path

import duckdb
import pytest

from concilium.backend import DuckDBBackend
from concilium.config import EntityType
from concilium.engine import Engine
from concilium.model_dbt import ident_macro
from concilium.normalise import build
from concilium.sql import ident_sql

CASES_FILE = Path(__file__).parent / "fixtures" / "ident-cases.csv"
with open(CASES_FILE, newline="", encoding="utf-8") as _f:
    CASES = list(csv.DictReader(_f))
DBT = str(Path(sys.executable).with_name("dbt"))


def _none(v):
    return v or None


def test_the_table_states_the_python_normal_form():
    run = build(("id",))
    for c in CASES:
        assert _none(run(c["value"])) == _none(c["id"]), c["case"]


def test_the_engines_sql_gives_the_same_normal_form():
    con = duckdb.connect()
    got = con.execute(
        f"SELECT v, {ident_sql('v')} FROM (SELECT unnest(?) AS v)", [[c["value"] for c in CASES]]
    ).fetchall()
    for c, (_, g) in zip(CASES, got, strict=True):
        assert _none(g) == _none(c["id"]), c["case"]


def test_the_sql_keeps_null_and_empty_as_null():
    con = duckdb.connect()
    assert con.execute(f"SELECT {ident_sql('NULL')}").fetchone()[0] is None
    assert con.execute(f"SELECT {ident_sql(repr('-.-'))}").fetchone()[0] is None


def test_the_engine_keys_records_in_the_same_normal_form():
    et = EntityType.from_dict(
        {
            "entity": {"name": "code"},
            "fields": {"record_id": "record_id", "source": "source", "observed_at": "seen"},
            "key": {"fields": ["code"]},
            "normalisers": {"id": ["id"]},
            "normalise": {"fields": {"code": "id"}},
            "sources": {"precedence": ["t"]},
            "match_rules": [{"name": "code", "kind": "normalised", "fields": ["code"]}],
            "attributes": {"code": {"survivorship": ["most_recent"]}},
        }
    )
    db = DuckDBBackend(None)
    e = Engine(et, db)
    rows = [[f"r{i}", "t", None, c["value"]] for i, c in enumerate(CASES)]
    db.con.execute(
        "CREATE TABLE src (record_id VARCHAR, source VARCHAR, seen VARCHAR, code VARCHAR)"
    )
    db.insert_rows("src", ["record_id", "source", "seen", "code"], rows)
    e.load_batch("src")
    got = dict(db.con.execute("SELECT record_id, key_norm FROM code__records").fetchall())
    for i, c in enumerate(CASES):
        assert _none(got[f"r{i}"]) == _none(c["id"]), c["case"]


@pytest.mark.dbt
def test_the_dbt_macro_gives_the_same_normal_form(tmp_path):
    """The macro the generated project uses, run by dbt on the table as a seed."""
    p = tmp_path / "p"
    (p / "seeds").mkdir(parents=True)
    (p / "macros").mkdir()
    (p / "models").mkdir()
    shutil.copy(CASES_FILE, p / "seeds" / "cases.csv")
    (p / "dbt_project.yml").write_text(
        'name: "ident_cases"\nversion: "1.0.0"\nprofile: "ident_cases"\n'
        "seeds:\n  ident_cases:\n    +column_types: {case: varchar, value: varchar, id: varchar}\n"
        "    +quote_columns: true\n"
    )
    (p / "profiles.yml").write_text(
        "ident_cases:\n  target: dev\n  outputs:\n    dev:\n      type: duckdb\n"
        f"      path: {p / 'w.duckdb'}\n      threads: 1\n"
    )
    (p / "macros" / "ident.sql").write_text(ident_macro())
    (p / "models" / "got.sql").write_text(
        "SELECT \"case\", {{ concilium_ident('\"value\"') }} AS got FROM {{ ref('cases') }}\n"
    )
    env = {**os.environ, "DBT_PROFILES_DIR": str(p), "DBT_SEND_ANONYMOUS_USAGE_STATS": "false"}
    done = subprocess.run(
        [DBT, "build"], cwd=p, env=env, capture_output=True, text=True, timeout=600
    )
    assert done.returncode == 0, done.stdout[-3000:]
    con = duckdb.connect(str(p / "w.duckdb"), read_only=True)
    got = dict(con.execute('SELECT "case", got FROM got').fetchall())
    for c in CASES:
        assert _none(got[c["case"]]) == _none(c["id"]), c["case"]
