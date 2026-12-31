"""A model file holds SQL, and no SQL can read a file (review B6, probe 6).

A model file is Splink's settings JSON, whose conditions are SQL text; the review pinned one whose
condition read a local file. The adapter runs Splink on a connection of its own with external
access switched off and the configuration locked, as every engine connection is: such a
condition fails, and nothing is read.
"""

import json
import sys

import pytest
from conftest import ROOT
from test_probabilistic import pytestmark as needs_splink

from concilium import DuckDBBackend, Engine, EntityType
from concilium import matching as P

PINNED = [
    ROOT / "bench" / "models" / "fake_1000.json",
    ROOT / "bench" / "models" / "febrl.json",
    ROOT / "bench" / "models" / "organisations.json",
    ROOT / "bench" / "models" / "organisations-hn.json",
    ROOT / "tutorial" / "data" / "fuzzy-model.json",
]


def tutorial_fuzzy_definition() -> dict:
    sys.path.insert(0, str(ROOT / "tutorial"))
    import tour

    return tour.overlay(
        tour.read_toml(tour.DEFAULT_ENTITY), tour.read_toml(ROOT / "tutorial/data/fuzzy.toml")
    )


def evil(tmp_path) -> tuple:
    """Probe 6: the tutorial's model with a level that reads a file."""
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP SECRET (made up for the test)\n", encoding="utf-8")
    m = json.loads((ROOT / "tutorial/data/fuzzy-model.json").read_text(encoding="utf-8"))
    lv = m["comparisons"][0]["comparison_levels"][1]
    lv["sql_condition"] += f" AND (SELECT COUNT(*) FROM read_text('{secret}')) > 0"
    path = tmp_path / "evil-model.json"
    path.write_text(json.dumps(m), encoding="utf-8")
    return path, secret


@needs_splink
def test_probe6_a_model_that_reads_a_file_cannot_read_it(tmp_path):
    path, _ = evil(tmp_path)
    d = tutorial_fuzzy_definition()
    d["probabilistic"].update(model=str(path), model_sha256=P.sha256(path))
    et = EntityType.from_dict(d, base_dir=ROOT / "tutorial" / "data")  # pinned: it loads
    e = Engine(et)
    with pytest.raises(Exception, match="Permission|disabled"):
        e.load_batch(ROOT / "tutorial" / "data" / "records.csv")
    assert e.stats()["records"] == 0  # the whole load was rolled back


@needs_splink
def test_probe6_no_connection_of_the_engine_can_read_a_file(tmp_path):
    _, secret = evil(tmp_path)
    e = Engine(EntityType.from_dict(tutorial_fuzzy_definition(), base_dir=ROOT / "tutorial/data"))
    e.load_batch(ROOT / "tutorial" / "data" / "records.csv")  # inputs still load
    splink_con = e._matcher().scorer.con  # the adapter's connection, where Splink runs
    for con in (e.db.con, splink_con):
        for sql in (
            f"SELECT content FROM read_text('{secret}')",
            f"SELECT * FROM read_csv('{secret}')",
            "SELECT * FROM read_csv('https://example.invalid/x.csv')",
            f"COPY (SELECT 1) TO '{tmp_path / 'out.csv'}'",
            f"ATTACH '{tmp_path / 'other.duckdb'}'",
            "LOAD httpfs",
        ):
            with pytest.raises(Exception, match="Permission|disabled"):
                con.execute(sql).fetchall()
        with pytest.raises(Exception, match="Cannot change configuration"):
            con.execute("SET enable_external_access = true").fetchall()
    assert not (tmp_path / "out.csv").exists()


def test_every_pinned_model_is_splinks_settings_with_the_engines_section():
    for path in PINNED:
        d = json.loads(path.read_text(encoding="utf-8"))
        assert d[P.META]["format"] == P.FORMAT, path
        model = P.parse(d, str(path))
        assert model.normalisers and model.comparisons, path
        conditions = [
            lv["sql_condition"] for c in d["comparisons"] for lv in c["comparison_levels"]
        ] + [b["blocking_rule"] for b in d["blocking_rules_to_generate_predictions"]]
        for word in ("read_", "SELECT", "COPY", "ATTACH", "INSTALL", "LOAD"):
            assert not any(word in c for c in conditions), (path, word)


def test_backends_share_one_locked_configuration(tmp_path):
    path = tmp_path / "x.duckdb"
    a = DuckDBBackend(path)
    b = DuckDBBackend(path)  # a second instance in the process must open with equal settings
    assert a.query("SELECT current_setting('enable_external_access') AS v") == [{"v": False}]
    assert b.query("SELECT current_setting('lock_configuration') AS v") == [{"v": True}]
