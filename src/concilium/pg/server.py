"""``concilium serve``: BI tools read a build's metrics over the PostgreSQL protocol.

The gateway routes each statement a tool sends:

- transaction control (BEGIN, COMMIT, ROLLBACK, SAVEPOINT), SET, RESET, SHOW, DISCARD and
  DEALLOCATE are answered from the session's own state;
- writes and DDL (INSERT, UPDATE, DELETE, CREATE, ...) get 25006: the gateway is read-only;
- a SELECT that reads the ``metrics`` schema is read into a metric query (``translate``) and
  answered by :meth:`MetricService.query`: MetricFlow writes the SQL that runs;
- any other SELECT (``pg_catalog``, ``information_schema``, ``SELECT version()``) is a catalog
  query, answered from the metric tables' names and types (``catalog``).

Before each metric or catalog statement the gateway asks the service to switch to a newer
build (:meth:`MetricService.reload`, at most once a second), and rebuilds the catalog when it
did. Every statement can be logged as a JSON line (``--log``); no password is ever logged.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import json
import logging
import re
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlglot import exp

from ..metrics import MetricRefused, MetricService, MetricTable
from . import pgtypes as T
from .auth import Users
from .catalog import Catalog
from .errors import (
    FEATURE_NOT_SUPPORTED,
    INSUFFICIENT_PRIVILEGE,
    INTERNAL,
    INVALID_PARAMETER,
    READ_ONLY,
    PgError,
)
from .pgtypes import Field, Result
from .protocol import REPORTED, AuthConfig, Connection, PgServer, default_settings, is_loopback
from .sqltext import bind, first_words, parameter_numbers, parse
from .translate import Plan, convert, metric_table_refs, translate

log = logging.getLogger("concilium.pg")

RELOAD_INTERVAL = 1.0  # seconds between two reload() calls at most

_WRITES = {"INSERT", "UPDATE", "DELETE", "MERGE", "CREATE", "DROP", "ALTER", "TRUNCATE", "GRANT",
           "REVOKE", "COMMENT", "REINDEX", "CLUSTER", "VACUUM", "ANALYZE", "ANALYSE", "REFRESH",
           "SECURITY", "LOCK", "IMPORT", "CALL", "DO", "NOTIFY", "UPSERT", "REPLACE"}  # fmt: skip
_UNSUPPORTED = {"DECLARE", "FETCH", "MOVE", "PREPARE", "EXECUTE", "EXPLAIN", "COPY", "LOAD",
                "CHECKPOINT", "REASSIGN", "ATTACH", "DETACH", "INSTALL", "PRAGMA", "EXPORT",
                "USE", "SUMMARIZE", "DESCRIBE"}  # fmt: skip
_SET = re.compile(
    r"^\s*SET\s+(?:(?P<scope>SESSION|LOCAL)\s+)?(?:"
    r"(?P<chars>CHARACTERISTICS\s+AS\s+TRANSACTION\b.*)|(?P<tx>TRANSACTION\b.*)|"
    r"TIME\s+ZONE\s+(?P<tz>.+)|(?P<role>ROLE\b.*|SESSION\s+AUTHORIZATION\b.*)|"
    r"(?P<name>[\w.]+)\s*(?:=|\bTO\b)\s*(?P<value>.+))$",
    re.I | re.S,
)
_SHOW = re.compile(r"^\s*SHOW\s+(?P<name>.+?)\s*$", re.I | re.S)
_SHOW_ALIAS = {"transaction isolation level": "transaction_isolation", "time zone": "TimeZone",
               "timezone": "TimeZone", "datestyle": "DateStyle", "intervalstyle": "IntervalStyle",
               "session authorization": "session_authorization"}  # fmt: skip
_READ_WRITE = re.compile(r"\bREAD\s+WRITE\b", re.I)
_PASSWORD = re.compile(r"\bPASSWORD\b", re.I)


@dataclass
class Stmt:
    """A parsed statement: its route, tree and parameter types."""

    sql: str
    route: str  # empty, begin, commit, rollback, rollback_to, savepoint, set, reset, show,
    #   discard, deallocate, noop, write, unsupported, metric, catalog
    tree: exp.Expression | None = None
    param_oids: list[int] = field(default_factory=list)
    info: dict[str, Any] = field(default_factory=dict)


class StatementLog:
    """JSON lines, one per statement: who, what, how it was routed, the metric query."""

    def __init__(self, path: Path | None):
        self.path = Path(path) if path else None
        self.lock = threading.Lock()

    def write(self, conn: Connection, stmt: Stmt | None, sql: str, params: list[Any] | None, *,
              ok: bool, route: str, ms: float, rows: int | None = None,
              error: PgError | None = None, query: Any = None, build: str | None = None) -> None:  # fmt: skip
        if self.path is None:
            return
        redacted = bool(_PASSWORD.search(sql))
        rec: dict[str, Any] = {
            "t": dt.datetime.now(dt.UTC).isoformat(timespec="milliseconds"),
            "user": conn.user, "app": conn.settings.get("application_name", ""),
            "peer": conn.peer, "tls": conn.tls, "route": route, "ok": ok,
            "sql": "(not logged: the statement names a password)" if redacted else sql,
            "ms": round(ms, 1),
        }  # fmt: skip
        if params and not redacted:
            rec["params"] = [None if p is None else str(p) for p in params]
        if rows is not None:
            rec["rows"] = rows
        if error is not None:
            rec["code"], rec["error"] = error.code, error.message
        if query is not None:
            rec["query"] = _query_json(query)
        if build:
            rec["build"] = build
        line = json.dumps(rec, default=str, ensure_ascii=False)
        with self.lock:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line + "\n")


def _query_json(q: Any) -> dict[str, Any]:
    return {
        "metrics": list(q.metrics),
        "group_by": [g.name + (f"@{g.grain}" if g.grain else "") for g in q.group_by],
        "where": list(q.where),
        "order_by": [("-" if o.descending else "") + o.name for o in q.order_by],
        "limit": q.limit,
    }


class Gateway:
    """The backend of the protocol server: the routes above, over one MetricService."""

    def __init__(self, service: MetricService, *, database: str = "concilium",
                 log_path: Path | None = None, reload_interval: float = RELOAD_INTERVAL):  # fmt: skip
        self.service = service
        self.database = database
        self.statement_log = StatementLog(log_path)
        self.reload_interval = reload_interval
        self._service_lock = threading.RLock()  # the service is called by one thread at a time
        self._last_reload = time.monotonic()
        self._tables: dict[str, MetricTable] = {}
        self._catalog: Catalog | None = None
        self._set_tables(service.tables())

    # -- the build
    def _set_tables(self, tables: list[MetricTable]) -> None:
        old = self._catalog
        self._tables = {t.name.lower(): t for t in tables}
        self._catalog = Catalog(list(tables), database=self.database)
        if old is not None:
            old.close()

    def tables(self) -> Mapping[str, MetricTable]:
        return self._tables

    def maybe_reload(self) -> None:
        now = time.monotonic()
        if now - self._last_reload < self.reload_interval:
            return
        with self._service_lock:
            if now - self._last_reload < self.reload_interval:
                return
            self._last_reload = now
            try:
                changed = self.service.reload()
            except Exception:
                log.exception("MetricService.reload failed; keeping the build in use")
                return
            if changed:
                self._set_tables(self.service.tables())
                log.info(
                    "switched to a newer build: %s", ", ".join(sorted(self._tables)) or "no metrics"
                )

    def close(self) -> None:
        if self._catalog is not None:
            self._catalog.close()

    # -- Backend: prepare
    def kind(self, stmt: Stmt) -> str:
        return (
            stmt.route if stmt.route in ("begin", "commit", "rollback", "rollback_to") else "other"
        )

    def prepare(self, sql: str, param_oids: list[int], conn: Connection) -> Stmt:
        words = first_words(sql, 4)
        if not words:
            return Stmt(sql, "empty")
        w = words[0]
        if w in ("BEGIN", "START"):
            if _READ_WRITE.search(sql):
                raise PgError(
                    "cannot start a read-write transaction: the gateway is read-only", READ_ONLY
                )
            return Stmt(sql, "begin")
        if w in ("COMMIT", "END") or (w == "PREPARE" and words[1:2] == ["TRANSACTION"]):
            return Stmt(sql, "commit")
        if w in ("ROLLBACK", "ABORT"):
            return Stmt(sql, "rollback_to" if "TO" in words[1:3] else "rollback")
        if w in ("SAVEPOINT", "RELEASE"):
            return Stmt(sql, "savepoint", info={"tag": w})
        if w == "SET":
            return Stmt(sql, "set")
        if w == "RESET":
            return Stmt(sql, "reset")
        if w == "SHOW":
            return Stmt(sql, "show")
        if w == "DISCARD":
            return Stmt(sql, "discard")
        if w == "DEALLOCATE":
            return Stmt(sql, "deallocate")
        if w in ("LISTEN", "UNLISTEN", "CLOSE"):
            return Stmt(sql, "noop", info={"tag": w})
        if w in _WRITES:
            raise PgError(f"cannot execute {w} in a read-only transaction: the metrics gateway is "
                          "read-only", READ_ONLY)  # fmt: skip
        if w in _UNSUPPORTED:
            raise PgError(f"{w} is not supported by the metrics gateway", FEATURE_NOT_SUPPORTED,
                          "send a SELECT over metrics.<metric>")  # fmt: skip
        tree = parse(sql)
        writes = tuple(getattr(exp, n) for n in ("Insert", "Update", "Delete", "Merge", "Create",
                                                   "Drop", "Alter") if hasattr(exp, n))  # fmt: skip
        if isinstance(tree, writes) or tree.find(*writes) is not None:
            raise PgError("cannot execute a write in a read-only transaction: the metrics "
                          "gateway is read-only", READ_ONLY)  # fmt: skip
        if not isinstance(tree, exp.Query):
            raise PgError(f"{w} is not supported by the metrics gateway", FEATURE_NOT_SUPPORTED)
        route = "metric" if metric_table_refs(tree, self._tables) else "catalog"
        oids = self._param_types(tree, param_oids, route)
        return Stmt(sql, route, tree, oids)

    def _param_types(self, tree: exp.Expression, declared: list[int], route: str) -> list[int]:
        numbers = parameter_numbers(tree)
        n = max([len(declared), *numbers, 0])
        oids = list(declared) + [0] * (n - len(declared))
        inferred: dict[int, int] = {}
        if route == "metric":
            cols = {}
            for t in metric_table_refs(tree, self._tables):
                table = self._tables.get(t.name.lower())
                if table is not None:
                    cols.update({c.name.lower(): c for c in table.columns})
            for p in tree.find_all(exp.Parameter):
                num = p.this.name if isinstance(p.this, exp.Expression) else str(p.this)
                if not str(num).isdigit():
                    continue
                parent = p.parent
                if isinstance(parent, (exp.Limit, exp.Offset, exp.Fetch)):
                    inferred[int(num)] = T.INT8
                    continue
                while isinstance(parent, (exp.Cast, exp.Paren)):
                    parent = parent.parent
                if isinstance(parent, (exp.Binary, exp.In, exp.Between)):
                    other = [a for a in parent.args.values() if isinstance(a, exp.Column)]
                    for c in other:
                        col = cols.get(c.name.lower())
                        if col is not None:
                            inferred[int(num)] = T.COLUMN_TYPE_OID.get(col.type, T.TEXT)
        else:
            for p in tree.find_all(exp.Parameter):
                if isinstance(p.parent, (exp.Limit, exp.Offset, exp.Fetch)):
                    num = p.this.name if isinstance(p.this, exp.Expression) else str(p.this)
                    if str(num).isdigit():
                        inferred[int(num)] = T.INT8
        return [o or inferred.get(i + 1, T.TEXT) for i, o in enumerate(oids)]

    # -- Backend: describe
    def describe(
        self, stmt: Stmt, params: list[Any] | None, conn: Connection
    ) -> list[Field] | None:
        if stmt.route == "metric":
            return self._plan(stmt, params).fields()
        if stmt.route == "catalog":
            tree = bind(stmt.tree, params)
            return self._catalog_run(tree, conn).fields
        if stmt.route == "show":
            return self._show(stmt.sql, conn).fields
        return None

    # -- Backend: execute
    def execute(self, stmt: Stmt, params: list[Any], conn: Connection) -> Result:
        start = time.perf_counter()
        route = stmt.route
        extra: dict[str, Any] = {}
        try:
            res = self._execute(stmt, params, conn, extra)
        except PgError as e:
            self.statement_log.write(conn, stmt, stmt.sql, params, ok=False, route=route,
                                     ms=(time.perf_counter() - start) * 1000, error=e, **extra)  # fmt: skip
            raise
        self.statement_log.write(conn, stmt, stmt.sql, params, ok=True, route=route,
                                 ms=(time.perf_counter() - start) * 1000,
                                 rows=len(res.rows) if res.fields is not None else None, **extra)  # fmt: skip
        return res

    def _execute(self, stmt: Stmt, params: list[Any], conn: Connection, extra: dict) -> Result:
        r = stmt.route
        if r == "empty":
            return Result(None, tag="EMPTY")
        if r == "begin":
            return Result(None, tag="BEGIN")
        if r == "commit":
            return Result(None, tag="COMMIT")
        if r in ("rollback", "rollback_to"):
            return Result(None, tag="ROLLBACK")
        if r in ("savepoint", "noop"):
            return Result(None, tag=stmt.info["tag"])
        if r == "set":
            return self._set(stmt.sql, conn)
        if r == "reset":
            return self._reset(stmt.sql, conn)
        if r == "show":
            return self._show(stmt.sql, conn)
        if r == "discard":
            conn.settings.update({k: v for k, v in default_settings().items()
                                  if k not in ("application_name", "session_authorization")})  # fmt: skip
            if "ALL" in first_words(stmt.sql):
                conn.statements = {k: v for k, v in conn.statements.items() if k == ""}
            return Result(None, tag="DISCARD ALL" if "ALL" in first_words(stmt.sql) else "DISCARD")
        if r == "deallocate":
            words = first_words(stmt.sql, 3)
            name = [x for x in stmt.sql.split()[1:] if x.upper() != "PREPARE"]
            if words[1:2] == ["ALL"] or words[2:3] == ["ALL"]:
                conn.statements = {k: v for k, v in conn.statements.items() if k == ""}
            elif name:
                key = name[0].strip('"').rstrip(";")
                if key not in conn.statements:
                    raise PgError(f'prepared statement "{key}" does not exist', "26000")
                conn.statements.pop(key, None)
            return Result(None, tag="DEALLOCATE")
        if r == "catalog":
            self.maybe_reload()
            return self._catalog_run(bind(stmt.tree, params), conn)
        if r == "metric":
            self.maybe_reload()
            return self._metric(stmt, params, conn, extra)
        raise PgError(f"cannot run a {r} statement", INTERNAL)

    def _catalog_run(self, tree: exp.Expression, conn: Connection) -> Result:
        cat = self._catalog
        assert cat is not None
        return cat.run(tree, conn.settings, conn.user)

    def _plan(self, stmt: Stmt, params: list[Any] | None) -> Plan:
        return translate(bind(stmt.tree, params), self._tables)

    def _metric(self, stmt: Stmt, params: list[Any], conn: Connection, extra: dict) -> Result:
        plan = self._plan(stmt, params)
        extra["query"] = plan.query
        if conn.cancelled.is_set():
            raise PgError("canceling statement due to user request", "57014")
        with self._service_lock:
            try:
                res = self.service.query(plan.query)
            except MetricRefused as e:
                code = getattr(e, "sqlstate", None) or INSUFFICIENT_PRIVILEGE
                raise PgError(e.reason, code, e.hint or None) from None
            except PgError:
                raise
            except Exception as e:
                log.exception("MetricService.query failed")
                raise PgError(f"the metric service failed: {type(e).__name__}: "
                              f"{str(e).splitlines()[0][:300] if str(e) else ''}", INTERNAL) from None  # fmt: skip
        extra["build"] = res.build
        index = _result_index(res.columns)
        positions = []
        for o in plan.outs:
            i = _find(index, o.column)
            if i is None:
                raise PgError(f"the metric service's answer has no column {o.source} "
                              f"(it has {', '.join(c.name for c in res.columns)})", INTERNAL)  # fmt: skip
            positions.append(i)
        rows = [tuple(convert(row[i], o.cast) for i, o in zip(positions, plan.outs, strict=True))
                for row in res.rows]  # fmt: skip
        return Result(plan.fields(), rows)

    # -- SET, RESET, SHOW
    def _set(self, sql: str, conn: Connection) -> Result:
        m = _SET.match(sql.strip().rstrip(";"))
        if not m:
            raise PgError(f"cannot read the SET statement: {sql[:80]}", "42601")
        if m.group("chars") or m.group("tx"):
            if _READ_WRITE.search(sql):
                raise PgError(
                    "cannot set transaction read-write mode: the gateway is read-only", READ_ONLY
                )
            iso = re.search(r"ISOLATION\s+LEVEL\s+(READ\s+UNCOMMITTED|READ\s+COMMITTED|REPEATABLE\s+READ|SERIALIZABLE)",
                            sql, re.I)  # fmt: skip
            if iso:
                conn.settings["transaction_isolation"] = " ".join(iso.group(1).lower().split())
            return Result(None, tag="SET")
        if m.group("role"):
            raise PgError(
                "SET ROLE and SET SESSION AUTHORIZATION are not supported", FEATURE_NOT_SUPPORTED
            )
        if m.group("tz"):
            name, value = "TimeZone", m.group("tz")
        else:
            name, value = m.group("name"), m.group("value")
        value = value.strip().rstrip(";").strip()
        if value.upper() in ("DEFAULT", "LOCAL"):
            value = default_settings().get(_canonical(name, conn), "")
        value = value.strip().strip("'\"")
        key = _canonical(name, conn)
        low = key.lower()
        if low in ("default_transaction_read_only", "transaction_read_only") and value.lower() in (
            "off",
            "false",
            "0",
            "no",
        ):
            raise PgError(
                "cannot set transaction read-write mode: the gateway is read-only", READ_ONLY
            )
        if low == "client_encoding" and value.upper().replace("-", "") not in ("UTF8", "UNICODE"):
            raise PgError(f'the gateway speaks UTF8 only, not "{value}"', INVALID_PARAMETER)
        if low == "client_encoding":
            value = "UTF8"
        conn.settings[key] = value
        report = {key: value} if key in REPORTED else None
        return Result(None, tag="SET", report=report)

    def _reset(self, sql: str, conn: Connection) -> Result:
        words = sql.strip().rstrip(";").split()
        defaults = default_settings()
        if len(words) >= 2 and words[1].upper() == "ALL":
            keep = {k: conn.settings[k] for k in ("application_name", "session_authorization")}
            conn.settings = {**defaults, **keep}
        elif len(words) >= 2:
            key = _canonical(words[1], conn)
            conn.settings[key] = defaults.get(key, "")
        return Result(None, tag="RESET")

    def _show(self, sql: str, conn: Connection) -> Result:
        m = _SHOW.match(sql.strip().rstrip(";"))
        name = " ".join((m.group("name") if m else "").split()).strip('"')
        key = _SHOW_ALIAS.get(name.lower(), name)
        if key.lower() == "all":
            rows = sorted(conn.settings.items())
            return Result([Field("name", T.TEXT), Field("setting", T.TEXT), Field("description", T.TEXT)],
                          [(k, v, "") for k, v in rows], f"SHOW {len(rows)}")  # fmt: skip
        k = _canonical(key, conn)
        if k not in conn.settings:
            raise PgError(f'unrecognized configuration parameter "{key}"', "42704")
        return Result([Field(k.lower() if k != "TimeZone" else "TimeZone", T.TEXT)],
                      [(conn.settings[k],)], "SHOW")  # fmt: skip


def _canonical(name: str, conn: Connection) -> str:
    low = name.lower()
    for k in conn.settings:
        if k.lower() == low:
            return k
    for k in default_settings():
        if k.lower() == low:
            return k
    return name


def _result_index(columns) -> dict[str, int]:
    return {c.name: i for i, c in enumerate(columns)}


def _find(index: dict[str, int], column) -> int | None:
    """The position of a table column in the service's answer (by name; for time, also by the
    time dimension's name with the grain)."""
    if column.name in index:
        return index[column.name]
    if column.kind == "time":
        from .translate import time_base

        base, grain = time_base(column), column.grain or "day"
        for name in (f"{base}__{grain}", base):
            if name in index:
                return index[name]
    return None


# ----------------------------------------------------------------------------- TLS


TRUSTED_CERT_NOTE = (
    "Power BI and Excel (Npgsql 4.0) check the certificate against the Windows certificate "
    "store when the connection is encrypted, and reject a self-signed one ('The remote "
    "certificate is invalid according to the validation procedure'). Serve a certificate the "
    "client trusts with --tls-cert/--tls-key: one from your organisation's CA, or one made "
    "with mkcert (mkcert -install on the client machine, then mkcert localhost 127.0.0.1). "
    "A self-signed certificate (--tls-self-signed) is for tests and for tools that can skip "
    "the check (psql sslmode=require, Npgsql Trust Server Certificate=true)."
)


def tls_context(cert: Path, key: Path) -> ssl.SSLContext:
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(str(cert), str(key))
    return ctx


def self_signed(folder: Path, hosts: list[str]) -> tuple[Path, Path]:
    """A self-signed certificate for ``hosts`` (made with openssl, or the cryptography package
    when it is installed), in ``folder``."""
    folder.mkdir(parents=True, exist_ok=True)
    crt, key = folder / "gateway.crt", folder / "gateway.key"
    names = []
    for h in dict.fromkeys(hosts):
        try:
            ipaddress.ip_address(h)
            names.append(f"IP:{h}")
        except ValueError:
            names.append(f"DNS:{h}")
    try:
        _self_signed_cryptography(crt, key, hosts)
        return crt, key
    except ImportError:
        pass
    openssl = shutil.which("openssl")
    if openssl is None:
        raise RuntimeError("--tls-self-signed needs openssl on the PATH or the cryptography "
                           "package; or pass --tls-cert and --tls-key")  # fmt: skip
    subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "30",
                    "-subj", "/CN=Concilium metrics gateway (self-signed)",
                    "-addext", "subjectAltName=" + ",".join(names),
                    "-keyout", str(key), "-out", str(crt)],
                   check=True, capture_output=True)  # fmt: skip
    key.chmod(0o600)
    return crt, key


def _self_signed_cryptography(crt: Path, key: Path, hosts: list[str]) -> None:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    k = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, "Concilium metrics gateway (self-signed)")]
    )
    alt = []
    for h in dict.fromkeys(hosts):
        try:
            alt.append(x509.IPAddress(ipaddress.ip_address(h)))
        except ValueError:
            alt.append(x509.DNSName(h))
    now = dt.datetime.now(dt.UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(k.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=30))
            .add_extension(x509.SubjectAlternativeName(alt), critical=False)
            .sign(k, hashes.SHA256()))  # fmt: skip
    key.write_bytes(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption()))  # fmt: skip
    key.chmod(0o600)
    crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


# ----------------------------------------------------------------------------- serve


@dataclass
class ServeConfig:
    host: str = "127.0.0.1"
    port: int = 5433
    tls_cert: Path | None = None
    tls_key: Path | None = None
    tls_self_signed: bool = False
    users: Path | None = None
    auth: str = "scram"  # with a users file: scram or password (cleartext)
    log: Path | None = None
    max_connections: int = 32
    database: str = "concilium"


class ConfigError(Exception):
    """A configuration the gateway refuses to start with."""


def check_config(cfg: ServeConfig) -> None:
    """The rules for binding: loopback by default; another address needs TLS and users."""
    if (cfg.tls_cert is None) != (cfg.tls_key is None):
        raise ConfigError("--tls-cert and --tls-key go together")
    if cfg.tls_cert is not None and cfg.tls_self_signed:
        raise ConfigError("give --tls-cert/--tls-key or --tls-self-signed, not both")
    tls = cfg.tls_cert is not None or cfg.tls_self_signed
    if not _is_loopback_bind(cfg.host):
        if not tls or cfg.users is None:
            raise ConfigError(
                f"refusing to listen on {cfg.host}: an address other machines reach needs TLS "
                "(--tls-cert/--tls-key) and a users file (--users). Without them the gateway "
                "listens on 127.0.0.1 only."
            )
    if cfg.users is not None and not Path(cfg.users).exists():
        raise ConfigError(f"the users file {cfg.users} does not exist: create it with "
                          f"concilium serve --add-user NAME --users {cfg.users}")  # fmt: skip
    if cfg.auth not in ("scram", "password"):
        raise ConfigError("--auth is scram or password")


def _is_loopback_bind(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    return bool(infos) and all(is_loopback(i[4][0]) for i in infos)


def make_server(service: MetricService, cfg: ServeConfig) -> tuple[PgServer, Gateway]:
    check_config(cfg)
    ctx = None
    if cfg.tls_cert is not None:
        ctx = tls_context(cfg.tls_cert, cfg.tls_key)
    elif cfg.tls_self_signed:
        folder = Path(tempfile.mkdtemp(prefix="concilium-tls-"))
        try:  # the key lives in memory only, for this run
            crt, key = self_signed(folder, ["localhost", "127.0.0.1", "::1", cfg.host])
            ctx = tls_context(crt, key)
        finally:
            shutil.rmtree(folder, ignore_errors=True)
    if cfg.users is not None:
        auth = AuthConfig(cfg.auth, Users(cfg.users))
    else:
        auth = AuthConfig("trust")
    gw = Gateway(service, database=cfg.database, log_path=cfg.log)
    server = PgServer(gw, cfg.host, cfg.port, ssl_context=ctx, auth=auth,
                      max_connections=cfg.max_connections)  # fmt: skip
    return server, gw
