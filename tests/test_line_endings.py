"""Files are the same bytes on every system (issue #19). On Windows a file written in text mode
gets CRLF, and git's core.autocrlf checks committed files out with CRLF; both would change the
sha256 that pins a ranking, a Splink model or its term frequencies, and the generated files
that tests compare with committed ones. The files Concilium writes use LF everywhere, and
.gitattributes keeps LF in a checkout."""

import hashlib
import subprocess
from pathlib import Path

import pytest

from concilium import cli, trust

ROOT = Path(__file__).resolve().parents[1]
LIBRARY = ROOT / "examples" / "library"


def test_checkouts_keep_lf():
    lines = (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines()
    assert "* text=auto eol=lf" in lines


def test_committed_text_files_have_lf_in_this_checkout():
    try:
        files = subprocess.run(
            ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True, timeout=60
        ).stdout.split(b"\0")
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    crlf = []
    for f in filter(None, files):
        p = ROOT / f.decode("utf-8")
        if p.suffix in {".py", ".md", ".toml", ".csv", ".json", ".ttl", ".rq", ".tsv", ".yml"}:
            if b"\r\n" in p.read_bytes():
                crlf.append(p.relative_to(ROOT).as_posix())
    assert crlf == []


def test_a_pinned_file_has_the_same_sha256_everywhere(tmp_path):
    ranking = {"sources": {"a": 1.0, "b": 0.5}, "note": "São Paulo"}
    digest = trust.write(ranking, tmp_path / "ranking.json")
    data = (tmp_path / "ranking.json").read_bytes()
    assert b"\r" not in data
    assert digest == hashlib.sha256(data).hexdigest()


def test_generated_definitions_are_lf(tmp_path):
    assert cli.main(["model", "entities", str(LIBRARY / "model.toml"), "--out", str(tmp_path)]) == 0
    written = sorted(tmp_path.glob("*.entity.toml"))
    assert written
    for f in written:
        assert b"\r" not in f.read_bytes(), f.name
        assert f.read_bytes() == (LIBRARY / f.name).read_bytes()
