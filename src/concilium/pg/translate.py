"""The tool's SQL read into a :class:`~concilium.metrics.MetricQuery`, or refused.

The rule (the owner's, issue #57): **MetricFlow writes every statement that runs on the
warehouse.** This module only *reads* the SQL a tool sends: which metric, grouped by which
dimensions (with the grain from ``date_trunc`` or a ``metric_time__<grain>`` column), filtered
how (rendered in MetricFlow's where syntax), in which order, how many rows. What cannot be said
as a metric query is refused with a PostgreSQL error naming the reason; nothing is computed
here.

Each metric is a table in the schema ``metrics`` (``MetricTable``): its value column, named like
the metric, and the columns it can be grouped by. A tool may write the metric bare, in
``MEASURE()``, or in the aggregate that gives the metric itself at the query's grouping:
``SUM`` for an additive metric, ``AVG`` for a non-additive one (an average, a ratio, a distinct
count), which is never re-aggregated. ``COUNT`` is refused (a metric table has no rows to
count), and so is any other aggregate.

Nested SELECTs (Power BI folds every step into one) are first flattened with SQLGlot's
optimizer (qualify, pushdown_projections, merge_subqueries); then an outer SELECT that only
renames, filters, orders or limits its subquery's columns is folded into it. An aggregate over
an aggregate is a re-aggregation, and is refused.

Filters are rendered in a small, engine-neutral subset of SQL: comparisons, IN, BETWEEN,
IS [NOT] NULL, LIKE, AND, OR, NOT; column references as MetricFlow's
``{{ Dimension('x') }}``, ``{{ Entity('x') }}``, ``{{ TimeDimension('x', 'grain') }}`` and, in
HAVING, ``{{ Metric('m', group_by=[...]) }}``; literals as strings, numbers, booleans, NULL,
``DATE '...'`` and ``TIMESTAMP '...'``. A string compared with a time column becomes a date or
timestamp literal (what PostgreSQL does with an untyped literal). ``CURRENT_DATE``, ``NOW()``,
``TO_TIMESTAMP('...', 'format')`` and ``... ± INTERVAL '...'`` of them are constants, folded into
literals when the query is read.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.merge_subqueries import merge_subqueries
from sqlglot.optimizer.pushdown_projections import pushdown_projections
from sqlglot.optimizer.qualify import qualify

from ..metrics import Column, GroupBy, MetricQuery, MetricTable, Order
from .errors import (
    INVALID_DATETIME,
    SYNTAX_ERROR,
    UNDEFINED_COLUMN,
    UNDEFINED_TABLE,
    PgError,
    refused,
)
from .pgtypes import CAST_TYPES, COLUMN_TYPE_OID, NUMERIC, Field, parse_timestamp

SCHEMA = "metrics"
GRAINS = ("day", "week", "month", "quarter", "year")
_GRAIN_RANK = {g: i for i, g in enumerate(GRAINS)}
_SQLGLOT_TYPE = {
    "text": "TEXT", "integer": "BIGINT", "decimal": "DECIMAL", "float": "DOUBLE",
    "date": "DATE", "timestamp": "TIMESTAMP", "boolean": "BOOLEAN",
}  # fmt: skip
_SAFE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_JINJA = re.compile(r"\{\{|\}\}|\{%|%\}|\{#|#\}")


@dataclass(frozen=True)
class Out:
    """One column of the answer: its label, the table column (or the metric) it shows, and the
    type a CAST in the projection asked for."""

    label: str
    column: Column
    cast: int | None = None  # a PostgreSQL type OID

    @property
    def source(self) -> str:
        return self.column.name

    def field(self) -> Field:
        if self.cast is not None:
            return Field(self.label, self.cast)
        return Field(self.label, COLUMN_TYPE_OID.get(self.column.type, 25))


@dataclass
class Plan:
    """The metric query a statement asks for, and how to lay its rows out for the tool."""

    table: MetricTable
    query: MetricQuery
    outs: list[Out] = field(default_factory=list)

    def fields(self) -> list[Field]:
        return [o.field() for o in self.outs]


# ----------------------------------------------------------------------------- which tables


def metric_table_refs(tree: exp.Expression, tables: Mapping[str, MetricTable]) -> list[exp.Table]:
    """The references to the ``metrics`` schema (or to a metric table by its bare name)."""
    out = []
    for t in tree.find_all(exp.Table):
        if not isinstance(t.this, exp.Identifier):
            continue
        db = (t.db or "").lower()
        if db == SCHEMA or (not db and t.name.lower() in tables):
            out.append(t)
    return out


def time_base(c: Column) -> str:
    """The time dimension a time column shows: ``metric_time`` for ``metric_time__month``."""
    if c.grain and c.name.endswith(f"__{c.grain}"):
        return c.name[: -len(c.grain) - 2]
    return c.name


def group_by_item(c: Column) -> GroupBy:
    """What to group by for a column, named so that the result column and an ORDER BY of it
    carry the column's name: a bare time column (``metric_time``) at its own grain, with no
    grain given (MetricFlow's default for the metric); ``metric_time__month`` or
    ``date_trunc('month', metric_time)`` as ``GroupBy('metric_time', 'month')``."""
    if c.kind == "time" and c.grain and c.name != time_base(c):
        return GroupBy(time_base(c), c.grain)
    return GroupBy(c.name)


def _schema(tables: Mapping[str, MetricTable]) -> dict:
    return {
        SCHEMA: {
            t.name: {c.name: _SQLGLOT_TYPE.get(c.type, "TEXT") for c in t.columns}
            for t in tables.values()
        }
    }


def _from(sel: exp.Select) -> exp.Expression | None:
    f = sel.args.get("from_") or sel.args.get("from")
    return f.this if f is not None else None


def _list(tables: Mapping[str, MetricTable]) -> str:
    return ", ".join(sorted(tables)) or "(none)"


# ----------------------------------------------------------------------------- the entry point


def translate(tree: exp.Expression, tables: Mapping[str, MetricTable]) -> Plan:
    """The metric query ``tree`` (one parsed SELECT, parameters bound) asks for."""
    refs = metric_table_refs(tree, tables)
    for r in refs:
        if r.name.lower() not in tables:
            raise PgError(
                f'relation "{SCHEMA}.{r.name}" does not exist',
                UNDEFINED_TABLE,
                f"the metrics are {_list(tables)}; a metric the model does not declare is "
                "not a table",
            )
    if tree.find(exp.With) is not None or isinstance(tree, exp.With):
        raise refused("WITH (a CTE) does not map to a metric query", "select from one metric table")
    if not isinstance(tree, exp.Select):
        raise refused(
            "only one SELECT maps to a metric query (no UNION, INTERSECT or EXCEPT)",
            "ask for each metric in its own query",
        )
    if len({r.name.lower() for r in refs}) != 1 or len(refs) != 1:
        raise refused(
            "a query reads one metric table once: no joins or unions of metric tables",
            "ask for each metric in its own query; MetricFlow joins dimensions itself",
        )
    for t in tree.find_all(exp.Table):
        if t not in refs:
            raise refused(
                f"{t.sql('postgres')} is not a metric table: a metric query reads only "
                f"{SCHEMA}.<metric>"
            )
    if tree.find(exp.Join) is not None:
        raise refused("joins do not map to a metric query", "MetricFlow joins dimensions itself")
    if tree.find(exp.Window) is not None:
        raise refused("window functions do not map to a metric query")
    for s in tree.find_all(exp.Select):
        if s.args.get("locks"):
            raise PgError("cannot lock rows in a read-only gateway (FOR UPDATE/SHARE)", "25006")
        if s.args.get("into"):
            raise PgError("SELECT INTO writes a table: the gateway is read-only", "25006")
        d = s.args.get("distinct")
        if d is not None and d.args.get("on") is not None:
            raise refused("DISTINCT ON does not map to a metric query")
    table = tables[refs[0].name.lower()]
    sel = _flatten(tree, refs[0], tables, table)
    return _Reader(table).read(sel)


def _flatten(
    tree: exp.Select, ref: exp.Table, tables: Mapping[str, MetricTable], table: MetricTable
) -> exp.Select:
    t = tree.copy()
    for r in t.find_all(exp.Table):  # every reference as metrics.<name>, no database part
        r.set("db", exp.to_identifier(SCHEMA))
        r.set("catalog", None)
    try:
        t = qualify(t, schema=_schema(tables), dialect="postgres", validate_qualify_columns=True)
        t = merge_subqueries(pushdown_projections(t))
    except sqlglot.errors.OptimizeError as e:
        text = str(e)
        m = re.search(r"Column '([^']+)' could not be resolved", text)
        if m:
            name = m.group(1).split(".")[-1].strip('"')
            raise PgError(
                f'column "{name}" does not exist in {SCHEMA}.{table.name}',
                UNDEFINED_COLUMN,
                f"its columns are {', '.join(c.name for c in table.columns)}; a column the "
                "model does not declare, or keeps personal, is never a column of a metric",
            ) from None
        raise refused(f"the gateway cannot read this query: {text.splitlines()[0]}") from None
    while isinstance(t, exp.Select) and isinstance(_from(t), exp.Subquery):
        t = _fold(t)
    if not isinstance(t, exp.Select) or not isinstance(_from(t), exp.Table):
        raise refused("the query reads a subquery the gateway could not fold into a metric query")
    return t


def _fold(outer: exp.Select) -> exp.Select:
    """An outer SELECT over one subquery that only renames, filters, orders or limits its
    columns, folded into the subquery."""
    sub = _from(outer)
    inner = sub.this
    own_aggs = [a for a in outer.find_all(exp.AggFunc) if a.parent_select is outer]
    if (
        not isinstance(inner, exp.Select)
        or outer.args.get("joins")
        or outer.args.get("group")
        or outer.args.get("having")
        or own_aggs
        or (inner.args.get("limit") is not None and outer.args.get("order") is not None)
        or (inner.args.get("limit") is not None and outer.args.get("where") is not None)
    ):
        raise refused(
            "the query aggregates (or filters) the result of an aggregate: a re-aggregation, "
            "which MetricFlow cannot do for the tool",
            "ask for the metric at the grouping you want",
        )
    alias = sub.alias_or_name
    by_name = {
        e.alias_or_name: (e.this if isinstance(e, exp.Alias) else e) for e in inner.expressions
    }

    def sub_col(node: exp.Expression) -> exp.Expression:
        if isinstance(node, exp.Column) and node.table == alias and node.name in by_name:
            return by_name[node.name].copy()
        return node

    new = inner.copy()
    new.set(
        "expressions",
        [
            exp.alias_(
                (e.this if isinstance(e, exp.Alias) else e).transform(sub_col),
                e.alias_or_name,
                quoted=True,
            )
            for e in outer.expressions
        ],
    )
    w = outer.args.get("where")
    if w is not None:
        cond = w.this.transform(sub_col)
        if cond.find(exp.AggFunc) is not None:
            old = new.args.get("having")
            new.set("having", exp.Having(this=exp.and_(old.this, cond) if old else cond))
        else:
            old = new.args.get("where")
            new.set("where", exp.Where(this=exp.and_(old.this, cond) if old else cond))
    if outer.args.get("order") is not None:
        new.set("order", outer.args["order"].transform(sub_col))
    if outer.args.get("offset") is not None:
        if new.args.get("offset") is not None:
            raise refused("OFFSET on an OFFSET is not a metric query")
        new.set("offset", outer.args["offset"])
    if outer.args.get("limit") is not None:
        lim = outer.args["limit"]
        if new.args.get("limit") is not None:
            a, b = _limit_value(new.args["limit"]), _limit_value(lim)
            values = [v for v in (a, b) if v is not None]
            lim = exp.Limit(expression=exp.Literal.number(min(values))) if values else None
        new.set("limit", lim)
    return new


def _limit_value(node: exp.Expression) -> int | None:
    e = node.args.get("count") if isinstance(node, exp.Fetch) else node.expression
    if e is None or isinstance(e, exp.Null):
        return None
    if isinstance(e, exp.Literal) and not e.is_string and re.fullmatch(r"\d+", e.this):
        return int(e.this)
    raise PgError(f"LIMIT {e.sql('postgres')}: a LIMIT is a whole number", SYNTAX_ERROR)


# ----------------------------------------------------------------------------- column names


def pg_label(e: exp.Expression) -> str:
    """A select item's name as PostgreSQL gives it: the alias, the column, the function."""
    if isinstance(e, exp.Alias):
        name = e.alias
        if not re.fullmatch(r"_col_\d+", name):
            return name
        e = e.this
    return _figure_name(e) or "?column?"


def _figure_name(e: exp.Expression) -> str | None:
    if isinstance(e, exp.Column):
        return e.name
    if isinstance(e, exp.Cast):
        return _figure_name(e.this) or e.to.sql("postgres").lower().split("(")[0]
    if isinstance(e, exp.Paren):
        return _figure_name(e.this)
    if _trunc(e) is not None:
        return "date_trunc"
    if isinstance(e, exp.Anonymous):
        return e.name.lower()
    if isinstance(e, exp.Case):
        return "case"
    if isinstance(e, exp.Func):
        return e.sql_name().lower()
    return None


def _trunc(node: exp.Expression) -> tuple[str, exp.Expression] | None:
    """date_trunc('<grain>', <expr>) in its SQLGlot forms: (grain, the expression)."""
    if isinstance(node, (exp.DateTrunc, exp.TimestampTrunc)) or (
        hasattr(exp, "DatetimeTrunc") and isinstance(node, exp.DatetimeTrunc)
    ):
        unit, arg = node.args.get("unit"), node.this
    elif isinstance(node, exp.Anonymous) and node.name.lower() == "date_trunc":
        if len(node.expressions) != 2:
            return None
        unit, arg = node.expressions
    else:
        return None
    if unit is None:
        return None
    u = unit.name if isinstance(unit, (exp.Var, exp.Literal, exp.Identifier)) else unit.sql()
    return u.strip("'").lower(), arg


def _strip_casts(e: exp.Expression) -> exp.Expression:
    while isinstance(e, (exp.Cast, exp.Paren)):
        e = e.this
    return e


def _cast_type(to: exp.DataType) -> int:
    name = to.sql("postgres").lower().split("(")[0].strip()
    name = name.removeprefix("pg_catalog.")
    if name not in CAST_TYPES:
        raise refused(
            f"CAST(... AS {name}) is not a type the gateway converts to",
            "cast to text, numeric, double precision, bigint, integer, date, timestamp or boolean",
        )
    return CAST_TYPES[name]


# ----------------------------------------------------------------------------- reading a SELECT


class _Reader:
    def __init__(self, table: MetricTable):
        self.t = table
        self.by_name = {c.name.lower(): c for c in table.columns}
        self.metric_col = next((c for c in table.columns if c.kind == "metric"), None)
        if self.metric_col is None:  # a table always has its value column; be safe
            self.metric_col = Column(table.name, "decimal", "metric")
        for c in table.columns:
            if not _SAFE_NAME.fullmatch(c.name):
                raise refused(f"the column name {c.name!r} cannot be used in a metric query")

    # -- columns
    def column(self, name: str) -> Column:
        c = self.by_name.get(name.lower())
        if c is None:
            raise PgError(
                f'column "{name}" does not exist in {SCHEMA}.{self.t.name}',
                UNDEFINED_COLUMN,
                f"its columns are {', '.join(c.name for c in self.t.columns)}",
            )
        return c

    def time_column(self, base: str, grain: str) -> Column | None:
        for c in self.t.columns:
            if c.kind == "time" and time_base(c) == base and (c.grain or "day") == grain:
                return c
        return None

    def dimension(self, e: exp.Expression) -> Column | None:
        """A group-by item: a column of the table, or date_trunc of a time column."""
        e = _strip_casts(e)
        u = _trunc(e)
        if u is not None:
            grain, arg = u
            arg = _strip_casts(arg)
            c = self.column(arg.name) if isinstance(arg, exp.Column) else None
            if c is None or c.kind != "time":
                raise refused(
                    f"{e.sql('postgres')}: date_trunc of a time column of "
                    f"{SCHEMA}.{self.t.name} only"
                )
            if grain not in GRAINS:
                raise refused(
                    f"date_trunc('{grain}', ...): MetricFlow's grains are {', '.join(GRAINS)}"
                )
            if _GRAIN_RANK[grain] < _GRAIN_RANK.get(c.grain or "day", 0):
                raise refused(f"{c.name} is by {c.grain}: date_trunc('{grain}') is finer")
            g = self.time_column(time_base(c), grain)
            if g is None:
                raise refused(f"{time_base(c)} has no {grain} grain in {SCHEMA}.{self.t.name}")
            return g
        if isinstance(e, exp.Column):
            c = self.column(e.name)
            return None if c.kind == "metric" else c
        return None

    def metric(self, e: exp.Expression) -> bool:
        """Whether ``e`` is the metric itself: bare, in MEASURE(), or in the aggregate that
        matches its kind. Refuses what would re-aggregate it."""
        e = _strip_casts(e)
        name = self.t.name
        if isinstance(e, exp.Column):
            return self.column(e.name).kind == "metric"
        fn = None
        if isinstance(e, exp.AggFunc):
            fn = e.sql_name().lower()
            arg = e.this
        elif isinstance(e, exp.Anonymous) and e.name.lower() == "measure":
            fn, arg = "measure", (e.expressions[0] if len(e.expressions) == 1 else None)
        else:
            return False
        if isinstance(e, exp.Count) or fn == "count":
            raise refused(
                f"COUNT over {SCHEMA}.{name} counts rows, which a metric table does not have",
                f"ask for the metric: {'SUM' if self.t.additive else 'AVG'}({name}) or "
                f"MEASURE({name})",
            )
        if isinstance(arg, exp.Distinct):
            raise refused(f"{fn.upper()}(DISTINCT ...) would re-aggregate {name}")
        inner = _strip_casts(arg) if arg is not None else None
        if not isinstance(inner, exp.Column) or self.column(inner.name).kind != "metric":
            what = inner.sql("postgres") if inner is not None else "nothing"
            raise refused(
                f"{e.sql('postgres')}: an aggregate in a metric query is over the metric "
                f"{name}, not over {what}",
                "group by the dimensions instead; MetricFlow computes the metric",
            )
        allowed = {"measure", "sum"} if self.t.additive else {"measure", "avg"}
        if fn not in allowed:
            kind = (
                "additive"
                if self.t.additive
                else "not additive (an average, a ratio or a distinct count)"
            )
            want = f"SUM({name})" if self.t.additive else f"AVG({name})"
            raise refused(
                f"{name} is {kind}: {fn.upper()}({name}) would re-aggregate it",
                f"write {want} or MEASURE({name}): either is the metric itself at the "
                "query's grouping",
            )
        return True

    # -- the SELECT
    def read(self, sel: exp.Select) -> Plan:
        if sel.args.get("joins") or not isinstance(_from(sel), exp.Table):
            raise refused(
                "the query reads a subquery the gateway could not fold into a metric query"
            )
        outs: list[Out] = []
        group: list[Column] = []
        labels: dict[str, Column] = {}
        has_metric = False
        for e in sel.expressions:
            label = pg_label(e)
            item = e.this if isinstance(e, exp.Alias) else e
            cast = None
            if isinstance(item, exp.Cast):
                cast = _cast_type(item.to)
            d = self.dimension(item)
            if d is not None:
                if d not in group:
                    group.append(d)
                outs.append(Out(label, d, cast))
            elif self.metric(item):
                has_metric = True
                outs.append(Out(label, self.metric_col, cast))
            else:
                raise refused(
                    f"{item.sql('postgres')} is neither a dimension, date_trunc of a time "
                    f"column, nor the metric {self.t.name}: MetricFlow cannot compute it here",
                    "select dimensions and the metric; EXTRACT and other expressions are not "
                    "part of a metric query",
                )
            labels.setdefault(label.lower(), outs[-1].column)
            if isinstance(e, exp.Alias):
                labels.setdefault(e.alias.lower(), outs[-1].column)
        for g in (sel.args.get("group") or exp.Group()).expressions:
            if isinstance(g, exp.Literal) and not g.is_string:  # GROUP BY 1
                i = int(g.this)
                if not 1 <= i <= len(outs):
                    raise PgError(f"GROUP BY position {i} is not in select list", SYNTAX_ERROR)
                if outs[i - 1].column.kind == "metric":
                    raise refused("GROUP BY the metric: group by dimensions only")
                continue
            d = self.dimension(g)
            if d is None:
                raise refused(
                    f"GROUP BY {g.sql('postgres')}: group by a dimension or date_trunc of a "
                    "time column"
                )
            if d not in group:
                group.append(d)
        if not has_metric and not group:
            raise refused(f"select the metric {self.t.name} or a dimension")

        where: list[str] = []
        if sel.args.get("where") is not None:
            where += self.filters(sel.args["where"].this, group, labels, in_having=False)
        if sel.args.get("having") is not None:
            where += self.filters(sel.args["having"].this, group, labels, in_having=True)

        order: list[Order] = []
        for o in (sel.args.get("order") or exp.Order()).expressions:
            e = o.this
            if isinstance(e, exp.Literal) and not e.is_string:
                i = int(e.this)
                if not 1 <= i <= len(outs):
                    raise PgError(f"ORDER BY position {i} is not in select list", SYNTAX_ERROR)
                c = outs[i - 1].column
            elif isinstance(e, exp.Column) and not e.table and e.name.lower() in labels:
                c = labels[e.name.lower()]
            else:
                d = self.dimension(e)
                if d is not None:
                    c = d
                elif self.metric(e):
                    c = self.metric_col
                else:
                    raise refused(
                        f"ORDER BY {e.sql('postgres')}: order by an output column, a dimension "
                        "or the metric"
                    )
            if c.kind != "metric" and c not in group:
                raise refused(
                    f"ORDER BY {c.name}: it is not in the select list or GROUP BY",
                    "ordering by another dimension would change the grouping",
                )
            if c.kind == "metric" and not has_metric:
                raise refused(f"ORDER BY {self.t.name}: the metric is not selected")
            order.append(Order(c.name, bool(o.args.get("desc"))))

        limit = None
        if sel.args.get("limit") is not None:
            limit = _limit_value(sel.args["limit"])
        off = sel.args.get("offset")
        if off is not None:
            v = off.expression
            if not (isinstance(v, exp.Literal) and not v.is_string and int(v.this) == 0):
                raise refused(
                    "OFFSET is not part of a metric query (MetricFlow has LIMIT only)",
                    "ask for the rows with LIMIT and page in the tool",
                )
        # one group-by per time dimension and grain: metric_time (at its grain, day) and
        # metric_time__day are one MetricFlow column, and both outputs read it
        items: list[GroupBy] = []
        seen: set[tuple[str, str | None]] = set()
        for c in group:
            g = group_by_item(c)
            key = (time_base(c), c.grain) if c.kind == "time" else (c.name, None)
            if key not in seen:
                seen.add(key)
                items.append(g)
        # a dimension alone (a tool's filter list, SELECT DISTINCT) is asked with the metric
        # and the metric's column left out: the values the metric table has, from MetricFlow
        q = MetricQuery(
            metrics=(self.t.name,),
            group_by=tuple(items),
            where=tuple(where),
            order_by=tuple(order),
            limit=limit,
        )
        return Plan(self.t, q, outs)

    # -- filters
    def filters(
        self,
        cond: exp.Expression,
        group: list[Column],
        labels: dict[str, Column],
        *,
        in_having: bool,
    ) -> list[str]:
        parts = _conjuncts(cond)
        r = _FilterRenderer(self, group, labels, in_having)
        return [r.condition(p) for p in parts]


def _conjuncts(e: exp.Expression) -> list[exp.Expression]:
    while isinstance(e, exp.Paren):
        e = e.this
    if isinstance(e, exp.And):
        return _conjuncts(e.this) + _conjuncts(e.expression)
    return [e]


_CMP = {exp.EQ: "=", exp.NEQ: "<>", exp.GT: ">", exp.GTE: ">=", exp.LT: "<", exp.LTE: "<="}
_UNITS = {"day": "days", "days": "days", "week": "weeks", "weeks": "weeks", "hour": "hours",
          "hours": "hours", "minute": "minutes", "minutes": "minutes", "second": "seconds",
          "seconds": "seconds", "month": "months", "months": "months", "mon": "months",
          "year": "years", "years": "years"}  # fmt: skip


@dataclass
class _Lit:
    """A constant: its value (str, int, Decimal, float, bool, None, date, datetime)."""

    value: object


class _FilterRenderer:
    def __init__(
        self, reader: _Reader, group: list[Column], labels: dict[str, Column], having: bool
    ):
        self.r = reader
        self.group = group
        self.labels = labels
        self.having = having

    # a whole condition
    def condition(self, e: exp.Expression) -> str:
        if isinstance(e, exp.Paren):
            return "(" + self.condition(e.this) + ")"
        if isinstance(e, exp.And):
            return f"({self.condition(e.this)} AND {self.condition(e.expression)})"
        if isinstance(e, exp.Or):
            return f"({self.condition(e.this)} OR {self.condition(e.expression)})"
        if isinstance(e, exp.Not):
            return f"NOT ({self.condition(e.this)})"
        neg = "NOT " if e.args.get("negate") else ""
        for cls, op in _CMP.items():
            if type(e) is cls:
                a, b = e.this, e.expression
                ta, tb = self.time_of(a), self.time_of(b)
                return f"{self.operand(a, tb)} {op} {self.operand(b, ta)}"
        if isinstance(e, exp.Is):
            if not isinstance(e.expression, exp.Null):
                raise refused(f"{e.sql('postgres')}: only IS [NOT] NULL is supported in a filter")
            return f"{self.operand(e.this, None)} IS {neg}NULL"
        if isinstance(e, exp.In):
            if e.args.get("query") is not None or e.args.get("unnest") is not None:
                raise refused("IN (SELECT ...) does not map to a metric query")
            t = self.time_of(e.this)
            items = ", ".join(self.literal(x, t) for x in e.expressions)
            return f"{self.operand(e.this, None)} {neg}IN ({items})"
        if isinstance(e, exp.Between):
            t = self.time_of(e.this)
            return (
                f"{self.operand(e.this, None)} {neg}BETWEEN {self.literal(e.args['low'], t)} "
                f"AND {self.literal(e.args['high'], t)}"
            )
        if isinstance(e, exp.Like):
            pat = self.literal(e.expression, None)
            if e.args.get("escape") is not None:
                raise refused("LIKE ... ESCAPE is not supported in a filter")
            return f"{self.operand(e.this, None)} {neg}LIKE {pat}"
        if isinstance(e, exp.Escape):
            raise refused("LIKE ... ESCAPE is not supported in a filter")
        if isinstance(e, exp.ILike):
            raise refused(
                "ILIKE is not in every engine MetricFlow writes for",
                "use LIKE, or = with the exact value",
            )
        if isinstance(e, exp.Boolean):
            return "TRUE" if e.this else "FALSE"
        if isinstance(e, exp.Column):
            c = self.r.dimension(e)
            if c is not None and c.type == "boolean":
                return self.ref(c)
        raise refused(
            f"{e.sql('postgres')}: a filter is comparisons, IN, BETWEEN, IS NULL and LIKE on "
            "dimensions and constants, with AND, OR and NOT"
        )

    def time_of(self, e: exp.Expression) -> Column | None:
        try:
            c = self.r.dimension(e) if not _constant(e) else None
        except PgError:
            return None
        return c if c is not None and c.kind == "time" else None

    # a column, the metric or a constant
    def operand(self, e: exp.Expression, other_time: Column | None) -> str:
        if _constant(e):
            return self.literal(e, other_time)
        inner = _strip_casts(e)
        if (
            isinstance(inner, exp.Column)
            and not inner.table
            and inner.name.lower() in self.labels
            and inner.name.lower() not in self.r.by_name
        ):
            c = self.labels[inner.name.lower()]  # an output alias (HAVING s > 10)
            if c.kind == "metric":
                return self.metric_ref()
            return self.ref(c)
        d = self.r.dimension(e)
        if d is not None:
            return self.ref(d)
        if self.r.metric(e):
            return self.metric_ref()
        raise refused(
            f"{e.sql('postgres')}: a filter compares dimensions (or, in HAVING, the metric) "
            "with constants"
        )

    def ref(self, c: Column) -> str:
        if c.kind == "entity":
            return f"{{{{ Entity('{c.name}') }}}}"
        if c.kind == "time":
            return f"{{{{ TimeDimension('{time_base(c)}', '{c.grain or 'day'}') }}}}"
        return f"{{{{ Dimension('{c.name}') }}}}"

    def metric_ref(self) -> str:
        name = self.r.t.name
        if not self.having:
            raise refused(
                f"a filter on the metric {name} goes in HAVING, not WHERE",
                f"HAVING SUM({name}) > ... with GROUP BY an entity",
            )
        entities = [c.name for c in self.group]
        if not entities or any(c.kind != "entity" for c in self.group):
            ents = [c.name for c in self.r.t.columns if c.kind == "entity"]
            raise refused(
                f"a filter on the metric {name} works when the query is grouped by entities "
                "only: MetricFlow computes the metric per entity for the filter",
                f"group by {' or '.join(ents) or 'an entity'} to filter on {name}",
            )
        return f"{{{{ Metric('{name}', group_by={entities!r}) }}}}"

    def literal(self, e: exp.Expression, time: Column | None) -> str:
        if not _constant(e):
            raise refused(f"{e.sql('postgres')}: expected a constant")
        v = _evaluate(e)
        if time is not None and isinstance(v, str):
            when = parse_timestamp(v)
            if when is None:
                raise PgError(
                    f'invalid input syntax for type timestamp: "{v}"',
                    INVALID_DATETIME,
                    f"{time.name} is a time column: compare it with a date like '2026-06-01'",
                )
            v = when
        return _render(v)


def _constant(e: exp.Expression) -> bool:
    if isinstance(e, (exp.Literal, exp.Null, exp.Boolean)):
        return True
    if isinstance(e, (exp.Neg, exp.Paren)):
        return _constant(e.this)
    if isinstance(e, exp.Cast):
        return _constant(e.this)
    if isinstance(e, (exp.CurrentDate, exp.CurrentTimestamp)) or (
        hasattr(exp, "Localtimestamp") and isinstance(e, exp.Localtimestamp)
    ):
        return True
    if isinstance(e, exp.Anonymous) and e.name.lower() in ("now", "localtimestamp"):
        return not e.expressions
    if isinstance(e, (exp.StrToTime, exp.StrToDate)):
        return _constant(e.this) and _constant(e.args.get("format"))
    if isinstance(e, exp.Interval):
        return True
    if isinstance(e, (exp.Add, exp.Sub)):
        return _constant(e.this) and _constant(e.expression)
    if _trunc(e) is not None:
        return _constant(_trunc(e)[1])
    return False


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC).replace(tzinfo=None)


def _evaluate(e: exp.Expression) -> object:
    """A constant's value; the clock is UTC (the gateway's TimeZone)."""
    if isinstance(e, exp.Paren):
        return _evaluate(e.this)
    if isinstance(e, exp.Null):
        return None
    if isinstance(e, exp.Boolean):
        return bool(e.this)
    if isinstance(e, exp.Literal):
        if e.is_string:
            return e.this
        text = e.this
        if re.fullmatch(r"\d+", text):
            return int(text)
        try:
            return Decimal(text)
        except ArithmeticError:
            raise PgError(f"invalid number {text}", SYNTAX_ERROR) from None
    if isinstance(e, exp.Neg):
        v = _evaluate(e.this)
        if isinstance(v, (int, Decimal, float)) and not isinstance(v, bool):
            return -v
        raise refused(f"{e.sql('postgres')}: minus of a non-number")
    if isinstance(e, exp.Cast):
        v = _evaluate(e.this)
        oid = _cast_type(e.to)
        return _coerce(v, oid, e)
    if isinstance(e, exp.CurrentDate):
        return _now().date()
    if isinstance(e, (exp.CurrentTimestamp, exp.Anonymous)) or (
        hasattr(exp, "Localtimestamp") and isinstance(e, exp.Localtimestamp)
    ):
        return _now()
    if isinstance(e, (exp.StrToTime, exp.StrToDate)):
        text, fmt = _evaluate(e.this), _evaluate(e.args["format"])
        if not isinstance(text, str) or not isinstance(fmt, str):
            raise refused(f"{e.sql('postgres')}: expected a string and a format")
        try:
            when = dt.datetime.strptime(text, fmt)
        except ValueError:
            raise PgError(
                f'"{text}" does not match the format of {e.sql("postgres")}', INVALID_DATETIME
            ) from None
        return when.date() if isinstance(e, exp.StrToDate) else when
    if isinstance(e, exp.Interval):
        return _interval(e)
    if isinstance(e, (exp.Add, exp.Sub)):
        a, b = _evaluate(e.this), _evaluate(e.expression)
        if isinstance(a, str):
            a = parse_timestamp(a) or a
        if isinstance(a, (dt.date, dt.datetime)) and isinstance(b, _Delta):
            return b.apply(a, -1 if isinstance(e, exp.Sub) else 1)
        if (
            isinstance(b, (dt.date, dt.datetime))
            and isinstance(a, _Delta)
            and isinstance(e, exp.Add)
        ):
            return a.apply(b, 1)
        raise refused(f"{e.sql('postgres')}: only a date ± an interval is folded")
    u = _trunc(e)
    if u is not None:
        grain, arg = u
        v = _evaluate(arg)
        if isinstance(v, str):
            v = parse_timestamp(v) or v
        if not isinstance(v, (dt.date, dt.datetime)) or grain not in GRAINS:
            raise refused(f"{e.sql('postgres')}: date_trunc of a date by {', '.join(GRAINS)}")
        return _truncate(v, grain)
    raise refused(f"{e.sql('postgres')}: not a constant the gateway reads")


def _coerce(v: object, oid: int, e: exp.Expression) -> object:
    from . import pgtypes as t

    if v is None:
        return None
    if oid in (t.DATE, t.TIMESTAMP, t.TIMESTAMPTZ):
        if isinstance(v, str):
            when = parse_timestamp(v)
            if when is None:
                raise PgError(f'invalid input syntax for type date: "{v}"', INVALID_DATETIME)
            v = when
        if not isinstance(v, (dt.date, dt.datetime)):
            raise refused(f"{e.sql('postgres')}: not a date")
        if oid == t.DATE:
            return v.date() if isinstance(v, dt.datetime) else v
        return v if isinstance(v, dt.datetime) else dt.datetime(v.year, v.month, v.day)
    if oid in (t.TEXT, t.VARCHAR):
        return v if isinstance(v, str) else _render(v).strip("'")
    if oid in (t.INT2, t.INT4, t.INT8, t.NUMERIC, t.FLOAT4, t.FLOAT8):
        try:
            d = Decimal(str(v))
        except ArithmeticError:
            raise PgError(f'invalid input syntax for a number: "{v}"', "22P02") from None
        return int(d) if oid in (t.INT2, t.INT4, t.INT8) and d == d.to_integral_value() else d
    if oid == t.BOOL:
        if isinstance(v, bool):
            return v
        return str(v).strip().lower() in ("t", "true", "1", "yes", "on")
    return v


@dataclass
class _Delta:
    months: int = 0
    seconds: float = 0

    def apply(self, when: dt.date | dt.datetime, sign: int) -> dt.date | dt.datetime:
        base = (
            when if isinstance(when, dt.datetime) else dt.datetime(when.year, when.month, when.day)
        )
        m = base.month - 1 + sign * self.months
        year, month = base.year + m // 12, m % 12 + 1
        import calendar

        day = min(base.day, calendar.monthrange(year, month)[1])
        out = base.replace(year=year, month=month, day=day) + dt.timedelta(
            seconds=sign * self.seconds
        )
        return out


def _interval(e: exp.Interval) -> _Delta:
    text = e.this.name if isinstance(e.this, exp.Expression) else str(e.this)
    unit = e.args.get("unit")
    if unit is not None:
        text = f"{text} {unit.name if isinstance(unit, exp.Expression) else unit}"
    d = _Delta()
    tokens = text.replace(",", " ").split()
    if len(tokens) % 2:
        raise refused(f"INTERVAL '{text}': the gateway reads '<n> <unit>' intervals")
    for n, u in zip(tokens[::2], tokens[1::2], strict=True):
        try:
            k = float(n)
        except ValueError:
            raise refused(f"INTERVAL '{text}': the gateway reads '<n> <unit>' intervals") from None
        unit_name = _UNITS.get(u.lower())
        if unit_name is None:
            raise refused(f"INTERVAL '{text}': unit {u} is not supported")
        if unit_name in ("months", "years"):
            if k != int(k):
                raise refused(f"INTERVAL '{text}': whole months and years only")
            d.months += int(k) * (12 if unit_name == "years" else 1)
        else:
            d.seconds += k * {"days": 86400, "weeks": 604800, "hours": 3600, "minutes": 60,
                              "seconds": 1}[unit_name]  # fmt: skip
    return d


def _truncate(v: dt.date | dt.datetime, grain: str) -> dt.datetime:
    d = v if isinstance(v, dt.datetime) else dt.datetime(v.year, v.month, v.day)
    d = d.replace(hour=0, minute=0, second=0, microsecond=0)
    if grain == "week":
        return d - dt.timedelta(days=d.weekday())
    if grain == "month":
        return d.replace(day=1)
    if grain == "quarter":
        return d.replace(month=(d.month - 1) // 3 * 3 + 1, day=1)
    if grain == "year":
        return d.replace(month=1, day=1)
    return d


def _render(v: object) -> str:
    """A constant in engine-neutral SQL; strings never carry template markers."""
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, (Decimal, float)):
        d = Decimal(str(v))
        if not d.is_finite():
            raise refused("a filter compares with a number that is not finite")
        return format(d, "f")
    if isinstance(v, dt.datetime):
        return f"TIMESTAMP '{v.isoformat(sep=' ')}'"
    if isinstance(v, dt.date):
        return f"DATE '{v.isoformat()}'"
    s = str(v)
    if _JINJA.search(s):
        raise refused(
            "a string in a filter may not contain {{, }}, {%, %}, {# or #}: MetricFlow reads "
            "them as its template syntax"
        )
    if "\x00" in s:
        raise refused("a string in a filter may not contain a NUL character")
    return "'" + s.replace("'", "''") + "'"


# ----------------------------------------------------------------------------- the answer


def convert(value: object, oid: int | None) -> object:
    """A value converted to the type a CAST in the projection asked for (wire level only)."""
    from . import pgtypes as t

    if value is None or oid is None:
        return value
    if (
        oid in (t.TIMESTAMP, t.TIMESTAMPTZ)
        and isinstance(value, dt.date)
        and not isinstance(value, dt.datetime)
    ):
        return dt.datetime(value.year, value.month, value.day)
    if oid == t.DATE and isinstance(value, dt.datetime):
        return value.date()
    if oid in (t.TEXT, t.VARCHAR):
        return t.text_value(value, t.TEXT)
    if oid == NUMERIC:
        return value if isinstance(value, Decimal) else Decimal(str(value))
    if oid in (t.FLOAT4, t.FLOAT8):
        return float(value)
    if oid in (t.INT2, t.INT4, t.INT8):  # PostgreSQL rounds half away from zero
        return int(Decimal(str(value)).to_integral_value(ROUND_HALF_UP))
    if oid == t.BOOL:
        return bool(value)
    return value
