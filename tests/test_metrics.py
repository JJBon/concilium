"""Reading metrics (issues #57 and #46): MetricService, the core the PostgreSQL gateway and the MCP
server's metric tools share, on the library example's build.

Each metric is a table (its entities, dimensions and metric_time at each grain, typed by
binding MetricFlow's SQL); a query gives the numbers ``mf query`` gives and the engine gives;
MetricFlow writes every statement that runs, on the warehouse opened read-only. An undeclared
metric or column, a personal attribute, a filter that is more than comparisons, a failing
``model check --dbt`` and a query MetricFlow refuses are each refused by name, and nothing runs.
A newer build is picked up by ``reload``; queries already running finish on the old one.

These tests run dbt and MetricFlow (concilium[dbt]), offline: datavault4dbt comes from pytest's
cache (tests/dbt_run.py). Made-up data only; the model is accepted in a temp folder.
"""

import json
import os
import shutil
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb
import pytest
from dbt_run import library_project, mf_rows
from metric_answers import METRICS, answers, engine_answers, number

from concilium import cli, metrics
from concilium.build import build
from concilium.metrics import GroupBy, MetricQuery, MetricRefused, MetricService, Order
from concilium.model import dump_model, load_model
from concilium.model_dbt import MARKER, text_sha256

pytestmark = pytest.mark.dbt
GRAINS = ("day", "week", "month", "quarter", "year")
# MetricFlow's date_trunc of a date, typed as DuckDB types it: a timestamp (a date on 1.1)
TIME = str(duckdb.sql("SELECT date_trunc('month', DATE '2026-01-31')").types[0]).lower()


def quiet(_line: str) -> None:
    pass


@pytest.fixture(scope="module")
def built(packages, tmp_path_factory):
    tmp = tmp_path_factory.mktemp("metrics")
    out = library_project(tmp, packages)
    model = tmp / "library" / "model.toml"
    build(model, db=tmp / "store.duckdb", dbt_dir=out, echo=quiet)
    return tmp, out, model


@pytest.fixture(scope="module")
def svc(built):
    s = MetricService.open(built[1])
    yield s
    s.close()


@pytest.fixture
def ran(monkeypatch):
    """Every statement run on the warehouse, in order (MetricFlow's SQL)."""
    done: list[str] = []
    real = metrics._Build.execute

    def execute(self, sql):
        done.append(sql)
        return real(self, sql)

    monkeypatch.setattr(metrics._Build, "execute", execute)
    return done


def _copy_built(built, tmp_path: Path) -> tuple[Path, Path, Path]:
    tmp, _, _ = built
    shutil.copytree(tmp, tmp_path / "w", symlinks=True)
    w = tmp_path / "w"
    return w / "library" / "model.toml", w / "store.duckdb", w / "dbt"


def _day(v) -> date:
    return v.date() if isinstance(v, datetime) else v


def _result(r, group: str | None) -> dict:
    """A result as metric_answers.answers reads mf's CSV: text keys (a day as mf prints it, at
    midnight), numbers to 6 places."""
    names = [c.name for c in r.columns]
    out = {}
    for row in r.rows:
        d = dict(zip(names, row, strict=True))
        k = d.get(group)
        if isinstance(k, date) and not isinstance(k, datetime):
            k = datetime(k.year, k.month, k.day)
        key = "total" if group is None else ("" if k is None else str(k))
        out[key] = tuple(number(None if d[m] is None else str(d[m])) for m in METRICS)
    return out


# ---------------------------------------------------------------------------- tables


def test_each_metric_is_a_table_of_its_dimensions(svc, built):
    tables = {t.name: t for t in svc.tables()}
    assert sorted(tables) == sorted(METRICS)
    base = "urn:concilium:model:library/"
    for name, t in tables.items():
        value, *cols = t.columns
        assert (value.name, value.kind, t.iri) == (name, "metric", f"{base}metric/{name}")
        assert value.iri == t.iri and t.description == value.description and t.description
        by = {c.name: c for c in cols}
        assert {"member", "item", "member__name", "item__item_code", "metric_time"} <= set(by)
        assert {f"metric_time__{g}" for g in GRAINS} <= set(by)
        assert [c.kind for c in cols if c.name in ("member", "item")] == ["entity", "entity"]
        assert by["member__name"].kind == "dimension" and by["member__name"].type == "text"
        assert by["member__name"].iri == f"{base}satellite/member_members/attribute/name"
        for g in GRAINS:
            c = by[f"metric_time__{g}"]
            assert (c.kind, c.grain, c.type) == ("time", g, TIME)
            assert c.iri == f"{base}link/loan/attribute/loaned_on"
        assert all(c.description for c in cols)
    # the grain metric_time has when none is asked: the metric's own (loans per month)
    assert {n: t.columns[[c.name for c in t.columns].index("metric_time")].grain
            for n, t in tables.items()} == {"loans_per_month": "month",
                                            "average_loan_days": "day", "late_fees": "day"}  # fmt: skip
    # a sum and a count add up; an average never does
    assert {n: t.additive for n, t in tables.items()} == {
        "loans_per_month": True, "late_fees": True, "average_loan_days": False
    }  # fmt: skip
    assert {n: t.columns[0].type for n, t in tables.items()} == {
        "loans_per_month": "integer", "late_fees": "decimal", "average_loan_days": "float"
    }  # fmt: skip
    assert svc.refusal is None
    marker = (built[1] / MARKER).read_text(encoding="utf-8")
    assert svc.build.startswith(text_sha256(marker)[:12] + " built 20")


def test_no_table_has_a_personal_column(svc, built):
    """The marts leave personal attributes out (S6); the tables are checked against the model
    again: no column is a personal attribute, by name or by IRI."""
    m = load_model(built[2])
    personal = {a for s in m.satellites for a in s.personal} | {
        k for h in m.hubs for k in h.personal
    }
    assert personal == {"phone", "email"}
    iris = {f"satellite/{s.name}/attribute/{a}" for s in m.satellites for a in s.personal}
    iris |= {f"hub/{h.name}/key/{k}" for h in m.hubs for k in h.personal}
    for t in svc.tables():
        for c in t.columns:
            assert c.name.split("__")[-1] not in personal and not any(
                c.iri.endswith(x) for x in iris
            ), c


# ---------------------------------------------------------------------------- the numbers


@pytest.mark.parametrize("group", [None, "metric_time__month", "member", "item", "member__name"])
def test_every_metric_gives_mf_querys_numbers_and_the_engines(svc, built, tmp_path, group):
    """Each library metric through MetricService equals mf query on the same build and the
    engine's own numbers (the export and the source file, without dbt or MetricFlow)."""
    tmp, out, _ = built
    q = MetricQuery(METRICS, (GroupBy(group),) if group else ())
    got = _result(svc.query(q), group)
    args = ["--metrics", ",".join(METRICS), *(["--group-by", group] if group else [])]
    assert got == answers(mf_rows(out, tmp_path / "mf.csv", *args), group)
    assert got == engine_answers(out, tmp / "library", group)


def test_a_result_names_its_columns_its_build_and_metricflows_sql(svc, ran):
    q = MetricQuery(
        ("late_fees",),
        (GroupBy("member__name"), GroupBy("metric_time", "month")),
        ("{{ TimeDimension('metric_time', 'day') }} >= '2026-06-01'",),
        (Order("late_fees", descending=True), Order("member__name"), Order("metric_time__month")),
        3,
    )
    r = svc.query(q)
    assert [(c.name, c.type, c.kind, c.grain) for c in r.columns] == [
        ("member__name", "text", "dimension", None),
        ("metric_time__month", TIME, "time", "month"),
        ("late_fees", "decimal", "metric", None),
    ]
    assert len(r.rows) == 3 and r.rows[0][2] >= r.rows[1][2] >= r.rows[2][2]
    assert all(_day(row[1]) >= date(2026, 6, 1) for row in r.rows)
    assert r.build == svc.build and ran == [r.sql]
    assert '"warehouse"."main"."fct_loan_v1"' in r.sql and "LIMIT 3" in r.sql
    # the same question by other names: metric_time__month, a string group-by, -name order
    again = svc.query(MetricQuery(("late_fees",), ("member__name", "metric_time__month"), q.where,
                                  ("-late_fees", "member__name", "metric_time__month"), 3))  # fmt: skip
    assert again.rows == r.rows
    # metric_time alone is at the metric's own grain; a time dimension at another grain
    by_default = svc.query(MetricQuery(("loans_per_month",), (GroupBy("metric_time"),)))
    assert [(c.name, c.grain) for c in by_default.columns][0] == ("metric_time", "month")
    joined = svc.query(MetricQuery(("late_fees",), (GroupBy("member__joined_on", "year"),)))
    assert joined.columns[0].name == "member__joined_on__year"
    same = svc.query(MetricQuery(("late_fees",), ("member__joined_on__year",)))
    assert sorted(map(str, joined.rows)) == sorted(map(str, same.rows))


# ---------------------------------------------------------------------------- refusals


@pytest.mark.parametrize(
    "q, says, hint",
    [
        (MetricQuery(("late_fee",)), 'metric "late_fee" is not declared by the model',
         "did you mean late_fees"),
        (MetricQuery(("fines",)), 'metric "fines" is not declared', "they are average_loan_days"),
        (MetricQuery(()), "name at least one metric", "late_fees"),
        (MetricQuery(("late_fees",), (GroupBy("member__nmae"),)),
         'column "member__nmae" is not in the table of late_fees', "did you mean member__name"),
        (MetricQuery(("late_fees",), (GroupBy("member__phone"),)),
         "member__phone is personal in the model: it is never a column", "vault"),
        (MetricQuery(("late_fees",), (GroupBy("member__email"),)),
         "member__email is personal in the model", ""),
        (MetricQuery(("late_fees",), (), ("{{ Dimension('member__phone') }} = '555'",)),
         "member__phone is personal in the model", ""),
        (MetricQuery(("late_fees",), (GroupBy("member", "month"),)),
         "member is not a time column", ""),
        (MetricQuery(("late_fees",), (GroupBy("metric_time__month", "day"),)),
         "metric_time__month is at month, and the grain asked is day", ""),
        (MetricQuery(("late_fees", "loans_per_month"), (GroupBy("metric_time"),)),
         "metric_time is at another grain for each metric: give the grain",
         "late_fees: metric_time__day and loans_per_month: metric_time__month"),
        (MetricQuery(("late_fees",), (GroupBy("late_fees"),)), "late_fees is a metric", ""),
        (MetricQuery(("late_fees",), (), (), (Order("member"),)),
         "ORDER BY member: order by a metric or a group-by column of the query", ""),
        (MetricQuery(("late_fees",), limit=-1), "LIMIT -1", ""),
        # a filter compares declared columns with values, and nothing else
        (MetricQuery(("late_fees",), (), ("{{ Dimension('member__name') }} IN (SELECT name "
                                          "FROM main.dim_member_v1)",)),
         "a filter compares the metric's columns with values: SUBQUERY is not allowed", ""),
        (MetricQuery(("late_fees",), (), ("phone = '555'",)), "the filter names phone directly",
         ""),
        (MetricQuery(("late_fees",), (), ("{{ Dimension('member__name') }} = 'a'; DROP TABLE x",)),
         "a filter is one condition", ""),
        (MetricQuery(("late_fees",), (), ("{{ Dimension('member__name') }} = read_text('/x')",)),
         "read_text is not allowed", ""),
        (MetricQuery(("late_fees",), (), ("{{ Dimension('member__name').date_part('x') }} = 1",)),
         ".date_part('x') is not allowed", ""),
        (MetricQuery(("late_fees",), (), ("{% if true %}1=1{% endif %}",)),
         "a filter holds references as {{ Dimension('name') }} only", ""),
        # MetricFlow's own refusal: a metric filter groups by entities only
        (MetricQuery(("late_fees",), (GroupBy("member__name"),),
                     ("{{ Metric('late_fees', group_by=['member__name']) }} > 1",)),
         "MetricFlow refused the query: The given input does not match any of the available "
         "group-by-items", ""),
    ],
)  # fmt: skip
def test_a_query_outside_the_model_is_refused_by_name_and_nothing_runs(svc, ran, q, says, hint):
    with pytest.raises(MetricRefused) as e:
        svc.query(q)
    assert says in e.value.reason, e.value.reason
    assert hint in e.value.hint, e.value.hint
    assert ran == []


def test_dates_and_text_in_a_filter(svc):
    """What a BI tool's filter becomes: comparisons, IN, BETWEEN, LIKE, IS NULL, casts and date
    functions over declared columns."""
    where = (
        "{{ TimeDimension('metric_time', 'day') }} BETWEEN CAST('2026-01-01' AS TIMESTAMP) AND "
        "CURRENT_DATE + INTERVAL '1 day'",
        "({{ Dimension('member__name') }} LIKE 'A%' OR {{ Dimension('member__name') }} IN ('x', "
        "'y')) AND {{ Entity('member') }} IS NOT NULL",
    )
    r = svc.query(MetricQuery(("late_fees",), (GroupBy("member__name"),), where))
    assert r.rows and all(name.startswith("A") for name, _ in r.rows)


def test_a_failing_check_refuses_everything_with_its_first_violations(built, tmp_path, ran):
    """While the build does not match its model (here: the model declares a metric the build
    does not have), no table is listed and every query is refused with the check's reason;
    once the model matches again, reload checks it again and answers."""
    model, _, out = _copy_built(built, tmp_path)
    import tomllib

    good = model.read_text(encoding="utf-8")
    data = tomllib.loads(good)
    late = next(x for x in data["metrics"] if x["name"] == "late_fees")
    data["metrics"].append({**late, "name": "late_fees_again"})
    model.write_text(dump_model(data), encoding="utf-8")
    s = MetricService.open(out)
    try:
        assert s.tables() == []
        assert s.refusal.startswith("model check --dbt fails on this build (")
        assert "late_fees_again" in s.refusal
        assert s.refusal.endswith("no metric is answered until it passes")
        with pytest.raises(MetricRefused, match="model check --dbt fails"):
            s.query(MetricQuery(("late_fees",)))
        assert ran == []
        assert s.reload() is False  # nothing changed
        model.write_text(good, encoding="utf-8")  # the model as it was built: checked again
        os.utime(model, ns=(time.time_ns(), time.time_ns() + 10**9))
        assert s.reload() is True and s.refusal is None
        assert s.query(MetricQuery(("late_fees",))).rows
    finally:
        s.close()
    # the model given by hand wins over the one beside the project
    s = MetricService.open(out, built[2])
    try:
        assert s.refusal is None and s.query(MetricQuery(("late_fees",))).rows
    finally:
        s.close()


def test_no_build_or_no_model_is_refused(built, tmp_path, packages):
    _, out, model = built
    assert metrics.model_beside(out) == model.resolve()
    moved = tmp_path / "elsewhere" / "dbt"
    shutil.copytree(out, moved, symlinks=True)  # its model is no longer beside it
    assert metrics.model_beside(moved) is None
    s = MetricService.open(moved)
    assert s.tables() == [] and s.refusal.startswith("no model to check the build against")
    s.close()
    fresh = library_project(tmp_path / "fresh", packages)  # generated, not built
    s = MetricService.open(fresh)
    assert s.refusal.startswith(f"{fresh.as_posix()} is not built yet: run concilium build")
    s.close()
    with pytest.raises(ValueError, match="is not a generated dbt project"):
        MetricService.open(tmp_path)


# ---------------------------------------------------------------------------- builds


def _loans(s: MetricService) -> int:
    return s.query(MetricQuery(("loans_per_month",))).rows[0][0]


def test_reload_switches_to_a_newer_build_and_running_queries_finish_on_the_old(built, tmp_path):
    """A service held open across concilium build picks up the new build with reload (and, with
    the file closed between queries, at the next query); until then, and for a query already
    running, the old build answers. While the build works, nothing switches."""
    model, store, out = _copy_built(built, tmp_path)
    posix = os.name != "nt"  # Windows cannot replace a file a query holds open
    held = MetricService.open(out, keep_open=True) if posix else None
    closed = MetricService.open(out, keep_open=False)
    try:
        services = [s for s in (held, closed) if s]
        assert [_loans(s) for s in services] == [300] * len(services)
        first = closed.build
        running = None
        if held:  # a query that has the old warehouse open when the build swaps the new in
            old = held._current
            running = old._acquire_db()
            sql = old.compile(["loans_per_month"])
        f = model.parent / "loans.csv"
        rows = f.read_text(encoding="utf-8").splitlines()
        head = rows[0].split(",")
        extra = dict(zip(head, rows[1].split(","), strict=True))
        day = min(date.fromisoformat(r.split(",")[head.index("loaned_on")]) for r in rows[1:])
        extra.update({"loan_id": "L09002", "loaned_on": (day - timedelta(days=2)).isoformat()})
        f.write_text("\n".join([*rows, ",".join(extra[h] for h in head)]) + "\n", "utf-8")
        build(model, db=store, dbt_dir=out, echo=quiet, load_time="2099-01-01 09:00:00")
        if held:
            assert _loans(held) == 300  # the old build, until reload
            (out / ".concilium-build").mkdir()  # a build at work: its swap is not done
            assert held.reload() is False and _loans(held) == 300
            (out / ".concilium-build").rmdir()
            assert held.reload() is True and held.build != first
            assert _loans(held) == 301
            assert held.reload() is False
            # the running query finishes on the old warehouse, which closes after it
            assert running.sql(sql).fetchall() == [(300,)]
            assert old._db is not None
            running.close()
            old._release_db()
            assert old._db is None
        # the file closed between queries: the next query sees another build on disk, switches
        assert _loans(closed) == 301 and closed.build != first
        assert closed.reload() is False
    finally:
        for s in (held, closed):
            if s:
                s.close()


def test_several_threads_query_at_once(built):
    """The gateway serves each connection in a thread: queries at once give what they give one
    at a time, with the warehouse held open and with it opened for the queries running."""
    queries = [MetricQuery((m,), tuple(GroupBy(g) for g in by))
               for m in METRICS
               for by in ([], ["member"], ["metric_time__month"], ["member__name"],
                          ["item__item_code", "metric_time__year"])]  # fmt: skip
    for keep in (True, False):
        s = MetricService.open(built[1], keep_open=keep)
        try:
            want = {q: sorted(map(str, s.query(q).rows)) for q in queries}
            bad, errors = [], []

            def work(s=s, want=want, bad=bad, errors=errors):
                for _ in range(10):
                    for q in queries:
                        try:
                            if sorted(map(str, s.query(q).rows)) != want[q]:
                                bad.append(q)
                        except Exception as e:  # noqa: BLE001
                            errors.append(repr(e))

            start = time.perf_counter()
            threads = [threading.Thread(target=work) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            took = time.perf_counter() - start
            assert (bad, errors) == ([], [])
            assert took < 60, took
        finally:
            s.close()


# ---------------------------------------------------------------------------- the CLI


def test_the_cli_lists_and_queries_the_metrics(svc, built, capsys):
    out = str(built[1])
    assert cli.main(["metrics", "list", out]) == 0
    text = capsys.readouterr().out
    assert text.startswith(f"build {svc.build}\n")
    assert "\nlate_fees (decimal; adds up): Q4: " in text
    assert "\naverage_loan_days (float; does not add up: never sum its rows): Q3: " in text
    assert f"\n  metric_time__month  {TIME}  time, by month\n" in text
    assert f"\n  metric_time  {TIME}  time, by month (its default grain)\n" in text
    args = ["metrics", "query", out, "--metric", "late_fees", "--by", "member__name", "--grain",
            "month", "--order=-late_fees", "--limit", "4", "--sql"]  # fmt: skip
    assert cli.main(args) == 0
    text = capsys.readouterr().out.splitlines()
    want = svc.query(MetricQuery(("late_fees",), ("member__name", "metric_time__month"), (),
                                 ("-late_fees",), 4))  # fmt: skip
    assert text[0].split() == ["member__name", "metric_time__month", "late_fees"]
    assert [x.split()[-1] for x in text[2:6]] == [str(r[2]) for r in want.rows]
    assert text[6] == f"(4 rows; build {svc.build})" and "SELECT" in "\n".join(text[7:])
    bad = ["metrics", "query", out, "--metric", "late_fees", "--by", "member__phone"]
    assert cli.main(bad) == 1
    err = capsys.readouterr().err
    assert err.startswith("refused: member__phone is personal in the model")
    assert cli.main(["metrics", "list", str(built[0])]) == 2
    assert "is not a generated dbt project" in capsys.readouterr().err


# ---------------------------------------------------------------------------- the MCP tools


@pytest.mark.mcp
def test_the_mcp_tools_read_the_metrics(svc, built, tmp_path):
    """list_metrics and metric (#46), end to end through the SDK's in-memory client: the
    tables, a metric by member, a refusal as a tool error, rows cut at the limit; without
    --dbt the tools are not offered."""
    pytest.importorskip("mcp", reason="needs concilium[mcp]")
    import anyio
    from mcp import Client

    from concilium.mcp_server import Settings, build_server

    data = tmp_path / "data"
    shutil.copytree(Path(__file__).resolve().parents[1] / "tutorial" / "data", data)
    base = {"entity": data / "entity.toml", "db": tmp_path / "state" / "t.duckdb",
            "person": "Sam Steward", "allow_dirs": (data,), "cwd": tmp_path}  # fmt: skip
    server = build_server(Settings(**base, dbt=built[1]))
    plain = build_server(Settings(**base))

    async def main():
        async with Client(plain) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            assert not {"list_metrics", "metric"} & names
        async with Client(server) as c:
            tools = {t.name: t for t in (await c.list_tools()).tools}
            for name in ("list_metrics", "metric"):
                assert tools[name].annotations.read_only_hint is True
            assert set(tools["metric"].input_schema["properties"]) == {
                "metrics", "group_by", "where", "order_by", "limit"
            }  # fmt: skip
            listed = json.loads((await c.call_tool("list_metrics", {})).content[0].text)
            assert listed["build"] == svc.build and listed["refused"] is None
            by = {m["name"]: m for m in listed["metrics"]}
            assert sorted(by) == sorted(METRICS) and by["average_loan_days"]["additive"] is False
            assert {"name": "member__name", "type": "text", "kind": "dimension"}.items() <= next(
                c for c in by["late_fees"]["columns"] if c["name"] == "member__name"
            ).items()
            args = {"metrics": ["late_fees"], "group_by": ["member__name"],
                    "order_by": ["-late_fees", "member__name"]}  # fmt: skip
            got = await c.call_tool("metric", args)
            assert not got.is_error, got.content[0].text
            got = json.loads(got.content[0].text)
            want = svc.query(MetricQuery(("late_fees",), ("member__name",), (),
                                         ("-late_fees", "member__name")))  # fmt: skip
            assert [c["name"] for c in got["columns"]] == ["member__name", "late_fees"]
            assert got["rows"] == [[n, float(v)] for n, v in want.rows]
            assert got["cut"] is False and got["build"] == svc.build and "SELECT" in got["sql"]
            cut = json.loads((await c.call_tool("metric", {**args, "limit": 2})).content[0].text)
            assert cut["rows"] == got["rows"][:2] and cut["cut"] is True
            bad = await c.call_tool("metric", {"metrics": ["late_fees"],
                                               "group_by": ["member__phone"]})  # fmt: skip
            assert bad.is_error
            assert "Refused: member__phone is personal in the model" in bad.content[0].text
            who = await c.call_tool("metric", {"metrics": ["late_fees"], "person": "x"})
            assert who.is_error and "would name who decides" in who.content[0].text

    anyio.run(main)
