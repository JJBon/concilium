"""The backend layer: every SELECT the engine runs is portable to Spark SQL."""

import sqlglot
from conftest import ORG_RECORDS, read_records

from concilium import DuckDBBackend, Engine, Person
from concilium.backend import quote_literal, transpile


def test_quote_literal_escapes():
    assert quote_literal("it's") == "'it''s'"


def test_every_engine_select_transpiles_to_spark(org_type):
    log: list[str] = []
    e = Engine(org_type, DuckDBBackend(log=log))
    e.load_batch(ORG_RECORDS)
    for r in read_records()[:2]:
        r = dict(r, record_id=r["record_id"] + "x")
        e.add_record(r)
    c = e.open_conflicts()[0]
    e.resolve(
        c["conflict_id"],
        value=e.claims(c["conflict_id"])[0]["value"],
        decided_by=Person("s"),
        question="Which is right?",
    )
    e.steward_queue()
    assert len(log) > 50
    for statement in log:
        spark = transpile(statement, "spark")
        assert spark
        sqlglot.parse_one(spark, read="spark")  # parses back as Spark SQL


def test_reads_parquet(tmp_path, org_type):
    import duckdb

    pq = tmp_path / "records.parquet"
    duckdb.sql(f"COPY (SELECT * FROM read_csv('{ORG_RECORDS}', all_varchar=true)) TO '{pq}'")
    e = Engine(org_type)
    assert e.load_batch(pq)["entities"] == 5
