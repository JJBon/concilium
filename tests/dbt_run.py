"""Running dbt on a generated project, for the tests that need concilium[dbt].

datavault4dbt comes from dbt Hub: the first run fetches it once (`dbt deps`, the only network
use) into pytest's cache (the session fixture ``packages`` in conftest.py), and later runs copy
it from there; without the network those tests skip.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from library_accepted import accept

from concilium.model import load_model
from concilium.model_dbt import DATAVAULT4DBT, SHIM, dbt_env, dbt_executable, generate

DBT = dbt_executable()


def dbt(project: Path, *args: str) -> subprocess.CompletedProcess:
    """dbt in the project's directory (its own profile), as a person runs it."""
    env = dbt_env(
        DBT_PROFILES_DIR=str(project),
        DBT_SEND_ANONYMOUS_USAGE_STATS="false",
        DBT_USE_COLORS="false",
    )
    env.pop("DBT_PROJECT_DIR", None)
    return subprocess.run(
        [DBT, *args], cwd=project, env=env, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=600,
    )  # fmt: skip


def fetch_packages(request, tmp_path_factory):
    """datavault4dbt, fetched once (dbt deps) and kept in pytest's cache."""
    cache = Path(request.config.cache.mkdir(f"concilium-datavault4dbt-{DATAVAULT4DBT}"))
    if not (cache / "datavault4dbt" / "dbt_project.yml").is_file():
        lib = tmp_path_factory.mktemp("deps")
        out = lib / "dbt"
        generate(load_model(accept(lib / "library")), out)
        done = dbt(out, "deps")
        if done.returncode != 0:
            pytest.skip("dbt deps could not fetch datavault4dbt from dbt Hub (no network?)")
        keep_packages(out / "dbt_packages" / "datavault4dbt", cache)
    return cache


def keep_packages(fetched: Path, cache: Path) -> None:
    """Copy a fetched datavault4dbt into pytest's cache in one step: copied beside it, then
    renamed into place. Several pytest-xdist workers may fetch at once; the first rename wins,
    and no worker ever reads a half-copied package."""
    final = cache / "datavault4dbt"
    part = cache / f"datavault4dbt.part-{os.getpid()}"
    shutil.rmtree(part, ignore_errors=True)
    shutil.copytree(fetched, part)
    if final.exists() and not (final / "dbt_project.yml").is_file():
        shutil.rmtree(final, ignore_errors=True)  # left half-copied by an older run
    try:
        os.rename(part, final)
    except OSError:
        if not (final / "dbt_project.yml").is_file():
            raise
        shutil.rmtree(part, ignore_errors=True)  # another worker's copy is in place


def place_packages(out: Path, packages: Path) -> None:
    """The packages in a generated project, as dbt deps would leave them."""
    shutil.copytree(packages / "datavault4dbt", out / "dbt_packages" / "datavault4dbt")
    shutil.copytree(out / "shim" / SHIM, out / "dbt_packages" / SHIM)


def mf(project: Path, *args: str) -> subprocess.CompletedProcess:
    """MetricFlow's mf in the project's directory, as a person runs it (offline: it reads the
    project's warehouse file)."""
    from concilium.model_dbt import mf_executable

    env = dbt_env(DBT_PROFILES_DIR=str(project), DBT_SEND_ANONYMOUS_USAGE_STATS="false")
    env.pop("DBT_PROJECT_DIR", None)
    return subprocess.run(
        [mf_executable(), *args], cwd=project, env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=600,
    )  # fmt: skip


def mf_rows(project: Path, out: Path, *args: str) -> list[dict]:
    """The rows of an mf query (``--csv``), as dicts of text."""
    import csv

    done = mf(project, "query", *args, "--csv", str(out))
    assert done.returncode == 0, done.stdout[-2000:]
    with open(out, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def library_project(tmp: Path, packages: Path, **kw) -> Path:
    """The accepted library model, its files in tmp/library, its project in tmp/dbt with the
    packages in place."""
    out = tmp / "dbt"
    generate(load_model(accept(tmp / "library", **kw)), out)
    place_packages(out, packages)
    return out
