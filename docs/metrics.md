# Reading metrics: `concilium metrics` and `concilium.metrics`

A built project's metrics (`concilium build`, [modelling.md](modelling.md), "The semantic layer:
MetricFlow") can be read without writing SQL: each metric is a **table** of the columns it can
be grouped by, and a **metric query** names metrics, columns, filters, an order and a limit.
`concilium.metrics.MetricService` answers it. The agents' MCP tools `list_metrics` and
`metric` ([mcp.md](mcp.md)) and the PostgreSQL gateway for BI tools (issue #57) both read
through it, so a spreadsheet, a dashboard and an agent get the same numbers under the same
rules. It needs the dbt extra (`pip install 'concilium[dbt]'`).

**MetricFlow writes every statement that runs on the warehouse.** A query is handed to
MetricFlow (`MetricFlowQueryRequest`), MetricFlow compiles it with its renderer for the
warehouse's engine (DuckDB now), and its SQL runs on the warehouse opened read-only. Nothing
here writes metric SQL. What MetricFlow cannot say, or what the model does not declare, is
refused with the reason and no rows.

## From the command line

```
concilium metrics list dbt
concilium metrics query dbt --metric late_fees --by member__name --grain month --order=-late_fees --limit 5
concilium metrics query dbt --metric loans_per_month --by metric_time --where "{{ TimeDimension('metric_time', 'day') }} >= '2026-06-01'" --sql
```

`list` prints each metric with its columns, their types and whether it adds up. `query` prints
the rows as a table and the build that answered (`--sql`: MetricFlow's SQL too). `--metric`,
`--by`, `--where` and `--order` repeat; `--grain` groups by `metric_time` at that grain (or sets
the grain of `--by metric_time`); `--order=-name` is descending. A refusal prints `refused:` and
the reason, with exit code 1. `--model` names the model file to check the project against (by
default the one beside the project, below).

## From Python

```python
from pathlib import Path
from concilium.metrics import GroupBy, MetricQuery, MetricRefused, MetricService, Order

svc = MetricService.open(Path("dbt"))  # the model beside the project is checked
for t in svc.tables():
    print(t.name, t.additive, [c.name for c in t.columns])
r = svc.query(
    MetricQuery(
        ("late_fees",),
        (GroupBy("member__name"), GroupBy("metric_time", "month")),
        order_by=(Order("late_fees", descending=True),),
        limit=5,
    )
)
print([c.name for c in r.columns], r.rows, r.build)
```

## The tables

One table per metric the model declares, named after it. Its first column is the metric's
value; then what it can be grouped by, as MetricFlow lists it for that metric:

| Kind | Columns (library) | |
|---|---|---|
| `entity` | `member`, `item` | the stable entity id of each role of the fact |
| `dimension` | `member__name`, `item__item_code`, `loan__loan_id` | a mart's columns, by MetricFlow's names |
| `time` | `loan__loaned_on`, `member__joined_on` | a time dimension at its own grain |
| `time` | `metric_time`, `metric_time__day` ... `metric_time__year` | the metric's time: at its default grain (the metric's `grain`, else the day), and at each grain |

Each column has a type (`text`, `integer`, `decimal`, `float`, `date`, `timestamp`, `boolean`),
found by binding MetricFlow's SQL for the metric grouped by every column (nothing is read:
`metric_time` is a `timestamp`, a `date` on DuckDB 1.1, as DuckDB types `date_trunc`), a
description, and its element's IRI (`meta.concilium`). `additive` says whether the metric's
values add up: a sum or a count does; an average, a distinct count, a median, a minimum or a
maximum does not, and a tool must never add its rows up (it asks for the grouping it needs).

**No personal attribute is ever a column.** The marts leave them out; the tables are checked
against the model again, by IRI and by name, and a build that shows one is refused as a whole.

## A query

`MetricQuery(metrics, group_by, where, order_by, limit)`:

- `metrics`: one or more, with the same columns. `metric_time` alone must be at one grain for
  all of them.
- `group_by`: `GroupBy(name, grain=None)`. A time column takes a grain, as
  `GroupBy("metric_time", "month")` or by name, `metric_time__month` (and
  `member__joined_on__year`). The result's columns are the group-by columns in the order asked,
  then the metrics.
- `where`: filters in MetricFlow's syntax, each naming columns only through its references,
  `{{ Dimension('member__name') }}`, `{{ TimeDimension('metric_time', 'day') }}`,
  `{{ Entity('member') }}`, `{{ Metric('late_fees', group_by=['member']) }}`, and comparing them
  with values: `=`, `<>`, `<`, `>`, `IN`, `BETWEEN`, `LIKE`, `IS NULL`, `AND`, `OR`, `NOT`,
  casts, date arithmetic (`CURRENT_DATE - INTERVAL '7 days'`) and a few date and text functions
  (`date_trunc`, `to_timestamp`, `lower`). Anything else (a subquery, a table, a column named
  directly, another function, a second statement) is refused: a filter is text MetricFlow puts
  into its SQL, so it is held to that.
- `order_by`: `Order(name, descending=False)`, a metric or a group-by column of the result.
- `limit`: at most that many rows.

## Refusals

Each is a `MetricRefused` (`reason`, and a `hint` where one helps), and nothing runs:

| Asked | Refused with |
|---|---|
| a metric the model does not declare | `metric "late_fee" is not declared by the model (did you mean late_fees)` |
| a column no table has | `column "member__nmae" is not in the table of late_fees (did you mean member__name, ...)` |
| a personal attribute, by name | `member__phone is personal in the model: it is never a column of a metric` |
| a filter that is more than comparisons | `a filter compares the metric's columns with values: SUBQUERY is not allowed` |
| what MetricFlow cannot say | `MetricFlow refused the query: <MetricFlow's first line>` |
| anything, while `model check --dbt` fails | `model check --dbt fails on this build (N violations): <the first three>; no metric is answered until it passes` |
| anything, with no build or no model | `... is not built yet: run concilium build`, `no model to check the build against ...` |

## Which build answers

A result names its build, `MetricResult.build`: the first 12 characters of the sha256 of the
project's `concilium-generated.json` and the time dbt finished building it
(`target/run_results.json`), as `5719c19d7591 built 2027-01-02T04:07:44Z`; `svc.build` is the
one answering now.

**Opening** a project loads its semantic manifest (`target/semantic_manifest.json`), finds its
model and runs `model check --dbt` (a few seconds): while the check fails, `tables()` lists
nothing and every query is refused, with the check's first violations. The model is the one
given (`--model`), or the one beside the project: in its data directory
(`var('concilium_data')` in `dbt_project.yml`, relative to the project) under the file name the
generated files' header names. A seeded or moved project has none beside it; with no model,
everything is refused, as when the check fails.

**`reload()`** switches to a newer build: one whose warehouse, `target/semantic_manifest.json`,
`target/run_results.json` or `concilium-generated.json` changed on disk, or the model it is
checked against did (the check runs again). While `concilium build`
works (`DIR/.concilium-build` exists) the last good build's files are in place and keep
answering, and nothing switches until the build has swapped its own in (all or nothing,
modelling.md). The new build is loaded and checked beside the old one, then takes its place at
once; a query already running finishes on the old build, whose warehouse closes after it. The
MCP tools reload before each call. A query that finds the warehouse on disk is no longer its
build's switches and asks again.

## Concurrency and speed

Several threads may query at once (the gateway serves each connection in a thread). MetricFlow
compiles under a lock (about 2 ms; compiled SQL is kept per build), and each query runs on its
own DuckDB cursor of the build's warehouse, which is attached read-only to an in-memory database
of its own, with external access off (MetricFlow's SQL reads the warehouse and nothing else).
On the library, measured on 16 cores:

| | one query at a time | six threads at once |
|---|---|---|
| warehouse opened for the queries running (default) | 17 ms a query | 0.9 ms a query |
| warehouse held open (`keep_open=True`) | 1.6 ms a query | 0.9 ms a query |

Opening the file is most of a lone query's time. It is closed when no query runs, by default:
while it is open, no other program can open it for writing (`mf query` and `dbt` do), and on
Windows `concilium build` cannot replace it. A server that owns its warehouse can pass
`keep_open=True`. A query that runs longer than 60 seconds is stopped, and nothing is returned.
