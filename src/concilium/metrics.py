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

from dataclasses import dataclass, field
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
    """The metrics of one built dbt project (``concilium build``), read-only."""

    @classmethod
    def open(cls, dbt_dir: Path, model: Path | None = None) -> MetricService:
        """Open a build: its MetricFlow semantic manifest and its warehouse, read-only.

        ``model`` is the model file to check the project against (``model check --dbt``); while
        the check fails, :meth:`query` refuses everything and :meth:`tables` lists nothing."""
        raise NotImplementedError

    def tables(self) -> list[MetricTable]:
        """Every metric the model declares, as a table (no personal column)."""
        raise NotImplementedError

    def query(self, q: MetricQuery) -> MetricResult:
        """MetricFlow's answer to ``q`` on the build; :class:`MetricRefused` if not allowed."""
        raise NotImplementedError

    def reload(self) -> bool:
        """Switch to a newer build if ``concilium build`` has finished one; True if it did."""
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError
