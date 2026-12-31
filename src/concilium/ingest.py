"""Feed records from a stream into the engine, in micro-batches.

    concilium ingest --entity E --db D --jsonl - [--batch-size N] [--max-wait S]
                     [--on-error stop|skip] [--busy-timeout S]

Reads one JSON object per line (from standard input with ``-``, or from a file) and adds them
with the engine's incremental path (``Engine.add_records``), **one transaction per batch**: a
batch is added when it holds ``batch_size`` records, or when its first record has waited
``max_wait`` seconds, or at the end of the input. After each batch it prints one line: the
records added, the entities they touched (recomputed), and the steward queue's size with the
change.

The engine connects to nothing: to feed it from a message broker, pipe a consumer into it, for
example ``kcat -C -b BROKER -t TOPIC -e | concilium ingest ...`` (see docs/ingest.md).

**Bad lines.** A line that is not a JSON object of plain values (text, numbers, true, false,
null), that has no record id or no source, whose record id appeared earlier in the stream or is
stored already (records are immutable), is reported on standard error with its line number and
the reason, never its content. With ``[intake] versions = true`` a repeated or stored record id
is a new version of that record instead (see docs/state.md): a line that cannot be ordered among
the record's versions is a bad line, and a replay of a stored version is counted apart. With ``on_error="stop"`` (the default) the records before it are
added and nothing from that line on: the report says where to resume. With ``"skip"`` the line
is counted and left out, and the rest goes on. Blank lines are ignored, and a UTF-8
byte-order mark on the first line. Record ids are compared as the engine stores them (trimmed).
Fields the definition does not read are ignored, and named once on standard error.

**The writer lock.** The database is opened for each batch and closed after it, so that a
person can run ``concilium decide`` (another process) between batches. When another writer
holds the database (``WriterBusy``), the batch waits and retries for up to ``busy_timeout``
seconds; then ingest stops, says which lines were not added, and exits with code 3. A failure
inside a batch rolls the whole batch back.

Exit codes: 0 done (also when lines were skipped), 1 stopped at a bad line, 2 the engine
refused a batch or the definition, 3 the database stayed busy, 130 interrupted.
"""

from __future__ import annotations

import json
import queue
import sys
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

from .backend import DuckDBBackend, WriterBusy, quote_literal
from .config import ConfigError, EntityType
from .engine import Engine, MatcherChanged

DEFAULT_BATCH = 100
DEFAULT_WAIT = 2.0
DEFAULT_BUSY = 30.0
_EOF = object()


class Stop(Exception):
    """Ingest stops: ``code`` is the exit code."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class Counts:
    lines: int = 0
    added: int = 0
    batches: int = 0
    bad: int = 0
    versions: int = 0  # [intake] versions: of the records added, later versions of stored ones
    late: int = 0  # and earlier ones (kept, changing nothing else)
    replays: int = 0  # lines equal to a stored version: not added
    pending_from: int | None = None  # the first line read but not added yet
    in_flight: tuple[int, int] | None = None  # the lines of the batch being added
    seen: set[str] = field(default_factory=set)  # record ids of this run
    ignored: set[str] = field(default_factory=set)  # field names reported as ignored


def _reader(stream: Iterable, q: queue.Queue) -> None:
    try:
        for n, line in enumerate(stream, 1):
            q.put((n, line))
    except Exception as e:  # the stream itself failed; reported by the main loop
        q.put(e)
    q.put(_EOF)


def _plain(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (str, int, float)):
        return str(v)
    raise TypeError


def parse_line(
    text: str | bytes, et: EntityType, *, first: bool = False
) -> tuple[dict[str, str | None] | None, str]:
    """One line as a record, or None and the reason it is not one (never its content).
    ``first``: the input's first line, where a UTF-8 byte-order mark (from some Windows tools)
    is skipped."""
    if isinstance(text, bytes):
        try:
            text = text.decode("utf-8-sig" if first else "utf-8")
        except UnicodeDecodeError:
            return None, "not UTF-8 text"
    elif first and text.startswith("\ufeff"):
        text = text[1:]
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as e:
        return None, f"not valid JSON ({e.msg} at column {e.colno})"
    if not isinstance(obj, dict):
        return None, f"not a JSON object (a JSON {type(obj).__name__})"
    rec: dict[str, str | None] = {}
    for k, v in obj.items():
        try:
            rec[str(k)] = _plain(v)
        except TypeError:
            return None, f"field {k!r} is not a plain value (text, number, true, false or null)"
    for f, what in ((et.record_id, "record id"), (et.source, "source")):
        if not (rec.get(f) or "").strip():
            return None, f"no {what} ({f!r})"
    return rec, ""


def ingest(
    entity: str | Path,
    db: str | Path,
    stream: Iterable,
    *,
    batch_size: int = DEFAULT_BATCH,
    max_wait: float = DEFAULT_WAIT,
    on_error: str = "stop",
    busy_timeout: float = DEFAULT_BUSY,
    out: IO[str] | None = None,
    err: IO[str] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Add the JSON lines of ``stream`` to the database in micro-batches (see the module
    text). Returns the exit code."""
    out = out or sys.stdout
    err = err or sys.stderr
    if batch_size < 1:
        raise ValueError("batch size: at least 1")
    if max_wait < 0 or busy_timeout < 0:
        raise ValueError("max wait and busy timeout: seconds, at least 0")
    if on_error not in ("stop", "skip"):
        raise ValueError("on error: stop or skip")

    def say(msg: str) -> None:
        print(msg, file=out, flush=True)

    def warn(msg: str) -> None:
        print(msg, file=err, flush=True)

    try:
        et = EntityType.from_toml(entity)
        if et.probabilistic and et.probabilistic.external:
            raise ConfigError(
                "this definition's matcher has its pairs passed in, and ingest takes no pairs: "
                "use Engine.add_records(records, pairs=...) or the MCP add_records tool"
            )
        Path(db).parent.mkdir(parents=True, exist_ok=True)
        with _open(et, db, busy_timeout, clock):
            pass  # the tables exist, and the store was built with this definition (else
            # DefinitionChanged, which says what changed)
    except Stop as e:
        warn(f"ingest: {e}")
        return e.code
    except (ConfigError, ValueError, MatcherChanged) as e:
        warn(f"ingest: {e}")
        return 2

    cols = set(et.input_columns())
    c = Counts()
    q: queue.Queue = queue.Queue(maxsize=max(4 * batch_size, 1000))  # back-pressure
    threading.Thread(target=_reader, args=(stream, q), daemon=True).start()
    pending: list[tuple[int, dict]] = []
    deadline: float | None = None

    def flush() -> None:
        nonlocal pending, deadline
        if not pending:
            return
        batch, pending, deadline = pending, [], None
        c.in_flight = (batch[0][0], batch[-1][0])
        _add(et, db, batch, c, on_error, busy_timeout, clock, say, warn)
        c.in_flight = None
        c.pending_from = None

    try:
        while True:
            try:
                timeout = None if deadline is None else max(0.0, deadline - clock())
                item = q.get(timeout=timeout)
            except queue.Empty:
                flush()
                continue
            if item is _EOF:
                break
            if isinstance(item, Exception):
                flush()
                raise Stop(1, f"after line {c.lines}, the input could not be read: {item}")
            n, text = item
            c.lines = n
            if not (text.strip() if isinstance(text, (str, bytes)) else text):
                continue
            rec, problem = parse_line(text, et, first=n == 1)
            if rec is None:
                c.bad += 1
                warn(f"line {n}: {problem}")
                if on_error == "stop":
                    flush()
                    raise Stop(1, _stopped_at(n))
                continue
            extra = sorted(set(rec) - cols - c.ignored)
            if extra:
                c.ignored |= set(extra)
                warn(f"line {n}: fields the definition does not read, ignored: {extra}")
            pending.append((n, {k: v for k, v in rec.items() if k in cols}))
            if c.pending_from is None:
                c.pending_from = n
            if deadline is None:
                deadline = clock() + max_wait
            if len(pending) >= batch_size:
                flush()
        flush()
    except Stop as e:
        warn(f"ingest: {e}")
        _summary(c, say)
        return e.code
    except KeyboardInterrupt:
        lost = ""
        if c.in_flight:  # the batch being added was rolled back, with the lines read after it
            a, b = c.in_flight
            lost = (
                f" the batch of lines {a} to {b} was being added and was rolled back: nothing "
                f"of it is stored; lines {a} to {c.lines} were read and not added (resume from "
                f"line {a});"
            )
        elif pending:
            lost = (
                f" lines {c.pending_from} to {c.lines} were read and not added (resume from "
                f"line {c.pending_from});"
            )
        warn(f"ingest: interrupted;{lost} every batch before was added")
        _summary(c, say)
        return 130
    _summary(c, say)
    return 0


def _queue(e: Engine) -> tuple[int, int]:
    """Open conflicts and open possible duplicates (pairs), as ``concilium run`` counts them."""
    s = e.stats()
    return s["open_conflicts"], s["open_candidates"]


def _stopped_at(n: int) -> str:
    done = "every line before it was added and none from it on" if n > 1 else "nothing added"
    return (
        f"stopped at line {n} (--on-error stop): {done}; fix it and resume from line {n} "
        f"(e.g. tail -n +{n} FILE | concilium ingest ...), or use --on-error skip"
    )


def _versions(versions: int, late: int, replays: int) -> str:
    """How many of the records added were versions, and how many lines were replays."""
    out = []
    if versions or late:
        out.append(f"of them {versions} later and {late} earlier version{'s' if late != 1 else ''}")
    if replays:
        out.append(f"{replays} replay{'s' if replays != 1 else ''} of a stored version not added")
    return "".join(f", {x}" for x in out)


def _summary(c: Counts, say: Callable[[str], None]) -> None:
    skipped = f", {c.bad} bad line{'s' if c.bad != 1 else ''}" if c.bad else ""
    say(
        f"done: {c.lines} line{'s' if c.lines != 1 else ''} read, {c.added} "
        f"record{'s' if c.added != 1 else ''} added in {c.batches} "
        f"batch{'es' if c.batches != 1 else ''}"
        f"{_versions(c.versions, c.late, c.replays)}{skipped}"
    )


class _open:
    """The engine on the database for one batch, waiting up to ``busy`` seconds for the
    writer lock (another process holding the file, or another writer in this process)."""

    def __init__(self, et: EntityType, db, busy: float, clock, lines: str = ""):
        self.et, self.db, self.busy, self.clock, self.lines = et, db, busy, clock, lines
        self.backend: DuckDBBackend | None = None

    def __enter__(self) -> Engine:
        end = self.clock() + self.busy
        wait = 0.1
        while True:
            try:
                left = max(0.0, end - self.clock())
                self.backend = DuckDBBackend(self.db, lock_timeout=max(left, 0.01))
                return Engine(self.et, self.backend)
            except WriterBusy as e:
                if self.backend is not None:
                    self.backend.con.close()
                    self.backend = None
                if self.clock() >= end:
                    what = f"{self.lines} were not added" if self.lines else "nothing was added"
                    raise Stop(
                        3, f"the database stayed busy for {self.busy} s ({e}); {what}"
                    ) from None
                time.sleep(min(wait, max(0.0, end - self.clock())))
                wait = min(wait * 2, 1.0)

    def __exit__(self, *exc) -> None:
        if self.backend is not None:
            self.backend.con.close()


def _add(et, db, batch, c: Counts, on_error, busy, clock, say, warn) -> None:
    """One batch, in one transaction."""
    first, last = batch[0][0], batch[-1][0]
    lines = f"lines {first} to {last}" if first != last else f"line {first}"
    rid = et.record_id
    with _open(et, db, busy, clock, lines) as e:

        def stored(ids: list[str]) -> set[str]:
            if not ids:
                return set()
            lits = ", ".join(quote_literal(i) for i in ids)
            rows = e.db.query(f"SELECT record_id FROM {e.t.records} WHERE record_id IN ({lits})")
            return {r["record_id"] for r in rows}

        ids = e.clean_ids([r[rid] for _, r in batch])  # as the engine stores them
        # [intake] versions: a stored or repeated record id is a version of that record; the
        # engine says, line by line, which it could not order and which are replays
        exists = set() if et.versions else stored(sorted(set(ids)))
        kinds = e.check_versions([r for _, r in batch]) if et.versions else None
        keep, stop_at = [], None
        versions = late = replays = 0
        for k, ((n, r), i) in enumerate(zip(batch, ids, strict=True)):
            problem = None
            if kinds is not None:
                kind, why = kinds[k]
                if kind == "replay":
                    replays += 1
                    continue
                if kind == "refused":
                    problem = f"record {i!r} cannot be ordered among its versions: {why}"
                versions += kind == "version"
                late += kind == "late"
            elif i in exists:
                problem = "this record id is stored already (records are immutable: send a "
                problem += "correction record instead)"
            elif i in c.seen:
                problem = "this record id appeared earlier in the input"
            if problem:
                c.bad += 1
                warn(f"line {n}: {problem}")
                if on_error == "stop":
                    stop_at = n
                    break
                continue
            c.seen.add(i)
            keep.append(r)
        if keep:
            before = _queue(e)
            try:
                e.add_records(keep)
            except WriterBusy as x:
                raise Stop(3, f"{x}; the batch of {lines} was not added") from None
            except Exception as x:  # rolled back: nothing of the batch is stored
                why = str(x) if isinstance(x, ValueError) else f"{type(x).__name__}: {x}"
                raise Stop(2, f"the engine refused the batch of {lines}; nothing of it was "
                           f"added: {why}") from None  # fmt: skip
            scope = e.last_scope
            lits = ", ".join(quote_literal(r) for r in scope) or "NULL"
            touched = e.db.query(
                f"SELECT count(DISTINCT entity_id) AS n FROM {e.t.entities} "
                f"WHERE record_id IN ({lits})"
            )[0]["n"]
            after = _queue(e)
            c.added += len(keep)
            c.versions += versions
            c.late += late
            c.batches += 1
            change = sum(after) - sum(before)
            say(
                f"batch {c.batches} ({lines}): {len(keep)} record"
                f"{'s' if len(keep) != 1 else ''} added"
                f"{_versions(versions, late, replays)}, {touched} "
                f"entit{'ies' if touched != 1 else 'y'} touched, queue {sum(after)} "
                f"({change:+d}): {after[0]} conflict{'s' if after[0] != 1 else ''}, "
                f"{after[1]} possible duplicate{'s' if after[1] != 1 else ''}"
            )
    c.replays += replays
    if stop_at is not None:
        raise Stop(1, _stopped_at(stop_at))
