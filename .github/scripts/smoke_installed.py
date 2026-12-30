"""Smoke test of an installed concilium (the wheel, in a clean environment), run from outside
the repository so that nothing is imported from the source tree.

    python .github/scripts/smoke_installed.py REPO_DIR

It runs the README's quick start (as a user would after pip install concilium), checks that
the ontology and the SHACL shapes ship in the package, and runs the concilium command on a copy
of the example data. Synthetic data only; no network.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

repo = Path(sys.argv[1]).resolve()
work = Path(tempfile.mkdtemp(prefix="concilium-smoke-"))
os.chdir(work)
sys.path = [p for p in sys.path if not Path(p or ".").resolve().is_relative_to(repo)]

import concilium  # noqa: E402

where = Path(concilium.__file__).resolve()
assert not where.is_relative_to(repo), f"imported from the source tree: {where}"
print("concilium", concilium.__version__, "from", where.parent)

text = (repo / "README.md").read_text(encoding="utf-8")
section = text.split("## Quick start", 1)[1].split("\n## ", 1)[0]
(block,) = re.findall(r"```python\n(.*?)```", section, re.S)
exec(compile(block, "README.md (quick start)", "exec"), {})
assert (work / "lineage.ttl").stat().st_size > 0
print("README quick start: ok")

from rdflib import Graph  # noqa: E402

from concilium.ontology import validate  # noqa: E402

assert (where.parent / "ontology").is_dir(), "the ontology is not in the package"
assert (where.parent / "vocab").is_dir(), "the vocabularies are not in the package"
ok, report = validate(Graph().parse(work / "lineage.ttl"))
assert ok, report
print("SHACL shapes from the package: ok")

for f in ("entity.toml", "records.csv"):
    shutil.copy(repo / "examples" / "organisations" / f, work / f)
cli = shutil.which("concilium")
assert cli, "no concilium command on PATH"
for args in (
    ["run", "entity.toml", "records.csv", "--db", "state.duckdb", "--queue"],
    ["profile", "records.csv"],
):
    done = subprocess.run([cli, *args], capture_output=True, text=True)
    assert done.returncode == 0, (args, done.stderr)
print("concilium run and profile: ok")
