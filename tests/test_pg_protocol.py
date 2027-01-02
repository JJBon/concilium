"""The gateway's PostgreSQL wire protocol, message by message (issue #57).

A raw socket client speaks the protocol to the server on 127.0.0.1, with the fake
MetricService of tests/pg_fake.py (made-up data). Also: the value encodings, SCRAM-SHA-256
(RFC 7677's example), the users file and the statement log.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import os
import socket
import struct
import threading
import time
from decimal import Decimal

import pytest
from pg_fake import CAN_SELF_SIGN, FakeService

from concilium.pg import ServeConfig, make_server
from concilium.pg import pgtypes as T
from concilium.pg.auth import ScramExchange, Users, Verifier, add_user, saslprep
from concilium.pg.errors import PgError
from concilium.pg.server import ConfigError, check_config

# ----------------------------------------------------------------------------- a raw client


class Raw:
    def __init__(self, port: int):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=10)
        self.buf = b""

    def send(self, code: bytes, payload: bytes = b"") -> None:
        self.s.sendall(code + struct.pack("!i", len(payload) + 4) + payload)

    def send_startup(self, params: dict | None = None, version: int = 196608) -> None:
        body = struct.pack("!i", version)
        for k, v in (params or {"user": "ada", "database": "concilium"}).items():
            body += k.encode() + b"\0" + v.encode() + b"\0"
        body += b"\0"
        self.s.sendall(struct.pack("!i", len(body) + 4) + body)

    def recv_exact(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.s.recv(65536)
            if not chunk:
                raise EOFError
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def message(self) -> tuple[bytes, bytes]:
        head = self.recv_exact(5)
        return head[:1], self.recv_exact(struct.unpack("!i", head[1:])[0] - 4)

    def until_ready(self) -> list[tuple[bytes, bytes]]:
        out = []
        while True:
            code, body = self.message()
            out.append((code, body))
            if code == b"Z":
                return out

    def connect(self, params=None) -> list[tuple[bytes, bytes]]:
        self.send_startup(params)
        return self.until_ready()

    def query(self, sql: str) -> list[tuple[bytes, bytes]]:
        self.send(b"Q", sql.encode() + b"\0")
        return self.until_ready()

    def close(self) -> None:
        try:
            self.send(b"X")
        except OSError:
            pass
        self.s.close()


def fields(body: bytes) -> dict[str, str]:
    out = {}
    for part in body.split(b"\0"):
        if part:
            out[chr(part[0])] = part[1:].decode()
    return out


def errors(msgs) -> list[dict[str, str]]:
    return [fields(b) for c, b in msgs if c == b"E"]


def parse_msg(name: str, sql: str, oids=()) -> bytes:
    return (
        name.encode()
        + b"\0"
        + sql.encode()
        + b"\0"
        + struct.pack(f"!h{len(oids)}I", len(oids), *oids)
    )


def bind_msg(portal: str, stmt: str, params=(), result_formats=()) -> bytes:
    out = portal.encode() + b"\0" + stmt.encode() + b"\0" + struct.pack("!h", 0)
    out += struct.pack("!h", len(params))
    for p in params:
        out += struct.pack("!i", -1) if p is None else struct.pack("!i", len(p)) + p
    out += struct.pack(f"!h{len(result_formats)}h", len(result_formats), *result_formats)
    return out


@pytest.fixture
def served():
    made = []

    def start(service=None, **cfg):
        service = service or FakeService()
        server, gw = make_server(service, ServeConfig(port=0, **cfg))
        server.start()
        made.append((server, gw))
        return server, service

    yield start
    for server, gw in made:
        server.shutdown()
        gw.close()


# ----------------------------------------------------------------------------- startup


def test_startup_reports_what_drivers_expect(served):
    server, _ = served()
    c = Raw(server.address[1])
    msgs = c.connect()
    assert msgs[0] == (b"R", struct.pack("!i", 0))
    status = dict(b.split(b"\0")[:2] for code, b in msgs if code == b"S")
    status = {k.decode(): v.decode() for k, v in status.items()}
    assert status["server_version"] == "14.0" and status["client_encoding"] == "UTF8"
    assert status["DateStyle"] == "ISO, MDY" and status["integer_datetimes"] == "on"
    assert status["standard_conforming_strings"] == "on" and status["TimeZone"] == "UTC"
    assert (
        status["session_authorization"] == "ada" and status["default_transaction_read_only"] == "on"
    )
    assert any(code == b"K" for code, _ in msgs) and msgs[-1] == (b"Z", b"I")
    c.close()


def test_ssl_and_gssenc_requests_are_declined_without_tls(served):
    server, _ = served()
    c = Raw(server.address[1])
    c.s.sendall(struct.pack("!ii", 8, 80877103))
    assert c.recv_exact(1) == b"N"
    c.s.sendall(struct.pack("!ii", 8, 80877104))
    assert c.recv_exact(1) == b"N"
    assert c.connect()[-1] == (b"Z", b"I")
    c.close()


@pytest.mark.skipif(not CAN_SELF_SIGN, reason="needs openssl or the cryptography package")
def test_unencrypted_bytes_after_the_ssl_request_are_refused(served):
    server, _ = served(tls_self_signed=True)
    c = Raw(server.address[1])
    c.s.sendall(struct.pack("!ii", 8, 80877103) + b"\x00\x00\x00\x08junk")
    data = c.s.recv(100)
    assert data[:1] in (b"E", b"S", b"")  # refused, or TLS offered and the junk fails the handshake
    c.s.close()


def test_unsupported_protocol_and_bad_length(served):
    server, _ = served()
    c = Raw(server.address[1])
    c.send_startup(version=2 << 16)
    code, body = c.message()
    assert code == b"E" and fields(body)["S"] == "FATAL" and fields(body)["C"] == "0A000"
    c.s.close()
    c = Raw(server.address[1])
    c.s.sendall(struct.pack("!i", 1_000_000))
    code, body = c.message()
    assert code == b"E" and fields(body)["C"] == "08P01"
    c.s.close()


def test_trust_only_from_loopback_and_no_user(served):
    server, _ = served()
    c = Raw(server.address[1])
    c.send_startup({"database": "concilium"})
    code, body = c.message()
    assert code == b"E" and fields(body)["C"] == "28000"
    c.s.close()


def test_connection_limit(served):
    server, _ = served(max_connections=1)
    a = Raw(server.address[1])
    a.connect()
    b = Raw(server.address[1])
    b.send_startup()
    code, body = b.message()
    assert code == b"E" and fields(body)["C"] == "53300"
    b.s.close()
    a.close()
    deadline = time.time() + 5
    while server.connections() and time.time() < deadline:
        time.sleep(0.02)
    c = Raw(server.address[1])
    assert c.connect()[-1] == (b"Z", b"I")
    c.close()


# ----------------------------------------------------------------------------- queries


def test_simple_query_several_statements_and_errors(served):
    server, svc = served()
    c = Raw(server.address[1])
    c.connect()
    msgs = c.query(
        "SET application_name = 'x'; SELECT 1; SELECT COUNT(*) FROM metrics.late_fees; SELECT 2"
    )
    codes = [m[0] for m in msgs]
    assert codes == [b"S", b"C", b"T", b"D", b"C", b"E", b"Z"]  # stops at the error
    assert fields(msgs[5][1])["C"] == "0A000" and "COUNT" in fields(msgs[5][1])["M"]
    assert svc.queries == []
    assert c.query("")[0][0] == b"I"  # EmptyQueryResponse
    assert errors(c.query("INSERT INTO metrics.late_fees VALUES (1)"))[0]["C"] == "25006"
    assert errors(c.query("CREATE TABLE t (a int)"))[0]["C"] == "25006"
    assert errors(c.query("BEGIN READ WRITE"))[0]["C"] == "25006"
    assert errors(c.query("SET default_transaction_read_only = off"))[0]["C"] == "25006"
    assert errors(c.query("SELECT * FROM nowhere.t"))[0]["C"] == "42P01"
    c.close()


def test_failed_transaction_until_rollback(served):
    server, _ = served()
    c = Raw(server.address[1])
    c.connect()
    assert c.query("BEGIN")[-1] == (b"Z", b"T")
    assert c.query("SELECT COUNT(*) FROM metrics.late_fees")[-1] == (b"Z", b"E")
    msgs = c.query("SELECT 1")
    assert errors(msgs)[0]["C"] == "25P02" and msgs[-1] == (b"Z", b"E")
    msgs = c.query("ROLLBACK")
    assert (b"C", b"ROLLBACK\0") in msgs and msgs[-1] == (b"Z", b"I")
    c.query("BEGIN")
    c.query("SELECT COUNT(*) FROM metrics.late_fees")
    msgs = c.query("COMMIT")  # COMMIT of a failed transaction rolls back
    assert (b"C", b"ROLLBACK\0") in msgs and msgs[-1] == (b"Z", b"I")
    c.close()


def test_extended_protocol_discards_until_sync_after_an_error(served):
    server, _ = served()
    c = Raw(server.address[1])
    c.connect()
    c.send(b"P", parse_msg("", "SELEC 1"))  # refused at Parse: the rest is skipped
    c.send(b"B", bind_msg("", ""))
    c.send(b"E", b"\0" + struct.pack("!i", 0))
    c.send(b"S")
    msgs = c.until_ready()
    assert [m[0] for m in msgs] == [b"E", b"Z"]
    c.send(b"P", parse_msg("", "SELECT COUNT(*) FROM metrics.late_fees"))  # refused at Execute
    c.send(b"B", bind_msg("", ""))
    c.send(b"E", b"\0" + struct.pack("!i", 0))
    c.send(b"E", b"\0" + struct.pack("!i", 0))
    c.send(b"S")
    msgs = c.until_ready()
    assert [m[0] for m in msgs] == [b"1", b"2", b"E", b"Z"]
    # the statement is fine on its own afterwards
    c.send(b"P", parse_msg("s1", "SELECT member, SUM(late_fees) FROM metrics.late_fees "
                                 "WHERE member <> $1 GROUP BY 1 ORDER BY 1"))  # fmt: skip
    c.send(b"D", b"Ss1\0")
    c.send(b"B", bind_msg("p1", "s1", [b"zz"]))
    c.send(b"E", b"p1\0" + struct.pack("!i", 1))  # one row at a time
    c.send(b"E", b"p1\0" + struct.pack("!i", 0))
    c.send(b"C", b"Pp1\0")
    c.send(b"S")
    msgs = c.until_ready()
    codes = [m[0] for m in msgs]
    assert codes == [b"1", b"t", b"T", b"2", b"D", b"s", b"D", b"D", b"C", b"3", b"Z"]
    assert struct.unpack("!hI", msgs[1][1]) == (
        1,
        T.TEXT,
    )  # the parameter compares with a text column
    assert msgs[-3] == (b"C", b"SELECT 2\0")
    c.close()


def test_duplicate_and_missing_statements(served):
    server, _ = served()
    c = Raw(server.address[1])
    c.connect()
    c.send(b"P", parse_msg("a", "SELECT 1"))
    c.send(b"P", parse_msg("a", "SELECT 2"))
    c.send(b"S")
    msgs = c.until_ready()
    assert errors(msgs)[0]["C"] == "42P05"
    c.send(b"B", bind_msg("", "missing"))
    c.send(b"S")
    assert errors(c.until_ready())[0]["C"] == "26000"
    c.send(b"P", parse_msg("", "SELECT 1; SELECT 2"))
    c.send(b"S")
    assert errors(c.until_ready())[0]["C"] == "42601"
    c.close()


def test_binary_results(served):
    server, svc = served()
    c = Raw(server.address[1])
    c.connect()
    c.send(
        b"P",
        parse_msg("", "SELECT member__name, metric_time__month, late_fees FROM metrics.late_fees"),
    )
    c.send(b"B", bind_msg("", "", result_formats=[1]))
    c.send(b"D", b"P\0")
    c.send(b"E", b"\0" + struct.pack("!i", 0))
    c.send(b"S")
    msgs = c.until_ready()
    row = next(b for code, b in msgs if code == b"D")
    n = struct.unpack("!h", row[:2])[0]
    pos, vals = 2, []
    for _ in range(n):
        ln = struct.unpack("!i", row[pos : pos + 4])[0]
        vals.append(row[pos + 4 : pos + 4 + ln])
        pos += 4 + ln
    assert vals[0] == b"Ada Fernwood"
    assert vals[1] == T.binary_value(dt.datetime(2026, 1, 1), T.TIMESTAMP)
    assert T._numeric_from_binary(vals[2]) == Decimal("10.50")
    c.close()


def test_cancel_request_stops_the_running_statement(served):
    svc = FakeService()
    svc.delay = 1.0
    server, _ = served(svc)
    c = Raw(server.address[1])
    msgs = c.connect()
    pid, key = struct.unpack("!iI", next(b for code, b in msgs if code == b"K"))
    c.send(b"Q", b"SELECT SUM(late_fees) FROM metrics.late_fees\0")
    time.sleep(0.3)
    k = socket.create_connection(("127.0.0.1", server.address[1]))
    k.sendall(struct.pack("!iiiI", 16, 80877102, pid, key))
    k.close()
    msgs = c.until_ready()
    assert errors(msgs)[0]["C"] == "57014"
    # a wrong key cancels nothing
    c.send(b"Q", b"SELECT SUM(late_fees) FROM metrics.late_fees\0")
    time.sleep(0.3)
    k = socket.create_connection(("127.0.0.1", server.address[1]))
    k.sendall(struct.pack("!iiiI", 16, 80877102, pid, key ^ 1))
    k.close()
    assert errors(c.until_ready()) == []
    c.close()


def test_set_show_reset_and_parameter_status(served):
    server, _ = served()
    c = Raw(server.address[1])
    c.connect()
    msgs = c.query("SET application_name TO 'tool'")
    assert (b"S", b"application_name\0tool\0") in msgs
    msgs = c.query("SHOW application_name")
    assert any(code == b"D" and b"tool" in body for code, body in msgs)
    c.query("SET SESSION CHARACTERISTICS AS TRANSACTION ISOLATION LEVEL READ UNCOMMITTED")
    msgs = c.query("SHOW TRANSACTION ISOLATION LEVEL")
    assert any(code == b"D" and b"read uncommitted" in body for code, body in msgs)
    c.query("RESET ALL")
    msgs = c.query("SHOW transaction_isolation")
    assert any(code == b"D" and b"read committed" in body for code, body in msgs)
    assert errors(c.query("SET client_encoding = 'LATIN1'"))[0]["C"] == "22023"
    assert errors(c.query("SHOW no_such_setting"))[0]["C"] == "42704"
    assert errors(c.query("DISCARD ALL")) == []
    c.close()


def test_a_newer_build_rebuilds_the_catalog(served):
    svc = FakeService()
    server, _ = served(svc)
    gw = server.backend
    gw.reload_interval = 0
    c = Raw(server.address[1])
    c.connect()

    def tables():
        msgs = c.query("SELECT table_name FROM information_schema.tables ORDER BY 1")
        return [b[6:].decode() for code, b in msgs if code == b"D"]

    assert tables() == ["average_loan_days", "late_fees", "loans_per_month"]
    svc._tables = svc._tables[:1]
    svc.new_build = True
    assert tables() == ["late_fees"]
    assert (
        errors(c.query("SELECT SUM(loans_per_month) FROM metrics.loans_per_month"))[0]["C"]
        == "42P01"
    )
    assert svc.reloads >= 2
    c.close()


def test_the_service_refusal_reaches_the_client(served):
    from concilium.metrics import MetricRefused

    svc = FakeService()
    svc.refuse["late_fees"] = MetricRefused(
        "model check --dbt fails on this build", "run model check"
    )
    server, _ = served(svc)
    c = Raw(server.address[1])
    c.connect()
    e = errors(c.query("SELECT SUM(late_fees) FROM metrics.late_fees"))[0]
    assert e["C"] == "42501" and e["M"].startswith("model check") and e["H"] == "run model check"
    c.close()


def test_statement_log_never_holds_a_password(served, tmp_path):
    log = tmp_path / "statements.jsonl"
    server, _ = served(log=log)
    c = Raw(server.address[1])
    c.connect({"user": "ada", "application_name": "tool"})
    c.query("SELECT member, SUM(late_fees) FROM metrics.late_fees GROUP BY 1")
    c.query("ALTER ROLE ada PASSWORD 'hunter2'")
    c.query("SET x.password = 'hunter3'")
    c.close()
    text = log.read_text(encoding="utf-8")
    assert "hunter2" not in text and "hunter3" not in text
    recs = [json.loads(line) for line in text.splitlines()]
    metric = next(r for r in recs if r["route"] == "metric")
    assert metric["user"] == "ada" and metric["app"] == "tool" and metric["ok"]
    assert metric["query"]["metrics"] == ["late_fees"] and metric["build"].startswith("fake-build")


# ----------------------------------------------------------------------------- values


@pytest.mark.parametrize("v", ["0", "1", "-1", "10.50", "0.0001", "123456789.123456789",
                               "-0.5", "1E+3", "99990000", "0.00"])  # fmt: skip
def test_numeric_binary_round_trip(v):
    d = Decimal(v)
    assert T._numeric_from_binary(T.binary_value(d, T.NUMERIC)) == d


def test_text_values():
    assert T.text_value(True, T.BOOL) == "t"
    assert T.text_value(dt.datetime(2026, 1, 2, 3, 4, 5), T.TIMESTAMP) == "2026-01-02 03:04:05"
    assert T.text_value(dt.date(2026, 1, 2), T.TIMESTAMP) == "2026-01-02 00:00:00"
    # what MetricFlow gives back may be a date for a timestamp column (DuckDB 1.1), or the reverse
    assert T.text_value(dt.datetime(2026, 1, 2), T.DATE) == "2026-01-02"
    assert T.binary_value(dt.date(2026, 1, 2), T.TIMESTAMP) == T.binary_value(
        dt.datetime(2026, 1, 2), T.TIMESTAMP
    )
    assert T.text_value(3, T.NUMERIC) == "3" and T.text_value(Decimal("3"), T.INT8) == "3"
    assert T.text_value(Decimal("1E+3"), T.NUMERIC) == "1000"
    assert T.text_value(float("inf"), T.FLOAT8) == "Infinity"
    assert T.text_value(["a b", None, 'x"'], T.TEXT_ARRAY) == '{"a b",NULL,"x\\""}'
    assert T.binary_value(dt.date(2000, 1, 2), T.DATE) == struct.pack("!i", 1)


def test_parameters_decode_by_type():
    assert T.decode_param(b"2026-06-01 +00", 0, 0) == dt.date(
        2026, 6, 1
    )  # pgjdbc's unspecified date
    assert T.decode_param(b"2026-06-01 02:00:00+02", 0, 0) == dt.datetime(2026, 6, 1, 0, 0)
    assert T.decode_param(b"42", T.INT8, 0) == 42
    assert T.decode_param(struct.pack("!q", 7), T.INT8, 1) == 7
    assert T.decode_param(b"x", T.TEXT, 0) == "x"
    with pytest.raises(PgError):
        T.decode_param(b"nope", T.DATE, 0)


# ----------------------------------------------------------------------------- SCRAM, users


def test_scram_rfc7677_example():
    v = Verifier.make("pencil", salt=base64.b64decode("W22ZaJ0SNY7soEsUEjb6gQ=="), iterations=4096)
    ex = ScramExchange(v, server_nonce="%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0")
    first = ex.first("n,,n=user,r=rOprNGfwEbeRWgbNEkqO")
    assert (
        first
        == "r=rOprNGfwEbeRWgbNEkqO%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0,s=W22ZaJ0SNY7soEsUEjb6gQ==,i=4096"
    )
    final = ex.final("c=biws,r=rOprNGfwEbeRWgbNEkqO%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0,"
                     "p=dHzbZapWIk4jUhN+Ute9ytag9zjfMHgsqmmiz7AndVQ=")  # fmt: skip
    assert final == "v=6rriTRBi23WpRR/wtup+mMhUZUn/dB5nLTJRsjl95G4="
    ex = ScramExchange(v, server_nonce="%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0")
    ex.first("n,,n=user,r=rOprNGfwEbeRWgbNEkqO")
    from concilium.pg.auth import ScramError

    with pytest.raises(ScramError):
        ex.final("c=biws,r=rOprNGfwEbeRWgbNEkqO%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0,"
                 "p=AAAAZapWIk4jUhN+Ute9ytag9zjfMHgsqmmiz7AndVQ=")  # fmt: skip
    with pytest.raises(ScramError):
        ScramExchange(v).first("p=tls-server-end-point,,n=,r=abc")


def test_verifier_checks_cleartext_and_round_trips():
    v = Verifier.make("s3cret")
    assert v.check_password("s3cret") and not v.check_password("s3cret ")
    assert Verifier.parse(str(v)) == v
    assert saslprep("I\u00adX") == "IX" and saslprep("\u2168") == "IX"


def test_users_file(tmp_path):
    path = tmp_path / "users"
    assert add_user(path, "ada", "pw1") is True
    assert add_user(path, "bo", "pw2") is True
    assert add_user(path, "ada", "pw3") is False
    if os.name != "nt":
        assert (path.stat().st_mode & 0o777) == 0o600
    text = path.read_text(encoding="utf-8")
    assert "pw1" not in text and "pw3" not in text and text.startswith("#")
    users = Users(path)
    assert users.get("ada").check_password("pw3") and users.get("bo").check_password("pw2")
    assert users.get("cy") is None and users.mock("cy").salt == users.mock("cy").salt
    with pytest.raises(ValueError):
        add_user(path, "bad name", "x")
    path.write_text("ada:plain-password\n", encoding="utf-8")
    with pytest.raises(ValueError):
        Users(path)


# ----------------------------------------------------------------------------- binding rules


def test_binding_rules(tmp_path):
    users = tmp_path / "users"
    add_user(users, "ada", "pw")
    check_config(ServeConfig())  # loopback, trust
    with pytest.raises(ConfigError, match="TLS"):
        check_config(ServeConfig(host="0.0.0.0"))
    with pytest.raises(ConfigError, match="users"):
        check_config(ServeConfig(host="0.0.0.0", tls_self_signed=True))
    check_config(ServeConfig(host="0.0.0.0", tls_self_signed=True, users=users))
    with pytest.raises(ConfigError, match="does not exist"):
        check_config(ServeConfig(users=tmp_path / "missing"))
    with pytest.raises(ConfigError, match="together"):
        check_config(ServeConfig(tls_cert=tmp_path / "c"))


def test_threads_per_connection(served):
    svc = FakeService()
    svc.delay = 0.3
    server, _ = served(svc)
    results = []

    def one():
        c = Raw(server.address[1])
        c.connect()
        results.append(errors(c.query("SELECT 1")))
        c.close()

    ts = [threading.Thread(target=one) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(10)
    assert results == [[]] * 8
