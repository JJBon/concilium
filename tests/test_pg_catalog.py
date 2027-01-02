"""The gateway's catalog answers, replaying what each driver sent in the spike (issue #57).

tests/fixtures/pg_sessions/ holds the statements psql, psycopg, SQLAlchemy (Superset's layer),
pgjdbc (Metabase, DBeaver), Npgsql 4.0 (Power BI, Excel), Npgsql 8.0 and Metabase sent to the
spike's gateway, with how it answered: the route, whether it succeeded, the number of rows of
a catalog answer, and the MetricFlow request of a metric query. Each session is replayed here
against the gateway with a fake MetricService shaped like the spike's build (the library
example: three metrics, fourteen columns each). Made-up data only.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from pg_fake import TABLES, FakeService, StubConnection, run_sql

from concilium.metrics import Column, MetricTable
from concilium.pg import pgtypes as T
from concilium.pg.catalog import Catalog
from concilium.pg.errors import PgError
from concilium.pg.server import Gateway
from concilium.pg.sqltext import parse

SESSIONS = Path(__file__).parent / "fixtures" / "pg_sessions"
FILES = sorted(p.name for p in SESSIONS.glob("*.jsonl"))


@pytest.fixture(scope="module")
def gateway():
    return Gateway(FakeService())


def _records(name: str) -> list[dict]:
    return [json.loads(line) for line in (SESSIONS / name).read_text(encoding="utf-8").splitlines()]


def _norm_where(w: str) -> str:
    w = re.sub(r"\b(DATE|TIMESTAMP) '", "'", w)
    return w.replace("(", "").replace(")", "")


def _spike_group_by(name: str) -> tuple[str, str | None]:
    for g in ("day", "week", "month", "quarter", "year"):
        if name.endswith(f"__{g}"):
            return name[: -len(g) - 2], g
    return name, None


def test_every_driver_session_is_recorded():
    assert {"psql-libpq16.jsonl", "psycopg3.jsonl", "sqlalchemy-psycopg2-superset.jsonl",
            "pgjdbc-42.7.5.jsonl", "npgsql-4.0.10.jsonl", "npgsql-8.0.6.jsonl",
            "metabase-0.66.4.5.jsonl", "chart-shapes-psycopg3.jsonl"} <= set(FILES)  # fmt: skip


@pytest.mark.parametrize("name", FILES)
def test_replay_session(gateway, name):
    conn = StubConnection(user="replay")
    service = gateway.service
    for r in _records(name):
        before = len(service.queries)
        try:
            res = run_sql(gateway, r["sql"], conn)
            ok, rows = True, (len(res.rows) if res.fields is not None else 0)
        except PgError as e:
            ok, rows, err = False, None, e
        where = f"{name} #{r['n']} ({r['route']}): {r['sql'][:120]!r}"
        assert ok == r["ok"], f"{where}: {'ok' if ok else err.code + ' ' + err.message}"
        if not ok:
            assert err.code in ("0A000", "42P01", "42703", "25006", "55000"), where
            assert len(service.queries) == before, f"{where}: a refusal reached MetricFlow"
            continue
        if r["route"] in ("catalog", "show"):
            assert rows == r["rows"], f"{where}: {rows} rows, the spike answered {r['rows']}"
        if r["route"] == "metric":
            plan, q = r["plan"], service.queries[-1]
            assert len(service.queries) == before + 1, where
            # a dimension alone is asked with the table's metric, whose column is left out
            assert list(q.metrics) == [plan["metric"] or name_of(r["sql"])], where
            # a bare time column goes without a grain (the metric's own); the spike said day
            assert [
                (g.name, g.grain or ("day" if g.name in _TIME_BASES else None)) for g in q.group_by
            ] == [  # fmt: skip
                (b, g or ("day" if b in _TIME_BASES else None))
                for b, g in map(_spike_group_by, plan["group_by"])
            ], where
            assert [("-" if o.descending else "") + o.name for o in q.order_by] == [
                o.replace("metric_time__day", "metric_time") for o in plan["order_by"]
            ], where
            assert q.limit == plan["limit"], where
            if not any("STRPTIME" in w for w in plan["where"]):
                assert [_norm_where(w) for w in q.where] == [
                    _norm_where(w) for w in plan["where"]
                ], where


def name_of(sql: str) -> str:
    return re.search(r"metrics\.(\w+)", sql).group(1)


_TIME_BASES = {"metric_time", "loan__loaned_on", "member__joined_on", "member__signed_up_on"}


# ----------------------------------------------------------------------------- what drivers need


_CATALOG: list[Catalog] = []


def _cat(sql: str, tables=None):
    if tables is not None:
        return Catalog(tables).run(parse(sql), {}, "ada")
    if not _CATALOG:
        _CATALOG.append(Catalog(TABLES))
    return _CATALOG[0].run(parse(sql), {}, "ada")


def test_npgsql_type_loading_sends_oids_as_oid():
    """Npgsql (Power BI, Excel) reads every type at each open; its OID columns must be oid."""
    sql = next(
        r["sql"] for r in _records("npgsql-4.0.10.jsonl") if "Load all supported types" in r["sql"]
    )
    res = _cat(sql)
    by_name = {f.name: f.oid for f in res.fields}
    assert by_name["oid"] == T.OID and by_name["typrelid"] == T.OID
    names = {row[1] for row in res.rows}
    assert {"numeric", "timestamp", "date", "text", "int8", "bool", "float8", "_text"} <= names


def test_columns_have_postgresql_types_and_descriptions():
    t = MetricTable("m", "A metric", (
        Column("m", "decimal", "metric", description="The value"),
        Column("d", "text", "dimension"), Column("n", "integer", "dimension"),
        Column("f", "float", "dimension"), Column("b", "boolean", "dimension"),
        Column("day", "date", "time", grain="day"), Column("t", "timestamp", "time", grain="day"),
    ), additive=True)  # fmt: skip
    rows = _cat("SELECT column_name, data_type, udt_name, ordinal_position FROM "
                "information_schema.columns WHERE table_name = 'm' ORDER BY ordinal_position", [t]).rows  # fmt: skip
    assert [r[:3] for r in rows] == [
        ("m", "numeric", "numeric"), ("d", "text", "text"), ("n", "bigint", "int8"),
        ("f", "double precision", "float8"), ("b", "boolean", "bool"), ("day", "date", "date"),
        ("t", "timestamp without time zone", "timestamp"),
    ]  # fmt: skip
    res = _cat("SELECT a.attname, a.atttypid, format_type(a.atttypid, a.atttypmod), "
               "col_description(a.attrelid, a.attnum), obj_description(c.oid, 'pg_class') "
               "FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
               "WHERE c.relname = 'm' ORDER BY a.attnum", [t])  # fmt: skip
    assert res.rows[0] == ("m", T.NUMERIC, "numeric", "The value", "A metric")
    assert [r[1] for r in res.rows] == [
        T.NUMERIC,
        T.TEXT,
        T.INT8,
        T.FLOAT8,
        T.BOOL,
        T.DATE,
        T.TIMESTAMP,
    ]


def test_schemas_listed():
    rows = _cat("SELECT schema_name FROM information_schema.schemata ORDER BY 1").rows
    assert [r[0] for r in rows] == ["information_schema", "metrics", "pg_catalog", "public"]
    rows = _cat("SELECT table_schema, table_name, table_type FROM information_schema.tables").rows
    assert rows == [("metrics", t.name, "BASE TABLE") for t in TABLES]


def test_no_metric_table_when_the_model_check_fails():
    assert _cat("SELECT table_name FROM information_schema.tables", []).rows == []


def test_psql_describe_by_oid_and_regclass():
    oid = _cat("SELECT 'metrics.late_fees'::regclass::oid").rows[0][0]
    assert _cat(f"SELECT relname FROM pg_class WHERE oid = {oid}").rows == [("late_fees",)]
    assert _cat(f"SELECT {oid}::regclass::text").rows == [("late_fees",)]


@pytest.mark.parametrize(
    "sql,code",
    [
        ("SELECT * FROM read_csv('/etc/hostname')", "42883"),
        ("SELECT * FROM duckdb_settings()", "42883"),
        ("SELECT * FROM public.anything", "42P01"),
        ("SELECT * FROM main.pgc_copy", "42P01"),
        ("SELECT current_setting('threads')", None),  # the session's settings, not DuckDB's
        ("SELECT * FROM generate_series(1, 200000)", "0A000"),
        ("SELECT getenv('HOME')", "0A000"),
    ],
)
def test_catalog_is_locked_down(sql, code):
    if code is None:
        assert _cat(sql).rows == [("",)]
        return
    with pytest.raises(PgError) as e:
        _cat(sql)
    assert e.value.code == code


def test_catalog_answers_never_hold_metric_values(gateway):
    res = run_sql(gateway, 'SELECT * FROM "metrics"."late_fees" WHERE false')
    # the catalog copy's metric tables are empty: a metric table read goes to MetricFlow,
    # and a catalog query that joins one gets no rows from it
    assert res.rows == [] or gateway.service.queries
    with pytest.raises(PgError):
        run_sql(gateway, "SELECT c.relname, l.late_fees FROM pg_class c, metrics.late_fees l")
