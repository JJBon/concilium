"""A fake MetricService for the PostgreSQL gateway's tests (made-up data only).

Three metric tables shaped like the library example's (``late_fees``, ``average_loan_days``,
``loans_per_month``), answered from a handful of made-up rows; every query it gets is recorded,
so a test checks what the gateway asked MetricFlow for. It evaluates nothing of the filters:
a test that needs rows for a filter gives them in ``answers``.
"""

from __future__ import annotations

import datetime as dt
import threading
from decimal import Decimal
from importlib.util import find_spec as _find_spec
from shutil import which as _which

from concilium.metrics import Column, MetricQuery, MetricRefused, MetricResult, MetricTable

GRAINS = ("week", "month", "quarter", "year")


def _dims(metric: str) -> tuple[Column, ...]:
    return (
        Column("member", "text", "entity", description="The library member"),
        Column("item", "text", "entity"),
        Column("item__item_code", "text", "dimension"),
        Column("loan__loan_id", "text", "dimension"),
        Column("loan__loaned_on", "date", "time", grain="day"),
        Column("member__joined_on", "date", "time", grain="day"),
        Column("member__name", "text", "dimension", description="The member's name"),
        Column("member__signed_up_on", "date", "time", grain="day"),
        Column("metric_time", "timestamp", "time", grain="day"),
        *(Column(f"metric_time__{g}", "timestamp", "time", grain=g) for g in GRAINS),
    )


TABLES = [
    MetricTable(
        "late_fees",
        "Late fees charged, in euros",
        (Column("late_fees", "decimal", "metric", description="Late fees, euros"), *_dims("")),
        additive=True,
        iri="https://example.org/library#late_fees",
    ),
    MetricTable(
        "average_loan_days",
        "Average length of a loan, in days",
        (Column("average_loan_days", "decimal", "metric"), *_dims("")),
        additive=False,
    ),
    MetricTable(
        "loans_per_month",
        "Loans started",
        (Column("loans_per_month", "integer", "metric"), *_dims("")),
        additive=True,
    ),
]

MEMBERS = [("m1", "Ada Fernwood", Decimal("10.50")), ("m2", "Bo Quill", Decimal("7.25")),
           ("m3", "Cy Marsh", Decimal("7.00"))]  # fmt: skip


def _value(name: str, i: int):
    if name in ("member",):
        return MEMBERS[i % 3][0]
    if name == "member__name":
        return MEMBERS[i % 3][1]
    if name.startswith("metric_time"):
        return dt.datetime(2026, 1 + i, 1)
    if name in ("loan__loaned_on", "member__joined_on", "member__signed_up_on"):
        return dt.date(2026, 1 + i, 2)
    return f"{name}-{i}"


class FakeService:
    """Answers each MetricQuery with up to three rows, recording the queries."""

    def __init__(self, tables: list[MetricTable] | None = None):
        self._tables = list(tables if tables is not None else TABLES)
        self.queries: list[MetricQuery] = []
        self.reloads = 0
        self.new_build = False  # set to make the next reload() switch
        self.answers: dict[MetricQuery, MetricResult] = {}
        self.refuse: dict[str, MetricRefused] = {}  # metric name -> refusal
        self.delay = 0.0  # seconds each query takes (for cancel tests)
        self.lock = threading.Lock()
        self.closed = False

    def tables(self) -> list[MetricTable]:
        return list(self._tables)

    def reload(self) -> bool:
        with self.lock:
            self.reloads += 1
            if self.new_build:
                self.new_build = False
                return True
            return False

    def query(self, q: MetricQuery) -> MetricResult:
        with self.lock:
            self.queries.append(q)
        if self.delay:
            import time

            time.sleep(self.delay)
        for m in q.metrics:
            if m in self.refuse:
                raise self.refuse[m]
        if q in self.answers:
            return self.answers[q]
        table = next(t for t in self._tables if t.name == (q.metrics or (None,))[0]) if q.metrics \
            else self._tables[0]  # fmt: skip
        cols = []
        for g in q.group_by:
            name = g.name if g.grain in (None, "day") else f"{g.name}__{g.grain}"
            cols.append(next(c for c in table.columns if c.name == name))
        cols += [c for c in table.columns if c.name in q.metrics]
        n = 1 if not q.group_by else 3
        if q.limit is not None:
            n = min(n, q.limit)
        rows = []
        for i in range(n):
            row = []
            for c in cols:
                if c.kind == "metric":
                    row.append(MEMBERS[i][2] if c.type == "decimal" else (i + 1) * 10)
                else:
                    row.append(_value(c.name, i))
            rows.append(tuple(row))
        return MetricResult(
            tuple(cols), rows, build="fake-build 2027-01-01T00:00:00Z", sql="-- fake"
        )

    def close(self) -> None:
        self.closed = True


class StubConnection:
    """What the gateway reads of a connection, for running statements without a socket."""

    def __init__(self, user: str = "ada"):
        from concilium.pg.protocol import default_settings

        self.user = user
        self.peer = "test"
        self.tls = False
        self.settings = default_settings()
        self.settings["session_authorization"] = user
        self.statements: dict = {}
        self.cancelled = threading.Event()


def run_sql(gateway, sql: str, conn=None, params=None):
    """Prepare and execute one statement the way the simple protocol does."""
    conn = conn or StubConnection()
    stmt = gateway.prepare(sql, [], conn)
    return gateway.execute(stmt, list(params or []), conn)


# --tls-self-signed makes its certificate with the cryptography package or the openssl command
CAN_SELF_SIGN = _find_spec("cryptography") is not None or _which("openssl") is not None
