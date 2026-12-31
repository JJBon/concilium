"""The dbt extra's pins and the install notes agree (issue #20). dbt-core 1.12 needs
dbt-core-experimental-parser, which PyPI has only as a source package that downloads its
wheel from dbt's GitHub releases while it installs; where that download fails, the docs say
which wheel to fetch by hand, so they must name the pinned version."""

import re
import tomllib
from importlib import metadata
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXTRA = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
    "optional-dependencies"
]["dbt"]
PINS = dict(r.split("==") for r in EXTRA)


def test_the_parser_is_pinned_and_the_docs_name_its_wheel():
    v = PINS["dbt-core-experimental-parser"]
    docs = (ROOT / "docs" / "modelling.md").read_text(encoding="utf-8")
    assert f"releases/tag/v{v}" in docs
    assert f"dbt_core_experimental_parser-{v}-py3-none-win_amd64.whl" in docs
    assert re.search(r"sha256 [0-9a-f]{64}", docs)
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "Installing the dbt extra" in readme


def test_the_pins_are_what_is_installed():
    """When the dbt extra is installed, it is at the pinned versions, and dbt-core accepts the
    pinned parser."""
    try:
        core = metadata.version("dbt-core")
    except metadata.PackageNotFoundError:
        pytest.skip("the dbt extra is not installed")
    from packaging.requirements import Requirement  # a dependency of dbt-core

    assert core == PINS["dbt-core"]
    for name, v in PINS.items():
        assert metadata.version(name) == v, name
    (req,) = [
        Requirement(r)
        for r in metadata.requires("dbt-core")
        if r.startswith("dbt-core-experimental-parser")
    ]
    assert req.specifier.contains(PINS["dbt-core-experimental-parser"])
