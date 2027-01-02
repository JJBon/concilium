"""A store that another program holds (issue #19). DuckDB lets one program at a time open a store
for writing, and on Windows it locks the file for every other program, with the system's own
message in the system's language. Every command then says in plain words which file is busy and
what to do, with exit 3 and no traceback; the Python API raises ``WriterBusy`` with that text.
Runs on every system: a second process holds the file."""

import subprocess
import sys
from pathlib import Path

import duckdb
import pytest

from concilium import cli
from concilium.backend import DuckDBBackend, WriterBusy, _locked_by_another_program

ORGS = Path(__file__).resolve().parents[1] / "examples" / "organisations"
HOLD = (
    "import duckdb, sys; c = duckdb.connect(sys.argv[1]); print('ready', flush=True); "
    "sys.stdin.read()"
)


@pytest.fixture
def held(tmp_path):
    """A store, and another process that keeps it open until the test ends."""
    path = tmp_path / "store.duckdb"
    duckdb.connect(str(path)).close()
    p = subprocess.Popen(
        [sys.executable, "-c", HOLD, str(path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert p.stdout.readline().strip() == "ready"
        yield path
    finally:
        p.stdin.close()  # the holder reads to the end, then exits and closes the store
        p.wait(timeout=30)


def _plain(text, path):
    assert "Traceback" not in text
    assert str(path) in text  # which file
    assert "is open in another program" in text
    assert "Close the other program" in text and "read-only" in text  # what to do


@pytest.mark.parametrize("read_only", [False, True])
def test_the_api_names_the_file_and_what_to_do(held, read_only):
    with pytest.raises(WriterBusy) as e:
        DuckDBBackend(held, read_only=read_only)
    _plain(str(e.value), held)


def test_the_command_says_it_plainly(held, capsys):
    code = cli.main(
        ["run", str(ORGS / "entity.toml"), str(ORGS / "records.csv"), "--db", str(held)]
    )
    assert code == 3
    err = capsys.readouterr().err
    assert err.startswith("error: ")
    _plain(err, held)


def test_the_installed_command_prints_no_traceback(held):
    """In its own process, as a person runs it (the exit code and stderr of the program)."""
    r = subprocess.run(
        [
            sys.executable,
            "-m",
            "concilium.cli",
            "reload",
            str(ORGS / "entity.toml"),
            "--db",
            str(held),
        ],  # fmt: skip
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert r.returncode == 3, r.stderr
    _plain(r.stderr, held)


def test_the_english_message_is_recognised_and_other_systems_need_it(monkeypatch, tmp_path):
    """The English wording is recognised on every system; elsewhere than Windows a message
    without it is not taken for a busy store (no Windows probe there)."""
    import concilium.backend as backend

    store = tmp_path / "s.duckdb"
    store.write_bytes(b"")
    english = (
        f'IO Error: Cannot open file "{store}": The process cannot access the file because it '
        "is being used by another process."
    )
    assert _locked_by_another_program(str(store), english)
    monkeypatch.setattr(backend.os, "name", "posix")
    assert not _locked_by_another_program(str(store), "IO Error: (mensaje en otro idioma)")


def test_a_sharing_violation_is_recognised_in_any_language(monkeypatch, tmp_path):
    """A Spanish message gives no English word to match, so the Windows probe must recognise the
    held file (simulated, so it runs on every system)."""
    import concilium.backend as backend

    store = tmp_path / "s.duckdb"
    store.write_bytes(b"x")
    spanish = (
        f'IO Error: Cannot open file "{store}": El proceso no tiene acceso al archivo porque '
        "está siendo utilizado por otro proceso."
    )
    monkeypatch.setattr(backend.os, "name", "nt")
    monkeypatch.setattr(backend, "_held_on_windows", lambda f: f == str(store))
    assert _locked_by_another_program(str(store), spanish)
    monkeypatch.setattr(backend, "_held_on_windows", lambda f: False)
    assert not _locked_by_another_program(str(store), spanish)


@pytest.mark.skipif(
    sys.platform != "win32", reason="the byte lock is how DuckDB holds a file on Windows"
)
def test_a_real_holder_is_recognised_without_the_message(held):
    """On Windows, with a real second process holding the store, the file alone tells: no
    English word in the message is needed (the tester's Windows was in Spanish)."""
    assert _locked_by_another_program(str(held), "IO Error: (mensaje en otro idioma)")


@pytest.mark.skipif(sys.platform != "win32", reason="the probe is the Windows API")
def test_the_probe_leaves_a_free_file_as_it_was(tmp_path):
    store = tmp_path / "s.duckdb"
    store.write_bytes(b"abc")
    before = store.stat().st_mtime_ns
    assert not _locked_by_another_program(str(store), "IO Error: (mensaje en otro idioma)")
    assert store.read_bytes() == b"abc" and store.stat().st_mtime_ns == before


def test_a_free_store_opens(tmp_path):
    db = DuckDBBackend(tmp_path / "free.duckdb")
    db.con.close()


@pytest.mark.parametrize("fmt", ["duckdb", "parquet"])
def test_an_export_another_program_has_open_is_left_as_it_was(tmp_path, monkeypatch, fmt):
    """On Windows the earlier export cannot be replaced while a program has it open; the
    export then stops in plain words, leaves no part behind and the earlier export intact.
    (Simulated with the error Windows gives, so that it runs on every system.)"""
    import os

    import concilium.export as export_mod
    from concilium import Engine, EntityType

    db = DuckDBBackend(tmp_path / "store.duckdb")
    e = Engine(EntityType.from_toml(ORGS / "entity.toml"), db)
    e.load_batch(ORGS / "records.csv")
    out = tmp_path / ("w.duckdb" if fmt == "duckdb" else "w")
    export_mod.export(db, out, format=fmt)
    before = sorted(p.name for p in tmp_path.iterdir())

    def in_use(*a, **k):
        err = PermissionError(13, "The process cannot access the file")
        err.winerror = 32
        raise err

    monkeypatch.setattr(export_mod.os, "replace", in_use)
    monkeypatch.setattr(export_mod.os, "rename", in_use)
    with pytest.raises(OSError, match="is open in another program") as got:
        export_mod.export(db, out, format=fmt)
    monkeypatch.undo()
    assert str(out) in str(got.value) and "Close that program" in str(got.value)
    assert sorted(p.name for p in tmp_path.iterdir()) == before  # no .part left
    assert os.path.exists(out)
    db.con.close()


def _generated(tmp_path):
    """The accepted library, generated (no dbt needed), its packages folder in place."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from library_accepted import accept

    from concilium.model import load_model
    from concilium.model_dbt import generate

    model = accept(tmp_path / "library")
    generate(load_model(model), tmp_path / "dbt")
    (tmp_path / "dbt" / "dbt_packages" / "datavault4dbt").mkdir(parents=True)
    return model, tmp_path / "dbt"


def test_build_waits_for_a_busy_store_then_says_so(held, tmp_path, capsys):
    """Review 4, m3: build waits up to --busy-timeout for a held store, as export does."""
    import time

    model, out = _generated(tmp_path / "p")
    args = ["build", str(model), "--db", str(held), "--dbt", str(out), "--busy-timeout", "1"]
    t = time.monotonic()
    assert cli.main(args) == 3
    assert time.monotonic() - t >= 1
    err = capsys.readouterr().err
    _plain(err, held)
    assert "waited 1 s (--busy-timeout)" in err


def test_build_checks_the_load_date_before_it_loads(tmp_path, capsys):
    """Review 4, m1: a load date that is no day is refused first: nothing is loaded."""
    model, out = _generated(tmp_path)
    store = tmp_path / "store.duckdb"
    for bad in ("2026-13-45", "26-01-01", "2026-01-01T00:00"):
        args = ["build", str(model), "--db", str(store), "--dbt", str(out), "--load-date", bad]
        assert cli.main(args) == 2
        assert "is not a day YYYY-MM-DD" in capsys.readouterr().err
    assert not store.exists()


def test_build_checks_the_load_time_before_it_loads(tmp_path, capsys):
    """Issue #34: a load time that is no day or time is refused first: nothing is loaded."""
    model, out = _generated(tmp_path)
    store = tmp_path / "store.duckdb"
    for bad in ("2026-13-45", "yesterday", "2026-01-01 25:00", "2026-01-01 09:00 UTC"):
        args = ["build", str(model), "--db", str(store), "--dbt", str(out), "--load-time", bad]
        assert cli.main(args) == 2
        assert "is not a day or a time" in capsys.readouterr().err
    assert not store.exists()


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("2026-12-02", "2026-12-02 00:00:00"),
        ("2026-12-02 09:30", "2026-12-02 09:30:00"),
        ("2026-12-02T09:30:15.25", "2026-12-02 09:30:15.250000"),
        ("2026-12-02 09:30:00+02:00", "2026-12-02 07:30:00"),
        ("2026-12-02T09:30:00Z", "2026-12-02 09:30:00"),
    ],
)
def test_a_load_time_is_read_in_utc(text, want):
    from concilium.build import parse_load_time

    assert parse_load_time(text).isoformat(sep=" ") == want
