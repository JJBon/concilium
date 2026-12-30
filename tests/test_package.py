import os
import re
import tomllib
from pathlib import Path

import concilium

ROOT = Path(__file__).resolve().parents[1]


def test_version():
    assert concilium.__version__
    meta = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert meta["version"] == concilium.__version__


def test_the_metadata_names_the_licence_once():
    meta = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert meta["license"] == "Apache-2.0"
    assert not [c for c in meta["classifiers"] if c.startswith("License ::")]  # PEP 639


def readme_quick_start() -> str:
    """The Python block of the README's quick start (the one a pip install must run)."""
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    section = text.split("## Quick start", 1)[1].split("\n## ", 1)[0]
    (block,) = re.findall(r"```python\n(.*?)```", section, re.S)
    return block


def test_the_readme_quick_start_runs_without_the_repository(tmp_path):
    here = os.getcwd()
    os.chdir(tmp_path)  # no repository file is reachable from here
    try:
        exec(compile(readme_quick_start(), "README.md", "exec"), {})
    finally:
        os.chdir(here)
    assert (tmp_path / "lineage.ttl").stat().st_size > 0
