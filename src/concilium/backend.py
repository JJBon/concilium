"""The backend layer: where the engine's SQL runs.

The engine writes every query once, as a SELECT in one canonical dialect (DuckDB's), and hands it
to a backend. A backend owns storage and the few statements that differ most between engines
(create, insert, delete). A backend for another engine transpiles the SELECTs with SQLGlot, the
approach Splink uses to run one set of SQL on several engines. See docs/backends.md.

Only DuckDB is implemented today.

**No external access.** Every connection is opened with ``enable_external_access = false``
(no file, network or extension access from SQL), ``autoload_known_extensions`` and
``autoinstall_known_extensions`` off, and ``lock_configuration = true`` (no SQL statement can
change these). Input files are read by a separate, short-lived connection that runs only the
backend's own ``read_csv`` / ``read_parquet`` / ``read_json`` of the given path, and copied in as
text. The path is one exact, regular file (``exact_file``): a path with glob characters, which
the readers would take as a pattern for other files, and a URL are refused. So no text that reaches the engine's SQL (a definition, a model file, a record) can read a
file or reach the network.

**One writer at a time.** DuckDB lets one process open a database file for writing. Inside that
process, several connections to one file share it, but their concurrent writes conflict. The
engine therefore takes a **writer lock** per database (per file, or per in-memory database) for
each operation that writes, and runs the operation in **one transaction**: writers in one
process wait their turn (up to ``lock_timeout`` seconds, then ``WriterBusy``), a failure rolls
the whole operation back, and a second process that tries to open the file gets ``WriterBusy``
instead of a corrupted store. Readers do not wait: each query sees the last committed state.
"""

from __future__ import annotations

import os
import re
import stat
import threading
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Protocol

import sqlglot

CANONICAL_DIALECT = "duckdb"
_TABLE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def quote_literal(value: str) -> str:
    """A SQL string literal, safely quoted."""
    return sqlglot.exp.Literal.string(str(value)).sql(dialect=CANONICAL_DIALECT)


GLOB_CHARS = frozenset("*?[]{}")


def exact_file(path: str | Path, within: Sequence[str | Path] | None = None) -> Path:
    """The real path of one regular file, checked right before it is read.

    DuckDB's readers take a path as a pattern: ``*``, ``?``, ``[...]`` and ``{...}`` match
    other files, and ``*`` follows directory links, so a name with one of them could read files
    elsewhere. Such a path is refused (as given and once links are resolved), and so is a URL;
    the path is resolved (links followed), must name a regular file (not a directory, a pipe or
    a device) and, with ``within``, lie inside one of those directories."""
    s = str(path)
    if "://" in s:
        raise ValueError(f"{s!r} is a URL: only local files are read")
    if GLOB_CHARS & set(s):
        raise ValueError(
            f"{s!r}: a file path with * ? [ ] {{ or }} is refused (the reader would take it "
            "as a pattern for several files): rename the file or its directory"
        )
    p = Path(s).resolve()
    if GLOB_CHARS & set(str(p)):
        raise ValueError(
            f"{s!r} leads to {str(p)!r}, a path with * ? [ ] {{ or }}: refused (the reader "
            "would take it as a pattern for several files)"
        )
    if within is not None:
        dirs = [Path(d).resolve() for d in within]
        if not any(p == d or p.is_relative_to(d) for d in dirs):
            raise ValueError(f"{s!r} is not in a directory that may be read")
    try:
        mode = os.stat(p).st_mode
    except FileNotFoundError:
        raise ValueError(f"no file {s!r}") from None
    if not stat.S_ISREG(mode):
        raise ValueError(f"{s!r} is not a regular file")
    return p


def quote_ident(name: str) -> str:
    """A column name, double-quoted, so that one named like a keyword (``order``, ``group``)
    reads as a column. Only plain identifiers are accepted, so no quoting can be escaped."""
    if not isinstance(name, str) or not _TABLE.match(name):
        raise ValueError(f"not a plain column name: {name!r}")
    return f'"{name}"'


def transpile(select_sql: str, dialect: str) -> str:
    """Translate a canonical SELECT into another dialect."""
    if dialect == CANONICAL_DIALECT:
        return select_sql
    return sqlglot.transpile(select_sql, read=CANONICAL_DIALECT, write=dialect)[0]


class WriterBusy(RuntimeError):
    """Another writer holds the database: another process has the file open, or a writer in
    this process did not finish within the lock timeout."""


# DuckDB's message when another process holds the file: "Could not set lock on file ...:
# Conflicting lock is held in <program> (PID <n>)" on Linux and macOS; on Windows the system's
# own message, in the system's language ("The process cannot access the file because it is
# being used by another process"), so there the file itself is tried as well (below).
_HELD_IN = re.compile(r"held in (?P<program>.+?) \(PID (?P<pid>\d+)\)")
_SHARING_VIOLATION = (32, 33)  # Windows: ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION


def _locked_by_another_program(where: str, message: str) -> bool:
    """Whether opening ``where`` failed because another program holds the file."""
    m = message.lower()
    if "lock" in m or "used by another process" in m:
        return True
    if os.name != "nt":
        return False
    for f in (where, where + ".wal"):
        if os.path.exists(f) and _held_on_windows(f):
            return True
    return False


def _held_on_windows(path: str) -> bool:
    """Whether another program has ``path`` open for writing, on Windows.

    DuckDB opens its file sharing it for both reading and writing, so Python's ``open`` (which
    asks to share both too) succeeds on a held file. A second DuckDB asks to share it for reading
    only, and that clash is what Windows refuses (ERROR_SHARING_VIOLATION, 32, the same number in
    every language). So the file is opened here the same way, through CreateFileW, and closed at
    once: read access, share read only, nothing written."""
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    generic_read, file_share_read, open_existing = 0x80000000, 0x1, 3
    h = k32.CreateFileW(path, generic_read, file_share_read, None, open_existing, 0, None)
    if h in (None, wintypes.HANDLE(-1).value):
        return ctypes.get_last_error() in _SHARING_VIOLATION
    k32.CloseHandle(h)
    return False


def busy_message(where: str, message: str = "") -> str:
    """A plain message for a store that another program holds: which file, which program when
    DuckDB says, and what to do."""
    held = _HELD_IN.search(message)
    by = f" (DuckDB says: {held['program']}, process {held['pid']})" if held else ""
    return (
        f"{where} is open in another program{by}. DuckDB lets only one program at a time open "
        "a store for writing (on Windows the file is locked for every other program). Close "
        "the other program (another concilium command, a Python session, a database viewer) "
        "and try again. To only read a store that another program also only reads, open it "
        "read-only: `concilium mcp --read-only`, `concilium export`, or "
        "DuckDBBackend(path, read_only=True)"
    )


def typed_path(path) -> str | None:
    """A path as a person types it in a command Concilium prints: on Windows with forward
    slashes, which PowerShell and concilium read, so that it needs no quoting."""
    if not path:
        return None
    if os.name == "nt":
        from pathlib import PureWindowsPath

        return PureWindowsPath(str(path)).as_posix()
    return str(path)


class Backend(Protocol):
    """What the engine needs from an execution engine."""

    dialect: str

    def query(self, select_sql: str) -> list[dict[str, Any]]: ...
    def create_table(self, name: str, select_sql: str, *, temp: bool = False) -> None: ...
    def transaction(self) -> Any: ...  # a context manager: commit, or roll back on an error
    def writer(self) -> Any: ...  # a context manager: the database's writer lock
    def insert_select(
        self, name: str, select_sql: str, columns: Sequence[str] | None = None
    ) -> None: ...
    def delete_where(self, name: str, where_sql: str) -> None: ...
    def insert_rows(self, name: str, columns: Sequence[str], rows: Iterable[Sequence]) -> None: ...
    def has_table(self, name: str) -> bool: ...
    def columns(self, name: str) -> list[str]: ...
    def create_view(self, name: str, select_sql: str) -> None: ...
    def drop_view(self, name: str) -> None: ...
    def add_column(self, name: str, column: str, sql_type: str) -> None: ...
    def drop_table(self, name: str) -> None: ...
    def source_relation(self, source: str | Path, name: str = "tmp_source") -> str: ...


def _check_table(name: str) -> str:
    if not _TABLE.match(name):
        raise ValueError(f"not a plain table name: {name!r}")
    return name


SECURE = {
    "enable_external_access": False,
    "autoload_known_extensions": False,
    "autoinstall_known_extensions": False,
    "lock_configuration": True,
}
_READ_CHUNK = 100_000

_LOCKS: dict[tuple, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


def _writer_lock(key: tuple) -> threading.RLock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.RLock())


class DuckDBBackend:
    """In-process DuckDB. ``path=None`` keeps everything in memory; ``read_only`` opens an
    existing file so that nothing can be written to it.

    Use one backend per thread: a DuckDB connection is not meant to be shared between threads.
    Several backends on one file (in threads of one process) take turns to write."""

    dialect = "duckdb"

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        log: list[str] | None = None,
        lock_timeout: float = 60.0,
        read_only: bool = False,
        read_within: Sequence[str | Path] | None = None,
    ):
        import duckdb

        where = str(path) if path else ":memory:"
        if read_only and (not path or not Path(where).is_file()):
            raise ValueError(f"{where}: a read-only database must be an existing file")
        try:
            self.con = duckdb.connect(where, read_only=read_only, config=dict(SECURE))
        except duckdb.IOException as e:
            if path and _locked_by_another_program(where, str(e)):
                raise WriterBusy(busy_message(where, str(e))) from None
            raise
        self.log = log  # when a list is given, every SELECT the engine runs is appended to it
        self.lock_timeout = lock_timeout
        self._key = ("file", str(Path(where).resolve())) if path else ("memory", id(self))
        self.path = str(path) if path else None  # the database file, None in memory
        self._depth = 0
        self.read_only = read_only
        # files are read only inside these directories (checked again right before reading)
        self.read_within = tuple(read_within) if read_within is not None else None

    @contextmanager
    def writer(self) -> Iterator[None]:
        lock = _writer_lock(self._key)
        if not lock.acquire(timeout=self.lock_timeout):
            raise WriterBusy(
                f"another writer held the database for more than {self.lock_timeout} s"
            )
        try:
            yield
        finally:
            lock.release()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """One transaction; nested uses join the outer one."""
        if self._depth:
            self._depth += 1
            try:
                yield
            finally:
                self._depth -= 1
            return
        self.con.execute("BEGIN TRANSACTION")
        self._depth = 1
        try:
            yield
        except BaseException:
            self._depth = 0
            try:
                self.con.execute("ROLLBACK")
            except Exception:  # pragma: no cover - the original error matters more
                pass
            raise
        self._depth = 0
        self.con.execute("COMMIT")

    def _select(self, select_sql: str) -> str:
        if self.log is not None:
            self.log.append(select_sql)
        return transpile(select_sql, self.dialect)

    def query(self, select_sql: str) -> list[dict[str, Any]]:
        cur = self.con.execute(self._select(select_sql))
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]

    def create_table(self, name: str, select_sql: str, *, temp: bool = False) -> None:
        kind = "TEMP TABLE" if temp else "TABLE"
        self.con.execute(
            f"CREATE OR REPLACE {kind} {_check_table(name)} AS {self._select(select_sql)}"
        )

    def insert_select(
        self, name: str, select_sql: str, columns: Sequence[str] | None = None
    ) -> None:
        """Insert a SELECT's rows; with ``columns``, by those names (in the SELECT's order)."""
        cols = f" ({', '.join(quote_ident(c) for c in columns)})" if columns else ""
        self.con.execute(f"INSERT INTO {_check_table(name)}{cols} {self._select(select_sql)}")

    def delete_where(self, name: str, where_sql: str) -> None:
        # The condition is checked like a SELECT so that it is portable too.
        self._select(f"SELECT 1 FROM {_check_table(name)} WHERE {where_sql}")
        self.con.execute(f"DELETE FROM {name} WHERE {where_sql}")

    def insert_rows(self, name: str, columns: Sequence[str], rows: Iterable[Sequence]) -> None:
        cols = ", ".join(quote_ident(c) for c in columns)
        marks = ", ".join("?" for _ in columns)
        rows = [list(r) for r in rows]
        if len(rows) > 50:  # many rows: one statement over column lists is much faster
            unnest = ", ".join(f"UNNEST(${i + 1})" for i in range(len(columns)))
            self.con.execute(
                f"INSERT INTO {_check_table(name)} ({cols}) SELECT {unnest}",
                [list(c) for c in zip(*rows, strict=True)],
            )
        elif rows:
            self.con.executemany(
                f"INSERT INTO {_check_table(name)} ({cols}) VALUES ({marks})", rows
            )

    def has_table(self, name: str) -> bool:
        """Whether a table (or view) of this name exists, in any case: DuckDB's names ignore
        case, so ``Member__records`` is ``member__records``."""
        return bool(
            self.con.execute(
                "SELECT count(*) FROM information_schema.tables WHERE lower(table_name) = lower(?)",
                [name],
            ).fetchone()[0]
        )

    def create_view(self, name: str, select_sql: str) -> None:
        """A view: its rows are computed when it is read (DuckDB binds the names then)."""
        self.con.execute(
            f"CREATE OR REPLACE VIEW {_check_table(name)} AS {self._select(select_sql)}"
        )

    def drop_view(self, name: str) -> None:
        self.con.execute(f"DROP VIEW IF EXISTS {_check_table(name)}")

    def columns(self, name: str) -> list[str]:
        """A table's columns, in order."""
        return [
            r[0]
            for r in self.con.execute(
                "SELECT column_name FROM information_schema.columns WHERE lower(table_name) = "
                "lower(?) ORDER BY ordinal_position",
                [name],
            ).fetchall()
        ]

    def add_column(self, name: str, column: str, sql_type: str) -> None:
        """A new column, NULL in every row (a store made before the column existed)."""
        if not re.match(r"^[A-Z]+(\(\d+(, ?\d+)?\))?(\[\])?$", sql_type):
            raise ValueError(f"not a plain column type: {sql_type!r}")
        self.con.execute(
            f"ALTER TABLE {_check_table(name)} ADD COLUMN {quote_ident(column)} {sql_type}"
        )

    def drop_table(self, name: str) -> None:
        self.con.execute(f"DROP TABLE IF EXISTS {_check_table(name)}")

    def source_relation(self, source: str | Path, name: str = "tmp_source") -> str:
        """A table to read records from: an existing table, or a file (CSV, Parquet, JSON) copied
        into a working table as text by a separate connection (see the module text)."""
        s = str(source)
        if _TABLE.match(s) and self.has_table(s):
            return s
        suffix = Path(s).suffix.lower()
        if suffix not in (".csv", ".tsv", ".txt", ".parquet", ".json", ".jsonl", ".ndjson"):
            raise ValueError(f"cannot read {s!r}: not a table, CSV, Parquet or JSON file")
        p = exact_file(s, self.read_within)  # one file, never a pattern
        lit = quote_literal(str(p))
        if suffix in (".csv", ".tsv", ".txt"):
            rel = f"read_csv({lit}, all_varchar = true, header = true)"
        elif suffix == ".parquet":
            rel = f"read_parquet({lit})"
        elif suffix in (".json", ".jsonl", ".ndjson"):
            rel = f"read_json_auto({lit})"
        else:
            raise ValueError(f"cannot read {s!r}: not a table, CSV, Parquet or JSON file")
        return self._copy_in(rel, name)

    def _copy_in(self, relation: str, name: str) -> str:
        import duckdb

        reader = duckdb.connect(
            ":memory:",
            config={"autoload_known_extensions": False, "autoinstall_known_extensions": False},
        )
        try:
            cols = [d[0] for d in reader.execute(f"SELECT * FROM {relation} LIMIT 0").description]
            cols = [c for c in cols if _TABLE.match(c)]  # only names a definition can refer to
            if not cols:
                raise ValueError("the file has no columns with plain names")
            sel = ", ".join(f'CAST("{c}" AS VARCHAR)' for c in cols)
            self.con.execute(
                f"CREATE OR REPLACE TEMP TABLE {_check_table(name)} AS SELECT "
                + ", ".join(f"CAST(NULL AS VARCHAR) AS {quote_ident(c)}" for c in cols)
                + " WHERE FALSE"
            )
            cur = reader.execute(f"SELECT {sel} FROM {relation}")
            while rows := cur.fetchmany(_READ_CHUNK):
                self.insert_rows(name, cols, rows)
        finally:
            reader.close()
        return name
