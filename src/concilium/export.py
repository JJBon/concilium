"""Export the engine's outputs for a warehouse: a separate DuckDB file, or Parquet files.

dbt (with dbt-duckdb) reads the golden satellites, the references and the id registry as
sources. It reads them from an export, not from the engine's own file, because DuckDB lets one
process open a database file for writing and then no other process may open it at all, not
even to read: dbt would fail while an engine process (``concilium mcp``, ``concilium ingest``)
holds the store, and a dbt run would stop the engine. The export is taken under the store's
writer lock, in one transaction, so it is one consistent state; it holds only the documented
outputs, and the warehouse owns the file it reads. No table that holds source records or claims
is exported: not the records, not ``T__record_versions`` (every version of every record), not
the claims, values, lineage, questions or decisions (``EXPORTED`` is the whole list).

The engine's own connection cannot write files (its external access is off, see
``concilium.backend``). The rows are read through it and written by a separate, short-lived
connection that runs only the statements below, on the path given.

Tables, per entity type ``T`` in the store (each only if the store has it):

- ``T__golden_<view>``: every row (history), as in the store (see ``sql.golden_layout``);
- ``T__references``: the references as resolved at the export (a table, not a view);
- ``T__entities`` (record_id, entity_id), ``T__aliases`` (alias_id, entity_id, since) and
  ``T__entity_ids`` (the registry: entity_id, seq, first_record, origin, parent, created_at);

and ``concilium_export``: one row per table (table_name, entity_type, rows, exported_at).
"""

from __future__ import annotations

import os
import re
import shutil
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .backend import DuckDBBackend, WriterBusy, quote_ident, quote_literal

_PLAIN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# every table of a type the export copies (after its golden satellites); nothing else is
REGISTRY = ("entities", "aliases", "entity_ids")
EXPORTED = ("golden_<view>", "references", *REGISTRY)
MANIFEST = "concilium_export"
_CHUNK = 50_000


def tables_to_export(db: DuckDBBackend, types: Sequence[str] | None = None) -> list[tuple]:
    """(entity type, table) for every output table of the store, in a stable order."""
    rows = db.query(
        "SELECT DISTINCT table_name FROM information_schema.tables WHERE table_schema = 'main' "
        "ORDER BY table_name"
    )
    names = {r["table_name"] for r in rows}
    found = sorted(n[: -len("__definition")] for n in names if n.endswith("__definition"))
    if types is not None:
        unknown = sorted(set(types) - set(found))
        if unknown:
            raise ValueError(f"the store has no entity type {', '.join(unknown)}")
        found = [t for t in found if t in types]
    out = []
    for t in found:
        out += [(t, n) for n in sorted(names) if n.startswith(f"{t}__golden_")]
        out += [(t, f"{t}__{x}") for x in ("references", *REGISTRY) if f"{t}__{x}" in names]
    return out


def export_file(
    store: str | Path,
    out: str | Path,
    *,
    types: Sequence[str] | None = None,
    format: str | None = None,
    busy_timeout: float = 30.0,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, int]:
    """``export`` from a store file, opened read-only for the export and closed after it.
    While another process has the file open for writing (DuckDB then lets no other process
    open it), wait and retry for up to ``busy_timeout`` seconds, then raise ``WriterBusy``.
    ``concilium mcp`` and ``concilium ingest`` close the file between tool calls and batches,
    so an export waits for the next gap; an application that keeps its engine open exports
    through it instead (``Engine.export``)."""
    end, wait = clock() + busy_timeout, 0.05
    while True:
        try:
            db = DuckDBBackend(store, read_only=True)
            break
        except WriterBusy:
            if clock() >= end:
                raise
            time.sleep(min(wait, max(0.0, end - clock())))
            wait = min(wait * 2, 1.0)
    try:
        return export(db, out, types=types, format=format)
    finally:
        db.con.close()


def export(
    db: DuckDBBackend,
    out: str | Path,
    *,
    types: Sequence[str] | None = None,
    format: str | None = None,
    now: datetime | None = None,
) -> dict[str, int]:
    """Write the store's outputs to ``out``: a DuckDB file (``.duckdb``, ``.db``; replaced
    whole, atomically) or a directory of Parquet files (``format="parquet"``, or a path with
    no suffix; one ``<table>.parquet`` each). A Parquet export is written into a new directory
    next to ``out`` that then takes its place, so the directory always holds one export, whole,
    and no file of an earlier one (another type, a view no longer declared) is left in it; a
    directory that holds anything but Parquet files is not replaced. Returns the rows per
    table."""
    import duckdb

    out = Path(out)
    fmt = format or ("duckdb" if out.suffix.lower() in (".duckdb", ".db") else "parquet")
    if fmt not in ("duckdb", "parquet"):
        raise ValueError('format is "duckdb" or "parquet"')
    if db.path and out.resolve() == Path(db.path).resolve():
        raise ValueError("the export is a separate file, not the store itself")
    stamp = (now or datetime.now(UTC).replace(tzinfo=None)).replace(microsecond=0)
    if fmt == "duckdb":
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(f".{out.name}.part")
        tmp.unlink(missing_ok=True)
        target = duckdb.connect(str(tmp))
    else:
        if out.exists() and (
            not out.is_dir() or any(f.is_dir() or f.suffix != ".parquet" for f in out.iterdir())
        ):
            raise ValueError(
                f"{out} is not a directory of an earlier export (it holds other files): "
                "name a new directory, or an earlier export's"
            )
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(f".{out.name}.part")
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir()
        target = duckdb.connect(":memory:")
    counts: dict[str, int] = {}
    try:
        target.execute(
            f"CREATE TABLE {MANIFEST} (table_name VARCHAR, entity_type VARCHAR, rows BIGINT, "
            "exported_at TIMESTAMP)"
        )
        with db.writer(), db.transaction():  # one consistent state of the store
            for etype, table in tables_to_export(db, types):
                counts[table] = _copy(db, table, target)
                target.execute(
                    f"INSERT INTO {MANIFEST} VALUES (?, ?, ?, ?)",
                    [table, etype, counts[table], stamp],
                )
        if fmt == "duckdb":
            target.execute("CHECKPOINT")
            target.close()
            _in_use(lambda: os.replace(tmp, out), out)
        else:
            for table in [*counts, MANIFEST]:
                dest = tmp / f"{table}.parquet"
                target.execute(
                    f"COPY {quote_ident(table)} TO {quote_literal(str(dest))} (FORMAT PARQUET)"
                )
            target.close()
            _in_use(lambda: _swap(tmp, out), out)
    except BaseException:
        target.close()
        if fmt == "duckdb":
            tmp.unlink(missing_ok=True)
        else:
            shutil.rmtree(tmp, ignore_errors=True)
        raise
    return counts


def _in_use(step, out: Path) -> None:
    """Run the step that puts the new export in place. On Windows a file another program has
    open (dbt, say, which attaches the export) cannot be replaced: say so plainly."""
    try:
        step()
    except PermissionError as e:
        raise OSError(
            f"{out} is open in another program, so the new export cannot take its place (on "
            "Windows a file in use cannot be replaced). Close that program (a dbt run, a "
            "database viewer, a Python session) and export again; the earlier export is as "
            f"it was ({e.strerror})"
        ) from None


def _swap(new: Path, out: Path) -> None:
    """The new directory takes the place of ``out``: two renames (a reader sees the old
    export or the new one, or for that instant none), then the old one is removed."""
    if not out.exists():
        os.rename(new, out)
        return
    old = out.with_name(f".{out.name}.old")
    shutil.rmtree(old, ignore_errors=True)
    os.rename(out, old)
    os.rename(new, out)
    shutil.rmtree(old, ignore_errors=True)


def _copy(db: DuckDBBackend, table: str, target: Any) -> int:
    """One table (or view) of the store into the target, with its column types."""
    if not _PLAIN.match(table):
        raise ValueError(f"not a plain table name: {table!r}")
    described = db.con.execute(f"DESCRIBE SELECT * FROM {table}").fetchall()
    cols = [(r[0], r[1]) for r in described]
    target.execute(
        f"CREATE OR REPLACE TABLE {quote_ident(table)} ("
        + ", ".join(f"{quote_ident(c)} {t}" for c, t in cols)
        + ")"
    )
    cur = db.con.execute(f"SELECT * FROM {table}")
    n = 0
    names = ", ".join(quote_ident(c) for c, _ in cols)
    unnest = ", ".join(f"UNNEST(${i + 1})" for i in range(len(cols)))
    while rows := cur.fetchmany(_CHUNK):
        target.execute(
            f"INSERT INTO {quote_ident(table)} ({names}) SELECT {unnest}",
            [list(c) for c in zip(*rows, strict=True)],
        )
        n += len(rows)
    return n
