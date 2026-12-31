"""Survivorship by agreement (most_sources), source trust, and source rankings from the data."""

import csv
import json
import random

import pytest
import sqlglot

from concilium import ConfigError, DuckDBBackend, Engine, EntityType
from concilium import trust as T
from concilium.backend import transpile
from concilium.cli import main
from concilium.ontology import validate


def definition(survivorship, sources=None) -> dict:
    d = {
        "entity": {"name": "book"},
        "fields": {"record_id": "record_id", "source": "source", "observed_at": "seen"},
        "key": {"fields": ["isbn"]},
        "match_rules": [{"name": "same-isbn", "kind": "normalised", "fields": ["isbn"]}],
        "normalise": {"fields": {"isbn": ["isbn"], "authors": ["name_list"]}},
        "attributes": {"authors": {"survivorship": survivorship}},
        "views": [{"name": "current"}],
    }
    if sources:
        d["sources"] = sources
    return d


def et(survivorship, sources=None, base_dir=None) -> EntityType:
    return EntityType.from_dict(definition(survivorship, sources), base_dir=base_dir)


def listing(rid, store, isbn, authors):
    return {"record_id": rid, "source": store, "isbn": isbn, "authors": authors, "seen": None}


BOOK = [
    listing("l1", "s1", "0-201-89683-4", "Knuth, Donald E."),
    listing("l2", "s2", "9780201896831", "Donald Knuth"),
    listing("l3", "s2", "9780201896831", "D. E. Knuth (Author)"),  # s2 again: one vote
    listing("l4", "s3", "0201896834", "Donald Ervin Knuth"),
    listing("l5", "s4", "0201896834", "Graham, Ronald"),
]


def current(e, rid="l1"):
    (row,) = e.view("current", e.entity_of(rid))
    return row


def load(entity_type, records):
    e = Engine(entity_type)
    e.add_records(records)
    return e


def test_most_sources_takes_the_value_most_sources_give():
    row = current(load(et(["most_sources"]), BOOK))
    assert row["status"] == "settled" and row["rule"] == "most_sources"
    assert row["value"] in {"Knuth, Donald E.", "Donald Knuth", "Donald Ervin Knuth"}


def test_one_source_repeating_itself_is_one_vote():
    records = [
        listing("l1", "s1", "1", "Ann Brown"),
        listing("l2", "s2", "1", "Bea Black"),
        listing("l3", "s2", "1", "Bea Black"),
        listing("l4", "s2", "1", "Bea Black"),
    ]
    row = current(load(et(["most_sources"]), records))
    assert row["status"] == "conflict"  # one source against one source: a tie


def test_a_tie_stays_a_conflict_for_a_person():
    records = [listing("l1", "s1", "1", "Ann Brown"), listing("l2", "s2", "1", "Bea Black")]
    e = load(et(["most_sources"]), records)
    assert current(e)["status"] == "conflict"
    (c,) = e.open_conflicts()
    assert {x["value"] for x in e.claims(c["conflict_id"])} == {"Ann Brown", "Bea Black"}


def test_trust_weights_change_the_vote():
    records = [
        listing("l1", "reg", "1", "Ann Brown"),
        listing("l2", "s2", "1", "Bea Black"),
        listing("l3", "s3", "1", "Bea Black"),
    ]
    assert current(load(et(["most_sources"]), records))["value"] == "Bea Black"
    heavy = et(["most_sources"], {"trust": {"reg": 3, "s2": 1, "s3": 1}})
    assert current(load(heavy, records))["value"] == "Ann Brown"
    even = et(["most_sources"], {"trust": {"reg": 2, "s2": 1, "s3": 1}})
    assert current(load(even, records))["status"] == "conflict"


def test_decimal_weights_tie_exactly():
    # 0.1 + 0.2 is not 0.3 in binary floating point; in the engine it is, so this is a tie
    records = [
        listing("l1", "a", "1", "Ann Brown"),
        listing("l2", "b", "1", "Bea Black"),
        listing("l3", "c", "1", "Bea Black"),
    ]
    e = load(et(["most_sources"], {"trust": {"a": 0.3, "b": 0.1, "c": 0.2}}), records)
    assert current(e)["status"] == "conflict"


@pytest.mark.parametrize("bad", [{"x": "much"}, {"x": -1}, "everyone", ["a"]])
def test_rejects_bad_trust(bad):
    with pytest.raises(ConfigError):
        et(["most_sources"], {"trust": bad})


# ---------------------------------------------------------------------------------- rankings

AGREE = [  # s1, s2 and s3 agree on every book; s4 never does
    listing(f"b{b}-{s}", s, str(b), "Ann Brown" if s != "s4" else f"Noone {b}")
    for b in range(4)
    for s in ("s1", "s2", "s3", "s4")
]


def ranking_file(tmp_path, records, name="ranking.json"):
    e = load(et(["most_sources"]), records)
    r = T.estimate(e)
    path = tmp_path / name
    return r, path, T.write(r, path)


def test_estimated_trust_ranks_agreeing_sources_first(tmp_path):
    r, _, _ = ranking_file(tmp_path, AGREE)
    by = {x["source"]: x for x in r["sources"]}
    assert by["s1"]["rank"] == by["s2"]["rank"] == by["s3"]["rank"] == 1
    assert by["s4"]["rank"] == 2
    assert by["s1"]["checked"] == 4 and by["s1"]["agreements"] == 4
    assert by["s4"]["agreements"] == 0
    assert by["s1"]["trust"] == pytest.approx(5 / 6, abs=1e-6)
    assert by["s4"]["trust"] == pytest.approx(1 / 6, abs=1e-6)


def test_ranked_sources_uses_the_pinned_ranking(tmp_path):
    _, path, digest = ranking_file(tmp_path, AGREE)
    records = [listing("x1", "s4", "9", "Zed Zulu"), listing("x2", "s1", "9", "Ann Brown")]
    e = load(
        et(["ranked_sources"], {"ranking": path.name, "ranking_sha256": digest}, tmp_path), records
    )
    assert current(e, "x1")["value"] == "Ann Brown"
    # two sources of the same rank still tie
    tied = [listing("x1", "s2", "9", "Zed Zulu"), listing("x2", "s1", "9", "Ann Brown")]
    e = load(
        et(["ranked_sources"], {"ranking": path.name, "ranking_sha256": digest}, tmp_path), tied
    )
    assert current(e, "x1")["status"] == "conflict"


def test_trust_from_the_ranking_weights_the_vote(tmp_path):
    _, path, digest = ranking_file(tmp_path, AGREE)
    src = {"trust": "ranking", "ranking": path.name, "ranking_sha256": digest}
    records = [
        listing("x1", "s1", "9", "Ann Brown"),
        listing("x2", "s4", "9", "Zed Zulu"),
        listing("x3", "new", "9", "Zed Zulu"),  # not in the ranking: the prior, 0.5
    ]
    # 5/6 against 1/6 + 1/2: Ann Brown wins although fewer sources give it
    assert current(load(et(["most_sources"], src, tmp_path), records), "x1")["value"] == "Ann Brown"


def test_the_ranking_must_be_the_pinned_file(tmp_path):
    _, path, digest = ranking_file(tmp_path, AGREE)
    for src in (
        {"ranking": path.name},
        {"ranking": path.name, "ranking_sha256": "0" * 64},
        {"ranking": "missing.json", "ranking_sha256": digest},
        {"trust": "ranking"},
    ):
        with pytest.raises(ConfigError):
            et(["ranked_sources"], src, tmp_path)
    with pytest.raises(ConfigError, match="needs sources.ranking"):
        et(["ranked_sources"])
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"format": "other"}), encoding="utf-8")
    with pytest.raises(ConfigError, match="not a"):
        et(["ranked_sources"], {"ranking": "bad.json", "ranking_sha256": T.sha256(bad)}, tmp_path)


def test_rank_sources_command(tmp_path, capsys):
    import tomllib

    path = tmp_path / "listings.csv"
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(AGREE[0]))
        w.writeheader()
        w.writerows(AGREE)
    d = definition(["most_sources", "ranked_sources"], {"ranking": "r.json", "ranking_sha256": ""})
    toml = tmp_path / "book.toml"
    toml.write_text(_toml(d), encoding="utf-8")
    assert main(["rank-sources", str(toml), str(path), "--out", str(tmp_path / "r.json")]) == 0
    printed = tomllib.loads(capsys.readouterr().out)
    assert printed["ranking_sha256"] == T.sha256(tmp_path / "r.json")
    d["sources"]["ranking_sha256"] = printed["ranking_sha256"]
    toml.write_text(_toml(d), encoding="utf-8")
    assert EntityType.from_toml(toml).source_ranking[0][:2] == ("s1", 1)


def _toml(d) -> str:
    out = []

    def val(v):
        return json.dumps(v)

    def table(prefix, t):
        scalars = {
            k: v
            for k, v in t.items()
            if not isinstance(v, dict | list)
            or (isinstance(v, list) and not any(isinstance(x, dict) for x in v))
        }
        out.append(f"[{prefix}]")
        out.extend(f"{k} = {val(v)}" for k, v in scalars.items())
        for k, v in t.items():
            if isinstance(v, dict):
                table(f"{prefix}.{k}", v)

    for k, v in d.items():
        if isinstance(v, dict):
            table(k, v)
        else:
            for item in v:
                out.append(f"[[{k}]]")
                out.extend(f"{a} = {val(b)}" for a, b in item.items())
    return "\n".join(out) + "\n"


# ------------------------------------------------------------------ modes, SQL, ontology


@pytest.mark.parametrize("seed", [None, "reverse", 1, 2])
def test_incremental_equals_batch_with_votes(tmp_path, seed):
    _, path, digest = ranking_file(tmp_path, AGREE)
    src = {"trust": "ranking", "ranking": path.name, "ranking_sha256": digest}
    entity_type = et(["most_sources", "ranked_sources"], src, tmp_path)
    records = AGREE + BOOK
    data = tmp_path / "all.csv"
    with open(data, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(records[0]))
        w.writeheader()
        w.writerows(records)
    batch = Engine(entity_type)
    batch.load_batch(data)
    order = list(records)
    if seed == "reverse":
        order.reverse()
    elif seed is not None:
        random.Random(seed).shuffle(order)
    inc = Engine(entity_type)
    for r in order:
        inc.add_record(r)
    assert inc.snapshot(canonical=True) == batch.snapshot(canonical=True)


def test_vote_sql_transpiles_to_spark_and_the_export_conforms(tmp_path):
    _, path, digest = ranking_file(tmp_path, AGREE)
    src = {"trust": "ranking", "ranking": path.name, "ranking_sha256": digest}
    log: list[str] = []
    e = Engine(et(["most_sources", "ranked_sources"], src, tmp_path), DuckDBBackend(log=log))
    e.add_records(AGREE + BOOK)
    assert any("DECIMAL" in s for s in log)
    for statement in log:
        sqlglot.parse_one(transpile(statement, "spark"), read="spark")
    conforms, report = validate(e.to_rdf())
    assert conforms, report
