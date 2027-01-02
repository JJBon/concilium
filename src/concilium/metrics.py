"""Metrics as tables: the one way to read a Concilium build's metrics (issues #57 and #46).

MetricFlow writes every statement that runs on the warehouse: a :class:`MetricQuery` names
metrics, the dimensions to group by (with a grain for time), filters, order and a limit, and
:meth:`MetricService.query` has MetricFlow compile it for the engine and runs MetricFlow's SQL on
the build, opened read-only. Nothing here writes metric SQL. What MetricFlow can't say, or what
the model doesn't declare (an undeclared metric or dimension, a personal column), is refused with
:class:`MetricRefused` and no rows; so is every query while ``model check --dbt`` fails.

The PostgreSQL gateway (``concilium.pg``) and the MCP server's metric tools both read metrics
through this module, so a spreadsheet, a dashboard and an agent get the same numbers under the
same rules.

This file is the interface both sides build against; the implementation fills it in.
"""

from __future__ import annotations

import difflib
import json
import re
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

# The logical types a column can have; the gateway maps them to PostgreSQL types
# (text, bigint, numeric, double precision, date, timestamp, boolean).
ColumnType = Literal["text", "integer", "decimal", "float", "date", "timestamp", "boolean"]

Grain = Literal["day", "week", "month", "quarter", "year"]


@dataclass(frozen=True)
class Column:
    """A column of a metric's table: the metric's value, or a dimension to group by."""

    name: str  # as tools see it: the metric's name, or MetricFlow's group-by name
    #   (``member__name``, ``metric_time__month``)
    type: ColumnType
    kind: Literal["metric", "dimension", "entity", "time"]
    grain: Grain | None = None  # for kind == "time": the grain of this column
    description: str = ""
    iri: str = ""  # the model's IRI for the metric or the dimension


@dataclass(frozen=True)
class MetricTable:
    """One metric as a table: its value column first, then what it can be grouped by."""

    name: str  # the metric's name
    description: str
    columns: tuple[Column, ...]
    additive: bool  # False for averages, ratios, distinct counts: never re-aggregated
    iri: str = ""


@dataclass(frozen=True)
class GroupBy:
    name: str  # a dimension or entity column name, or ``metric_time``
    grain: Grain | None = None  # for time: the grain (``date_trunc('month', metric_time)``)


@dataclass(frozen=True)
class Order:
    name: str  # a metric or a group-by column, as it appears in the result
    descending: bool = False


@dataclass(frozen=True)
class MetricQuery:
    """A question MetricFlow can answer: nothing here is SQL the gateway writes itself."""

    metrics: tuple[str, ...]
    group_by: tuple[GroupBy, ...] = ()
    # Filters in MetricFlow's where syntax ("{{ Dimension('member__name') }} = 'x'",
    # "{{ TimeDimension('metric_time', 'day') }} >= '2026-06-01'"); built by the caller
    # from the tool's SQL, never free SQL from the tool.
    where: tuple[str, ...] = ()
    order_by: tuple[Order, ...] = ()
    limit: int | None = None


@dataclass(frozen=True)
class MetricResult:
    columns: tuple[Column, ...]  # in the order of the rows' values
    rows: list[tuple[Any, ...]]
    build: str  # which build answered: the generated manifest's hash and the build time
    sql: str = field(default="", repr=False)  # MetricFlow's SQL, for logs and tests


class MetricRefused(Exception):
    """A query the model or MetricFlow does not allow: nothing was run, no rows."""

    def __init__(self, reason: str, hint: str = ""):
        super().__init__(reason + (f" ({hint})" if hint else ""))
        self.reason = reason
        self.hint = hint


class MetricService:
    """The metrics of one built dbt project (``concilium build``), read-only.

    Several threads may query at once. Each build is held as one snapshot (its semantic
    manifest, MetricFlow's engine, the check's verdict, the tables and the warehouse opened
    read-only); :meth:`reload` loads a newer build beside it and then switches, so a query
    that started on the old snapshot finishes on it."""

    def __init__(self, dbt_dir: Path, model: Path | None, keep_open: bool):
        self.dbt_dir = Path(dbt_dir)
        self.model = Path(model) if model is not None else None
        self.keep_open = keep_open
        self._reload_lock = threading.Lock()
        self._closed = False
        self._current = _load(self.dbt_dir, self.model, keep_open)

    @classmethod
    def open(
        cls, dbt_dir: Path, model: Path | None = None, *, keep_open: bool = False
    ) -> MetricService:
        """Open a build: its MetricFlow semantic manifest and its warehouse, read-only.

        ``model`` is the model file to check the project against (``model check --dbt``); while
        the check fails, :meth:`query` refuses everything and :meth:`tables` lists nothing.
        Without ``model``, the model the project was generated from is found beside it (its
        data directory, ``var('concilium_data')``, and the file name in its header); when none
        is found, everything is refused as when the check fails.

        ``keep_open``: hold the warehouse open between queries (about 1.5 ms a query instead of
        17 on the library example, one query at a time; queries running at once share one
        opening either way). Off by default: while the file is open, no other program can open
        it for writing (``mf query``, ``dbt``), and on Windows ``concilium build`` cannot
        replace it."""
        from .model_dbt import MARKER

        try:
            import dbt_metricflow  # noqa: F401
            import metricflow  # noqa: F401
            import yaml  # noqa: F401
        except ImportError as e:
            raise ImportError(
                f"reading metrics needs MetricFlow: pip install 'concilium[dbt]' ({e})"
            ) from e
        dbt_dir = Path(dbt_dir)
        if not (dbt_dir / MARKER).is_file():
            raise ValueError(
                f"{dbt_dir} is not a generated dbt project (no {MARKER}): run concilium model "
                "generate, then concilium build"
            )
        return cls(dbt_dir, model, bool(keep_open))

    @property
    def build(self) -> str:
        """The build that answers now: the generated manifest's hash and the build time."""
        return self._current.label

    @property
    def refusal(self) -> str | None:
        """Why every query is refused (the check fails, no build yet), or None."""
        return self._current.refusal

    def tables(self) -> list[MetricTable]:
        """Every metric the model declares, as a table (no personal column)."""
        b = self._current
        if b.refusal:
            return []
        return [b.tables[n].table for n in sorted(b.tables)]

    def query(self, q: MetricQuery) -> MetricResult:
        """MetricFlow's answer to ``q`` on the build; :class:`MetricRefused` if not allowed."""
        if self._closed:
            raise MetricRefused("the metric service is closed")
        for _ in range(3):
            b = self._current
            try:
                return b.query(q)
            except _Stale:  # the warehouse on disk is another build's: switch, then again
                self.reload()
        raise MetricRefused("the build changed while the query ran; nothing was returned")

    def reload(self) -> bool:
        """Switch to a newer build if ``concilium build`` has finished one; True if it did.

        A build is newer when its warehouse, ``target/semantic_manifest.json``,
        ``target/run_results.json`` or ``concilium-generated.json`` changed on disk, or the model
        it is checked against did (it is checked again). While
        ``concilium build`` works (``DIR/.concilium-build`` exists) the last good build's files
        are in place and keep answering: nothing is switched until it has swapped in its own.
        The new build is loaded and checked beside the old one, then takes its place at once;
        queries already running finish on the old one, which is closed after them."""
        if self._closed:
            return False
        with self._reload_lock:
            old = self._current
            if _fingerprint(self.dbt_dir, self.model) == old.fingerprint:
                return False
            if (self.dbt_dir / _BUILDING).exists():
                return False
            new = _load(self.dbt_dir, self.model, self.keep_open)
            self._current = new
            old.retire()
            return True

    def close(self) -> None:
        self._closed = True
        self._current.retire()


# ---------------------------------------------------------------------------- how it works

GRAINS: tuple[Grain, ...] = ("day", "week", "month", "quarter", "year")
# a measure that a sum of its groups gives back: the tool may add its rows up (Power BI's sum)
ADDITIVE = frozenset({"sum", "count", "sum_boolean"})
QUERY_SECONDS = 60.0  # a query that runs longer is interrupted, and nothing is returned
_BUILDING = ".concilium-build"  # concilium build's working directory (build.BUILDING)
_REF = re.compile(r"\{\{(.*?)\}\}", re.S)
_CALL = re.compile(r"^\s*(Dimension|TimeDimension|Entity|Metric)\s*\((.*?)\)\s*((?:\.\s*\w+\s*\([^()]*\)\s*)*)$", re.S)  # fmt: skip
_CHAIN = re.compile(r"\.\s*(\w+)\s*\(([^()]*)\)")
# MetricFlow's dialect for each engine, as SQLGlot names it (the filter's text is only read)
_DIALECTS = {"duckdb": "duckdb", "postgres": "postgres", "redshift": "redshift",
             "snowflake": "snowflake", "bigquery": "bigquery", "databricks": "databricks",
             "trino": "trino", "athena": "trino", "clickhouse": "clickhouse"}  # fmt: skip
# what a filter may hold besides the references to columns: values, comparisons, AND, OR,
# NOT, IN, BETWEEN, LIKE, IS NULL, casts, date arithmetic and a few date and text functions
_FILTER_NODES = {
    "Column", "Identifier", "Literal", "Boolean", "Null", "Paren", "And", "Or", "Not", "EQ",
    "NEQ", "GT", "GTE", "LT", "LTE", "Is", "In", "Between", "Like", "ILike", "Escape", "Cast",
    "TryCast", "DataType", "DataTypeParam", "Interval", "Var", "Add", "Sub", "Mul", "Div",
    "Neg", "CurrentDate", "CurrentTimestamp", "CurrentTime", "DateTrunc", "TimestampTrunc",
    "DatetimeTrunc", "Lower", "Upper", "Trim", "StrToTime", "StrToDate", "TsOrDsToDate",
    "TimeStrToTime", "UnixToTime", "Tuple",
}  # fmt: skip
_FILTER_FUNCTIONS = {"now", "to_timestamp", "to_date", "make_date", "make_timestamp",
                     "date_trunc", "strptime"}  # fmt: skip
_UNIT_PARENTS = {"Interval", "DateTrunc", "TimestampTrunc", "DatetimeTrunc"}
_PLACEHOLDER = "__concilium_ref_{}__"


class _Stale(Exception):
    """The warehouse on disk is no longer the build's: the service switches and asks again."""


def _stat(p: Path) -> tuple[int, int, int] | None:
    try:
        s = p.stat()
    except OSError:
        return None
    return (s.st_ino, s.st_mtime_ns, s.st_size)


def _files(dbt_dir: Path) -> tuple[Path, ...]:
    from .build import warehouse_path
    from .model_dbt import MARKER

    t = dbt_dir / "target"
    return (warehouse_path(dbt_dir), t / "semantic_manifest.json", t / "run_results.json",
            dbt_dir / MARKER)  # fmt: skip


def _fingerprint(dbt_dir: Path, model: Path | None = None) -> tuple:
    """What identifies a build on disk: each of its files' identity (inode, time, size), and the
    model's it is checked against (an edited model is checked again)."""
    path = model if model is not None else model_beside(dbt_dir)
    return (*(_stat(p) for p in _files(dbt_dir)), path, _stat(path) if path else None)


def _column_type(duck: str) -> ColumnType:
    t = duck.upper()
    if t.startswith("DECIMAL") or t.startswith("NUMERIC"):
        return "decimal"
    if t in ("DOUBLE", "FLOAT", "REAL"):
        return "float"
    if t in ("TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT", "USMALLINT",
             "UINTEGER", "UBIGINT", "UHUGEINT"):  # fmt: skip
        return "integer"
    if t == "DATE":
        return "date"
    if t.startswith("TIMESTAMP"):
        return "timestamp"
    if t == "BOOLEAN":
        return "boolean"
    return "text"


def _first_message(e: BaseException) -> str:
    """MetricFlow's message, first paragraph, on one line."""
    text = str(e).strip()
    m = re.search(r"Message:\s*\n(.+?)(?:\n\s*\n|\n\s*(?:Common issues|Suggestions|Query Input)|$)",
                  text, re.S)  # fmt: skip
    first = m.group(1) if m else (text.splitlines()[0] if text else type(e).__name__)
    first = re.split(r"\s(?:Common issues are|Suggestions):", " ".join(first.split()))[0]
    return first[:400]


def _close(name: str, names: list[str]) -> str:
    near = difflib.get_close_matches(name, names, n=5, cutoff=0.6)
    shown = near or sorted(names)[:12]
    more = "" if near or len(names) <= 12 else f" and {len(names) - 12} more"
    return ("did you mean " if near else "they are ") + ", ".join(shown) + more


def model_beside(dbt_dir: Path) -> Path | None:
    """The model a generated project was generated from, when it is beside it: in the
    project's data directory (``var('concilium_data')``, relative to the project), under the
    file name its header names (``Generated by `concilium model generate` from model.toml``).
    None when it is not there (a seeded project, a moved model)."""
    import yaml

    try:
        text = (dbt_dir / "dbt_project.yml").read_text(encoding="utf-8")
        data = yaml.safe_load(text) or {}
    except (OSError, ValueError, yaml.YAMLError):
        return None
    name = re.search(r"from `?([^`:\n]+?)`?: edit the model", text.splitlines()[0] if text else "")
    where = ((data.get("vars") or {}).get("concilium_data") or "").strip()
    if not name or not where:
        return None
    path = (dbt_dir / where / name.group(1).strip()).resolve()
    return path if path.is_file() else None


class _CompileOnly:
    """MetricFlow's SQL client, for compiling only: MetricFlow's renderer for the engine writes
    the SQL, and this module runs it on the warehouse opened read-only. Nothing runs here."""

    def __init__(self, adapter_type: str):
        from dbt_metricflow.cli.dbt_connectors.adapter_backed_client import SupportedAdapterTypes

        t = SupportedAdapterTypes(adapter_type)
        self.sql_engine_type = t.sql_engine_type
        self.sql_plan_renderer = t.sql_plan_renderer

    def query(self, *args, **kwargs):
        raise RuntimeError("MetricService runs MetricFlow's SQL itself, on the read-only warehouse")

    execute = dry_run = query

    def close(self) -> None:
        pass

    def render_bind_parameter_key(self, bind_parameter_key: str) -> str:
        raise RuntimeError("no bind parameters: MetricFlow's SQL is run as it compiled it")


@dataclass
class _Table:
    """A metric's table, and how its columns are asked of MetricFlow."""

    table: MetricTable
    columns: dict[str, Column]  # the group-by columns, by name
    mf: dict[str, str]  # column: MetricFlow's group-by name
    out: dict[str, str]  # column: MetricFlow's output column for it
    base: dict[str, str]  # a time column: its time dimension (metric_time, member__joined_on)
    times: dict[str, tuple[tuple[str, ...], str]]  # time dimension: its grains, default grain
    origin: dict[str, tuple[str, str]]  # column: (its semantic model, its element name)


@dataclass
class _Plan:
    metrics: tuple[str, ...]
    group_by: tuple[tuple[str, str, str, Column], ...]  # (result name, mf name, mf output, col)
    where: tuple[str, ...]
    order_by: tuple[str, ...]
    limit: int | None

    def key(self) -> tuple:
        return (self.metrics, tuple(g[1] for g in self.group_by), self.where, self.order_by,
                self.limit)  # fmt: skip


def _load(dbt_dir: Path, model: Path | None, keep_open: bool) -> _Build:
    """A snapshot of the build on disk; loaded again when the files changed while it loaded
    (``concilium build`` swapped its new build in meanwhile)."""
    for _ in range(3):
        try:
            b = _Build(dbt_dir, model, keep_open)
        except _Stale:
            continue
        if _fingerprint(dbt_dir, model) == b.fingerprint:
            return b
        b.retire()
    return _Build(dbt_dir, model, keep_open, raise_stale=False)


class _Build:
    """One build, as it was on disk when loaded; never changes after."""

    def __init__(
        self, dbt_dir: Path, model: Path | None, keep_open: bool, raise_stale: bool = True
    ):
        from .build import warehouse_path

        self.dbt_dir = dbt_dir
        self.keep_open = keep_open
        self.fingerprint = _fingerprint(dbt_dir, model)
        self.warehouse = warehouse_path(dbt_dir)
        self.label = _label(dbt_dir)
        self.refusal: str | None = None
        self.tables: dict[str, _Table] = {}
        self.personal: set[str] = set()
        self.dialect: str | None = None
        self.database = ""
        self._engine = None
        self._lock = threading.Lock()
        self._db = None
        self._active = 0
        self._retired = False
        self._compiled: dict[tuple, str] = {}
        self._compiling = threading.Lock()
        try:
            self._open(model)
        except MetricRefused as e:
            self.refusal = e.reason + (f" ({e.hint})" if e.hint else "")
        except _Stale:
            if raise_stale:
                raise
            self.refusal = (
                "the build on disk changed while it was read: it is read again at the next reload"
            )
        except Exception as e:  # noqa: BLE001 - a warehouse DuckDB cannot open (busy, broken)
            first = (str(e).strip().splitlines() or [type(e).__name__])[0][:300]
            self.refusal = f"the build cannot be read ({type(e).__name__}: {first})"
        if self.refusal:
            self.tables = {}
            self.retire()

    # ------------------------------------------------------------------ loading

    def _open(self, model: Path | None) -> None:
        from .config import ConfigError
        from .dbt_check import check_dbt
        from .model import load_model

        target = self.dbt_dir / "target"
        if not (target / "semantic_manifest.json").is_file() or not self.warehouse.is_file():
            raise MetricRefused(
                f"{self.dbt_dir.as_posix()} is not built yet: run concilium build (no metric is "
                "answered before)"
            )
        path = model if model is not None else model_beside(self.dbt_dir)
        if path is None:
            raise MetricRefused(
                "no model to check the build against (model check --dbt): give the model file "
                "the project was generated from; no metric is answered without the check"
            )
        try:
            m = load_model(path)
        except (ConfigError, OSError) as e:
            raise MetricRefused(f"the model {Path(path).name} cannot be read: {e}") from None
        r = check_dbt(m, self.dbt_dir, warehouse=self.warehouse)
        if r.violations:
            n = len(r.violations)
            raise MetricRefused(
                f"model check --dbt fails on this build ({n} violation{'s' if n != 1 else ''}): "
                + "; ".join(r.violations[:3])
                + ("; ..." if n > 3 else "")
                + "; no metric is answered until it passes"
            )
        raw = json.loads((target / "semantic_manifest.json").read_text(encoding="utf-8"))
        adapter = _adapter_type(target)
        if adapter != "duckdb":
            raise MetricRefused(
                f"this build's warehouse is {adapter or 'unknown'}: only a DuckDB warehouse is "
                "read for now"
            )
        self.dialect = _DIALECTS.get(adapter)
        dbs = {sm["node_relation"]["database"] for sm in raw.get("semantic_models", [])}
        if len(dbs) > 1:
            raise MetricRefused(f"the semantic models read {len(dbs)} databases: one is read")
        self.database = dbs.pop() if dbs else self.warehouse.stem
        self._engine = _engine(self.dbt_dir, adapter)
        self.personal, personal_iris, personal_by_model = _personal(m)
        self._acquire_db()  # the warehouse, opened read-only now: it is this build's
        try:
            self.tables = _tables(self, raw)
        finally:
            self._release_db()
        for t in self.tables.values():  # the marts leave personal attributes out: checked
            for c in t.columns.values():
                sm, element = t.origin.get(c.name, ("", ""))
                if c.iri in personal_iris or element in personal_by_model.get(sm, ()):
                    raise MetricRefused(
                        f"the build shows {c.name}, a personal attribute in the model, as a "
                        "column; generate and build again (no metric is answered meanwhile)"
                    )

    # ------------------------------------------------------------------ the warehouse

    def _acquire_db(self):
        """A cursor on the build's warehouse, opened read-only if it is not (a new in-memory
        database that attaches the file, so that it is never shared with another build's)."""
        import duckdb

        with self._lock:
            if self._db is None:
                before = _stat(self.warehouse)
                if before != self.fingerprint[0]:
                    raise _Stale
                con = duckdb.connect(":memory:")
                try:
                    path = str(self.warehouse).replace("'", "''")
                    db = self.database.replace('"', '""')
                    con.execute(f"ATTACH '{path}' AS \"{db}\" (READ_ONLY)")
                    con.execute(f'USE "{db}"')
                    con.execute("SET TimeZone = 'UTC'")  # as the generated profile sets it
                    # MetricFlow's SQL reads the warehouse, and nothing else
                    con.execute("SET enable_external_access = false")
                    con.execute("SET lock_configuration = true")
                except Exception:
                    con.close()
                    raise
                if _stat(self.warehouse) != before:
                    con.close()
                    raise _Stale
                self._db = con
            self._active += 1
            try:
                return self._db.cursor()
            except Exception:
                self._active -= 1
                raise

    def _release_db(self) -> None:
        with self._lock:
            self._active -= 1
            if self._active == 0 and self._db is not None and (self._retired or not self.keep_open):
                self._db.close()
                self._db = None

    def retire(self) -> None:
        """No longer the current build: closed once the queries running on it have finished."""
        with self._lock:
            self._retired = True
            if self._active == 0 and self._db is not None:
                self._db.close()
                self._db = None

    def bind(self, sql: str) -> dict[str, str]:
        """The types of MetricFlow's SQL's columns, as DuckDB binds it (nothing is read)."""
        cur = self._acquire_db()
        try:
            rel = cur.sql(sql)
            return dict(zip(rel.columns, (str(t) for t in rel.types), strict=True))
        finally:
            cur.close()
            self._release_db()

    def execute(self, sql: str) -> tuple[list[str], list[str], list[tuple]]:
        """MetricFlow's SQL, run on the read-only warehouse: its column names, types, rows."""
        import duckdb

        cur = self._acquire_db()
        timer = threading.Timer(QUERY_SECONDS, cur.interrupt)
        try:
            timer.start()
            rel = cur.sql(sql)
            names, types = list(rel.columns), [str(t) for t in rel.types]
            rows = rel.fetchall()
        except duckdb.InterruptException:
            raise MetricRefused(
                f"the query ran longer than {QUERY_SECONDS:g} s and was stopped; nothing was "
                "returned"
            ) from None
        finally:
            timer.cancel()
            cur.close()
            self._release_db()
        return names, types, rows

    # ------------------------------------------------------------------ MetricFlow

    def compile(self, metrics, group_by=(), where=(), order_by=(), limit=None) -> str:
        """MetricFlow's SQL for a query (MetricFlow writes it; it is never written here)."""
        from metricflow.engine.metricflow_engine import MetricFlowQueryRequest

        key = (tuple(metrics), tuple(group_by), tuple(where), tuple(order_by), limit)
        sql = self._compiled.get(key)
        if sql is not None:
            return sql
        req = MetricFlowQueryRequest.create(
            metric_names=list(metrics), group_by_names=list(group_by) or None,
            where_constraints=list(where) or None, order_by_names=list(order_by) or None,
            limit=limit,
        )  # fmt: skip
        try:
            with self._compiling:
                sql = self._engine.explain(req).sql_statement.sql
        except Exception as e:  # MetricFlow refuses: a dimension out of reach, a bad filter
            raise MetricRefused(f"MetricFlow refused the query: {_first_message(e)}") from None
        if len(self._compiled) >= 1024:
            self._compiled.clear()
        self._compiled[key] = sql
        return sql

    # ------------------------------------------------------------------ one query

    def query(self, q: MetricQuery) -> MetricResult:
        if self.refusal:
            raise MetricRefused(self.refusal)
        p = self.plan(q)
        sql = self.compile(p.metrics, [g[1] for g in p.group_by], p.where, p.order_by, p.limit)
        names, types, rows = self.execute(sql)
        at = {n: i for i, n in enumerate(names)}
        idx, cols = [], []
        for result, _, out, c in p.group_by:
            idx.append(at[out])
            cols.append(replace(c, name=result, type=_column_type(types[at[out]])))
        for m in p.metrics:
            idx.append(at[m])
            c = self.tables[m].table.columns[0]
            cols.append(replace(c, type=_column_type(types[at[m]])))
        out_rows = [tuple(row[i] for i in idx) for row in rows]
        return MetricResult(tuple(cols), out_rows, self.label, sql)

    def plan(self, q: MetricQuery) -> _Plan:
        """The query checked against the tables (declared names only), for MetricFlow."""
        metrics = tuple(q.metrics) if not isinstance(q.metrics, str) else (q.metrics,)
        if not metrics:
            raise MetricRefused("name at least one metric", _close("", list(self.tables)))
        for name in metrics:
            if name not in self.tables:
                raise MetricRefused(
                    f'metric "{name}" is not declared by the model', _close(name, list(self.tables))
                )
        if len(set(metrics)) != len(metrics):
            raise MetricRefused("a metric is named twice")
        tables = [self.tables[m] for m in metrics]
        group_by = []
        for g in q.group_by:
            g = GroupBy(g) if isinstance(g, str) else g
            resolved = [self._group_by(t, g) for t in tables]
            if len({r[1:3] for r in resolved}) != 1:
                raise MetricRefused(
                    f"{g.name} is at another grain for each metric: give the grain",
                    " and ".join(f"{m}: {r[2]}" for m, r in zip(metrics, resolved, strict=True)),
                )
            if any(resolved[0][0] == x[0] for x in group_by):
                raise MetricRefused(f"{resolved[0][0]} is grouped by twice")
            group_by.append(resolved[0])
        where = tuple(q.where) if not isinstance(q.where, str) else (q.where,)
        for w in where:
            self._filter(tables, w)
        results = {g[0]: g[1] for g in group_by} | {m: m for m in metrics}
        order = []
        for o in q.order_by:
            o = Order(o.lstrip("-"), o.startswith("-")) if isinstance(o, str) else o
            if o.name not in results:
                raise MetricRefused(
                    f"ORDER BY {o.name}: order by a metric or a group-by column of the query",
                    _close(o.name, list(results)),
                )
            order.append(("-" if o.descending else "") + results[o.name])
        limit = q.limit
        if limit is not None and (
            isinstance(limit, bool) or not isinstance(limit, int) or limit < 0
        ):
            raise MetricRefused(f"LIMIT {limit!r}: a whole number, 0 or more")
        return _Plan(metrics, tuple(group_by), where, tuple(order), limit)

    def _group_by(self, t: _Table, g: GroupBy) -> tuple[str, str, str, Column]:
        name = g.name.strip().lower() if isinstance(g.name, str) else ""
        metric = t.table.name
        if g.grain is not None and g.grain not in GRAINS:
            raise MetricRefused(f"grain {g.grain!r}: the grains are " + ", ".join(GRAINS))
        c = t.columns.get(name)
        if c is None:
            base, _, grain = name.rpartition("__")
            if grain in GRAINS and base in t.times:
                if g.grain not in (None, grain):
                    raise MetricRefused(f"{name} is at {grain}, and the grain asked is {g.grain}")
                return self._time(t, base, grain)
            if name in self.tables:
                raise MetricRefused(f"{name} is a metric: group by its dimensions, or ask for it")
            element = base if grain in GRAINS else name
            element = element.rpartition("__")[2]
            if element in self.personal:
                raise MetricRefused(
                    f"{name} is personal in the model: it is never a column of a metric",
                    "personal attributes stay in the vault; ask for a count by a dimension",
                )
            raise MetricRefused(
                f'column "{name}" is not in the table of {metric}', _close(name, list(t.columns))
            )
        if g.grain is None:
            return name, t.mf[name], t.out[name], c
        if c.kind != "time":
            raise MetricRefused(f"{name} is not a time column: it takes no grain")
        base = t.base[name]
        if name == base:  # metric_time, member__joined_on: at the grain asked
            return self._time(t, base, g.grain)
        if g.grain != c.grain:  # metric_time__month, and another grain
            raise MetricRefused(f"{name} is at {c.grain}, and the grain asked is {g.grain}")
        return name, t.mf[name], t.out[name], c

    def _time(self, t: _Table, base: str, grain: str) -> tuple[str, str, str, Column]:
        grains, default = t.times[base]
        if grain not in grains:
            raise MetricRefused(
                f"{base} has no {grain} grain for {t.table.name}",
                "its grains are " + ", ".join(grains),
            )
        name = f"{base}__{grain}"
        c = t.columns.get(name) or replace(
            t.columns[base], name=name, grain=grain,
            description=t.columns[base].description.replace(f"by {default}", f"by {grain}"),
        )  # fmt: skip
        return name, name, name, c

    def _filter(self, tables: list[_Table], text: str) -> None:
        """A filter in MetricFlow's where syntax: its references name declared columns, and
        the rest compares them with values (no query, no table, no other column)."""
        import ast

        import sqlglot
        from sqlglot import exp

        if not isinstance(text, str) or not text.strip():
            raise MetricRefused("a filter is empty")
        refs = []

        def one(m: re.Match) -> str:
            call = _CALL.match(m.group(1))
            if call is None:
                raise MetricRefused(
                    f"the filter reference {{{{{m.group(1).strip()}}}}} is not a Dimension, "
                    "TimeDimension, Entity or Metric"
                )
            kind, args, chain = call.groups()
            try:
                node = ast.parse(f"f({args})", mode="eval").body
                pos = [ast.literal_eval(a) for a in node.args]
                kw = {k.arg: ast.literal_eval(k.value) for k in node.keywords}
            except (SyntaxError, ValueError):
                raise MetricRefused(
                    f"the filter reference {kind}({args}) takes names in quotes"
                ) from None
            if not pos or not isinstance(pos[0], str):
                raise MetricRefused(f"the filter reference {kind}(...) names a column first")
            self._reference(tables, kind, pos, kw)
            for method, margs in _CHAIN.findall(chain or ""):
                if method != "grain" or margs.strip().strip("'\"") not in GRAINS:
                    raise MetricRefused(
                        f"the filter reference {kind}(...).{method}({margs}) is not allowed: .grain('<grain>') only"
                    )
            refs.append(m.group(0))
            return _PLACEHOLDER.format(len(refs) - 1)

        rest = _REF.sub(one, text)
        if "{{" in rest or "{%" in rest or "{#" in rest:
            raise MetricRefused("a filter holds references as {{ Dimension('name') }} only")
        try:
            trees = [x for x in sqlglot.parse(rest, read=self.dialect) if x is not None]
        except sqlglot.errors.ParseError as e:
            raise MetricRefused(
                f"the filter cannot be read: {str(e).splitlines()[0][:200]}"
            ) from None
        if len(trees) != 1 or type(trees[0]).__name__ == "Block":
            raise MetricRefused("a filter is one condition (no ; and no second statement)")
        tree = trees[0]
        for node in tree.walk():
            node = node[0] if isinstance(node, tuple) else node
            kind = type(node).__name__
            if kind == "Anonymous" and node.name.lower() in _FILTER_FUNCTIONS:
                continue
            if kind not in _FILTER_NODES:
                what = node.name if kind == "Anonymous" else node.key.upper()
                raise MetricRefused(
                    f"a filter compares the metric's columns with values: {what} is not allowed",
                    "comparisons, AND, OR, NOT, IN, BETWEEN, LIKE, IS NULL, casts and date "
                    "functions, with columns as {{ Dimension('name') }}",
                )
            if kind == "Var" and type(node.parent).__name__ not in _UNIT_PARENTS:
                raise MetricRefused(
                    f"the filter names {node.sql()} directly: a bare word is a unit of an "
                    "INTERVAL or a date_trunc only"
                )
            if isinstance(node, exp.Column) and (
                node.table or not re.fullmatch(r"__concilium_ref_\d+__", node.name)
            ):
                raise MetricRefused(
                    f"the filter names {node.sql()} directly: name a column as "
                    "{{ Dimension('name') }}, {{ TimeDimension('name', 'grain') }} or "
                    "{{ Entity('name') }}"
                )

    def _reference(self, tables: list[_Table], kind: str, pos: list, kw: dict) -> None:
        name = pos[0].strip().lower()
        if kind == "Metric":
            if name not in self.tables:
                raise MetricRefused(
                    f'metric "{name}" is not declared by the model', _close(name, list(self.tables))
                )
            for gb in kw.get("group_by") or []:
                self._group_by(self.tables[name], GroupBy(str(gb)))
            return
        for t in tables:
            if kind == "TimeDimension":
                if name not in t.times:
                    self._group_by(t, GroupBy(name))  # an undeclared or personal name: why
                    raise MetricRefused(
                        f"{name} is not a time dimension of {t.table.name}",
                        "TimeDimension('metric_time', 'day'), or another time column without "
                        "its grain",
                    )
                grain = pos[1] if len(pos) > 1 else kw.get("time_granularity_name")
                if grain is not None and grain not in GRAINS:
                    raise MetricRefused(f"grain {grain!r}: the grains are " + ", ".join(GRAINS))
                continue
            c = self._group_by(t, GroupBy(name))[3]
            if kind == "Entity" and c.kind != "entity":
                raise MetricRefused(f"{name} is not an entity of {t.table.name}")


def _adapter_type(target: Path) -> str | None:
    """The engine dbt built the warehouse with (``target/manifest.json``)."""
    try:
        with open(target / "manifest.json", encoding="utf-8") as f:
            return json.load(f).get("metadata", {}).get("adapter_type")
    except (OSError, ValueError):
        return None


def _label(dbt_dir: Path) -> str:
    """Which build: the generated manifest's hash (``concilium-generated.json``) and the time
    dbt finished building it (``target/run_results.json``)."""
    from .model_dbt import MARKER, text_sha256

    try:
        digest = text_sha256((dbt_dir / MARKER).read_text(encoding="utf-8"))[:12]
    except OSError:
        digest = "unknown"
    try:
        meta = json.loads((dbt_dir / "target" / "run_results.json").read_text(encoding="utf-8"))
        at = str(meta["metadata"]["generated_at"])
        at = at[:19] + "Z" if len(at) >= 19 else at
    except (OSError, ValueError, KeyError, TypeError):
        at = "not built"
    return f"{digest} built {at}"


def _engine(dbt_dir: Path, adapter: str):
    """MetricFlow's engine on the build's semantic manifest, compiling for its engine."""
    from dbt_metricflow.cli.dbt_connectors.dbt_config_accessor import dbtArtifacts
    from metricflow.engine.metricflow_engine import MetricFlowEngine
    from metricflow_semantics.model.semantic_manifest_lookup import SemanticManifestLookup

    try:
        manifest = dbtArtifacts.build_semantic_manifest_from_dbt_project_root(dbt_dir)
        return MetricFlowEngine(SemanticManifestLookup(manifest), _CompileOnly(adapter))
    except Exception as e:  # a manifest MetricFlow cannot read
        raise MetricRefused(f"MetricFlow cannot read the build: {_first_message(e)}") from None


def _personal(m) -> tuple[set[str], set[str], dict[str, set[str]]]:
    """The model's personal attributes: their names, their IRIs, and by semantic model (a
    dimension's: its hub's; a fact's: its link's) the names none of its columns may have."""
    from .model import _Iris

    iri = _Iris(m)
    names: set[str] = set()
    iris: set[str] = set()
    by_owner: dict[str, set[str]] = {}
    for s in m.satellites:
        for a in s.personal:
            iris.add(str(iri.attribute("satellite", s.name, a)))
            by_owner.setdefault(s.parent, set()).add(a)
    for lk in m.links:
        for a in lk.personal:
            iris.add(str(iri.attribute("link", lk.name, a)))
            by_owner.setdefault(lk.name, set()).add(a)
    for h in m.hubs:
        for k in h.personal:
            iris.add(str(iri("hub", h.name, "key", k)))
            by_owner.setdefault(h.name, set()).add(k)
    for v in by_owner.values():
        names |= v
    by_model = {d.name: by_owner.get(d.hub, set()) for d in m.dimensions}
    by_model |= {f.name: by_owner.get(f.link, set()) for f in m.facts}
    return names, iris, by_model


def _tables(b: _Build, raw: dict) -> dict[str, _Table]:
    """Each metric as a table: its group-by items as MetricFlow lists them, typed by binding
    MetricFlow's SQL for the metric grouped by all of them."""
    from metricflow.engine.models import Dimension as MfDimension

    sms = {sm["name"]: sm for sm in raw.get("semantic_models", [])}
    measures = {ms["name"]: (ms, sm) for sm in sms.values() for ms in sm.get("measures") or []}
    out: dict[str, _Table] = {}
    for metric in raw.get("metrics", []):
        name = metric["name"]
        tp = metric.get("type_params") or {}
        measure = (tp.get("measure") or {}).get("name") if metric.get("type") == "simple" else None
        ms, sm = measures.get(measure, (None, None))
        agg = (ms or {}).get("agg")
        rel = (sm or {}).get("node_relation", {}).get("alias", "")
        time = (ms or {}).get("agg_time_dimension") or ((sm or {}).get("defaults") or {}).get(
            "agg_time_dimension"
        )
        time_iri = next(
            (_iri(d) for d in (sm or {}).get("dimensions", []) if d["name"] == time), ""
        )
        desc = (metric.get("description") or "").strip()
        if agg:
            desc += f" ({agg} of {rel}.{ms.get('expr') or ms['name']}" + (
                f", in time by {time})" if time else ")"
            )
        value = Column(name, "text", "metric", description=desc.strip(), iri=_iri(metric))
        cols: dict[str, Column] = {}
        mf: dict[str, str] = {}
        outn: dict[str, str] = {}
        base: dict[str, str] = {}
        times: dict[str, tuple[tuple[str, ...], str]] = {}
        origin: dict[str, tuple[str, str]] = {}
        metric_grains: list[str] = []
        entities, dims, tdims = [], [], []
        for g in b._engine.list_group_bys([name], include_derived_time_granularities=True):
            if not isinstance(g, MfDimension):
                if g.name not in [e.name for e in entities]:
                    entities.append(g)
            elif g.name == "metric_time" and not g.entity_links:
                grain = g.type_params.time_granularity.name.lower()
                if grain in GRAINS:
                    metric_grains.append(grain)
            elif "TIME" in str(g.type):
                tdims.append(g)
            else:
                dims.append(g)
        for e in entities:
            smr = e.semantic_model_reference.semantic_model_name
            where = sms.get(smr, {}).get("node_relation", {}).get("alias", smr)
            cols[e.name] = Column(e.name, "text", "entity",
                                  description=e.description or f"the stable entity id of {e.name} ({where}.{e.expr or e.name})",
                                  iri=_meta_iri(e.config))  # fmt: skip
            mf[e.name] = outn[e.name] = e.name
            origin[e.name] = (smr, e.name)
        for d in dims:
            n = d.dunder_name
            smr = (
                d.semantic_model_reference.semantic_model_name if d.semantic_model_reference else ""
            )
            where = sms.get(smr, {}).get("node_relation", {}).get("alias", smr)
            cols[n] = Column(n, "text", "dimension",
                             description=d.description or f"{d.name} of {smr} ({where}.{d.expr or d.name})",
                             iri=_meta_iri(d.config))  # fmt: skip
            mf[n] = outn[n] = n
            origin[n] = (smr, d.name)
        for d in tdims:
            n = d.dunder_name
            grain = d.type_params.time_granularity.name.lower() if d.type_params else "day"
            smr = (
                d.semantic_model_reference.semantic_model_name if d.semantic_model_reference else ""
            )
            where = sms.get(smr, {}).get("node_relation", {}).get("alias", smr)
            cols[n] = Column(n, "text", "time", grain if grain in GRAINS else None,
                             description=d.description or f"{d.name} of {smr} ({where}.{d.expr or d.name}), by {grain}",
                             iri=_meta_iri(d.config))  # fmt: skip
            mf[n], outn[n], base[n] = n, f"{n}__{grain}", n
            times[n] = (GRAINS[GRAINS.index(grain) :] if grain in GRAINS else (), grain)
            origin[n] = (smr, d.name)
        if metric_grains:
            grains = tuple(g for g in GRAINS if g in metric_grains)
            try:  # the grain MetricFlow gives metric_time when none is asked
                probe = b.compile([name], ["metric_time"])
                default = next(c for c in b.bind(probe) if c.startswith("metric_time__"))
                default = default.rpartition("__")[2]
            except (MetricRefused, StopIteration):
                default = grains[0]
            what = f"the metric's time ({time} of {rel})" if time else "the metric's time"
            cols["metric_time"] = Column("metric_time", "text", "time", default,
                                         description=f"{what}, by {default} (its default grain)",
                                         iri=time_iri)  # fmt: skip
            mf["metric_time"], outn["metric_time"] = "metric_time", f"metric_time__{default}"
            base["metric_time"] = "metric_time"
            times["metric_time"] = (grains, default)
            origin["metric_time"] = ("", "metric_time")
            for g in grains:
                n = f"metric_time__{g}"
                cols[n] = Column(n, "text", "time", g, description=f"{what}, by {g}", iri=time_iri)
                mf[n] = outn[n] = n
                base[n] = "metric_time"
                origin[n] = ("", "metric_time")
        types = _bind_all(b, name, cols, mf, outn)
        typed = {n: replace(c, type=_column_type(types[n])) for n, c in cols.items() if n in types}
        value = replace(value, type=_column_type(types.get(name, "VARCHAR")))
        table = MetricTable(name, value.description, (value, *typed.values()),
                            additive=agg in ADDITIVE, iri=value.iri)  # fmt: skip
        keep = set(typed)
        out[name] = _Table(table, typed, {k: v for k, v in mf.items() if k in keep},
                           {k: v for k, v in outn.items() if k in keep},
                           {k: v for k, v in base.items() if k in keep},
                           {k: v for k, v in times.items() if k in keep},
                           {k: v for k, v in origin.items() if k in keep})  # fmt: skip
    return out


def _bind_all(b: _Build, metric: str, cols, mf, outn) -> dict[str, str]:
    """The DuckDB type of the metric and of each column: MetricFlow's SQL for the metric
    grouped by every column at once, bound; column by column where MetricFlow refuses the whole
    (a column MetricFlow refuses alone is left out: it cannot be asked for)."""
    names = [n for n in cols if n != "metric_time"]
    types: dict[str, str] = {}
    try:
        got = b.bind(b.compile([metric], [mf[n] for n in names]))
        types = {n: got[outn[n]] for n in names} | {metric: got[metric]}
    except MetricRefused:
        for n in names:
            try:
                got = b.bind(b.compile([metric], [mf[n]]))
            except MetricRefused:
                continue
            types[n], types[metric] = got[outn[n]], got[metric]
        if metric not in types:
            types[metric] = b.bind(b.compile([metric]))[metric]
    if "metric_time" in cols and outn["metric_time"] in types:  # as at its default grain
        types["metric_time"] = types[outn["metric_time"]]
    return types


def _meta_iri(config) -> str:
    meta = getattr(config, "meta", None) or {}
    return str(meta.get("concilium", "")) if isinstance(meta, dict) else ""


def _iri(node: dict) -> str:
    return str(((node.get("config") or {}).get("meta") or {}).get("concilium", ""))
