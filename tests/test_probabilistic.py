"""The probabilistic tier with a Splink model: pinned by hash, scored by Splink through the
adapter (concilium.splink_adapter), the thresholds and everything after them the engine's."""

import csv
import json
import random
import re
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path

import pytest
import sqlglot

from concilium import ConfigError, DuckDBBackend, Engine, EntityType, Person
from concilium import matching as P
from concilium.backend import transpile
from concilium.ontology import MDM, query_text, validate

# the helpers here are also used without Splink; the tests here all need it
pytestmark = pytest.mark.skipif(find_spec("splink") is None, reason="needs concilium[splink]")

ROOT = Path(__file__).resolve().parents[1]


def level(cond, label, m=None, u=None, null=False):
    lv = {"sql_condition": cond, "label_for_charts": label}
    if null:
        lv["is_null_level"] = True
    else:
        lv["m_probability"], lv["u_probability"] = m, u
    return lv


def model_dict() -> dict:
    """A small hand-written model in Splink's settings format: name, postcode and city.
    ``write_model`` adds the engine's section, as ``concilium splink-train`` does."""
    return {
        "link_type": "dedupe_only",
        "sql_dialect": "duckdb",
        "unique_id_column_name": "record_id",
        "probability_two_random_records_match": 0.01,
        "blocking_rules_to_generate_predictions": [
            {"blocking_rule": 'l."postcode" = r."postcode"', "sql_dialect": "duckdb"},
            {"blocking_rule": 'l."city" = r."city"', "sql_dialect": "duckdb"},
        ],
        "comparisons": [
            {
                "output_column_name": "name",
                "comparison_levels": [
                    level('"name_l" IS NULL OR "name_r" IS NULL', "name is NULL", null=True),
                    level('"name_l" = "name_r"', "exact match", 0.8, 0.001),
                    level(
                        'jaro_winkler_similarity("name_l", "name_r") >= 0.9',
                        "Jaro-Winkler >= 0.9",
                        0.15,
                        0.01,
                    ),
                    level("ELSE", "all other comparisons", 0.05, 0.989),
                ],
            },
            {
                "output_column_name": "postcode",
                "comparison_levels": [
                    level('"postcode_l" IS NULL OR "postcode_r" IS NULL', "null", null=True),
                    level('"postcode_l" = "postcode_r"', "exact match", 0.9, 0.01),
                    level("ELSE", "all other comparisons", 0.1, 0.99),
                ],
            },
            {
                "output_column_name": "city",
                "comparison_levels": [
                    level('"city_l" IS NULL OR "city_r" IS NULL', "null", null=True),
                    level('"city_l" = "city_r"', "exact match", 0.9, 0.05),
                    level("ELSE", "all other comparisons", 0.1, 0.95),
                ],
            },
        ],
    }


def stamp(d: dict, normalisers: dict | None = None, **meta) -> dict:
    """Record in a hand-written model how its fields were normalised, as splink-train does:
    by default the built-in text normal form of ``definition()``; ``normalisers`` gives a
    field other steps."""
    base = definition()
    if normalisers:
        base["normalise"] = {"fields": normalisers}
        for f in normalisers:  # so that the definition reads the field
            base["attributes"].setdefault(f, {"survivorship": ["most_recent"]})
    et = EntityType.from_dict(base)
    d[P.META] = {"format": P.FORMAT, "normalisers": P.identities(et, model_fields(d)), **meta}
    return d


def model_fields(d: dict) -> list[str]:
    """The fields a hand-written model reads: its comparisons' and its blocking rules'."""
    cols = [c["output_column_name"] for c in d["comparisons"]]
    for b in d["blocking_rules_to_generate_predictions"]:
        cols += re.findall(r'l\."(\w+)"', b["blocking_rule"])
    return list(dict.fromkeys(cols))


def write_model(tmp_path, d=None, name="model.json", *, raw=False):
    """Write a model file: Splink's settings with the engine's section (unless ``raw``)."""
    path = tmp_path / name
    d = d or model_dict()
    if not raw and P.META not in d:
        stamp(d)
    path.write_text(json.dumps(d), encoding="utf-8")
    return path, P.sha256(path)


def splink_version() -> str:
    import splink

    return splink.__version__


def train(*args, **kwargs):
    from concilium.splink_adapter import train

    return train(*args, **kwargs)


def scores(e: Engine, at_least: float = 0.0) -> dict:
    """Splink's probability for every pair its blocking compares, through the adapter."""
    m = e._matcher()
    m._sync(e)
    return {(a, b): p for a, b, p, _ in m.scorer.predict_all("mdm_records", at_least)}


def definition(model=None, digest=None, **extra) -> dict:
    d = {
        "entity": {"name": "organisation"},
        "fields": {"record_id": "record_id", "source": "source", "observed_at": "updated_at"},
        "key": {"fields": ["registry_id"]},
        "match_rules": [{"name": "same-key", "kind": "normalised", "fields": ["registry_id"]}],
        "attributes": {"name": {"survivorship": ["most_recent"]}},
        "views": [{"name": "current"}],
    }
    if model:
        d["probabilistic"] = {
            "name": "org-model",
            "model": model.name,
            "model_sha256": digest,
            "merge_at": 0.99,
            "ask_at": 0.5,
            **extra,
        }
    return d


def entity_type(tmp_path, **extra) -> EntityType:
    path, digest = write_model(tmp_path)
    return EntityType.from_dict(definition(path, digest, **extra), base_dir=tmp_path)


def rec(rid, name, postcode, city, key=None, source="crm"):
    return {
        "record_id": rid,
        "source": source,
        "registry_id": key,
        "name": name,
        "postcode": postcode,
        "city": city,
        "updated_at": None,
    }


# With the model above (prior odds 1/99): name, postcode and city all equal gives 0.9999;
# a close name with postcode and city equal 0.996; an equal name and postcode in another city
# 0.987; a close name and postcode in another city 0.589; a different name 0.453.
RECORDS = [
    rec("a1", "Alder Bakery", "EA1 1AA", "Easton"),
    rec("a2", "Alder Bakers", "EA1 1AA", "Easton"),  # 0.996 with a1: merged
    rec("b1", "Birch Tools", "BI2 2BB", "Bridgeford"),
    rec("b2", "Birch Tools", "BI2 2BB", "Brookside"),  # 0.987 with b1: asked
    rec("c1", "Cedar Books", "CE3 3CC", "Cliffton"),
    rec("c2", "Cedar Bookz", "CE3 3CC", "Coldwater"),  # 0.59 with c1: asked
    rec("d1", "Dogwood Coffee", "DO4 4DD", "Dunmore"),
    rec("d2", "Elm Lighting", "DO4 4DD", "Dunmore"),  # 0.45 with d1: nothing
]


def load(et, records=RECORDS, log=None):
    e = Engine(et, DuckDBBackend(log=log) if log is not None else None)
    e.add_records(records)
    return e


def together(e, a, b):
    return e.entity_of(a) == e.entity_of(b)


def test_the_model_scores_as_documented(tmp_path):
    e = load(entity_type(tmp_path))
    got = {k: round(p, 3) for k, p in scores(e).items()}
    assert got == {
        ("a1", "a2"): 0.996,
        ("b1", "b2"): 0.987,
        ("c1", "c2"): 0.589,
        ("d1", "d2"): 0.453,
    }


def test_above_merge_at_merges_between_asks_below_does_nothing(tmp_path):
    e = load(entity_type(tmp_path))
    assert together(e, "a1", "a2")
    assert not together(e, "b1", "b2") and not together(e, "c1", "c2")
    assert not together(e, "d1", "d2")
    asked = {(c["a"], c["b"]): c for c in e.open_candidates()}
    assert set(asked) == {("b1", "b2"), ("c1", "c2")}
    assert all(c["rule"] == "org-model" for c in asked.values())
    assert round(asked[("b1", "b2")]["probability"], 3) == 0.987


def test_a_merge_records_the_rule_the_model_hash_and_the_probability(tmp_path):
    e = load(entity_type(tmp_path))
    (pair,) = e.db.query(f"SELECT * FROM {e.t.pairs}")
    assert pair["rule"] == "org-model"
    assert pair["model_sha256"] == e.et.probabilistic.model.sha256
    assert (pair["matcher"], pair["matcher_version"]) == ("splink", splink_version())
    assert round(pair["probability"], 3) == 0.996 and pair["merge_at"] == 0.99


def test_the_question_shows_the_probability_and_the_comparison_levels(tmp_path):
    e = load(entity_type(tmp_path))
    items = [i for i in e.steward_queue() if i.get("rule") == "org-model"]
    item = next(i for i in items if {i["a"], i["b"]} == {"c1", "c2"})
    assert "0.59" in item["question"] and "merges at 0.99" in item["question"]
    assert "name: Jaro-Winkler >= 0.9" in item["question"]
    assert "city: all other comparisons" in item["question"]
    levels = {x["comparison"]: x["level"] for x in item["evidence"] if "comparison" in x}
    assert levels == {
        "name": "Jaro-Winkler >= 0.9",
        "postcode": "exact match",
        "city": "all other comparisons",
    }
    assert item["evidence"][0]["model_sha256"] == e.et.probabilistic.model.sha256


def test_a_person_settles_a_model_candidate(tmp_path):
    e = load(entity_type(tmp_path))
    cand = next(c for c in e.open_candidates() if c["a"] == "b1")
    e.resolve(
        cand["candidate_id"],
        same=True,
        decided_by=Person("steward-1"),
        question="Are these the same organisation?",
    )
    assert together(e, "b1", "b2")
    conforms, report = validate(e.to_rdf())
    assert conforms, report


def test_a_deterministic_rule_keeps_its_pair(tmp_path):
    records = [*RECORDS[:2]]
    records[0] = {**records[0], "registry_id": "REG-1"}
    records[1] = {**records[1], "registry_id": "reg-1"}
    e = load(entity_type(tmp_path), records)
    (pair,) = e.db.query(f"SELECT * FROM {e.t.pairs}")
    assert pair["rule"] == "same-key" and pair["probability"] is None


def test_when_key_missing_limits_the_model_to_pairs_without_a_key(tmp_path):
    records = [{**r, "registry_id": f"K-{r['record_id']}"} for r in RECORDS]
    e = load(entity_type(tmp_path, when_key_missing=True), records)
    assert not together(e, "a1", "a2")
    assert not [c for c in e.open_candidates() if c["rule"] == "org-model"]
    e2 = load(entity_type(tmp_path), records)
    assert together(e2, "a1", "a2")


def test_the_export_carries_model_hash_and_probability_and_conforms(tmp_path):
    e = load(entity_type(tmp_path))
    g = e.to_rdf()
    conforms, report = validate(g)
    assert conforms, report
    (row,) = list(g.query(query_text("CQ14")))
    assert str(row.modelHash) == e.et.probabilistic.model.sha256
    assert (str(row.matcher), str(row.version)) == ("splink", splink_version())
    assert round(float(row.probability), 3) == 0.996
    cq15 = list(g.query(query_text("CQ15")))
    assert [round(float(r.probability), 3) for r in cq15] == [0.987, 0.589]
    assert all("name: " in str(r.explanation) for r in cq15)
    # the decision is a rule's, never a model's
    kinds = set(g.objects(None, MDM.deciderKind))
    assert MDM.byModel not in kinds


@pytest.mark.parametrize("seed", [1, 2, 3, 4])
def test_incremental_equals_batch_with_the_model(tmp_path, seed):
    et = entity_type(tmp_path)
    more = [
        rec("a3", "Alder Bakery", "EA1 1AA", "Easton", key="REG-9"),
        rec("e1", "Elm Lighting", "EL5 5EE", "Elmore"),
        rec("e2", "Elm Lightning", "EL5 5EE", "Elmore", source="web"),
        rec("e3", "Elm Lighting Co", "EL5 5EF", "Elmore"),
    ]
    records = RECORDS + more
    data = tmp_path / "all.csv"
    with open(data, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(records[0]))
        w.writeheader()
        w.writerows(records)
    batch = Engine(et)
    batch.load_batch(data)
    order = records[:]
    random.Random(seed).shuffle(order)
    inc = Engine(et)
    for r in order:
        inc.add_records([r])
    assert inc.snapshot(canonical=True) == batch.snapshot(canonical=True)


def test_the_evidence_sql_transpiles_to_spark(tmp_path):
    log: list[str] = []
    load(entity_type(tmp_path), log=log)
    statements = [s for s in log if "organisation__evidence" in s]
    assert statements
    for statement in statements:
        sqlglot.parse_one(transpile(statement, "spark"), read="spark")


def test_without_a_splink_model_the_engine_never_imports_splink(tmp_path):
    """Rules only, and a matcher whose pairs are passed in: Splink is never imported."""
    d = definition()
    d["probabilistic"] = {"name": "org-model", "matcher": "other", "matcher_version": "1"}
    (tmp_path / "e.json").write_text(json.dumps(d), encoding="utf-8")
    (tmp_path / "r.json").write_text(json.dumps(RECORDS), encoding="utf-8")
    pairs = [{"record_id_l": "a1", "record_id_r": "a2", "match_probability": 0.996}]
    (tmp_path / "p.json").write_text(json.dumps(pairs), encoding="utf-8")
    code = (
        "import sys, json; sys.modules['splink'] = None\n"
        "from concilium import Engine, EntityType\n"
        f"d = json.load(open({str(tmp_path / 'e.json')!r}))\n"
        f"e = Engine(EntityType.from_dict(d, base_dir={str(tmp_path)!r}))\n"
        f"recs = json.load(open({str(tmp_path / 'r.json')!r}))\n"
        f"e.add_records(recs, pairs=json.load(open({str(tmp_path / 'p.json')!r})))\n"
        "print(e.entity_of('a1') == e.entity_of('a2'))\n"
        "d.pop('probabilistic'); e = Engine(EntityType.from_dict(d)); e.add_records(recs)\n"
        "print(e.entity_of('a1') == e.entity_of('a2'))"
    )
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert out.stdout.split() == ["True", "False"], out.stderr


# ------------------------------------------------------------------------------ refusals


def test_an_unpinned_or_changed_model_is_refused(tmp_path):
    path, digest = write_model(tmp_path)
    with pytest.raises(ConfigError, match="must pin it"):
        EntityType.from_dict(definition(path, ""), base_dir=tmp_path)
    path.write_text(path.read_text(encoding="utf-8").replace("0.01,", "0.02,", 1), encoding="utf-8")
    with pytest.raises(ConfigError, match="SHA-256"):
        EntityType.from_dict(definition(path, digest), base_dir=tmp_path)


@pytest.mark.parametrize(
    "spoil, message",
    [
        (lambda d: d.pop(P.META), "not a model file"),
        (lambda d: d[P.META].update(format=1), "not a model file"),
        (lambda d: d.update(format="medmdm-model/2"), "old data format"),
        (lambda d: d.update(medmdm=d.pop(P.META)), "renamed from medmdm"),
        (lambda d: d[P.META].pop("normalisers"), "does not record how"),
        (lambda d: d.update(link_type="link_only"), "dedupe_only"),
        (lambda d: d.update(unique_id_column_name="id"), "record_id"),
        (lambda d: d.update(blocking_rules_to_generate_predictions=[]), "no blocking"),
        (lambda d: d.update(comparisons=[]), "no comparisons"),
        (lambda d: d["comparisons"][0].update(output_column_name='name" OR 1=1 --'), "simple name"),
        (
            lambda d: d["comparisons"][2]["comparison_levels"][1].update(tf_adjustment_column="x"),
            "not fields the model reads",
        ),
        (lambda d: d[P.META].update(hard_negatives="yes"), "true or false"),
        (lambda d: d[P.META].update(validation={"set": "x"}), "validation record is malformed"),
    ],
)
def test_a_malformed_model_is_refused(tmp_path, spoil, message):
    d = stamp(model_dict())
    spoil(d)
    path = tmp_path / "model.json"
    path.write_text(json.dumps(d), encoding="utf-8")
    digest = P.sha256(path)
    with pytest.raises(ConfigError, match=message):
        EntityType.from_dict(definition(path, digest), base_dir=tmp_path)


@pytest.mark.parametrize(
    "extra, message",
    [
        ({"merge_at": 0.4}, "ask_at <= merge_at"),
        ({"ask_at": 0}, "ask_at <= merge_at"),
        ({"merge_at": 1}, "merge_at < 1"),
        ({"name": "same-key"}, "reserved"),
        ({"name": "key-guard"}, "name of its own"),
    ],
)
def test_bad_thresholds_and_names_are_refused(tmp_path, extra, message):
    path, digest = write_model(tmp_path)
    d = definition(path, digest)
    d["probabilistic"].update(extra)
    with pytest.raises(ConfigError, match=message):
        EntityType.from_dict(d, base_dir=tmp_path)


# ------------------------------------------------------------------- training (with Splink)


def training_definition() -> dict:
    d = definition()
    d["probabilistic"] = {
        "name": "org-model",
        "merge_at": 0.99,
        "ask_at": 0.5,
        "training": {
            "blocking": [["postcode"], ["name"]],
            "deterministic": [["name", "postcode"]],
            "recall": 0.7,
            "em_blocking": [["postcode"], ["name"]],
            "max_pairs": 2e4,
            "comparisons": [
                {"kind": "JaroWinklerAtThresholds", "column": "name", "args": [[0.92, 0.8]]},
                {"kind": "ExactMatch", "column": "postcode"},
                {"kind": "ExactMatch", "column": "city"},
                {"kind": "ExactMatch", "column": "phone"},
            ],
        },
    }
    return d


def training_data(tmp_path) -> Path:
    sys.path.insert(0, str(ROOT / "bench"))
    from generate import generate

    path = tmp_path / "train.csv"
    rows = generate(150, seed=11).records
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return path


def test_training_is_reproducible_and_matches_splinks_own_prediction(tmp_path):
    import logging

    from splink import DuckDBAPI, Linker

    data = training_data(tmp_path)
    d = training_definition()
    one = train(d, data, tmp_path / "one.json")
    two = train(d, data, tmp_path / "two.json")
    assert one["sha256"] == two["sha256"]
    assert one["term_frequencies"] is None and one["hard_negatives"] is False
    written = json.loads((tmp_path / "one.json").read_text(encoding="utf-8"))
    assert set(written[P.META]["normalisers"]) == {"name", "postcode", "city", "phone"}

    d["probabilistic"].update(model="one.json", model_sha256=one["sha256"])
    et = EntityType.from_dict(d, base_dir=tmp_path)
    e = Engine(et)
    e.load_batch(data)
    model = et.probabilistic.model
    ours = scores(e)
    # Splink on its own, with the settings as written (and the engine's section left out)
    cols = ", ".join(f"{et.model_column(c)} AS {c}" for c in model.columns)
    e.db.con.execute(f"CREATE TABLE sp AS SELECT record_id, {cols} FROM {e.t.records}").fetchall()
    settings = json.loads((tmp_path / "one.json").read_text(encoding="utf-8"))
    settings.pop(P.META)
    linker = Linker(DuckDBAPI(e.db.con).register("sp"), settings, log_level=logging.WARNING)
    rows = (
        linker.inference.predict()
        .as_duckdbpyrelation()
        .select("record_id_l, record_id_r, match_probability")
        .fetchall()
    )
    theirs = {(min(a, b), max(a, b)): p for a, b, p in rows}
    assert set(ours) == set(theirs)
    assert max(abs(ours[k] - theirs[k]) for k in ours) < 1e-12
    stored = {
        (r["a"], r["b"]): r["probability"] for r in e.db.query(f"SELECT * FROM {e.t.evidence}")
    }
    assert stored == {k: p for k, p in theirs.items() if p >= 0.5}


def test_the_train_command_prints_what_to_pin(tmp_path, capsys):
    import tomllib

    from concilium.cli import main

    data = training_data(tmp_path)
    toml = tmp_path / "org.toml"
    toml.write_text(TRAINING_TOML, encoding="utf-8")
    d = tomllib.loads(TRAINING_TOML)
    assert d["probabilistic"]["training"] == training_definition()["probabilistic"]["training"]
    assert main(["splink-train", str(toml), str(data), "--out", str(tmp_path / "m.json")]) == 0
    out = capsys.readouterr().out
    assert f'model_sha256 = "{P.sha256(tmp_path / "m.json")}"' in out


TRAINING_TOML = """
[entity]
name = "organisation"
[fields]
record_id = "record_id"
source = "source"
observed_at = "updated_at"
[key]
fields = ["registry_id"]
[[match_rules]]
name = "same-key"
kind = "normalised"
fields = ["registry_id"]
[attributes.name]
survivorship = ["most_recent"]
[[views]]
name = "current"
[probabilistic]
name = "org-model"
merge_at = 0.99
ask_at = 0.5
[probabilistic.training]
blocking = [["postcode"], ["name"]]
deterministic = [["name", "postcode"]]
recall = 0.7
em_blocking = [["postcode"], ["name"]]
max_pairs = 2e4
comparisons = [
  { kind = "JaroWinklerAtThresholds", column = "name", args = [[0.92, 0.8]] },
  { kind = "ExactMatch", column = "postcode" },
  { kind = "ExactMatch", column = "city" },
  { kind = "ExactMatch", column = "phone" },
]
"""


def test_the_key_guard_holds_a_model_merge_on_a_shared_key(tmp_path):
    path, digest = write_model(tmp_path)
    d = definition(path, digest)
    d["key_guard"] = {"rules": ["same-key"], "fields": ["name", "city"], "min_compared": 2}
    et = EntityType.from_dict(d, base_dir=tmp_path)
    # same key, same postcode, but name and city strongly disagree: the key guard fires
    records = [
        rec("k1", "Alder Bakery", "EA1 1AA", "Easton", key="REG-1"),
        rec("k2", "Zenith Haulage", "EA1 1AA", "Westmoor", key="REG-1"),
    ]
    e = load(et, records)
    (scored,) = scores(e).values()
    assert not together(e, "k1", "k2")
    assert [c["rule"] for c in e.open_candidates()] == ["key-guard"]
    assert scored < 0.99  # the hand model has no key comparison; add one:
    d2 = model_dict()
    d2["comparisons"].append(
        {
            "output_column_name": "registry_id",
            "comparison_levels": [
                level('"registry_id_l" IS NULL OR "registry_id_r" IS NULL', "null", null=True),
                level('"registry_id_l" = "registry_id_r"', "exact match", 0.99, 1e-6),
                level("ELSE", "all other comparisons", 0.05, 0.9999),
            ],
        }
    )
    path2, digest2 = write_model(tmp_path, d2, "keyed.json")
    d["probabilistic"].update(model=path2.name, model_sha256=digest2)
    et2 = EntityType.from_dict(d, base_dir=tmp_path)
    e2 = load(et2, records)
    (s2,) = scores(e2).values()
    assert s2 >= 0.99  # the key alone would merge them
    assert not together(e2, "k1", "k2")
    assert [c["rule"] for c in e2.open_candidates()] == ["key-guard"]


BRIDGE = [
    rec("x1", "Alder Bakery", "EA1 1AA", "Easton", key="REG-1"),
    rec("x2", "Alder Bakery", "EA1 1AA", "Easton", key="REG-2"),
    rec("x3", "Alder Bakery", "EA1 1AA", "Easton"),  # no key: merges with both by the model
    rec("y1", "Birch Tools", "BI2 2BB", "Bridgeford", key="REG-3"),
    rec("y2", "Birch Tools", "BI2 2BB", "Bridgeford"),  # no key: one key only, merges
]


@pytest.mark.parametrize("seed", [0, 1, 2, 3, 4, 5])
def test_a_keyless_bridge_by_the_model_joins_neither_in_any_order(tmp_path, seed):
    path, digest = write_model(tmp_path)
    d = definition(path, digest)
    d["keyless"] = {"bridges": "ask"}
    et = EntityType.from_dict(d, base_dir=tmp_path)
    batch = load(et, BRIDGE)
    assert not together(batch, "x3", "x1") and not together(batch, "x3", "x2")
    assert together(batch, "y1", "y2")
    asked = sorted((c["a"], c["b"], c["rule"]) for c in batch.open_candidates())
    assert asked == [("x1", "x3", "keyless-bridge"), ("x2", "x3", "keyless-bridge")]
    order = BRIDGE[:]
    random.Random(seed).shuffle(order)
    inc = Engine(et)
    for r in order:
        inc.add_records([r])
    assert inc.snapshot(canonical=True) == batch.snapshot(canonical=True)
    conforms, report = validate(inc.to_rdf())
    assert conforms, report


def test_the_model_reads_its_own_normal_form_of_a_field(tmp_path):
    path, digest = write_model(tmp_path)
    d = definition(path, digest)
    d["normalisers"] = {"loose": ["casefold", "punctuation", "drop:legal-forms", "sort_words"]}
    records = [
        rec("n1", "Alder Bakery Ltd", "EA1 1AA", "Brookside"),
        rec("n2", "Bakery Alder", "EA1 1AA", "Westmoor"),
    ]
    plain = load(EntityType.from_dict(d, base_dir=tmp_path), records)
    assert not together(plain, "n1", "n2")
    d["probabilistic"]["normalise"] = {"name": "loose"}
    with pytest.raises(ConfigError, match="field 'name' was normalised with"):
        EntityType.from_dict(d, base_dir=tmp_path)  # the model was trained on another form
    steps = ["casefold", "punctuation", "drop:legal-forms", "sort_words"]
    path2, digest2 = write_model(tmp_path, stamp(model_dict(), {"name": steps}), "loose.json")
    d["probabilistic"].update(model=path2.name, model_sha256=digest2)
    loose = EntityType.from_dict(d, base_dir=tmp_path)
    assert loose.model_column("name") == "norm__name__loose"
    e = load(loose, records)
    # an exact name, the postcode, another city: 0.987, between the thresholds
    (c,) = e.open_candidates()
    assert c["rule"] == "org-model" and round(c["probability"], 3) == 0.987
    d["probabilistic"]["normalise"] = {"name": "nope"}
    with pytest.raises(ConfigError, match="unknown normaliser"):
        EntityType.from_dict(d, base_dir=tmp_path)
    d["probabilistic"]["normalise"] = {"phone": "loose"}
    with pytest.raises(ConfigError, match="does not read"):
        EntityType.from_dict(d, base_dir=tmp_path)


def test_splinks_pairs_passed_in_give_what_the_adapter_gives(tmp_path):
    """The two ways in are one: Splink run by the adapter, or Splink's pairs passed in."""
    run = load(entity_type(tmp_path))
    pairs = [
        {"record_id_l": a, "record_id_r": b, "match_probability": p}
        for (a, b), p in scores(run).items()
    ]
    d = definition()
    d["probabilistic"] = {
        "name": "org-model",
        "matcher": "splink-elsewhere",
        "matcher_version": "5",
    }
    given = Engine(EntityType.from_dict(d))
    given.add_records(RECORDS, pairs=pairs)

    def parts(e):
        return sorted(
            sorted(e.records_of(x)) for x in {e.entity_of(r["record_id"]) for r in RECORDS}
        )

    assert parts(given) == parts(run)
    cands = [(c["a"], c["b"], c["rule"], c["probability"]) for c in run.open_candidates()]
    assert [(c["a"], c["b"], c["rule"], c["probability"]) for c in given.open_candidates()] == cands
