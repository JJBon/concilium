"""Running dbt on a generated project, for the tests that need concilium[dbt].

datavault4dbt comes from dbt Hub: the first run fetches it once (`dbt deps`, the only network
use) into pytest's cache (the session fixture ``packages`` in conftest.py), and later runs copy
it from there; without the network those tests skip.
"""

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
        shutil.rmtree(cache)
        shutil.copytree(out / "dbt_packages" / "datavault4dbt", cache / "datavault4dbt")
    return cache


def place_packages(out: Path, packages: Path) -> None:
    """The packages in a generated project, as dbt deps would leave them."""
    shutil.copytree(packages / "datavault4dbt", out / "dbt_packages" / "datavault4dbt")
    shutil.copytree(out / "shim" / SHIM, out / "dbt_packages" / SHIM)
