"""Term-frequency adjustments from a fixed table, pinned by SHA-256, registered with Splink.

Splink weighs agreement on a rare value more than on a common one, with frequencies counted on
the table it predicts on. The adapter registers the table written at training as Splink's
frequency lookup instead, so Splink never counts them at run time and a pair's score depends
only on the two records and the file.
"""

import csv
import json
import random
import sys
from pathlib import Path

import pytest
from test_probabilistic import (
    RECORDS,
    definition,
    load,
    model_dict,
    rec,
    scores,
    stamp,
    train,
    write_model,
)
from test_probabilistic import pytestmark as needs_splink

from concilium import ConfigError, Engine, EntityType
from concilium import matching as P

pytestmark = needs_splink

ROOT = Path(__file__).resolve().parents[1]

# city's exact level is adjusted for the value's frequency; u of that level is 0.05
COUNTS = {"easton": 8, "bridgeford": 1, "brookside": 1, "cliffton": 1, "coldwater": 1}


def tf_model() -> dict:
    d = model_dict()
    city = d["comparisons"][2]["comparison_levels"][1]
    city["tf_adjustment_column"] = "city"
    city["tf_adjustment_weight"] = 1.0
    return stamp(d)


def write_table(tmp_path, counts=None, name="tf.json", et=None):
    et = et or EntityType.from_dict(definition())
    path = tmp_path / name
    digest = P.write_term_frequencies(et, {"city": counts or COUNTS}, path)
    return path, digest


def tf_definition(tmp_path, **extra) -> dict:
    mpath, mdigest = write_model(tmp_path, tf_model())
    tpath, tdigest = write_table(tmp_path)
    return definition(
        mpath,
        mdigest,
        term_frequencies=tpath.name,
        term_frequencies_sha256=tdigest,
        **extra,
    )


def tf_type(tmp_path, **extra) -> EntityType:
    return EntityType.from_dict(tf_definition(tmp_path, **extra), base_dir=tmp_path)


def expected(name_bf: float, postcode_bf: float, city_bf: float) -> float:
    odds = 0.01 / 0.99 * name_bf * postcode_bf * city_bf
    return odds / (1 + odds)


CITY_RECORDS = [
    rec("e1", "Elm Lighting", "EL5 5EE", "Easton"),  # Easton: 8 of 12 values
    rec("e2", "Elm Lighting", "EL5 5EE", "Easton"),
]


def test_an_agreement_on_a_common_value_counts_less_than_on_a_rare_one(tmp_path):
    records = [
        rec("e1", "Elm Lighting", "EL5 5EE", "Easton"),  # Easton: 8 of 12 values
        rec("e2", "Elm Lighting", "EL5 5EE", "Easton"),
        rec("b1", "Birch Tools", "BI2 2BB", "Bridgeford"),  # Bridgeford: 1 of 12
        rec("b2", "Birch Tools", "BI2 2BB", "Bridgeford"),
    ]
    got = scores(load(tf_type(tmp_path), records))
    city = 0.9 / 0.05
    name, postcode = 0.8 / 0.001, 0.9 / 0.01
    # Splink's adjustment: times (u of the exact level / the value's frequency) ** weight
    assert got[("e1", "e2")] == pytest.approx(
        expected(name, postcode, city * 0.05 / (8 / 12)), abs=1e-12
    )
    assert got[("b1", "b2")] == pytest.approx(
        expected(name, postcode, city * 0.05 / (1 / 12)), abs=1e-12
    )
    assert got[("b1", "b2")] > got[("e1", "e2")]


def test_a_value_not_in_the_table_is_not_adjusted(tmp_path):
    records = [
        rec("w1", "Willow Glass", "WI1 1WW", "Westmoor"),
        rec("w2", "Willow Glass", "WI1 1WW", "Westmoor"),
    ]
    got = scores(load(tf_type(tmp_path), records))
    assert got[("w1", "w2")] == pytest.approx(expected(800, 90, 18), abs=1e-12)


def test_frequencies_are_never_counted_at_run_time(tmp_path):
    et = tf_type(tmp_path)
    few = scores(load(et, RECORDS))
    many = RECORDS + [rec(f"x{i}", f"Other {i}", f"XX{i} 9ZZ", "Bridgeford") for i in range(30)]
    more = scores(load(et, many))
    assert {k: more[k] for k in few} == few  # thirty more Bridgefords change no score


@pytest.mark.parametrize("seed", [1, 2, 3, 4])
def test_incremental_equals_batch_with_term_frequencies(tmp_path, seed):
    et = tf_type(tmp_path)
    records = RECORDS + [
        rec("e1", "Elm Lighting", "EL5 5EE", "Easton"),
        rec("e2", "Elm Lightning", "EL5 5EE", "Easton", source="web"),
    ]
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


# ------------------------------------------------------------------------------ refusals


def unpinned(tmp_path, **extra) -> dict:
    d = tf_definition(tmp_path, **extra)
    for k in ("term_frequencies", "term_frequencies_sha256"):
        d["probabilistic"].pop(k)
    return d


def test_without_a_table_a_model_with_adjustments_scores_without_them(tmp_path, caplog):
    import logging

    caplog.set_level(logging.INFO, logger="concilium")
    et = EntityType.from_dict(unpinned(tmp_path), base_dir=tmp_path)
    assert et.probabilistic.model.tf_columns == ()
    assert et.probabilistic.term_frequencies is None
    assert "no term-frequency table for ['city']" in caplog.text
    e = load(et, CITY_RECORDS)
    # exactly the plain Bayes factors: city's exact level counts 0.9 / 0.05, whatever the town
    assert scores(e)[("e1", "e2")] == pytest.approx(expected(800, 90, 18), abs=1e-12)


def test_term_frequencies_true_needs_a_table(tmp_path):
    d = unpinned(tmp_path)
    d["probabilistic"]["term_frequencies"] = True
    with pytest.raises(ConfigError, match="neither pinned .* nor recorded in the model file"):
        EntityType.from_dict(d, base_dir=tmp_path)


def test_term_frequencies_false_turns_a_pinned_table_off(tmp_path):
    on = tf_type(tmp_path)
    d = tf_definition(tmp_path)
    d["probabilistic"]["term_frequencies"] = False
    off = EntityType.from_dict(d, base_dir=tmp_path)
    assert on.probabilistic.model.tf_columns == ("city",) and on.probabilistic.term_frequencies
    assert off.probabilistic.model.tf_columns == () and off.probabilistic.term_frequencies is None
    a, b = scores(load(on, CITY_RECORDS)), scores(load(off, CITY_RECORDS))
    assert a[("e1", "e2")] < b[("e1", "e2")]  # Easton is common: on, it counts for less


def test_a_bad_term_frequencies_setting_is_refused(tmp_path):
    d = tf_definition(tmp_path)
    d["probabilistic"]["term_frequencies"] = 3
    with pytest.raises(ConfigError, match="a file name, true or false"):
        EntityType.from_dict(d, base_dir=tmp_path)


def recorded_model(tmp_path, table=True, sha=None) -> dict:
    """A model whose file records its frequency table (as splink-train writes it)."""
    tpath, tdigest = write_table(tmp_path, name="model-tf.json")
    d = tf_model()
    d[P.META]["term_frequencies"] = {"file": tpath.name, "sha256": sha or tdigest}
    if not table:
        tpath.unlink()
    mpath, mdigest = write_model(tmp_path, d)
    return definition(mpath, mdigest)


def test_the_table_the_model_file_records_is_used_by_default(tmp_path):
    et = EntityType.from_dict(recorded_model(tmp_path), base_dir=tmp_path)
    assert et.probabilistic.model.tf_columns == ("city",)
    assert et.probabilistic.term_frequencies.path.endswith("model-tf.json")
    assert scores(load(et, CITY_RECORDS)) == scores(load(tf_type(tmp_path), CITY_RECORDS))


def test_a_recorded_table_that_changed_is_refused(tmp_path):
    with pytest.raises(ConfigError, match="model's term-frequency table.*SHA-256"):
        EntityType.from_dict(recorded_model(tmp_path, sha="cd" * 32), base_dir=tmp_path)


def test_a_missing_recorded_table_turns_the_adjustments_off(tmp_path, caplog):
    et = EntityType.from_dict(recorded_model(tmp_path, table=False), base_dir=tmp_path)
    assert et.probabilistic.model.tf_columns == ()
    assert "is missing: scoring without term-frequency adjustments" in caplog.text
    d = recorded_model(tmp_path, table=False)
    d["probabilistic"]["term_frequencies"] = True
    with pytest.raises(ConfigError, match="no file"):
        EntityType.from_dict(d, base_dir=tmp_path)


def test_an_unpinned_or_changed_table_is_refused(tmp_path):
    d = tf_definition(tmp_path)
    d["probabilistic"]["term_frequencies_sha256"] = ""
    with pytest.raises(ConfigError, match="must pin it"):
        EntityType.from_dict(d, base_dir=tmp_path)
    d = tf_definition(tmp_path)
    path = tmp_path / d["probabilistic"]["term_frequencies"]
    path.write_text(
        path.read_text(encoding="utf-8").replace('"easton": 8', '"easton": 9'), encoding="utf-8"
    )
    with pytest.raises(ConfigError, match="SHA-256"):
        EntityType.from_dict(d, base_dir=tmp_path)


def test_a_table_without_the_field_is_refused(tmp_path):
    d = tf_definition(tmp_path)
    path = tmp_path / "other.json"
    digest = P.write_term_frequencies(EntityType.from_dict(definition()), {"name": {"x": 1}}, path)
    d["probabilistic"].update(term_frequencies=path.name, term_frequencies_sha256=digest)
    with pytest.raises(ConfigError, match=r"no frequencies for \['city'\]"):
        EntityType.from_dict(d, base_dir=tmp_path)


def test_a_table_counted_under_another_normaliser_is_refused(tmp_path):
    d = tf_definition(tmp_path)
    other = definition()
    other["normalise"] = {"fields": {"name": ["casefold"]}, "replace": {}}
    other["attributes"]["city"] = {"survivorship": ["most_recent"]}
    other["normalise"]["fields"] = {"city": ["casefold"]}
    path = tmp_path / "other.json"
    digest = P.write_term_frequencies(EntityType.from_dict(other), {"city": COUNTS}, path)
    d["probabilistic"].update(term_frequencies=path.name, term_frequencies_sha256=digest)
    with pytest.raises(ConfigError, match="field 'city' was normalised .* term-frequency table"):
        EntityType.from_dict(d, base_dir=tmp_path)


def test_a_table_for_a_model_without_adjustments_is_refused(tmp_path):
    mpath, mdigest = write_model(tmp_path)
    tpath, tdigest = write_table(tmp_path)
    d = definition(mpath, mdigest, term_frequencies=tpath.name, term_frequencies_sha256=tdigest)
    with pytest.raises(ConfigError, match="makes no term-frequency adjustments"):
        EntityType.from_dict(d, base_dir=tmp_path)


def test_a_malformed_table_is_refused(tmp_path):
    d = tf_definition(tmp_path)
    path = tmp_path / d["probabilistic"]["term_frequencies"]
    t = json.loads(path.read_text(encoding="utf-8"))
    t["fields"]["city"]["total"] = 99
    path.write_text(json.dumps(t), encoding="utf-8")
    d["probabilistic"]["term_frequencies_sha256"] = P.sha256(path)
    with pytest.raises(ConfigError, match="sum to total"):
        EntityType.from_dict(d, base_dir=tmp_path)


# ------------------------------------------------------------------- equal to Splink's own


def generated(tmp_path) -> Path:
    sys.path.insert(0, str(ROOT / "bench"))
    from generate import generate

    path = tmp_path / "train.csv"
    rows = generate(150, seed=11).records
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return path


def splink_scores(e: Engine, model_path: Path) -> dict:
    import logging

    from splink import DuckDBAPI, Linker

    et, model = e.et, e.et.probabilistic.model
    cols = ", ".join(f"{et.model_column(c)} AS {c}" for c in model.columns)
    e.db.con.execute(f"CREATE TABLE sp AS SELECT record_id, {cols} FROM {e.t.records}").fetchall()
    settings = json.loads(model_path.read_text(encoding="utf-8"))
    settings.pop(P.META)  # Splink counts the frequencies in the data itself here
    linker = Linker(DuckDBAPI(e.db.con).register("sp"), settings, log_level=logging.WARNING)
    rows = (
        linker.inference.predict()
        .as_duckdbpyrelation()
        .select("record_id_l, record_id_r, match_probability")
        .fetchall()
    )
    return {(min(a, b), max(a, b)): p for a, b, p in rows}


def test_training_keeps_the_adjustments_and_the_engine_equals_splink(tmp_path):
    data = generated(tmp_path)
    d = definition()
    d["probabilistic"] = {
        "name": "org-model",
        "training": {
            "blocking": [["postcode"], ["name"]],
            "deterministic": [["name", "postcode"]],
            "recall": 0.7,
            "em_blocking": [["postcode"], ["name"]],
            "max_pairs": 2e4,
            "term_frequencies": True,
            "comparisons": [
                {"kind": "JaroWinklerAtThresholds", "column": "name", "args": [[0.92, 0.8]]},
                {"kind": "ExactMatch", "column": "postcode"},
                {"kind": "ExactMatch", "column": "city", "term_frequency_adjustments": True},
                {"kind": "ExactMatch", "column": "phone"},
            ],
        },
    }
    done = train(d, data, tmp_path / "m.json")
    (tmp_path / "again").mkdir()
    again = train(d, data, tmp_path / "again" / "m.json")
    assert done["sha256"] == again["sha256"]
    tf = done["term_frequencies"]
    assert tf["fields"] == ["city"] and Path(tf["path"]).name == "m-tf.json"
    assert tf["sha256"] == again["term_frequencies"]["sha256"]
    meta = json.loads((tmp_path / "m.json").read_text(encoding="utf-8"))[P.META]
    assert meta["term_frequencies"] == {"file": "m-tf.json", "sha256": tf["sha256"]}
    # on by default: the model file names its table, inside its own pinned hash
    d["probabilistic"].update(model="m.json", model_sha256=done["sha256"])
    et = EntityType.from_dict(d, base_dir=tmp_path)
    assert et.probabilistic.model.tf_columns == ("city",)
    assert et.probabilistic.term_frequencies.sha256 == tf["sha256"]
    assert et.probabilistic.merge_at == 0.99  # not trained with hard negatives
    e = Engine(et)
    e.load_batch(data)
    ours, theirs = scores(e), splink_scores(e, tmp_path / "m.json")
    assert set(ours) == set(theirs)
    assert max(abs(ours[k] - theirs[k]) for k in ours) < 1e-12


def test_on_fake_1000_the_engine_equals_splinks_adjusted_prediction():
    """Splink's own term-frequency-adjusted prediction on its fake_1000 sample (skipped unless
    the dataset is in the local cache: python -I bench/datasets.py fetch fake_1000)."""
    sys.path.insert(0, str(ROOT / "bench"))
    import datasets
    import public

    try:
        datasets.verify(datasets.DATASETS["fake_1000"])
    except Exception:
        pytest.skip("fake_1000 is not in the local cache")
    prep = public.prepare("fake_1000", None)
    et = public.entity_type("fake_1000-splink-tf", prep)  # trained into the cache, then pinned
    assert set(et.probabilistic.model.tf_columns) == {"first_name", "city", "email"}
    e = Engine(et)
    e.load_batch(prep.path)
    ours = scores(e)
    theirs = splink_scores(e, Path(et.probabilistic.model.path))
    assert set(ours) == set(theirs)
    assert max(abs(ours[k] - theirs[k]) for k in ours) < 1e-9
