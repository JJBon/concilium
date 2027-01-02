"""concilium serve's command line: the users file and the refusals before listening (issue #57)."""

from __future__ import annotations

import io

import pytest

from concilium import cli
from concilium.metrics import MetricRefused, MetricService
from concilium.pg.auth import Users


def test_add_user_reads_the_password_from_stdin(tmp_path, monkeypatch, capsys):
    users = tmp_path / "users"
    monkeypatch.setattr("sys.stdin", io.StringIO("s3cret pass\n"))
    assert cli.main(["serve", "--users", str(users), "--add-user", "ada"]) == 0
    out = capsys.readouterr()
    assert "added ada" in out.out and "s3cret" not in out.out + out.err
    assert "s3cret" not in users.read_text(encoding="utf-8")
    assert Users(users).get("ada").check_password("s3cret pass")
    monkeypatch.setattr("sys.stdin", io.StringIO("other\n"))
    assert cli.main(["serve", "--users", str(users), "--add-user", "ada"]) == 0
    assert "replaced ada" in capsys.readouterr().out
    assert Users(users).get("ada").check_password("other")


def test_no_password_option_exists():
    with pytest.raises(SystemExit):
        cli.main(["serve", "--users", "u", "--add-user", "ada", "--password", "x"])


@pytest.mark.parametrize(
    "argv,words",
    [
        (["serve", "--add-user", "ada"], "--add-user needs --users"),
        (["serve"], "needs DBT_DIR"),
        (["serve", "DIR", "--host", "0.0.0.0"], "TLS"),
        (["serve", "DIR", "--host", "0.0.0.0", "--tls-self-signed"], "users"),
        (["serve", "DIR", "--tls-cert", "c.pem"], "together"),
        (["serve", "DIR", "--users", "missing-users-file"], "does not exist"),
    ],
)
def test_refused_before_listening(argv, words, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    opened = []
    monkeypatch.setattr(MetricService, "open", classmethod(lambda cls, *a: opened.append(a)))
    assert cli.main(argv) == 2
    assert words in capsys.readouterr().err
    assert opened == []


def test_a_build_that_cannot_be_read_is_reported(tmp_path, monkeypatch, capsys):
    def refuse(cls, dbt_dir, model=None):
        raise MetricRefused("no build in this folder", "run concilium build first")

    monkeypatch.setattr(MetricService, "open", classmethod(refuse))
    assert cli.main(["serve", str(tmp_path), "--port", "0"]) == 2
    err = capsys.readouterr().err
    assert "no build in this folder" in err and "hint: run concilium build first" in err
