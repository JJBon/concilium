import os
from importlib.util import find_spec
from pathlib import Path

import pytest
from rdflib import Graph

from concilium.ontology import ontology_dir


def _have_dbt() -> bool:
    try:
        return (
            find_spec("dbt.cli.main") is not None and find_spec("dbt.adapters.duckdb") is not None
        )
    except ModuleNotFoundError:
        return False


# Optional extras. Tests that need one are marked (``@pytest.mark.splink``, ``@pytest.mark.mcp``,
# ``@pytest.mark.dbt``, or a ``skipif`` whose reason names ``concilium[splink]`` /
# ``concilium[mcp]``) and skip when it is not installed: CI's core job installs ``.[dev]`` only.
# A job that installs an extra sets CONCILIUM_REQUIRE=splink (or mcp, or dbt, comma-separated):
# then those tests must run, and a skip for that extra fails the run instead.
HAVE = {
    "splink": find_spec("splink") is not None,
    "mcp": find_spec("mcp") is not None,
    "dbt": _have_dbt(),  # concilium[dbt]: the generated project's tests run dbt
    "gateway-test": find_spec("psycopg") is not None,  # the gateway's end-to-end tests (psycopg)
}
REQUIRED = {x.strip() for x in os.environ.get("CONCILIUM_REQUIRE", "").split(",") if x.strip()}


# A file or directory name that is a glob pattern: "*" where the system allows it, "[x]" on
# Windows, which does not allow * or ? in a name (brackets are a pattern too).
PATTERN = "[x]" if os.name == "nt" else "*"


def symlink(target, link) -> None:
    """A symbolic link, or a skip on a Windows account that may not make one (it needs Developer
    Mode or an administrator); CI's Windows runner may."""
    try:
        os.symlink(target, link, target_is_directory=Path(target).is_dir())
    except OSError as e:
        if os.name == "nt":
            pytest.skip(f"this Windows account cannot make symbolic links: {e.strerror}")
        raise


def pytest_configure(config):
    for extra in HAVE:
        config.addinivalue_line("markers", f"{extra}: needs the optional extra concilium[{extra}]")
    missing = sorted(x for x in REQUIRED if not HAVE.get(x))
    if missing:
        raise pytest.UsageError(
            f"CONCILIUM_REQUIRE names {missing}, which are not installed: "
            f"pip install -e '.[dev,{','.join(missing)}]'"
        )


def pytest_collection_modifyitems(config, items):
    for item in items:
        for extra, have in HAVE.items():
            if item.get_closest_marker(extra) and not have:
                item.add_marker(pytest.mark.skip(reason=f"needs concilium[{extra}]"))


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.skipped and REQUIRED:
        reason = str(report.longrepr[-1]) if isinstance(report.longrepr, tuple) else ""
        hit = [x for x in REQUIRED if f"concilium[{x}]" in reason]
        if hit:
            report.outcome = "failed"
            report.longrepr = f"skipped, but CONCILIUM_REQUIRE={','.join(hit)}: {reason}"


@pytest.fixture
def example_graph() -> Graph:
    return Graph().parse(ontology_dir() / "examples" / "example.ttl", format="turtle")


@pytest.fixture
def examples_dir() -> Path:
    return Path(__file__).resolve().parents[1] / "examples"


from concilium import Engine, EntityType  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
ORG_TYPE = ROOT / "examples" / "organisations" / "entity.toml"
ORG_RECORDS = ROOT / "examples" / "organisations" / "records.csv"


@pytest.fixture
def org_type() -> EntityType:
    return EntityType.from_toml(ORG_TYPE)


@pytest.fixture
def engine(org_type) -> Engine:
    e = Engine(org_type)
    e.load_batch(ORG_RECORDS)
    return e


def read_records(path=ORG_RECORDS) -> list[dict]:
    import csv

    with open(path, newline="", encoding="utf-8") as f:
        return [{k: (v or None) for k, v in row.items()} for row in csv.DictReader(f)]


@pytest.fixture(scope="session")
def packages(request, tmp_path_factory):
    """datavault4dbt, fetched once (dbt deps) and kept in pytest's cache (tests/dbt_run.py)."""
    from dbt_run import fetch_packages

    return fetch_packages(request, tmp_path_factory)
