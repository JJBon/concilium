import json

from conftest import ORG_RECORDS, ORG_TYPE

from concilium.cli import main


def test_cli_run(tmp_path, capsys):
    out = tmp_path / "lineage.ttl"
    assert main(["run", str(ORG_TYPE), str(ORG_RECORDS), "--rdf", str(out), "--queue"]) == 0
    first = capsys.readouterr().out.splitlines()[0]
    assert json.loads(first)["entities"] == 5
    assert out.stat().st_size > 1000
