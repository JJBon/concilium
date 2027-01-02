"""The gateway end to end with a real driver: psycopg 3 over libpq (issue #57).

TLS with a self-signed certificate, SCRAM-SHA-256 and cleartext sign-in, the schema through
information_schema, metric queries over the simple and the extended protocol (with typed
parameters, prepared statements and binary results), refusals with their SQLSTATE, cancel.
The MetricService is the fake of tests/pg_fake.py (made-up data). Needs the test extra
``concilium[gateway-test]`` (psycopg); CI's core job installs it.
"""

from __future__ import annotations

import datetime as dt
import shutil
import threading
import time
from decimal import Decimal

import pytest
from pg_fake import FakeService

from concilium.metrics import GroupBy, MetricQuery, Order
from concilium.pg import ServeConfig, make_server
from concilium.pg.auth import add_user

psycopg = pytest.importorskip("psycopg", reason="needs concilium[gateway-test] (psycopg)")
errors = psycopg.errors

needs_tls_tool = pytest.mark.skipif(
    shutil.which("openssl") is None and not __import__("importlib").util.find_spec("cryptography"),
    reason="a self-signed certificate needs openssl or the cryptography package",
)


@pytest.fixture
def gateway(tmp_path):
    """A running gateway: (dsn for a user, the fake service)."""
    made = []

    def start(*, auth=None, tls=False, service=None):
        service = service or FakeService()
        users = None
        if auth:
            users = tmp_path / "users"
            add_user(users, "ada", "correct horse")
        cfg = ServeConfig(port=0, users=users, auth=auth or "scram", tls_self_signed=tls,
                          log=tmp_path / "statements.jsonl")  # fmt: skip
        server, gw = make_server(service, cfg)
        server.start()
        made.append((server, gw))
        dsn = f"host=127.0.0.1 port={server.address[1]} dbname=concilium user=ada"
        dsn += " sslmode=require" if tls else " sslmode=disable"
        if auth:
            dsn += " password='correct horse'"
        return dsn, service

    yield start
    for server, gw in made:
        server.shutdown()
        gw.close()


@needs_tls_tool
@pytest.mark.parametrize("auth", ["scram", "password"])
def test_tls_and_password_sign_in(gateway, auth):
    dsn, _ = gateway(auth=auth, tls=True)
    with psycopg.connect(dsn, autocommit=True) as con:
        assert con.info.pgconn.ssl_in_use
        assert con.execute("SELECT current_user").fetchone() == ("ada",)
        assert con.info.parameter_status("client_encoding") == "UTF8"
    with pytest.raises(psycopg.OperationalError, match="password authentication failed"):
        psycopg.connect(dsn.replace("correct horse", "wrong"))
    with pytest.raises(psycopg.OperationalError, match="password authentication failed"):
        psycopg.connect(dsn.replace("user=ada", "user=nobody"))


def test_schema_through_information_schema(gateway):
    dsn, _ = gateway()
    with psycopg.connect(dsn, autocommit=True) as con:
        tables = con.execute("SELECT table_name FROM information_schema.tables "
                             "WHERE table_schema = 'metrics' ORDER BY 1").fetchall()  # fmt: skip
        assert tables == [("average_loan_days",), ("late_fees",), ("loans_per_month",)]
        cols = con.execute("SELECT column_name, data_type FROM information_schema.columns "
                           "WHERE table_name = %s ORDER BY ordinal_position", ["late_fees"]).fetchall()  # fmt: skip
        assert (
            cols[0] == ("late_fees", "numeric")
            and ("metric_time__month", "timestamp without time zone") in cols
        )
        assert len(cols) == 14


def test_metric_queries_simple_and_extended(gateway):
    dsn, svc = gateway()
    with psycopg.connect(dsn, autocommit=True) as con:
        # the simple protocol (libpq's PQexec)
        res = con.pgconn.exec_(b"SELECT member, SUM(late_fees) FROM metrics.late_fees "
                               b"GROUP BY member ORDER BY 2 DESC LIMIT 2")  # fmt: skip
        assert res.status == psycopg.pq.ExecStatus.TUPLES_OK
        assert [res.get_value(i, 1) for i in range(res.ntuples)] == [b"10.50", b"7.25"]
        assert svc.queries[-1] == MetricQuery(("late_fees",), (GroupBy("member"),), (),
                                              (Order("late_fees", True),), 2)  # fmt: skip
        # the extended protocol with typed parameters
        cur = con.execute(
            "SELECT date_trunc('month', metric_time) AS m, SUM(late_fees) FROM metrics.late_fees "
            "WHERE metric_time >= %s AND member__name <> %s GROUP BY 1 ORDER BY 1 LIMIT %s",
            [dt.date(2026, 1, 1), "nobody", 3],
        )
        assert [d.name for d in cur.description] == ["m", "sum"]
        rows = cur.fetchall()
        assert rows[0] == (dt.datetime(2026, 1, 1), Decimal("10.50"))
        q = svc.queries[-1]
        assert q.group_by == (GroupBy("metric_time", "month"),) and q.limit == 3
        assert q.where == ("{{ TimeDimension('metric_time', 'day') }} >= DATE '2026-01-01'",
                           "{{ Dimension('member__name') }} <> 'nobody'")  # fmt: skip
        # a named prepared statement, run twice; binary results
        for _ in range(2):
            cur = con.execute("SELECT member__name, late_fees FROM metrics.late_fees WHERE member = %s",
                              ["m1"], prepare=True)  # fmt: skip
            assert cur.fetchall()[0] == ("Ada Fernwood", Decimal("10.50"))
        cur = con.cursor(binary=True)
        cur.execute("SELECT metric_time__month, loans_per_month FROM metrics.loans_per_month")
        assert cur.fetchall()[0] == (dt.datetime(2026, 1, 1), 10)
        cur.execute("SELECT AVG(average_loan_days) FROM metrics.average_loan_days")
        assert cur.fetchone() == (Decimal("10.50"),)


@pytest.mark.parametrize(
    "sql,error",
    [
        ("SELECT COUNT(*) FROM metrics.late_fees", errors.FeatureNotSupported),
        (
            "SELECT SUM(average_loan_days) FROM metrics.average_loan_days",
            errors.FeatureNotSupported,
        ),
        (
            "SELECT SUM(s) FROM (SELECT member, SUM(late_fees) s FROM metrics.late_fees GROUP BY 1) t",
            errors.FeatureNotSupported,
        ),
        ("SELECT member, SUM(fines) FROM metrics.fines GROUP BY 1", errors.UndefinedTable),
        (
            "SELECT member__phone, SUM(late_fees) FROM metrics.late_fees GROUP BY 1",
            errors.UndefinedColumn,
        ),
        ("DELETE FROM metrics.late_fees", errors.ReadOnlySqlTransaction),
        ("CREATE TABLE metrics.x (a int)", errors.ReadOnlySqlTransaction),
    ],
)
def test_refusals_have_their_sqlstate(gateway, sql, error):
    dsn, svc = gateway()
    with psycopg.connect(dsn, autocommit=True) as con:
        with pytest.raises(error) as e:
            con.execute(sql)
        assert e.value.diag.message_primary
        assert svc.queries == []  # nothing reached MetricFlow
        assert con.execute("SELECT 1").fetchone() == (1,)  # the session goes on


def test_transactions_as_psycopg_runs_them(gateway):
    dsn, _ = gateway()
    with psycopg.connect(dsn) as con:  # not autocommit: psycopg sends BEGIN first
        assert con.execute("SELECT SUM(late_fees) FROM metrics.late_fees").fetchone() == (
            Decimal("10.50"),
        )
        assert con.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS
        with pytest.raises(errors.FeatureNotSupported):
            con.execute("SELECT COUNT(*) FROM metrics.late_fees")
        assert con.info.transaction_status == psycopg.pq.TransactionStatus.INERROR
        con.rollback()
        with con.transaction():
            assert con.execute("SELECT 1").fetchone() == (1,)
        con.commit()


def test_cancel(gateway):
    svc = FakeService()
    svc.delay = 1.5
    dsn, _ = gateway(service=svc)
    with psycopg.connect(dsn, autocommit=True) as con:
        # cancel_safe waits in Python: the older cancel() blocks in libpq holding the GIL,
        # which a server in this same process needs to answer it
        cancel = getattr(con, "cancel_safe", None)
        if cancel is None:
            pytest.skip("psycopg < 3.2 has no cancel_safe")
        threading.Timer(0.3, cancel).start()
        start = time.monotonic()
        with pytest.raises(errors.QueryCanceled):
            con.execute("SELECT SUM(late_fees) FROM metrics.late_fees")
        assert time.monotonic() - start < 5
        svc.delay = 0
        assert con.execute("SELECT SUM(late_fees) FROM metrics.late_fees").fetchone()


def test_serve_command(monkeypatch, tmp_path, capsys):
    """concilium serve: the command line, with the fake service in place of a build."""
    from concilium import cli
    from concilium.metrics import MetricService
    from concilium.pg import protocol

    svc = FakeService()
    monkeypatch.setattr(MetricService, "open", classmethod(lambda cls, d, m=None: svc))
    answers = []

    real_serve = protocol.PgServer.serve_forever

    def serve_once(self):
        accept = threading.Thread(target=real_serve, args=(self,), daemon=True)
        accept.start()
        with psycopg.connect(f"host=127.0.0.1 port={self.address[1]} user=ada sslmode=disable",
                             autocommit=True) as con:  # fmt: skip
            answers.append(con.execute("SELECT SUM(late_fees) FROM metrics.late_fees").fetchone())
        self.shutdown()
        accept.join(5)

    monkeypatch.setattr(protocol.PgServer, "serve_forever", serve_once)
    assert cli.main(["serve", str(tmp_path), "--port", "0"]) == 0
    assert answers == [(Decimal("10.50"),)] and svc.closed
    assert "trust (loopback only)" in capsys.readouterr().err
