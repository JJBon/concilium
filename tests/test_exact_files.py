"""Files are read as exact files, never as patterns (review 2, item 4).

DuckDB's readers take a path as a glob: a directory named ``*`` with a file ``*.csv`` in an
allowed directory, next to a link to another directory, made ``load`` and ``profile`` read a
file outside the allowed directories. Synthetic, invented records only.
"""

import os
from pathlib import Path

import pytest
from conftest import PATTERN, symlink

from concilium import Engine, EntityType
from concilium.backend import DuckDBBackend, exact_file
from concilium.profile import profile_file

ROOT = Path(__file__).resolve().parents[1]
HEAD = "record_id,source,registry_id,name,updated_at"


def _type():
    return EntityType.from_dict(
        {
            "entity": {"name": "org"},
            "fields": {"record_id": "record_id", "source": "source", "observed_at": "updated_at"},
            "key": {"fields": ["registry_id"]},
            "match_rules": [{"name": "exact-key", "kind": "exact", "fields": ["registry_id"]}],
            "attributes": {"name": {"survivorship": ["most_recent"]}},
            "views": [{"name": "current"}],
        }
    )


@pytest.fixture
def trap(tmp_path):
    """An allowed directory as a hostile archive could leave it, and a file outside it."""
    allowed = tmp_path / "Data"
    allowed.mkdir()
    outside = tmp_path / "outside" / "deep"
    outside.mkdir(parents=True)
    (outside / "private.csv").write_text(
        f"{HEAD}\nSECRET1,hr,K-1,Outside File,2026-01-01\n", encoding="utf-8"
    )
    (allowed / PATTERN).mkdir()
    (allowed / PATTERN / f"{PATTERN}.csv").write_text(HEAD + "\n", encoding="utf-8")
    symlink(outside, allowed / "link")
    (allowed / "ok.csv").write_text(
        f"{HEAD}\nr1,crm,K-2,Alder Bakery,2026-01-01\n", encoding="utf-8"
    )
    return tmp_path, allowed


@pytest.mark.parametrize("name", ["*/*.csv", "[o]k.csv", "o?.csv", "{ok,x}.csv", "**/*.csv"])
def test_a_pattern_is_refused_by_load_batch_and_profile(trap, name):
    _, allowed = trap
    with pytest.raises(ValueError, match=r"\* \? \[ \] \{ or \}"):
        Engine(_type()).load_batch(str(allowed / name))
    with pytest.raises(ValueError, match=r"\* \? \[ \] \{ or \}"):
        profile_file(allowed / name)


def test_a_link_to_a_path_with_pattern_characters_is_refused(trap):
    tmp, allowed = trap
    symlink(allowed / PATTERN, tmp / "plain")
    with pytest.raises(ValueError, match="leads to"):
        exact_file(tmp / "plain" / "x.csv")  # the real path is Data/*/x.csv (Data/[x]/x.csv)
    with pytest.raises(ValueError, match="leads to"):
        exact_file(tmp / "plain")


def test_urls_directories_and_pipes_are_refused(trap, tmp_path):
    _, allowed = trap
    with pytest.raises(ValueError, match="is a URL"):
        Engine(_type()).load_batch("http://127.0.0.1:9/x.csv")
    with pytest.raises(ValueError, match="not a regular file"):
        exact_file(allowed / "link")
    if hasattr(os, "mkfifo"):  # Windows has no named pipes in the file system
        fifo = allowed / "fifo.csv"
        os.mkfifo(fifo)
        with pytest.raises(ValueError, match="not a regular file"):
            Engine(_type()).load_batch(str(fifo))
    with pytest.raises(ValueError, match="no file"):
        exact_file(allowed / "missing.csv")


def test_the_allowed_directories_are_checked_right_before_reading(trap):
    tmp, allowed = trap
    db = DuckDBBackend(None, read_within=(allowed,))
    e = Engine(_type(), db)
    assert e.load_batch(str(allowed / "ok.csv"))["records"] == 1
    with pytest.raises(ValueError, match="not in a directory that may be read"):
        e.load_batch(str(tmp / "outside" / "deep" / "private.csv"))
    with pytest.raises(ValueError, match="not in a directory that may be read"):
        e.load_batch(str(allowed / "link" / "private.csv"))  # through the link: outside
    with pytest.raises(ValueError, match="not in a directory that may be read"):
        profile_file(allowed / "link" / "private.csv", within=(allowed,))


def test_the_mcp_server_refuses_the_glob_escape(trap):
    pytest.importorskip("mcp", reason="needs concilium[mcp]")
    from mcp.server.mcpserver.exceptions import ToolError

    from concilium.mcp_server import Concilium, Settings

    tmp, allowed = trap
    entity = tmp / "entity.toml"
    entity.write_text(
        (ROOT / "tutorial" / "data" / "entity.toml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    s = Concilium(
        Settings(
            entity=entity, db=tmp / "st" / "x.duckdb", person="p", allow_dirs=(allowed,), cwd=tmp
        )
    )
    with pytest.raises(ToolError, match="refused"):
        s.allowed_file("Data/*/*.csv")
    with s.open() as e:  # and the engine's reader refuses it too, should a path get past
        with pytest.raises(ValueError, match="refused"):
            e.load_batch(str(allowed / PATTERN / f"{PATTERN}.csv"))
        with pytest.raises(ValueError, match="not in a directory that may be read"):
            e.load_batch(str(tmp / "outside" / "deep" / "private.csv"))
