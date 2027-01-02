"""The PostgreSQL wire protocol, version 3.0, server side: one thread per connection.

Startup (SSLRequest answered with TLS when configured, GSSENCRequest declined, CancelRequest),
sign-in (trust, cleartext password, SCRAM-SHA-256), the simple query protocol (several
statements per message) and the extended one (Parse, Bind, Describe, Execute with a row limit,
Close, Sync, Flush; named and unnamed statements and portals), text and binary formats,
ErrorResponse with SQLSTATE codes and the discard-until-Sync rule, transaction status
(idle, in a transaction, failed), ParameterStatus, and Terminate.

What a statement means is not decided here: the ``Backend`` prepares, describes and executes
it. A cancel request marks the connection's running statement cancelled: the backend cannot
stop MetricFlow midway, so the statement's answer is dropped and the client gets 57014.
"""

from __future__ import annotations

import hmac
import ipaddress
import logging
import secrets
import socket
import ssl
import struct
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from .auth import MECHANISM, ScramError, ScramExchange, Users
from .errors import (
    IN_FAILED_TRANSACTION,
    INTERNAL,
    INVALID_AUTHORIZATION,
    INVALID_CURSOR_NAME,
    INVALID_PASSWORD,
    INVALID_SQL_STATEMENT_NAME,
    PROTOCOL_VIOLATION,
    QUERY_CANCELED,
    TOO_MANY_CONNECTIONS,
    PgError,
)
from .pgtypes import Field, Result, binary_supported, decode_param, encode
from .sqltext import split_statements

log = logging.getLogger("concilium.pg")

PROTOCOL_3 = 196608
SSL_REQUEST, GSSENC_REQUEST, CANCEL_REQUEST = 80877103, 80877104, 80877102
MAX_STARTUP = 10_000  # PostgreSQL's limit on a startup packet
MAX_MESSAGE = 64 * 1024 * 1024
STARTUP_TIMEOUT = 60.0  # seconds to finish TLS and sign-in (PostgreSQL's authentication_timeout)

SERVER_VERSION = "14.0"
REPORTED = ("server_version", "server_encoding", "client_encoding", "DateStyle", "TimeZone",
            "integer_datetimes", "standard_conforming_strings", "IntervalStyle", "is_superuser",
            "application_name", "session_authorization", "default_transaction_read_only")  # fmt: skip


def default_settings() -> dict[str, str]:
    return {
        "server_version": SERVER_VERSION, "server_version_num": "140000",
        "server_encoding": "UTF8", "client_encoding": "UTF8", "DateStyle": "ISO, MDY",
        "TimeZone": "UTC", "integer_datetimes": "on", "standard_conforming_strings": "on",
        "IntervalStyle": "postgres", "is_superuser": "off", "search_path": "metrics, public",
        "transaction_isolation": "read committed", "default_transaction_read_only": "on",
        "transaction_read_only": "on", "max_identifier_length": "63", "lc_collate": "C",
        "lc_ctype": "C", "extra_float_digits": "1", "application_name": "",
        "session_authorization": "", "statement_timeout": "0", "bytea_output": "hex",
    }  # fmt: skip


class Statement(Protocol):
    """What the backend makes of a Parse: the parameter types it infers."""

    param_oids: list[int]


class Backend(Protocol):
    def prepare(self, sql: str, param_oids: list[int], conn: Connection) -> Statement: ...

    def describe(
        self, stmt: Statement, params: list[Any] | None, conn: Connection
    ) -> list[Field] | None: ...

    def execute(self, stmt: Statement, params: list[Any], conn: Connection) -> Result: ...

    def kind(self, stmt: Statement) -> str: ...  # "begin", "commit", "rollback" or "other"


@dataclass
class AuthConfig:
    """How clients sign in: "trust" (loopback only), "password" (cleartext) or "scram"."""

    method: str = "trust"
    users: Users | None = None
    tls_required_remote: bool = True  # a client not on the loopback interface must use TLS


# ----------------------------------------------------------------------------- messages


def msg(code: bytes, payload: bytes = b"") -> bytes:
    return code + struct.pack("!i", len(payload) + 4) + payload


def cstr(s: str) -> bytes:
    return s.encode("utf-8") + b"\x00"


def error_response(e: PgError) -> bytes:
    fields = [b"S" + cstr(e.severity), b"V" + cstr(e.severity), b"C" + cstr(e.code),
              b"M" + cstr(e.message)]  # fmt: skip
    if e.hint:
        fields.append(b"H" + cstr(e.hint))
    return msg(b"E", b"".join(fields) + b"\x00")


def row_description(fields: list[Field], formats: list[int]) -> bytes:
    out = [struct.pack("!h", len(fields))]
    for i, f in enumerate(fields):
        fmt = formats[i] if i < len(formats) else 0
        out.append(
            cstr(f.name)
            + struct.pack("!IhIhih", f.table_oid, f.attnum, f.oid, f.typlen, f.typmod, fmt)
        )
    return msg(b"T", b"".join(out))


def data_row(row: tuple, fields: list[Field], formats: list[int]) -> bytes:
    out = [struct.pack("!h", len(row))]
    for i, v in enumerate(row):
        if v is None:
            out.append(b"\xff\xff\xff\xff")
            continue
        b = encode(v, fields[i].oid, formats[i] if i < len(formats) else 0)
        out.append(struct.pack("!i", len(b)) + b)
    return msg(b"D", b"".join(out))


def result_formats(codes: list[int], n: int) -> list[int]:
    if not codes:
        return [0] * n
    if len(codes) == 1:
        return codes * n
    if len(codes) != n:
        raise PgError(f"bind message has {len(codes)} result formats but query has {n} columns",
                      PROTOCOL_VIOLATION)  # fmt: skip
    return list(codes)


class _Reader:
    """Reads a message body's fields in order."""

    def __init__(self, body: bytes):
        self.b, self.pos = body, 0

    def int16(self) -> int:
        v = struct.unpack_from("!h", self.b, self.pos)[0]
        self.pos += 2
        return v

    def int32(self) -> int:
        v = struct.unpack_from("!i", self.b, self.pos)[0]
        self.pos += 4
        return v

    def uint32(self) -> int:
        v = struct.unpack_from("!I", self.b, self.pos)[0]
        self.pos += 4
        return v

    def cstr(self) -> str:
        end = self.b.index(b"\x00", self.pos)
        s = self.b[self.pos : end].decode("utf-8")
        self.pos = end + 1
        return s

    def take(self, n: int) -> bytes:
        if n < 0 or self.pos + n > len(self.b):
            raise PgError("invalid message format", PROTOCOL_VIOLATION)
        v = self.b[self.pos : self.pos + n]
        self.pos += n
        return v


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        addr = ipaddress.ip_address(host.split("%")[0])
    except ValueError:
        return False
    if addr.version == 6 and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return addr.is_loopback


# ----------------------------------------------------------------------------- one connection


@dataclass
class Prepared:
    stmt: Statement
    sql: str


@dataclass
class Portal:
    prepared: Prepared
    params: list[Any]
    result_codes: list[int]
    result: Result | None = None
    sent: int = 0
    done: bool = False


class _Closed(Exception):
    pass


class Connection:
    def __init__(self, server: PgServer, sock: socket.socket, addr: Any):
        self.server = server
        self.sock: socket.socket = sock
        self.peer_host = str(addr[0]) if isinstance(addr, tuple) else str(addr)
        self.peer = (
            f"{self.peer_host}:{addr[1]}"
            if isinstance(addr, tuple) and len(addr) > 1
            else self.peer_host
        )
        self.loopback = is_loopback(self.peer_host)
        self.buf = bytearray()
        self.out = bytearray()
        self.tls = False
        self.params: dict[str, str] = {}
        self.settings = default_settings()
        self.user = ""
        self.statements: dict[str, Prepared] = {}
        self.portals: dict[str, Portal] = {}
        self.tx = "I"  # I idle, T in a transaction, E failed transaction
        self.in_error = False  # extended protocol: discard until Sync
        self.pid = 0
        self.secret = 0
        self.busy = False
        self.cancelled = threading.Event()
        self.closing = False

    # -- io
    def _recv(self, n: int) -> bytes:
        while len(self.buf) < n:
            try:
                chunk = self.sock.recv(max(65536, n - len(self.buf)))
            except TimeoutError:
                raise _Closed("timeout") from None
            except (OSError, ssl.SSLError):
                raise _Closed("socket error") from None
            if not chunk:
                raise _Closed("eof")
            self.buf += chunk
        data = bytes(self.buf[:n])
        del self.buf[:n]
        return data

    def read_message(self) -> tuple[bytes, bytes]:
        head = self._recv(5)
        code, length = head[:1], struct.unpack("!i", head[1:])[0]
        if length < 4 or length > MAX_MESSAGE:
            raise PgError(f"invalid message length {length}", PROTOCOL_VIOLATION, severity="FATAL")
        return code, self._recv(length - 4)

    def send(self, data: bytes) -> None:
        self.out += data

    def flush(self) -> None:
        if self.out:
            try:
                self.sock.sendall(bytes(self.out))
            except (OSError, ssl.SSLError):
                raise _Closed("socket error") from None
            self.out.clear()

    def fatal(self, e: PgError) -> None:
        e.severity = "FATAL"
        self.send(error_response(e))
        try:
            self.flush()
        except _Closed:
            pass

    # -- startup and sign-in
    def startup(self) -> bool:
        while True:
            length = struct.unpack("!i", self._recv(4))[0]
            if length < 8 or length > MAX_STARTUP:
                raise PgError(
                    "invalid length of startup packet", PROTOCOL_VIOLATION, severity="FATAL"
                )
            body = self._recv(length - 4)
            code = struct.unpack("!i", body[:4])[0]
            if code == SSL_REQUEST:
                if self.tls or self.buf:  # no unencrypted bytes may follow the request
                    raise PgError(
                        "received unencrypted data after SSL request",
                        PROTOCOL_VIOLATION,
                        severity="FATAL",
                    )
                ctx = self.server.ssl_context
                if ctx is None:
                    self.sock.sendall(b"N")
                    continue
                self.sock.sendall(b"S")
                try:
                    self.sock = ctx.wrap_socket(self.sock, server_side=True)
                except (ssl.SSLError, OSError) as e:
                    log.info("%s TLS handshake failed: %s", self.peer, e)
                    raise _Closed("tls") from None
                self.tls = True
                continue
            if code == GSSENC_REQUEST:
                if self.buf:
                    raise PgError(
                        "received unencrypted data after GSSENC request",
                        PROTOCOL_VIOLATION,
                        severity="FATAL",
                    )
                self.sock.sendall(b"N")
                continue
            if code == CANCEL_REQUEST and len(body) >= 12:
                pid, key = struct.unpack("!iI", body[4:12])
                self.server.cancel(pid, key)
                return False
            if code >> 16 != 3:
                raise PgError(f"unsupported frontend protocol {code >> 16}.{code & 0xFFFF}: "
                              "the server supports 3.0", "0A000", severity="FATAL")  # fmt: skip
            if code != PROTOCOL_3:  # 3.x with x > 0: tell the client what we speak
                self.send(msg(b"v", struct.pack("!ii", PROTOCOL_3, 0)))
            parts = body[4:].split(b"\x00")
            try:
                self.params = {
                    parts[i].decode(): parts[i + 1].decode() for i in range(0, len(parts) - 2, 2)
                }
            except (UnicodeDecodeError, IndexError):
                raise PgError(
                    "invalid startup packet", PROTOCOL_VIOLATION, severity="FATAL"
                ) from None
            break
        self.user = self.params.get("user", "")
        if not self.user:
            raise PgError(
                "no PostgreSQL user name specified in startup packet",
                INVALID_AUTHORIZATION,
                severity="FATAL",
            )
        if self.server.ssl_context is not None and not self.tls and not self.loopback and \
                self.server.auth.tls_required_remote:  # fmt: skip
            raise PgError(
                "this gateway requires TLS for connections from other machines",
                INVALID_AUTHORIZATION,
                "connect with sslmode=require (Power BI and Excel: encrypt the connection)",
                severity="FATAL",
            )
        if not self.server.admit(self):
            raise PgError("sorry, too many clients already", TOO_MANY_CONNECTIONS, severity="FATAL")
        self.authenticate()
        self.send(msg(b"R", struct.pack("!i", 0)))  # AuthenticationOk
        self.settings["application_name"] = self.params.get("application_name", "")
        self.settings["session_authorization"] = self.user
        for k in REPORTED:
            self.send(msg(b"S", cstr(k) + cstr(self.settings[k])))
        self.pid, self.secret = self.server.register(self)
        self.send(msg(b"K", struct.pack("!iI", self.pid, self.secret)))
        self.ready()
        self.flush()
        return True

    def authenticate(self) -> None:
        a = self.server.auth
        failed = PgError(
            f'password authentication failed for user "{self.user}"',
            INVALID_PASSWORD,
            severity="FATAL",
        )
        if a.method == "trust":
            if not self.loopback:
                raise PgError(
                    "trust sign-in is for the loopback interface only",
                    INVALID_AUTHORIZATION,
                    severity="FATAL",
                )
            return
        users = a.users
        verifier = users.get(self.user) if users is not None else None
        if a.method == "password":
            self.send(msg(b"R", struct.pack("!i", 3)))  # AuthenticationCleartextPassword
            self.flush()
            code, body = self.read_message()
            if code != b"p":
                raise PgError("expected a password response", PROTOCOL_VIOLATION, severity="FATAL")
            password = body.rstrip(b"\x00").decode("utf-8", "replace")
            ok = verifier is not None and verifier.check_password(password)
            del password
            if not ok:
                raise failed
            return
        # SCRAM-SHA-256; an unknown user goes through the same exchange and fails at the end
        exchange = ScramExchange(verifier if verifier is not None else users.mock(self.user))
        self.send(msg(b"R", struct.pack("!i", 10) + cstr(MECHANISM) + b"\x00"))
        self.flush()
        code, body = self.read_message()
        if code != b"p":
            raise PgError("expected a SASL response", PROTOCOL_VIOLATION, severity="FATAL")
        r = _Reader(body)
        mech = r.cstr()
        if mech != MECHANISM:
            raise PgError(f"client selected an invalid SASL authentication mechanism {mech}",
                          PROTOCOL_VIOLATION, severity="FATAL")  # fmt: skip
        n = r.int32()
        first = r.take(n).decode("utf-8", "replace") if n >= 0 else ""
        try:
            server_first = exchange.first(first)
            self.send(msg(b"R", struct.pack("!i", 11) + server_first.encode()))
            self.flush()
            code, body = self.read_message()
            if code != b"p":
                raise PgError("expected a SASL response", PROTOCOL_VIOLATION, severity="FATAL")
            server_final = exchange.final(body.decode("utf-8", "replace"))
        except ScramError as e:
            if verifier is None or "password" in str(e):
                raise failed from None
            raise PgError(str(e), PROTOCOL_VIOLATION, severity="FATAL") from None
        if verifier is None:
            raise failed
        self.send(msg(b"R", struct.pack("!i", 12) + server_final.encode()))

    def ready(self) -> None:
        self.send(msg(b"Z", self.tx.encode()))

    # -- running statements
    def _run(self, fn: Callable[[], Result]) -> Result:
        self.cancelled.clear()
        self.busy = True
        try:
            res = fn()
        finally:
            self.busy = False
        if self.cancelled.is_set():
            self.cancelled.clear()
            raise PgError("canceling statement due to user request", QUERY_CANCELED)
        return res

    def _tx_gate(self, stmt: Statement) -> str:
        kind = self.server.backend.kind(stmt)
        if self.tx == "E" and kind not in ("commit", "rollback", "rollback_to"):
            raise PgError("current transaction is aborted, commands ignored until end of transaction block",
                          IN_FAILED_TRANSACTION)  # fmt: skip
        return kind

    def _tx_after(self, kind: str, res: Result) -> Result:
        if kind == "begin":
            self.tx = "T" if self.tx == "I" else self.tx
        elif kind == "rollback_to":
            self.tx = "T" if self.tx in ("T", "E") else self.tx
        elif kind in ("commit", "rollback"):
            if self.tx == "E":
                res = Result(None, tag="ROLLBACK")
            self.tx = "I"
        return res

    def _failed(self) -> None:
        if self.tx == "T":
            self.tx = "E"

    def _report(self, res: Result) -> None:
        for k, v in (res.report or {}).items():
            self.send(msg(b"S", cstr(k) + cstr(v)))

    def send_rows(self, res: Result, formats: list[int], start: int, end: int) -> None:
        for i, f in enumerate(res.fields or []):
            if i < len(formats) and formats[i] == 1 and not binary_supported(f.oid):
                raise PgError(f"binary output of type {f.oid} is not supported", "0A000")
        for row in res.rows[start:end]:
            if self.cancelled.is_set():
                self.cancelled.clear()
                raise PgError("canceling statement due to user request", QUERY_CANCELED)
            self.send(data_row(row, res.fields, formats))
            if len(self.out) > 1 << 20:
                self.flush()

    def simple_query(self, body: bytes) -> None:
        sql = body.rstrip(b"\x00").decode("utf-8", "replace")
        stmts = split_statements(sql)
        if not stmts:
            self.send(msg(b"I"))
        backend = self.server.backend
        for s in stmts:
            try:
                stmt = backend.prepare(s, [], self)
                kind = self._tx_gate(stmt)
                res = self._run(lambda stmt=stmt: backend.execute(stmt, [], self))
                res = self._tx_after(kind, res)
                self._report(res)
                if res.fields is not None:
                    self.send(row_description(res.fields, []))
                    self.send_rows(res, [0] * len(res.fields), 0, len(res.rows))
                self.send(msg(b"C", cstr(res.tag)))
            except PgError as e:
                self._failed()
                self.send(error_response(e))
                break
            except Exception as e:  # a bug: tell the client, keep the session
                log.exception("internal error")
                self._failed()
                self.send(
                    error_response(
                        PgError(f"internal error in the gateway: {type(e).__name__}", INTERNAL)
                    )
                )
                break
        self.ready()

    def parse(self, body: bytes) -> None:
        r = _Reader(body)
        name, sql = r.cstr(), r.cstr()
        n = r.int16()
        oids = [r.uint32() for _ in range(n)]
        if name and name in self.statements:
            raise PgError(f'prepared statement "{name}" already exists', "42P05")
        stmt = self.server.backend.prepare(sql, oids, self)
        self.statements[name] = Prepared(stmt, sql)
        self.send(msg(b"1"))

    def bind(self, body: bytes) -> None:
        r = _Reader(body)
        portal, stmt_name = r.cstr(), r.cstr()
        prepared = self.statements.get(stmt_name)
        if prepared is None:
            raise PgError(
                f'prepared statement "{stmt_name}" does not exist', INVALID_SQL_STATEMENT_NAME
            )
        if portal and portal in self.portals:
            raise PgError(f'portal "{portal}" already exists', "42P03")
        fmts = [r.int16() for _ in range(r.int16())]
        n = r.int16()
        raw: list[bytes | None] = []
        for _ in range(n):
            ln = r.int32()
            raw.append(None if ln == -1 else r.take(ln))
        rcodes = [r.int16() for _ in range(r.int16())]
        oids = list(prepared.stmt.param_oids)
        if n != len(oids) and not (n > len(oids) and all(o == 0 for o in oids)):
            raise PgError(f"bind message supplies {n} parameters, but prepared statement "
                          f'"{stmt_name}" requires {len(oids)}', PROTOCOL_VIOLATION)  # fmt: skip
        oids += [0] * (n - len(oids))
        pf = fmts * n if len(fmts) == 1 else (fmts or [0] * n)
        if len(pf) != n:
            raise PgError(
                "bind message has a wrong number of parameter formats", PROTOCOL_VIOLATION
            )
        params = [decode_param(raw[i], oids[i], pf[i]) for i in range(n)]
        self.portals[portal] = Portal(prepared, params, rcodes)
        self.send(msg(b"2"))

    def describe(self, body: bytes) -> None:
        kind, name = body[:1], body[1:].rstrip(b"\x00").decode("utf-8", "replace")
        backend = self.server.backend
        if kind == b"S":
            prepared = self.statements.get(name)
            if prepared is None:
                raise PgError(
                    f'prepared statement "{name}" does not exist', INVALID_SQL_STATEMENT_NAME
                )
            oids = prepared.stmt.param_oids
            self.send(msg(b"t", struct.pack(f"!h{len(oids)}I", len(oids), *oids)))
            fields = backend.describe(prepared.stmt, None, self)
            self.send(msg(b"n") if fields is None else row_description(fields, []))
            return
        p = self.portals.get(name)
        if p is None:
            raise PgError(f'portal "{name}" does not exist', INVALID_CURSOR_NAME)
        fields = backend.describe(p.prepared.stmt, p.params, self)
        if fields is None:
            self.send(msg(b"n"))
        else:
            self.send(row_description(fields, result_formats(p.result_codes, len(fields))))

    def execute(self, body: bytes) -> None:
        r = _Reader(body)
        name = r.cstr()
        limit = r.int32()
        p = self.portals.get(name)
        if p is None:
            raise PgError(f'portal "{name}" does not exist', INVALID_CURSOR_NAME)
        if not p.prepared.sql.strip() or not split_statements(p.prepared.sql):
            self.send(msg(b"I"))
            return
        backend = self.server.backend
        if p.result is None:
            kind = self._tx_gate(p.prepared.stmt)
            res = self._run(lambda: backend.execute(p.prepared.stmt, p.params, self))
            p.result = self._tx_after(kind, res)
            self._report(p.result)
        res = p.result
        if res.fields is None:
            self.send(msg(b"C", cstr(res.tag)))
            return
        fm = result_formats(p.result_codes, len(res.fields))
        start = p.sent
        end = len(res.rows) if limit <= 0 else min(len(res.rows), start + limit)
        self.send_rows(res, fm, start, end)
        p.sent = end
        if end < len(res.rows):
            self.send(msg(b"s"))  # PortalSuspended
            return
        self.send(msg(b"C", cstr(res.tag if start == 0 else f"SELECT {end - start}")))

    def close_message(self, body: bytes) -> None:
        kind, name = body[:1], body[1:].rstrip(b"\x00").decode("utf-8", "replace")
        if kind == b"S":
            prepared = self.statements.pop(name, None)
            if prepared is not None:
                self.portals = {k: v for k, v in self.portals.items() if v.prepared is not prepared}
        else:
            self.portals.pop(name, None)
        self.send(msg(b"3"))

    def serve(self) -> None:
        self.sock.settimeout(STARTUP_TIMEOUT)
        try:
            if not self.startup():
                return
        except PgError as e:
            self.fatal(e)
            return
        self.sock.settimeout(None)
        while not self.closing:
            try:
                code, body = self.read_message()
            except PgError as e:
                self.fatal(e)
                return
            if code == b"X":
                return
            if code == b"Q":
                self.in_error = False
                self.simple_query(body)
            elif code == b"S":  # Sync
                self.in_error = False
                self.portals.pop("", None)
                if self.tx == "I":
                    self.portals.clear()
                self.ready()
            elif code == b"H":  # Flush
                pass
            elif code in (b"d", b"c", b"f"):  # COPY data: never started
                pass
            elif self.in_error:
                pass  # discard until Sync
            else:
                try:
                    if code == b"P":
                        self.parse(body)
                    elif code == b"B":
                        self.bind(body)
                    elif code == b"D":
                        self.describe(body)
                    elif code == b"E":
                        self.execute(body)
                    elif code == b"C":
                        self.close_message(body)
                    else:
                        raise PgError(f"invalid frontend message type {code!r}", PROTOCOL_VIOLATION)
                except PgError as e:
                    self.in_error = True
                    self._failed()
                    self.send(error_response(e))
                except Exception as e:  # a bug: tell the client, keep the session
                    log.exception("internal error")
                    self.in_error = True
                    self._failed()
                    self.send(
                        error_response(
                            PgError(f"internal error in the gateway: {type(e).__name__}", INTERNAL)
                        )
                    )
            self.flush()


# ----------------------------------------------------------------------------- the server


class PgServer:
    """Listens on one address; a thread per connection, at most ``max_connections``."""

    def __init__(self, backend: Backend, host: str = "127.0.0.1", port: int = 5433, *,
                 ssl_context: ssl.SSLContext | None = None, auth: AuthConfig | None = None,
                 max_connections: int = 32):  # fmt: skip
        self.backend = backend
        self.host, self.port = host, port
        self.ssl_context = ssl_context
        self.auth = auth or AuthConfig()
        self.max_connections = max_connections
        self._lock = threading.Lock()
        self._active: dict[int, Connection] = {}  # pid -> connection
        self._admitted: set[int] = set()
        self._socket: socket.socket | None = None
        self._threads: set[threading.Thread] = set()
        self._stop = threading.Event()

    # -- connections
    def admit(self, conn: Connection) -> bool:
        with self._lock:
            if len(self._admitted) >= self.max_connections:
                return False
            self._admitted.add(id(conn))
            return True

    def register(self, conn: Connection) -> tuple[int, int]:
        with self._lock:
            while True:
                pid = secrets.randbelow(2**31 - 2) + 1
                if pid not in self._active:
                    break
            self._active[pid] = conn
        return pid, secrets.randbits(32)

    def cancel(self, pid: int, key: int) -> None:
        with self._lock:
            conn = self._active.get(pid)
        if conn is not None and hmac.compare_digest(
            struct.pack("!I", conn.secret), struct.pack("!I", key)
        ):
            if conn.busy:
                conn.cancelled.set()
                log.info("%s cancel request for the running statement", conn.peer)

    def _release(self, conn: Connection) -> None:
        with self._lock:
            self._admitted.discard(id(conn))
            if self._active.get(conn.pid) is conn:
                del self._active[conn.pid]

    def connections(self) -> int:
        with self._lock:
            return len(self._admitted)

    # -- listening
    def bind(self) -> tuple[str, int]:
        infos = socket.getaddrinfo(
            self.host, self.port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE
        )
        family, _, _, _, addr = infos[0]
        s = socket.socket(family, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(addr)
        s.listen(64)
        self._socket = s
        return s.getsockname()[:2]

    @property
    def address(self) -> tuple[str, int]:
        assert self._socket is not None
        return self._socket.getsockname()[:2]

    def serve_forever(self) -> None:
        if self._socket is None:
            self.bind()
        s = self._socket
        s.settimeout(0.1)
        while not self._stop.is_set():
            try:
                sock, addr = s.accept()
            except TimeoutError:
                continue
            except OSError:
                if self._stop.is_set():
                    break
                raise
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            t = threading.Thread(
                target=self._handle, args=(sock, addr), daemon=True, name=f"pg-{addr}"
            )
            with self._lock:
                self._threads.add(t)
            t.start()

    def _handle(self, sock: socket.socket, addr: Any) -> None:
        conn = Connection(self, sock, addr)
        try:
            conn.serve()
        except _Closed:
            pass
        except Exception:
            log.exception("connection %s ended with an error", conn.peer)
        finally:
            self._release(conn)
            try:
                conn.sock.close()
            except OSError:
                pass
            with self._lock:
                self._threads.discard(threading.current_thread())

    def start(self) -> threading.Thread:
        """Listen and serve in a background thread (for tests); ``shutdown`` stops it."""
        if self._socket is None:
            self.bind()
        t = threading.Thread(target=self.serve_forever, daemon=True, name="pg-accept")
        t.start()
        self._accept_thread = t
        return t

    def shutdown(self) -> None:
        self._stop.set()
        if self._socket is not None:
            try:  # wakes the accept() on Linux; elsewhere it times out within 0.1 s
                self._socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self._socket.close()
            except OSError:
                pass
        with self._lock:
            conns = list(self._active.values())
        for c in conns:
            c.closing = True
            try:
                c.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        t = getattr(self, "_accept_thread", None)
        if t is not None:
            t.join(timeout=5)


__all__ = ["AuthConfig", "Backend", "Connection", "PgServer", "error_response"]
