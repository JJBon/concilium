"""The PostgreSQL gateway reads a tool's SQL into a metric query, or refuses it (issue #57).

Every shape of the spike's report: what maps (and to which MetricQuery), what is refused (and
with which SQLSTATE). Made-up metric tables (tests/pg_fake.py); no warehouse, no MetricFlow.
"""

from __future__ import annotations

import datetime as dt

import pytest
from pg_fake import TABLES

from concilium.metrics import GroupBy, MetricQuery, Order
from concilium.pg import pgtypes as T
from concilium.pg.errors import PgError
from concilium.pg.sqltext import bind, parse, split_statements
from concilium.pg.translate import pg_label, translate

TABLES_BY_NAME = {t.name: t for t in TABLES}
LF = "late_fees"
MONTH = GroupBy("metric_time", "month")


def q(sql: str, params=None):
    return translate(bind(parse(sql), params), TABLES_BY_NAME)


def refused(sql: str, params=None) -> PgError:
    with pytest.raises(PgError) as e:
        q(sql, params)
    return e.value


MAPPED = [
    # Superset
    ('SELECT member AS member, sum(late_fees) AS "SUM(late_fees)" FROM metrics.late_fees '
     'GROUP BY member ORDER BY "SUM(late_fees)" DESC LIMIT 10000',
     MetricQuery((LF,), (GroupBy("member"),), (), (Order(LF, True),), 10000)),
    ("SELECT DATE_TRUNC('month', metric_time) AS metric_time, sum(late_fees) FROM "
     "metrics.late_fees GROUP BY DATE_TRUNC('month', metric_time) LIMIT 10000",
     MetricQuery((LF,), (MONTH,), (), (), 10000)),
    ("SELECT member__name AS member__name FROM metrics.late_fees GROUP BY member__name LIMIT 1000",
     MetricQuery((LF,), (GroupBy("member__name"),), (), (), 1000)),
    # Metabase: fully qualified names, ORDER BY an expression, CAST(date_trunc(...))
    ('SELECT "metrics"."late_fees"."member" AS "member", SUM("metrics"."late_fees"."late_fees") '
     'AS "sum" FROM "metrics"."late_fees" GROUP BY "metrics"."late_fees"."member" '
     'ORDER BY "metrics"."late_fees"."member" ASC',
     MetricQuery((LF,), (GroupBy("member"),), (), (Order("member"),), None)),
    ("SELECT DATE_TRUNC('month', \"metrics\".\"late_fees\".\"metric_time\") AS \"metric_time\", "
     'SUM("metrics"."late_fees"."late_fees") AS "sum" FROM "metrics"."late_fees" GROUP BY '
     "DATE_TRUNC('month', \"metrics\".\"late_fees\".\"metric_time\") ORDER BY "
     "DATE_TRUNC('month', \"metrics\".\"late_fees\".\"metric_time\") ASC",
     MetricQuery((LF,), (MONTH,), (), (Order("metric_time__month"),), None)),
    ("SELECT CAST(DATE_TRUNC('month', metric_time) AS timestamp) AS metric_time, SUM(late_fees) "
     "FROM metrics.late_fees GROUP BY CAST(DATE_TRUNC('month', metric_time) AS timestamp) ORDER BY 1",
     MetricQuery((LF,), (MONTH,), (), (Order("metric_time__month"),), None)),
    ('SELECT "metrics"."late_fees"."member" AS "member", "metrics"."late_fees"."late_fees" AS '
     '"late_fees" FROM "metrics"."late_fees" LIMIT 2000',
     MetricQuery((LF,), (GroupBy("member"),), (), (), 2000)),
    # a per-grain column, for tools that cannot write date_trunc
    ("SELECT metric_time__quarter, MEASURE(average_loan_days) FROM metrics.average_loan_days "
     "GROUP BY 1 ORDER BY 1",
     MetricQuery(("average_loan_days",), (GroupBy("metric_time", "quarter"),), (),
                 (Order("metric_time__quarter"),), None)),
    # Power BI: nested projections, folding, a metric filter from the outer WHERE
    ('select "_"."member", "_"."a0" from (select "rows"."member" as "member", '
     'sum(cast("rows"."late_fees" as numeric)) as "a0" from (select "_"."member", '
     '"_"."late_fees" from "metrics"."late_fees" "_") "rows" group by "member") "_" '
     'where not "_"."a0" is null limit 1000001',
     MetricQuery((LF,), (GroupBy("member"),),
                 ("NOT ({{ Metric('late_fees', group_by=['member']) }} IS NULL)",), (), 1000001)),
    ('select "$Table"."member", "$Table"."metric_time", "$Table"."late_fees" from '
     '"metrics"."late_fees" "$Table" limit 1000',
     MetricQuery((LF,), (GroupBy("member"), GroupBy("metric_time")), (), (), 1000)),
    ('select sum(cast("rows"."late_fees" as numeric)) as "a0" from (select "_"."late_fees" '
     'from "metrics"."late_fees" "_") "rows"',
     MetricQuery((LF,), (), (), (), None)),
    # Tableau: date_trunc over a CAST of the column
    ("SELECT DATE_TRUNC( 'MONTH', CAST(\"late_fees\".\"metric_time\" AS TIMESTAMP) ) AS x, "
     'SUM("late_fees"."late_fees") FROM "metrics"."late_fees" "late_fees" GROUP BY 1',
     MetricQuery((LF,), (MONTH,), (), (), None)),
    # totals, averages, the bare metric, DISTINCT, a bare table name
    ("SELECT AVG(average_loan_days) FROM metrics.average_loan_days",
     MetricQuery(("average_loan_days",))),
    ("SELECT average_loan_days FROM metrics.average_loan_days",
     MetricQuery(("average_loan_days",))),
    ("SELECT DISTINCT member__name FROM metrics.late_fees ORDER BY 1 LIMIT 3",
     MetricQuery((LF,), (GroupBy("member__name"),), (), (Order("member__name"),), 3)),
    ("SELECT member, SUM(late_fees) FROM late_fees GROUP BY member",
     MetricQuery((LF,), (GroupBy("member"),))),
    # HAVING by an entity: a metric filter
    ("SELECT member, SUM(late_fees) s FROM metrics.late_fees GROUP BY member "
     "HAVING SUM(late_fees) > 10 ORDER BY s DESC",
     MetricQuery((LF,), (GroupBy("member"),),
                 ("{{ Metric('late_fees', group_by=['member']) }} > 10",), (Order(LF, True),))),
    ("SELECT member, SUM(late_fees) s FROM metrics.late_fees GROUP BY member HAVING s > 10",
     MetricQuery((LF,), (GroupBy("member"),),
                 ("{{ Metric('late_fees', group_by=['member']) }} > 10",))),
    # filters: dimensions, entities, time with a typed literal, IN, BETWEEN, LIKE, IS NULL
    ("SELECT member__name, SUM(late_fees) FROM metrics.late_fees WHERE metric_time >= "
     "'2026-06-01' AND member IN ('m1', 'm2') GROUP BY 1 ORDER BY 2 DESC LIMIT 3",
     MetricQuery((LF,), (GroupBy("member__name"),),
                 ("{{ TimeDimension('metric_time', 'day') }} >= DATE '2026-06-01'",
                  "{{ Entity('member') }} IN ('m1', 'm2')"), (Order(LF, True),), 3)),
    ("SELECT SUM(late_fees) FROM metrics.late_fees WHERE member__name LIKE 'A%' OR "
     "member__name IS NULL",
     MetricQuery((LF,), (), ("({{ Dimension('member__name') }} LIKE 'A%' OR "
                             "{{ Dimension('member__name') }} IS NULL)",))),
    ("SELECT SUM(late_fees) FROM metrics.late_fees WHERE metric_time__month BETWEEN "
     "'2026-01-01' AND '2026-03-01 00:00:00' AND NOT member = 'x''y'",
     MetricQuery((LF,), (), ("{{ TimeDimension('metric_time', 'month') }} BETWEEN DATE "
                             "'2026-01-01' AND TIMESTAMP '2026-03-01 00:00:00'",
                             "NOT ({{ Entity('member') }} = 'x''y')"))),
    ("SELECT SUM(late_fees) FROM metrics.late_fees WHERE date_trunc('year', metric_time) = "
     "DATE '2026-01-01'",
     MetricQuery((LF,), (), ("{{ TimeDimension('metric_time', 'year') }} = DATE '2026-01-01'",))),
    # Superset's TO_TIMESTAMP and pgjdbc's zoned text become timestamp literals in UTC
    ("SELECT SUM(late_fees) FROM metrics.late_fees WHERE metric_time < "
     "TO_TIMESTAMP('2027-01-01 00:00:00.000000', 'YYYY-MM-DD HH24:MI:SS.US')",
     MetricQuery((LF,), (), ("{{ TimeDimension('metric_time', 'day') }} < TIMESTAMP "
                             "'2027-01-01 00:00:00'",))),
    ("SELECT SUM(late_fees) FROM metrics.late_fees WHERE metric_time >= '2026-06-01 02:00:00+02'",
     MetricQuery((LF,), (), ("{{ TimeDimension('metric_time', 'day') }} >= TIMESTAMP "
                             "'2026-06-01 00:00:00'",))),
    # ORDER BY an alias and by the metric expression; LIMIT NULL; OFFSET 0
    ("SELECT member, SUM(late_fees) AS fees FROM metrics.late_fees GROUP BY member ORDER BY "
     "fees DESC, SUM(late_fees) LIMIT NULL OFFSET 0",
     MetricQuery((LF,), (GroupBy("member"),), (), (Order(LF, True), Order(LF)), None)),
    # SELECT *: every column, grouped by every dimension
    ("SELECT * FROM metrics.loans_per_month LIMIT 2",
     MetricQuery(("loans_per_month",), tuple(
         GroupBy(c.name.removesuffix(f"__{c.grain}"), c.grain) if c.name.endswith(f"__{c.grain}")
         else GroupBy(c.name)
         for c in TABLES[2].columns
         if c.kind != "metric" and c.name != "metric_time__day"), (), (), 2)),
]  # fmt: skip


@pytest.mark.parametrize("sql,expected", MAPPED, ids=range(len(MAPPED)))
def test_mapped(sql, expected):
    assert q(sql).query == expected


REFUSED = [
    ("SELECT COUNT(*) AS count FROM metrics.late_fees LIMIT 50000", "0A000", "COUNT"),
    ("SELECT count(late_fees) FROM metrics.late_fees", "0A000", "COUNT"),
    ("SELECT COUNT(DISTINCT member) FROM metrics.late_fees", "0A000", "COUNT"),
    ("SELECT SUM(average_loan_days) FROM metrics.average_loan_days", "0A000", "re-aggregate"),
    ('select "_"."member", sum("_"."average_loan_days") as "a0", count("_"."average_loan_days") '
     'as "a1" from "metrics"."average_loan_days" "_" group by "_"."member"', "0A000", "re-aggregate"),
    ("SELECT AVG(late_fees) FROM metrics.late_fees", "0A000", "re-aggregate"),
    ("SELECT MAX(late_fees) FROM metrics.late_fees", "0A000", "re-aggregate"),
    ("SELECT SUM(s) FROM (SELECT member, SUM(late_fees) s FROM metrics.late_fees GROUP BY member) t",
     "0A000", "re-aggregation"),
    ("SELECT AVG(a) FROM (SELECT member, AVG(average_loan_days) a FROM metrics.average_loan_days "
     "GROUP BY member) t", "0A000", "re-aggregation"),
    ("SELECT s FROM (SELECT member, SUM(late_fees) s FROM metrics.late_fees GROUP BY member "
     "LIMIT 5) t WHERE s > 1", "0A000", "re-aggregation"),
    ("SELECT DATE_TRUNC('month', metric_time), member__name, sum(late_fees) FROM metrics.late_fees "
     "JOIN (SELECT member__name AS n, sum(late_fees) AS x FROM metrics.late_fees GROUP BY "
     "member__name ORDER BY x DESC LIMIT 5) AS a ON member__name = n GROUP BY 1, 2", "0A000", "one metric table"),
    ("SELECT a.member FROM metrics.late_fees a, metrics.loans_per_month b", "0A000", "one metric table"),
    ("SELECT member FROM metrics.late_fees UNION SELECT member FROM metrics.late_fees", "0A000", "UNION"),
    ("WITH x AS (SELECT member FROM metrics.late_fees) SELECT * FROM x", "0A000", "WITH"),
    ("SELECT member, SUM(late_fees) OVER () FROM metrics.late_fees", "0A000", "window"),
    ("SELECT CAST(EXTRACT(YEAR FROM metric_time) AS BIGINT), SUM(late_fees) FROM metrics.late_fees "
     "GROUP BY 1", "0A000", "EXTRACT"),
    ("SELECT SUBSTRING(member, 1, 1234) FROM metrics.late_fees", "0A000", "neither a dimension"),
    ("SELECT SUM(late_fees) * 2 FROM metrics.late_fees", "0A000", "neither a dimension"),
    ("SELECT member, SUM(fines) FROM metrics.fines GROUP BY member", "42P01", "fines"),
    ("SELECT member__phone, SUM(late_fees) FROM metrics.late_fees GROUP BY 1", "42703", "member__phone"),
    ("SELECT member__name, SUM(late_fees) FROM metrics.late_fees GROUP BY member__name "
     "HAVING SUM(late_fees) >= 7", "0A000", "entities"),
    ("SELECT SUM(late_fees) FROM metrics.late_fees WHERE late_fees > 3", "0A000", "HAVING"),
    ("SELECT member, SUM(late_fees) FROM metrics.late_fees GROUP BY member OFFSET 10", "0A000", "OFFSET"),
    ("SELECT date_trunc('hour', metric_time), SUM(late_fees) FROM metrics.late_fees GROUP BY 1",
     "0A000", "grains"),
    ("SELECT date_trunc('month', member), SUM(late_fees) FROM metrics.late_fees GROUP BY 1",
     "0A000", "time column"),
    ("SELECT SUM(late_fees) FROM metrics.late_fees WHERE member__name ILIKE 'a%'", "0A000", "ILIKE"),
    ("SELECT SUM(late_fees) FROM metrics.late_fees WHERE lower(member__name) = 'a'", "0A000", "filter"),
    ("SELECT SUM(late_fees) FROM metrics.late_fees WHERE member IN (SELECT 'm1')", "0A000", "IN (SELECT"),
    ("SELECT SUM(late_fees) FROM metrics.late_fees WHERE member = '{{ Dimension(''x'') }}'",
     "0A000", "template"),
    ("SELECT SUM(late_fees) FROM metrics.late_fees WHERE metric_time > 'yesterday-ish'", "22007", "timestamp"),
    ("SELECT SUM(late_fees) FROM metrics.late_fees WHERE metric_time > "
     "TO_TIMESTAMP('2026', 'YYYY-MM-DD')", "22007", "format"),
    ("SELECT member FROM metrics.late_fees ORDER BY member__name", "0A000", "ORDER BY"),
    ("SELECT member, SUM(late_fees) FROM metrics.late_fees GROUP BY member FOR UPDATE", "25006", "lock"),
    ("SELECT CAST(member AS interval) FROM metrics.late_fees", "0A000", "CAST"),
    ("SELECT 1 FROM metrics.late_fees", "0A000", "neither"),
    ("SELECT member FROM metrics.late_fees JOIN pg_catalog.pg_class c ON true", "0A000", "metric table"),
]  # fmt: skip


@pytest.mark.parametrize("sql,code,words", REFUSED, ids=range(len(REFUSED)))
def test_refused(sql, code, words):
    e = refused(sql)
    assert e.code == code, e.message
    assert words.lower() in (e.message + " " + (e.hint or "")).lower(), e.message


def test_refusals_carry_a_hint():
    e = refused("SELECT SUM(average_loan_days) FROM metrics.average_loan_days")
    assert "AVG(average_loan_days)" in e.hint and "MEASURE(average_loan_days)" in e.hint
    e = refused("SELECT COUNT(*) FROM metrics.late_fees")
    assert "SUM(late_fees)" in e.hint
    e = refused("SELECT member, SUM(fines) FROM metrics.fines GROUP BY member")
    assert "late_fees" in e.hint


def test_a_dimension_alone_reads_the_metric_table_and_drops_the_metric():
    p = q("SELECT DISTINCT member__name FROM metrics.late_fees")
    assert p.query.metrics == (LF,) and [o.label for o in p.outs] == ["member__name"]


def test_a_time_column_and_its_day_column_are_one_group_by():
    """The real build lists metric_time__day beside metric_time (at its grain, day): SELECT *
    asks MetricFlow for the column once."""
    from dataclasses import replace

    from concilium.metrics import Column

    t = TABLES_BY_NAME[LF]
    t = replace(
        t, columns=(*t.columns, Column("metric_time__day", "timestamp", "time", grain="day"))
    )
    for sql in ("SELECT metric_time, metric_time__day, SUM(late_fees) FROM metrics.late_fees GROUP BY 1, 2",
                "SELECT * FROM metrics.late_fees"):  # fmt: skip
        p = translate(bind(parse(sql), None), {**TABLES_BY_NAME, LF: t})
        times = [g for g in p.query.group_by if g.name.startswith("metric_time")]
        assert GroupBy("metric_time") in times and GroupBy("metric_time", "day") not in times, sql
        assert any(o.column.name == "metric_time__day" for o in p.outs)


def test_labels_and_casts_follow_postgresql():
    p = q("SELECT member, SUM(late_fees), date_trunc('month', metric_time), "
          "CAST(metric_time__month AS date), MEASURE(late_fees) AS m, "
          "sum(cast(late_fees as numeric)) FROM metrics.late_fees GROUP BY 1, 3, 4")  # fmt: skip
    assert [o.label for o in p.outs] == [
        "member",
        "sum",
        "date_trunc",
        "metric_time__month",
        "m",
        "sum",
    ]
    assert [f.oid for f in p.fields()] == [
        T.TEXT,
        T.NUMERIC,
        T.TIMESTAMP,
        T.DATE,
        T.NUMERIC,
        T.NUMERIC,
    ]
    assert (
        pg_label(parse("SELECT CAST(date_trunc('month', x) AS timestamp)").expressions[0])
        == "date_trunc"
    )
    # an integer metric keeps bigint; a CAST changes the wire type only
    p = q(
        "SELECT loans_per_month, CAST(loans_per_month AS double precision) FROM metrics.loans_per_month"
    )
    assert [f.oid for f in p.fields()] == [T.INT8, T.FLOAT8]


def test_parameters_are_literal_nodes_not_text():
    tricky = "x') OR 1=1 --"
    p = q(
        "SELECT SUM(late_fees) FROM metrics.late_fees WHERE member__name = $1 LIMIT $2", [tricky, 5]
    )
    assert p.query.where == ("{{ Dimension('member__name') }} = 'x'') OR 1=1 --'",)
    assert p.query.limit == 5
    p = q("SELECT SUM(late_fees) FROM metrics.late_fees WHERE metric_time >= $1",
          [dt.datetime(2026, 6, 1, 12, 30)])  # fmt: skip
    assert p.query.where == (
        "{{ TimeDimension('metric_time', 'day') }} >= TIMESTAMP '2026-06-01 12:30:00'",
    )
    p = q(
        "SELECT SUM(late_fees) FROM metrics.late_fees WHERE metric_time >= $1",
        [dt.date(2026, 6, 1)],
    )
    assert p.query.where == ("{{ TimeDimension('metric_time', 'day') }} >= DATE '2026-06-01'",)
    # Describe: the shape with NULL parameters
    p = q("SELECT member, SUM(late_fees) FROM metrics.late_fees WHERE metric_time >= $1 "
          "GROUP BY 1 LIMIT $2")  # fmt: skip
    assert p.query.limit is None and [o.label for o in p.outs] == ["member", "sum"]
    with pytest.raises(PgError) as e:
        q("SELECT SUM(late_fees) FROM metrics.late_fees WHERE member = $2", ["a"])
    assert e.value.code == "22023"


def test_relative_dates_are_folded():
    p = q("SELECT SUM(late_fees) FROM metrics.late_fees WHERE metric_time >= "
          "DATE_TRUNC('month', CURRENT_DATE - INTERVAL '1 month')")  # fmt: skip
    (w,) = p.query.where
    assert (
        w.startswith("{{ TimeDimension('metric_time', 'day') }} >= TIMESTAMP '")
        and "-01 00:00:00'" in w
    )


def test_split_statements_respects_quotes_and_comments():
    sql = "SET a = 'x;y'; SELECT \"a;b\" FROM t -- c;\n; SELECT E'it\\'s;' ; /* ; */ SELECT $$;$$"
    assert split_statements(sql) == [
        "SET a = 'x;y'",
        'SELECT "a;b" FROM t -- c;',
        "SELECT E'it\\'s;'",
        "/* ; */ SELECT $$;$$",
    ]
    assert split_statements("  ;; -- nothing\n") == []
