"""Paths on Windows (issue #19): a file on another drive has no relative path (CI's Windows
runner keeps the repository on D: and temporary files on C:), and paths that go into files
are written with forward slashes, which every system reads. Simulated so that it runs on
every system."""

import os
from pathlib import Path

import pytest

from concilium.model_suggest import suggest_model

LIBRARY = Path(__file__).resolve().parents[1] / "examples" / "library"
FILES = [LIBRARY / n for n in ("members.csv", "events.csv", "loans.csv")]


def test_a_draft_next_to_files_on_another_drive(monkeypatch, tmp_path):
    def other_drive(path, start=None):
        raise ValueError("path is on mount 'D:', start on mount 'C:'")

    monkeypatch.setattr(os.path, "relpath", other_drive)
    s = suggest_model(FILES, questions=LIBRARY / "questions.md", relative_to=tmp_path)
    assert f'questions = "{(LIBRARY / "questions.md").resolve().as_posix()}"' in s["toml"]
    assert "\\" not in s["toml"].split("[[hubs]]")[0]  # every path, with forward slashes


def test_the_dbt_project_reads_its_data_with_forward_slashes(tmp_path):
    pytest.importorskip("yaml", reason="reads the generated dbt_project.yml")
    import yaml

    from concilium.model import load_model
    from concilium.model_dbt import generate

    out = tmp_path / "dbt"
    generate(load_model(LIBRARY / "model.toml"), out, allow_drafts=True, data_dir=LIBRARY)
    data = yaml.safe_load((out / "dbt_project.yml").read_text(encoding="utf-8"))
    assert data["vars"]["concilium_data"] == LIBRARY.as_posix()


def test_the_persons_command_names_windows_paths_with_forward_slashes(monkeypatch):
    """The concilium decide command handed to a person: a Windows path with backslashes was
    quoted, and is awkward to paste; with forward slashes it needs no quoting."""
    import shlex

    import concilium.backend as backend
    from concilium.engine import _shell

    monkeypatch.setattr(backend.os, "name", "nt")
    typed = backend.typed_path(r"C:\Users\ana\lib\entity.toml")
    reload_path = _shell(r"C:\Users\ana\s.duckdb")  # the reload command's
    monkeypatch.undo()
    assert typed == "C:/Users/ana/lib/entity.toml" and reload_path == "C:/Users/ana/s.duckdb"
    assert shlex.quote(typed) == typed
    assert backend.typed_path(None) is None


def test_a_folder_given_as_the_questions_file_is_named_so(monkeypatch, tmp_path):
    """On Windows opening a folder fails with EACCES, so the message was "Permission denied"
    instead of "not a regular file". Simulated by refusing the open as Windows does."""
    import concilium.model as model

    real_open = os.open

    def windows_open(path, flags, *a, **k):
        if os.path.isdir(path):
            raise PermissionError(13, "Permission denied")
        return real_open(path, flags, *a, **k)

    monkeypatch.setattr(model.os, "open", windows_open)
    with pytest.raises(ValueError, match="is not a regular file"):
        model.read_questions(tmp_path)
    missing = tmp_path / "none.md"
    with pytest.raises(ValueError, match="cannot read the questions file none.md"):
        model.read_questions(missing)
