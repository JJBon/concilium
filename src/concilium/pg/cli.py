"""``concilium serve``: the command line of the PostgreSQL gateway."""

from __future__ import annotations

import argparse
import getpass
import logging
import sys
from pathlib import Path

HELP = """Serve a build's metrics over the PostgreSQL protocol, read-only, for BI tools (Power BI,
Excel, Metabase, Superset, DBeaver, psql): schema "metrics", one table per metric. MetricFlow
writes every statement that runs on the warehouse; what it cannot answer is refused.

Listens on 127.0.0.1 by default. Another address needs TLS (--tls-cert/--tls-key) and a users
file (--users). Without a users file, sign-in is trust, for the loopback interface only.

Power BI and Excel check the server certificate when the connection is encrypted: a
self-signed certificate is rejected there. Use --tls-cert/--tls-key with a certificate the
Windows machine trusts (your organisation's CA, or mkcert's local CA).

Users: concilium serve --add-user NAME --users FILE (asks for the password, or reads one line
from standard input). The file holds salted SCRAM-SHA-256 hashes, never passwords."""


def add_parser(sub) -> argparse.ArgumentParser:
    sv = sub.add_parser(
        "serve",
        help="serve the metrics of a build over the PostgreSQL protocol (for BI tools)",
        description=HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sv.add_argument("dbt_dir", nargs="?", type=Path, metavar="DBT_DIR",
                    help="the built dbt project (concilium build)")  # fmt: skip
    sv.add_argument("--model", type=Path, help="the model file to check the project against "
                    "(model check --dbt); while it fails, no metric is answered")  # fmt: skip
    sv.add_argument("--host", default="127.0.0.1", help="address to listen on (default 127.0.0.1)")
    sv.add_argument("--port", type=int, default=5433, help="port (default 5433)")
    sv.add_argument("--tls-cert", type=Path, help="the server certificate (PEM), with --tls-key")
    sv.add_argument("--tls-key", type=Path, help="the certificate's private key (PEM)")
    sv.add_argument("--tls-self-signed", action="store_true",
                    help="make a self-signed certificate for this run (tests, psql, DBeaver; "
                    "Power BI and Excel reject it with encryption on)")  # fmt: skip
    sv.add_argument("--users", type=Path, help="the users file (name:SCRAM-SHA-256 hash)")
    sv.add_argument("--auth", choices=("scram", "password"), default="scram",
                    help="with --users: SCRAM-SHA-256 (default) or a cleartext password, for an "
                    "old client (sent inside TLS, or on the loopback interface)")  # fmt: skip
    sv.add_argument("--log", type=Path, help="append every statement as a JSON line to FILE "
                    "(never a password)")  # fmt: skip
    sv.add_argument("--max-connections", type=int, default=32, help="default 32")
    sv.add_argument("--keep-open", action="store_true",
                    help="hold the warehouse open between queries: faster, but while the gateway "
                    "runs no other program can write to it (mf query, dbt; on Windows concilium "
                    "build)")  # fmt: skip
    sv.add_argument("--add-user", metavar="NAME", help="add or replace NAME in --users and exit; "
                    "the password is asked for, or read from standard input")  # fmt: skip
    return sv


def _read_password(name: str) -> str:
    if sys.stdin.isatty():
        first = getpass.getpass(f"password for {name}: ")
        again = getpass.getpass("again: ")
        if first != again:
            raise ValueError("the passwords differ")
        return first
    line = sys.stdin.readline()
    return line[:-1] if line.endswith("\n") else line


def run(args) -> int:
    from .auth import add_user

    if args.add_user:
        if args.users is None:
            print("error: --add-user needs --users FILE", file=sys.stderr)
            return 2
        try:
            new = add_user(args.users, args.add_user, _read_password(args.add_user))
        except ValueError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        print(f"{'added' if new else 'replaced'} {args.add_user} in {args.users}")
        return 0
    if args.dbt_dir is None:
        print("error: concilium serve needs DBT_DIR (or --add-user)", file=sys.stderr)
        return 2
    return _serve(args)


def _serve(args) -> int:
    from ..metrics import MetricRefused, MetricService
    from .server import TRUSTED_CERT_NOTE, ConfigError, ServeConfig, check_config, make_server

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    for name in ("metricflow", "metricflow_semantics", "dbt_metricflow", "dbt"):
        logging.getLogger(name).setLevel(logging.WARNING)
    cfg = ServeConfig(host=args.host, port=args.port, tls_cert=args.tls_cert, tls_key=args.tls_key,
                      tls_self_signed=args.tls_self_signed, users=args.users, auth=args.auth,
                      log=args.log, max_connections=args.max_connections)  # fmt: skip
    try:
        check_config(cfg)
    except ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    try:  # keep_open only when asked: the default is the interface's own
        extra = {"keep_open": True} if args.keep_open else {}
        service = MetricService.open(args.dbt_dir, args.model, **extra)
    except MetricRefused as e:
        print(f"error: {e.reason}" + (f"\nhint: {e.hint}" if e.hint else ""), file=sys.stderr)
        return 2
    except (ValueError, ImportError) as e:  # not a generated project; no dbt extra
        print(f"error: {e}", file=sys.stderr)
        return 2
    try:
        server, gw = make_server(service, cfg)
        try:
            host, port = server.bind()
        except OSError as e:
            print(
                f"error: cannot listen on {cfg.host}:{cfg.port}: {e.strerror or e}", file=sys.stderr
            )
            return 2
        tls = ("a self-signed certificate" if cfg.tls_self_signed else
               str(cfg.tls_cert) if cfg.tls_cert else "off")  # fmt: skip
        sign_in = f"{cfg.auth} ({cfg.users})" if cfg.users else "trust (loopback only)"
        print(f"concilium serve: listening on {host}:{port}; TLS {tls}; sign-in {sign_in}; "
              f"metrics: {', '.join(sorted(gw.tables())) or '(none)'}", file=sys.stderr)  # fmt: skip
        refusal = getattr(service, "refusal", None)
        if refusal:
            print(f"warning: every metric query is refused until this is fixed: {refusal}",
                  file=sys.stderr)  # fmt: skip
        if cfg.tls_self_signed:
            print(TRUSTED_CERT_NOTE, file=sys.stderr)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.shutdown()
            gw.close()
    finally:
        service.close()
    return 0
