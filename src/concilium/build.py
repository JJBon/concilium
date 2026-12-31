"""One build of a model's warehouse, in order: ``concilium build`` (design, section 7).

    concilium build model.toml --db STORE --dbt DIR [--export FILE] [--load-date DAY]

1. **load**: every source file of the model into the store (``concilium model load``), so the
   engine matches and reconciles each hub, keeping people's decisions;
2. **export**: the store's golden satellites, references and stable ids to a separate file
   (``concilium export``; default ``DIR/concilium-export.duckdb``), which dbt reads;
3. **dbt build** in DIR with that export: staging, raw vault, business vault (golden
   satellites, point-in-time tables), reconciled, semantic; then ``mf validate-configs``,
   MetricFlow's own checks of the semantic models and metrics;
4. **check**: the project against the model, through the ontology (``concilium model check
   --dbt``): vault, reconciled and semantic layers.

It stops at the first step that fails, with a plain message, and prints counts only. The
project is generated beforehand (``concilium model generate``) and its packages fetched once
(``dbt deps``, the only step that needs the network). Nothing here decides for a person: open
items stay open, and are counted.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

EXPORT_NAME = "concilium-export.duckdb"


class BuildFailed(Exception):
    """A step failed: ``step`` names it, the message says what to do."""

    def __init__(self, step: str, message: str, code: int = 2):
        super().__init__(message)
        self.step = step
        self.code = code


def _run(cmd: list[str], cwd: Path, timeout: int = 1800) -> subprocess.CompletedProcess:
    from .model_dbt import dbt_env

    env = dbt_env(DBT_PROFILES_DIR=str(cwd.resolve()), DBT_SEND_ANONYMOUS_USAGE_STATS="false")
    env.pop("DBT_PROJECT_DIR", None)
    return subprocess.run(
        cmd, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=timeout,
    )  # fmt: skip


def export_vars(export: str | Path, load_date: str | None = None) -> str:
    """dbt's ``--vars`` for a build from an export (JSON, which YAML reads; forward slashes)."""
    v: dict[str, str] = {"concilium_export": Path(export).resolve().as_posix()}
    if load_date:
        v["load_date"] = load_date
    return json.dumps(v)


def _results(dbt_dir: Path) -> dict[str, int]:
    """The last run's nodes by status (counts only)."""
    try:
        data = json.loads((dbt_dir / "target" / "run_results.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, int] = {}
    for r in data.get("results", []):
        out[str(r.get("status"))] = out.get(str(r.get("status")), 0) + 1
    return out


def _failed(dbt_dir: Path) -> list[str]:
    """The names of the nodes that failed or errored at the last run (no rows)."""
    try:
        data = json.loads((dbt_dir / "target" / "run_results.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return sorted(
        str(r["unique_id"]).split(".", 2)[-1]
        for r in data.get("results", [])
        if r.get("status") in ("error", "fail")
    )


def build(
    model_path: str | Path,
    *,
    db: str | Path,
    dbt_dir: str | Path,
    export: str | Path | None = None,
    load_date: str | None = None,
    echo: Callable[[str], Any] = print,
) -> dict[str, Any]:
    """Run the four steps (see the module text). Returns the counts of each step; raises
    ``BuildFailed`` at the first step that fails."""
    from .backend import DuckDBBackend, WriterBusy
    from .config import ConfigError
    from .dbt_check import check_dbt
    from .engine import DefinitionChanged
    from .export import export_file
    from .model import load_model
    from .model_dbt import MARKER, dbt_executable, mf_executable
    from .model_store import load, summary

    dbt_dir = Path(dbt_dir)
    export = Path(export) if export else dbt_dir / EXPORT_NAME
    try:
        m = load_model(model_path)
    except ConfigError as e:
        raise BuildFailed("load", str(e)) from None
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
    done: dict[str, Any] = {}

    # 1. load: the engine reconciles each hub
    try:
        store = DuckDBBackend(db)
    except WriterBusy as e:
        raise BuildFailed("load", str(e), 3) from None
    try:
        counts = summary(load(m, store))
    except (ConfigError, DefinitionChanged, ValueError, OSError) as e:
        raise BuildFailed("load", str(e)) from None
    finally:
        store.con.close()
    done["load"] = counts
    records = sum(c["records"] for c in counts.values())
    entities = sum(c["entities"] for c in counts.values())
    open_items = sum(c["open_conflicts"] + c["open_candidates"] for c in counts.values())
    echo(
        f"1/4 load: {records} records of {len(counts)} types, {entities} entities; "
        f"{open_items} open item{'' if open_items == 1 else 's'} for a person"
    )

    # 2. export: what dbt reads
    try:
        rows = export_file(db, export)
    except (WriterBusy, ValueError, OSError) as e:
        raise BuildFailed("export", str(e), 3 if isinstance(e, WriterBusy) else 2) from None
    done["export"] = rows
    echo(f"2/4 export: {len(rows)} tables, {sum(rows.values())} rows")

    # 3. dbt build from the export, then MetricFlow's own checks
    try:
        ran = _run([dbt_executable(), "build", "--vars", export_vars(export, load_date)], dbt_dir)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise BuildFailed(
            "dbt build", f"cannot run dbt (pip install 'concilium[dbt]'): {e}"
        ) from None
    status = _results(dbt_dir)
    done["dbt"] = status
    if ran.returncode != 0:
        failed = _failed(dbt_dir)
        what = ", ".join(failed[:10]) + (
            f" and {len(failed) - 10} more" if len(failed) > 10 else ""
        )
        raise BuildFailed(
            "dbt build",
            "dbt build failed"
            + (f" ({len(failed)}: {what})" if failed else "")
            + f"; run dbt build in {dbt_dir.as_posix()} to see why",
            1,
        )
    try:
        mf = _run([mf_executable(), "validate-configs"], dbt_dir)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise BuildFailed(
            "dbt build", f"cannot run MetricFlow's mf (pip install 'concilium[dbt]'): {e}"
        ) from None
    if mf.returncode != 0 or "ERRORS: 0" not in mf.stdout:
        raise BuildFailed(
            "dbt build",
            f"mf validate-configs found errors in the semantic models or metrics; run it in "
            f"{dbt_dir.as_posix()} to see them",
            1,
        )
    echo(
        "3/4 dbt build: "
        + ", ".join(f"{n} {s}" for s, n in sorted(status.items()))
        + "; MetricFlow's checks passed"
    )

    # 4. the project against the model, through the ontology
    r = check_dbt(m, dbt_dir)
    done["check"] = r
    if r.violations:
        lines = [f"the dbt project does not match the model ({len(r.violations)}):"]
        lines += [f"  - {v}" for v in r.violations]
        raise BuildFailed("check", "\n".join(lines), 1)
    c = r.counts
    echo(
        f"4/4 check: the project matches the model ({c.get('models', 0)} models, "
        f"{c.get('semantic_models', 0)} semantic models, {c.get('metrics', 0)} metrics, "
        f"{c.get('tests', 0)} tests)"
    )
    return done
