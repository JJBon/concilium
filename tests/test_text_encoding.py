"""Text is UTF-8 on every system (issue #19). On Windows Python's default for files and pipes is
the locale's code page (cp1252, say): a file opened without an encoding reads UTF-8 wrongly, and
printing a name that code page lacks stopped the command with a UnicodeEncodeError."""

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# x.open() calls that open no text file: os.open (a descriptor, read as bytes), the MCP
# server's state.open() and self.open() (an engine), and MetricService.open() (a build)
NOT_FILES = {"os", "self", "state", "MetricService"}


def _text_calls_without_encoding(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", None)
        if name not in ("open", "read_text", "write_text") or (
            isinstance(fn, ast.Name) and name != "open"
        ):
            continue
        if any(k.arg == "encoding" for k in node.keywords):
            continue
        mode = next((k.value for k in node.keywords if k.arg == "mode"), None)
        pos = 1 if isinstance(fn, ast.Name) else 0
        if mode is None and len(node.args) > pos:
            mode = node.args[pos]
        if isinstance(mode, ast.Constant) and "b" in str(mode.value):
            continue
        if isinstance(fn, ast.Attribute) and name == "open" and isinstance(fn.value, ast.Name):
            if fn.value.id in NOT_FILES:
                continue
        yield f"{path.relative_to(ROOT).as_posix()}:{node.lineno}"


def test_the_package_names_the_encoding_of_every_text_file():
    found = [
        site
        for p in sorted((ROOT / "src" / "concilium").glob("*.py"))
        for site in _text_calls_without_encoding(p)
    ]
    assert found == []


def test_output_to_a_pipe_is_utf8_whatever_the_code_page(tmp_path):
    data = tmp_path / "names.csv"
    data.write_text("id,name\n1,Иван Петров\n2,Ana\n", encoding="utf-8")
    env = {**os.environ, "PYTHONIOENCODING": "cp1252"}  # as a Windows pipe in Western Europe
    env.pop("PYTHONUTF8", None)
    r = subprocess.run(
        [sys.executable, "-m", "concilium.cli", "profile", str(data), "--examples", "2"],
        capture_output=True,
        env=env,
        timeout=120,
    )
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    assert "Иван Петров" in r.stdout.decode("utf-8")


def test_dbt_is_found_next_to_this_python():
    from concilium.model_dbt import dbt_executable

    exe = dbt_executable()
    if exe == "dbt":
        pytest.skip("dbt is not installed (pip install 'concilium[dbt]')")
    assert Path(exe).is_file()
    if os.name == "nt":
        assert exe.lower().endswith(".exe")


@pytest.mark.parametrize(
    "path, windows, read",
    [
        (r"C:\Users\ana\models\m.json", True, "C:/Users/ana/models/m.json"),
        (r"models\nhl\m.json", True, "models/nhl/m.json"),
        ("models/m.json", False, "models/m.json"),
        ('odd "name".json', False, 'odd "name".json'),
    ],
)
def test_a_printed_path_is_valid_toml(path, windows, read):
    """splink-train, validate-matcher and rank-sources print a line to paste into the
    definition; a Windows path's backslashes made it invalid TOML."""
    import tomllib

    from concilium.cli import _toml_path

    assert tomllib.loads(f"model = {_toml_path(path, windows)}")["model"] == read
