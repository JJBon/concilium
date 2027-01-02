"""One build of a model's warehouse, in order: ``concilium build`` (design, section 7).

    concilium build model.toml --db STORE --dbt DIR [--export FILE] [--load-time TIME]
                                [--load-date DAY] [--full-refresh]

1. **load**: every source file of the model into the store (``concilium model load``), so the
   engine matches and reconciles each hub, keeping people's decisions;
2. **export**: the store's golden satellites, references and stable ids to a separate file
   (``concilium export``; default ``DIR/concilium-export.duckdb``), which dbt reads;
3. **dbt build** in DIR with that export: staging, raw vault, business vault (golden
   satellites, point-in-time tables), reconciled, marts, semantic; then ``mf validate-configs``,
   MetricFlow's own checks of the semantic models and metrics;
4. **check**: the project against the model, through the ontology (``concilium model check
   --dbt``): vault, reconciled, marts and semantic layers.

**The load time** (issue #34) is one instant per build: ``--load-time`` (a day or a time, in
UTC), else the time the build starts. The engine loads with it as its ``now``, and dbt with it
as the raw vault's load date (``ldts``, the dbt var ``load_time``), so datavault4dbt's
high-water mark (load only rows newer than the latest loaded) passes every row of a new load,
a back-dated one too. A load time not after the warehouse's latest load would have every row
skipped: it is refused before anything is loaded. So is a warehouse built before load times
(its ``ldts`` the business date; its satellites have no ``observed_at``), named, until it is
rebuilt from the source files (``--full-refresh``: dbt builds a new warehouse, not a copy).
After dbt, the check confirms that the load skipped nothing: every hash key a source staged
is in its hub and link, and every version (hash key and hash diff) in its satellites.

Before step 1, the model is checked as ``concilium model generate`` checks it (well formed,
accepted by a person: issue #36); nothing is loaded from a model that cannot be generated, and
nothing here accepts an element. It stops at the first step that fails, with a plain message,
and prints counts only; when dbt or MetricFlow fails, the message shows their first errors
without a row's values (``tool_errors``, issue #35). The project is generated beforehand
(``concilium model generate``) and its packages fetched once (``dbt deps``, the only step that
needs the network). Nothing here decides for a person: open items stay open, and are counted.

**All or nothing.** Steps 2 to 4 work in ``DIR/.concilium-build/``: the export is written there,
dbt builds a copy of the warehouse there (its own ``target/``), MetricFlow validates that copy,
and the check reads it, with the engine's record counts compared with the warehouse's (per
source, and per reconciled link). Only when all of it passes do the new warehouse, ``target/``
and export replace the old ones. After a failed build, the project's warehouse, ``target/``
and export are the last good build's, whole, so MetricFlow answers as it did before; the store
keeps what step 1 loaded (a person's decisions are never undone), and the next build tries
again.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

EXPORT_NAME = "concilium-export.duckdb"
BUILDING = ".concilium-build"  # where a build works until it has passed


class BuildFailed(Exception):
    """A step failed: ``step`` names it, the message says what to do."""

    def __init__(self, step: str, message: str, code: int = 2):
        super().__init__(message)
        self.step = step
        self.code = code


def _run(
    cmd: list[str], cwd: Path, timeout: int = 1800, **env_extra: str
) -> subprocess.CompletedProcess:
    from .model_dbt import dbt_env

    env = dbt_env(
        DBT_PROFILES_DIR=str(cwd.resolve()), DBT_SEND_ANONYMOUS_USAGE_STATS="false",
        DBT_USE_COLORS="false", **env_extra,
    )  # fmt: skip
    env.pop("DBT_PROJECT_DIR", None)
    return subprocess.run(
        cmd, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=timeout,
    )  # fmt: skip


def export_vars(
    export: str | Path, load_date: str | None = None, load_time: str | None = None
) -> str:
    """dbt's ``--vars`` for a build from an export (JSON, which YAML reads; forward slashes)."""
    v: dict[str, str] = {"concilium_export": Path(export).resolve().as_posix()}
    if load_date:
        v["load_date"] = load_date
    if load_time:
        v["load_time"] = load_time
    return json.dumps(v)


def warehouse_path(dbt_dir: Path) -> Path:
    """The warehouse file the project's profile names (``$CONCILIUM_WAREHOUSE``, default
    ``warehouse.duckdb``, relative to the project)."""
    p = Path(os.environ.get("CONCILIUM_WAREHOUSE") or "warehouse.duckdb")
    return p if p.is_absolute() else dbt_dir / p


def _results(target: Path) -> dict[str, int]:
    """The last run's nodes by status (counts only)."""
    try:
        data = json.loads((target / "run_results.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, int] = {}
    for r in data.get("results", []):
        out[str(r.get("status"))] = out.get(str(r.get("status")), 0) + 1
    return out


def _failed(target: Path) -> list[str]:
    """The names of the nodes that failed or errored at the last run (no rows)."""
    try:
        data = json.loads((target / "run_results.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return sorted(
        str(r["unique_id"]).split(".", 2)[-1]
        for r in data.get("results", [])
        if r.get("status") in ("error", "fail")
    )


def grain_failures(target: Path) -> list[str]:
    """The row grain tests (``one_row_per``, #40) that failed at the last run, in plain words:
    the element, what the model says one row of it is, and how many values of that have more
    than one row (a count, never a value)."""
    try:
        data = json.loads((target / "run_results.json").read_text(encoding="utf-8"))
        nodes = json.loads((target / "manifest.json").read_text(encoding="utf-8"))["nodes"]
    except (OSError, ValueError, KeyError):
        return []
    out = []
    for r in data.get("results", []):
        if r.get("status") not in ("fail", "error"):
            continue
        meta = ((nodes.get(r.get("unique_id")) or {}).get("config") or {}).get("meta") or {}
        if meta.get("concilium_role") != "row_grain":
            continue
        grain = [str(x) for x in meta.get("concilium_one_row_per") or []]
        per = " and ".join(grain)
        n = r.get("failures")
        many = (f"{n} {'value' if n == 1 else 'values'} of {per} {'has' if n == 1 else 'have'}"
                " more than one row" if isinstance(n, int) and r.get("status") == "fail"
                else "its test did not run")  # fmt: skip
        out.append(
            f"{meta.get('concilium_element', '?')}: the model says one row per {per} "
            f"(one_row_per = {json.dumps(grain)}), and {many}: the declared grain is smaller "
            "than what one row is, or the source repeats rows"
        )
    return sorted(out)


def engine_counts(engines: dict[str, Any]) -> dict[tuple[str, str], int]:
    """The engine's records per (type, source): counts only."""
    out = {}
    for t, e in engines.items():
        for r in e.db.query(f"SELECT source, COUNT(*) AS n FROM {e.t.records} GROUP BY source"):
            out[(t, str(r["source"]))] = int(r["n"])
    return out


def compare_counts(model, counts: dict[tuple[str, str], int], warehouse: Path, dbt_dir: Path,
                   export_layers: bool = True, entities: dict[str, int] | None = None
                   ) -> list[str]:  # fmt: skip
    """Where the warehouse does not hold what the engine loaded: per source, the record ids
    of its rows in staging (``prep_<source>``) against the engine's records from it (for each
    hub whose records are its rows, and each link from it); per reconciled link, its rows in
    ``<link>_entities`` against the engine's records of that link; per information mart (its
    latest version), a dimension's stable entities against the engine's entities of its hub
    (``entities``), a fact's rows against the engine's records of its link. Counts only."""
    import duckdb

    from .backend import quote_ident
    from .model_dbt import _reconciled_link, plan
    from .model_store import transaction_source

    m = plan(model).model
    con = duckdb.connect(str(warehouse), read_only=True)
    try:
        # the staging views read the source files relative to the project
        con.execute(f"SET file_search_path = '{dbt_dir.resolve().as_posix()}'")
        out = []
        for s in m.sources:
            types = [h.name for h in m.hubs if s.name in h.sources
                     and not transaction_source(m, h, s.name)]  # fmt: skip
            types += [lk.name for lk in m.links if lk.source == s.name]
            if not types or len(s.record_id) != 1:
                continue
            rid = quote_ident(s.record_id[0])
            n = con.execute(f"SELECT COUNT(DISTINCT {rid}) FROM prep_{s.name}").fetchone()[0]
            for t in types:
                e = counts.get((t, s.name), 0)
                if e != n:
                    out.append(f"source {s.name!r}: the engine has {e} records of {t} from it, "
                               f"staging {n} record ids")  # fmt: skip
        if export_layers:
            for lk in m.links:
                if not _reconciled_link(m, lk):
                    continue
                n = con.execute(f"SELECT COUNT(*) FROM {lk.name}_entities").fetchone()[0]
                e = counts.get((lk.name, lk.source), 0)
                if e != n:
                    out.append(f"link {lk.name!r}: the engine has {e} records, "
                               f"{lk.name}_entities {n} rows")  # fmt: skip
            out += _mart_counts(con, m, counts, entities or {}, dbt_dir)
        out += vault_gaps(con, m)
        return out
    finally:
        con.close()


def _relations(con) -> set[str]:
    return {str(r[0]) for r in con.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
    ).fetchall()}  # fmt: skip


def vault_gaps(con, m) -> list[str]:
    """What this load staged that the raw vault does not hold (issue #34: the high-water mark
    is on, and must skip no row): per source, the hash keys of its stage (``stg_<source>``, ghost
    records aside) missing from each hub and link it feeds, and the versions (hash key and hash
    diff) missing from each satellite. Counts only."""
    from .backend import quote_ident as qi
    from .model_dbt import NOT_GHOST, hashdiff, hub_hk, hub_model, link_hk, link_model, sat_model

    have = _relations(con)
    out = []

    def missing(stage: str, keys: list[str], table: str) -> int:
        cols = ", ".join(qi(k) for k in keys)
        on = " AND ".join(f"v.{qi(k)} = x.{qi(k)}" for k in keys)
        return con.execute(
            f"SELECT COUNT(*) FROM (SELECT DISTINCT {cols} FROM {stage} WHERE "
            f"{NOT_GHOST.format(col=qi(keys[0]))}) AS x WHERE NOT EXISTS (SELECT 1 FROM {table} "
            f"AS v WHERE {on})"
        ).fetchone()[0]

    hubs = {h.name for h in m.hubs}
    for s in m.sources:
        stage = f"stg_{s.name}"
        if stage not in have:
            continue
        checks = [(f"hub {h.name!r}", [hub_hk(h.name)], hub_model(h.name), "hash key")
                  for h in m.hubs if s.name in h.sources]  # fmt: skip
        for lk in m.links:
            if lk.source != s.name:
                continue
            checks.append((f"link {lk.name!r}", [link_hk(lk.name)], link_model(lk), "hash key"))
            if lk.kind != "transaction" and lk.payload:
                checks.append((f"the satellite of link {lk.name!r}",
                               [link_hk(lk.name), hashdiff(lk.name)], sat_model(lk.name),
                               "version"))  # fmt: skip
        for sat in m.satellites:
            if sat.source == s.name:
                parent = hub_hk(sat.parent) if sat.parent in hubs else link_hk(sat.parent)
                checks.append((f"satellite {sat.name!r}", [parent, hashdiff(sat.name)],
                               sat_model(sat.name), "version"))  # fmt: skip
        for what, keys, table, unit in checks:
            if table not in have:
                continue
            n = missing(stage, keys, table)
            if n:
                out.append(f"{what}: {n} {unit}{'' if n == 1 else 's'} staged from {s.name} "
                           f"{'is' if n == 1 else 'are'} not in {table} (the load skipped "
                           f"{'it' if n == 1 else 'them'})")  # fmt: skip
    return out


def vault_state(warehouse: Path, m) -> tuple[Any, list[str]]:
    """An existing warehouse's raw vault: its latest load date (ghost records aside; None when
    it holds none), and its satellites built before load times (issue #34: their ``ldts`` was
    the business date, and they have no ``observed_at``)."""
    import duckdb

    from .model_dbt import OBSERVED_AT, hub_model, link_model, sat_model

    con = duckdb.connect(str(warehouse), read_only=True)
    try:
        con.execute("SET TimeZone = 'UTC'")
        have = _relations(con)
        dated = {s.name for s in m.sources if s.observed_at}
        tables = [hub_model(h.name) for h in m.hubs] + [link_model(lk) for lk in m.links]
        old = []
        sats = [(sat_model(s.name), s.source) for s in m.satellites]
        sats += [(sat_model(lk.name), lk.source) for lk in m.links
                 if lk.kind != "transaction" and lk.payload]  # fmt: skip
        for name, source in sats:
            tables.append(name)
            if name in have and source in dated:
                cols = {str(r[0]) for r in con.execute(
                    "SELECT column_name FROM information_schema.columns WHERE table_schema = "
                    "'main' AND table_name = ?", [name]).fetchall()}  # fmt: skip
                if OBSERVED_AT not in cols:
                    old.append(name)
        latest = None
        for name in tables:
            if name in have:
                t = con.execute(
                    f"SELECT MAX(CAST(ldts AS TIMESTAMP)) FROM {name} WHERE YEAR(ldts) BETWEEN "
                    "1900 AND 8000"
                ).fetchone()[0]
                if t is not None and (latest is None or t > latest):
                    latest = t
        return latest, sorted(old)
    finally:
        con.close()


def parse_load_time(text: str):
    """A load time as the build takes it: a day (its midnight) or a time (ISO 8601; with an
    offset, converted to UTC), in UTC, without a time zone."""
    from datetime import UTC, datetime

    if not re.match(
        r"^\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2}(\.\d{1,6})?)?)?([+-]\d{2}:?\d{2}|Z)?$",
        text.strip(),
    ):
        raise ValueError(text)
    d = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    return d.astimezone(UTC).replace(tzinfo=None) if d.tzinfo else d


def _mart_counts(con, m, counts: dict, entities: dict[str, int], dbt_dir: Path) -> list[str]:
    """A dimension's stable entities (its current rows) against the engine's entities of its
    hub; a fact's rows against the rows of its reconciled link (one per hash key for a
    relationship link), each in the latest version the project records."""
    import json

    from .backend import quote_ident
    from .model_dbt import MARKER, Dimension, link_hk, mart_model, mart_relation

    try:
        marts = json.loads((dbt_dir / MARKER).read_text(encoding="utf-8")).get("marts") or {}
    except (OSError, ValueError, AttributeError):
        marts = {}
    out = []
    for e in (*m.dimensions, *m.facts):
        name = mart_model(e)
        rel = mart_relation(name, (marts.get(name) or {}).get("latest", 1))
        if isinstance(e, Dimension):
            if e.hub not in entities:
                continue
            # a type 2 version's current rows: no business end (before business time, #34: no
            # processing end)
            have = {r[0] for r in con.execute(f"DESCRIBE {rel}").fetchall()}
            where = next((f"{c} IS NULL" for c in ("business_to", "valid_to") if c in have), "TRUE")
            n = con.execute(
                f"SELECT COUNT(DISTINCT entity_id) FROM {rel} WHERE {where}"
            ).fetchone()[0]
            if n != entities[e.hub]:
                out.append(f"dimension {e.name!r}: the engine has {entities[e.hub]} entities of "
                           f"{e.hub}, {rel} {n}")  # fmt: skip
            continue
        lk = next(x for x in m.links if x.name == e.link)
        rows = ("COUNT(*)" if lk.kind == "transaction"
                else f"COUNT(DISTINCT {quote_ident(link_hk(lk.name))})")  # fmt: skip
        want = con.execute(f"SELECT {rows} FROM {lk.name}_entities").fetchone()[0]
        n = con.execute(f"SELECT COUNT(*) FROM {rel}").fetchone()[0]
        if n != want:
            out.append(f"fact {e.name!r}: the link {lk.name} has {want} rows, {rel} {n}")
    return out


_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_STAMP = re.compile(r"^\d{2}:\d{2}:\d{2}(?:\.\d+)?  ")  # dbt's time, then its message
_HEADER = re.compile(r"^(?:\[(ERROR|WARNING)\]|• (ERROR|WARNING)):?\s*(.*)$")
_GOT = re.compile(r"^Got \d+ results?, configured to (?:fail|warn) if \S+ \d+$")
_ERROR_CLASS = re.compile(r"^([A-Z][a-z]+(?: [A-Z][a-z]+)* Error)(?:$|:|\s+in\s)")
# errors about the project's own files (no row is read to parse a project): shown whole
_PROJECT_ERRORS = ("Parsing Error", "Compilation Error")
_NOT_SHOWN = "the database's own message is left out: it can quote a row's values"


def tool_errors(output: str, limit: int = 6, *, ran: bool = False) -> list[str]:
    """The first errors in dbt's or MetricFlow's output, one line each, for the build's message
    (issue #35): what failed and how, never a row's values. While dbt parses the project (until
    it starts running, ``Concurrency:``; ``ran`` for MetricFlow, which queries the warehouse
    from the start) its errors are about the project's files and are shown whole, with the
    warnings that come with a parse error (the cause of a semantic manifest that fails to
    validate is often only in a warning). Once SQL runs, an error is shown by the node it is in
    and the names of its error classes (``Runtime Error``, ``Conversion Error``) and test counts
    (``Got 1 result``): a database's own message can quote a value, so it is left out."""
    blocks: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for raw in output.splitlines():
        line = _ANSI.sub("", raw).replace("\r", "")
        stamp = _STAMP.match(line)
        body = line[stamp.end() :] if stamp else line  # a line without dbt's time continues one
        stamped, indented = bool(stamp), body.startswith((" ", "\t"))
        text = " ".join(body.split())
        if text.startswith("Concurrency:"):
            ran = True
        head = _HEADER.match(text)
        if head:
            cur = {"level": head.group(1) or head.group(2), "text": head.group(3),
                   "details": [], "ran": ran}  # fmt: skip
            blocks.append(cur)
        elif cur is not None and text and (indented or not stamped):
            cur["details"].append(text)
        elif stamped and text and not indented:
            cur = None
    parse_failed = any(b["level"] == "ERROR" and not b["ran"] for b in blocks)
    out: list[str] = []
    for b in blocks:
        if b["level"] == "WARNING" and (b["ran"] or not parse_failed or "for macro" in b["text"]):
            continue  # a warning that did not fail the build, or a package's own
        parts, hidden = [b["text"].rstrip(":")], False
        for d in b["details"]:
            cls = _ERROR_CLASS.match(d)
            if _GOT.match(d):
                parts.append(d)
            elif cls and (b["ran"] or cls.group(1) not in _PROJECT_ERRORS):
                if cls.group(1) not in parts:
                    parts.append(cls.group(1))
                hidden = hidden or d != cls.group(1)
            elif not b["ran"]:
                parts.append(d)
        line = f"[{b['level']}] " + ": ".join(p for p in parts if p)
        line += f" ({_NOT_SHOWN})" if hidden else ""
        if line not in out:
            out.append(line)
    errors = [x for x in out if x.startswith("[ERROR]")]
    warnings = [x for x in out if not x.startswith("[ERROR]")]
    shown = (warnings + errors)[:limit] if parse_failed else errors[:limit]
    rest = len(warnings + errors if parse_failed else errors) - len(shown)
    return shown + ([f"... and {rest} more"] if rest > 0 else [])


def _said(tool: str, output: str, **kw) -> str:
    lines = tool_errors(output, **kw)
    return f"; {tool} said:\n" + "\n".join(f"  {x}" for x in lines) + "\n" if lines else "; "


_RECORD_ID = re.compile(r"""\b(record(?: id)?) (?:'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")""")


def _no_record_ids(message: str) -> str:
    """The engine's load errors name the record (``record 'M0001': ...``); a record id can be
    personal (an email used as one), and the build prints counts only: the id is left out, and
    ``concilium model load`` (run by the person) names it."""
    out, n = _RECORD_ID.subn(r"\1 (its id not shown)", message)
    return out + ("; concilium model load names it" if n else "")


def _replace(src: Path, dst: Path) -> None:
    """``src`` takes the place of ``dst`` (a file or a directory)."""
    if src.is_dir():
        old = dst.with_name(dst.name + ".old")
        if old.exists():
            shutil.rmtree(old)
        if dst.exists():
            dst.rename(old)
        src.rename(dst)
        if old.exists():
            shutil.rmtree(old)
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))


_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def build(
    model_path: str | Path,
    *,
    db: str | Path,
    dbt_dir: str | Path,
    export: str | Path | None = None,
    load_date: str | None = None,
    load_time: str | None = None,
    full_refresh: bool = False,
    busy_timeout: float = 30.0,
    echo: Callable[[str], Any] = print,
) -> dict[str, Any]:
    """Run the four steps (see the module text). Returns the counts of each step; raises
    ``BuildFailed`` at the first step that fails."""
    from datetime import UTC, date, datetime

    from .backend import DuckDBBackend, WriterBusy
    from .config import ConfigError
    from .engine import DefinitionChanged
    from .model import load_model
    from .model_dbt import MARKER, GenerateRefused, plan
    from .model_store import load, summary

    dbt_dir = Path(dbt_dir)
    export = Path(export) if export else dbt_dir / EXPORT_NAME
    # the model first (issue #36): well formed, and accepted by a person, as model generate
    # says; nothing here accepts an element
    try:
        m = load_model(model_path)
    except ConfigError as e:
        raise BuildFailed("model", str(e)) from None
    try:
        plan(m)
    except GenerateRefused as e:
        raise BuildFailed(
            "model",
            "\n".join(
                [
                    f"the model {Path(model_path).name} cannot be built yet "
                    f"({len(e.reasons)}); nothing was loaded:",
                    *e.explain(limit=8),
                ]
            ),
        ) from None
    if load_date is not None:
        try:
            if not _DAY.match(load_date):
                raise ValueError
            date.fromisoformat(load_date)
        except ValueError:
            raise BuildFailed(
                "load", f"--load-date {load_date!r} is not a day YYYY-MM-DD"
            ) from None
    if load_time is not None:
        try:
            loaded_at = parse_load_time(load_time)
        except ValueError:
            raise BuildFailed(
                "load",
                f"--load-time {load_time!r} is not a day or a time (YYYY-MM-DD HH:MM:SS, in UTC)",
            ) from None
    else:
        loaded_at = datetime.now(UTC).replace(tzinfo=None)
    if not (dbt_dir / MARKER).is_file():
        raise BuildFailed(
            "dbt build",
            f"{dbt_dir} is not a generated project: run concilium model generate "
            f"{Path(model_path).as_posix()} --out {dbt_dir.as_posix()} first",
        )
    if not (dbt_dir / "dbt_packages" / "datavault4dbt").is_dir():
        raise BuildFailed(
            "dbt build",
            f"the project's packages are not there: run dbt deps in {dbt_dir.as_posix()} once "
            "(it needs the network)",
        )
    # the raw vault's load dates are load times (issue #34): a warehouse from before, or a load
    # time not after its latest load, is refused before anything is loaded
    final = warehouse_path(dbt_dir)
    if final.is_file() and not full_refresh:
        try:
            latest, old = vault_state(final, plan(m).model)
        except Exception as e:  # noqa: BLE001 - a warehouse DuckDB cannot open (busy, broken)
            raise BuildFailed("load", f"cannot read the warehouse {final.name}: {e}") from None
        if old:
            raise BuildFailed(
                "load",
                f"the warehouse {final.name} was built before load times (issue #34): its load "
                f"dates are business dates, and {', '.join(old)} "
                f"{'has' if len(old) == 1 else 'have'} no observed_at; rebuild it from the "
                "source files with --full-refresh (the rows no longer in the files are not "
                "kept); nothing was loaded",
            )
        if latest is not None and loaded_at <= latest:
            raise BuildFailed(
                "load",
                f"the load time {loaded_at.isoformat(sep=' ')} is not after the warehouse's "
                f"latest load ({latest.isoformat(sep=' ')}): the raw vault's high-water mark "
                "would skip its rows; give a later --load-time (or none: now); nothing was loaded",
            )
    done: dict[str, Any] = {}

    # 1. load: the engine reconciles each hub
    end, wait = time.monotonic() + busy_timeout, 0.05
    while True:
        try:
            store = DuckDBBackend(db)
            break
        except WriterBusy as e:
            if time.monotonic() >= end:
                raise BuildFailed(
                    "load", f"{e}; waited {busy_timeout:g} s (--busy-timeout)", 3
                ) from None
            time.sleep(min(wait, max(0.0, end - time.monotonic())))
            wait = min(wait * 2, 1.0)
    try:
        engines = load(m, store, now=loaded_at)
        counts = summary(engines)
        records_by = engine_counts(engines)
    except (ConfigError, DefinitionChanged, ValueError, OSError) as e:
        raise BuildFailed("load", _no_record_ids(str(e))) from None
    finally:
        store.con.close()
    done["load"] = counts
    done["records"] = records_by  # the engine's records per (type, source)
    records = sum(c["records"] for c in counts.values())
    entities = sum(c["entities"] for c in counts.values())
    open_items = sum(c["open_conflicts"] + c["open_candidates"] for c in counts.values())
    echo(
        f"1/4 load: {records} records of {len(counts)} types, {entities} entities; "
        f"{open_items} open item{'' if open_items == 1 else 's'} for a person"
    )

    work = dbt_dir / BUILDING
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    try:
        stamp = loaded_at.strftime("%Y-%m-%d %H:%M:%S.%f")
        return _steps(m, Path(db), work, dbt_dir, export, load_date, busy_timeout, records_by,
                      done, echo, load_time=stamp, full_refresh=full_refresh)  # fmt: skip
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _steps(m, db: Path, work: Path, dbt_dir: Path, export: Path, load_date: str | None,
           busy_timeout: float, records_by: dict, done: dict, echo, *, load_time: str,
           full_refresh: bool = False) -> dict[str, Any]:  # fmt: skip
    """Steps 2 to 4 in ``work``, then the swap (see the module text)."""
    from .backend import WriterBusy
    from .dbt_check import check_dbt
    from .export import export_file
    from .model_dbt import dbt_executable, mf_executable

    final = warehouse_path(dbt_dir)
    wh = work / final.name  # the same file name: DuckDB names the database after it
    for suffix in ("", ".wal") if not full_refresh else ():  # a full refresh: a new warehouse
        old = final.with_name(final.name + suffix)
        if old.is_file():
            shutil.copy2(old, wh.with_name(wh.name + suffix))
    target = work / "target"

    # 2. export: what dbt reads
    tmp_export = work / EXPORT_NAME
    try:
        rows = export_file(db, tmp_export, busy_timeout=busy_timeout)
    except (WriterBusy, ValueError, OSError) as e:
        raise BuildFailed("export", str(e), 3 if isinstance(e, WriterBusy) else 2) from None
    done["export"] = rows
    echo(f"2/4 export: {len(rows)} tables, {sum(rows.values())} rows")

    # 3. dbt build from the export, into the copy; then MetricFlow's own checks
    env = {"CONCILIUM_WAREHOUSE": str(wh.resolve())}
    cmd = [dbt_executable(), "build", "--vars", export_vars(tmp_export, load_date, load_time),
           "--target-path", str(target.resolve())]  # fmt: skip
    try:
        ran = _run(cmd, dbt_dir, **env)
    except subprocess.TimeoutExpired:
        raise BuildFailed("dbt build", "dbt build did not finish in 30 minutes") from None
    except OSError as e:
        raise BuildFailed(
            "dbt build", f"cannot run dbt (pip install 'concilium[dbt]'): {e}"
        ) from None
    status = _results(target)
    done["dbt"] = status
    if ran.returncode != 0:
        failed = _failed(target)
        what = ", ".join(failed[:10]) + (
            f" and {len(failed) - 10} more" if len(failed) > 10 else ""
        )
        # a row grain test that failed, in plain words first (#40)
        grains = "".join(f"\n  - {g}" for g in grain_failures(target))
        said = _said("dbt", ran.stdout + ran.stderr)
        raise BuildFailed(
            "dbt build",
            ("dbt build failed" if ran.returncode == 1 else "dbt could not build the project")
            + (f" ({len(failed)}: {what})" if failed else "")
            + (f"{grains}\n{said[2:]}" if grains else said)
            + f"run dbt build in {dbt_dir.as_posix()} for its whole output (the warehouse is "
            "the last good build's)",
            1 if ran.returncode == 1 else 2,
        )
    try:
        semantic = json.loads((target / "semantic_manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        semantic = {}
    if semantic.get("metrics"):  # MetricFlow validates nothing without a metric (it refuses)
        for f in ("dbt_project.yml", "profiles.yml"):
            shutil.copy2(dbt_dir / f, work / f)
        try:
            mf = _run([mf_executable(), "validate-configs"], work, **env)
        except subprocess.TimeoutExpired:
            raise BuildFailed(
                "dbt build", "mf validate-configs did not finish in 30 minutes"
            ) from None
        except OSError as e:
            raise BuildFailed(
                "dbt build", f"cannot run MetricFlow's mf (pip install 'concilium[dbt]'): {e}"
            ) from None
        if mf.returncode != 0:
            raise BuildFailed(
                "dbt build",
                "mf validate-configs found errors in the semantic models or metrics"
                + _said("MetricFlow", mf.stdout + mf.stderr, ran=True)
                + f"run it in {dbt_dir.as_posix()} after dbt build for its whole output (the "
                "warehouse is the last good build's)",
                1,
            )
        checked = "MetricFlow's checks passed"
    else:
        checked = "no metric for MetricFlow to check"
    echo(
        "3/4 dbt build: "
        + ", ".join(f"{n} {s}" for s, n in sorted(status.items()))
        + f"; {checked}"
    )

    # 4. the project against the model, through the ontology, and the counts
    r = check_dbt(m, dbt_dir, target=target, warehouse=wh, require_built=True)
    done["check"] = r
    problems = list(r.violations)
    if not problems:
        entities = {t: c["entities"] for t, c in (done.get("load") or {}).items()}
        problems = compare_counts(m, records_by, wh, dbt_dir, entities=entities)
    if problems:
        lines = [f"the dbt project does not match the model ({len(problems)}):"]
        lines += [f"  - {v}" for v in problems]
        raise BuildFailed("check", "\n".join(lines), 1)

    # passed: the new warehouse, target/ and export take the old ones' place
    try:
        _replace(wh, final)
        if wh.with_name(wh.name + ".wal").is_file():
            _replace(wh.with_name(wh.name + ".wal"), final.with_name(final.name + ".wal"))
        _replace(target, dbt_dir / "target")
        _replace(tmp_export, export)
    except OSError as e:
        raise BuildFailed(
            "check", f"the build passed but could not replace the warehouse (is it open?): {e}"
        ) from None
    c = r.counts
    echo(
        f"4/4 check: the project matches the model ({c.get('models', 0)} models, "
        f"{c.get('semantic_models', 0)} semantic models, {c.get('metrics', 0)} metrics, "
        f"{c.get('tests', 0)} tests); the warehouse holds the engine's {sum(records_by.values())} "
        "records"
    )
    return done
