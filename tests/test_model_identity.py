"""A model's identity, its default thresholds, and the key guard on its merges.

- The model file records how every field it reads was normalised at training; the engine refuses
  to run it with other normalisers, naming the field.
- ``ask_at`` defaults to 0.5; ``merge_at`` to 0.99 for every model, or to a lower threshold the
  model file records a labelled validation at (a held-out labelled set's name and hash, the
  precision and recall there). An explicit ``merge_at`` below that is allowed with a warning;
  each merge's lineage records the threshold it was made at.
- The key guard holds the model's merges by default, as it holds the rules'.
"""

import json
import shutil

import pytest
from test_probabilistic import (
    RECORDS,
    definition,
    level,
    load,
    model_dict,
    model_fields,
    rec,
    scores,
    stamp,
    together,
    train,
    write_model,
)
from test_probabilistic import pytestmark as needs_splink

from concilium import ConfigError, EntityType
from concilium import matching as P
from concilium.normalise import vocab_dir

# ---------------------------------------------------------------------- normaliser identity


def test_the_model_file_records_each_fields_normaliser(tmp_path):
    path, digest = write_model(tmp_path)
    meta = json.loads(path.read_text(encoding="utf-8"))[P.META]
    assert set(meta["normalisers"]) == {"name", "postcode", "city"}
    assert meta["normalisers"]["name"]["steps"] == ["builtin:text"]
    et = EntityType.from_dict(definition(path, digest), base_dir=tmp_path)
    assert dict((f, s) for f, s, _ in et.probabilistic.model.normalisers) == {
        f: P.field_identity(et, f)["sha256"] for f in ("name", "postcode", "city")
    }


def test_a_field_normalised_differently_from_training_is_refused_by_name(tmp_path):
    path, digest = write_model(tmp_path)
    d = definition(path, digest)
    d["normalise"] = {"fields": {"postcode": ["casefold", "postcode"]}}
    with pytest.raises(
        ConfigError, match=r"field 'postcode' was normalised with \['builtin:text'\]"
    ):
        EntityType.from_dict(d, base_dir=tmp_path)


def test_changed_word_replacements_change_the_built_in_normal_form(tmp_path):
    path, digest = write_model(tmp_path)
    d = definition(path, digest)
    d["normalise"] = {"replace": {"limited": "ltd"}}
    with pytest.raises(ConfigError, match="field 'city' was normalised"):  # the first, by name
        EntityType.from_dict(d, base_dir=tmp_path)


def test_a_changed_vocabulary_file_changes_the_identity(tmp_path):
    vocab = tmp_path / "forms.ttl"
    shutil.copy(vocab_dir() / "legal-forms.ttl", vocab)
    steps = ["casefold", "punctuation", "vocab:forms"]
    base = definition()
    base["normalise"] = {"vocab": ["forms.ttl"], "fields": {"name": steps}}
    m = model_dict()
    m[P.META] = {
        "format": P.FORMAT,
        "normalisers": P.identities(EntityType.from_dict(base, base_dir=tmp_path), model_fields(m)),
    }
    path, digest = write_model(tmp_path, m)
    d = definition(path, digest)
    d["normalise"] = base["normalise"]
    EntityType.from_dict(d, base_dir=tmp_path)  # as trained: loads
    vocab.write_text(
        vocab.read_text(encoding="utf-8").replace('"ltd"', '"ltd", "ltd co"'), encoding="utf-8"
    )
    with pytest.raises(ConfigError, match="field 'name' was normalised"):
        EntityType.from_dict(d, base_dir=tmp_path)


def test_a_renamed_normaliser_with_the_same_steps_is_the_same(tmp_path):
    steps = ["casefold", "punctuation", "postcode"]
    path, digest = write_model(tmp_path, stamp(model_dict(), {"postcode": steps}))
    d = definition(path, digest)
    d["normalisers"] = {"any_name": steps}
    d["normalise"] = {"fields": {"postcode": "any_name"}}
    EntityType.from_dict(d, base_dir=tmp_path)


def test_a_model_that_does_not_record_its_normalisers_is_refused(tmp_path):
    path, digest = write_model(tmp_path, model_dict(), raw=True)
    with pytest.raises(ConfigError, match="not a model file"):
        EntityType.from_dict(definition(path, digest), base_dir=tmp_path)


def test_the_identity_is_part_of_the_pinned_hash(tmp_path):
    path, digest = write_model(tmp_path)
    d = json.loads(path.read_text(encoding="utf-8"))
    d[P.META]["normalisers"]["city"]["sha256"] = "0" * 64
    path.write_text(json.dumps(d), encoding="utf-8")
    with pytest.raises(ConfigError, match="SHA-256"):
        EntityType.from_dict(definition(path, digest), base_dir=tmp_path)


def test_every_repository_model_matches_its_definition():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    for toml in (root / "bench" / "entities").glob("*-splink*.toml"):
        et = EntityType.from_toml(toml)
        if et.probabilistic:  # fake_1000-splink-tf is trained at run time (bench/public.py)
            assert et.probabilistic.model.normalisers, toml.name


# ---------------------------------------------------------------------- default thresholds


def without_thresholds(path, digest) -> dict:
    d = definition(path, digest)
    for k in ("merge_at", "ask_at"):
        d["probabilistic"].pop(k)
    return d


def test_defaults_without_hard_negatives_ask_at_half_merge_at_099(tmp_path):
    path, digest = write_model(tmp_path)
    et = EntityType.from_dict(without_thresholds(path, digest), base_dir=tmp_path)
    assert (et.probabilistic.ask_at, et.probabilistic.merge_at) == (0.5, 0.99)
    assert et.probabilistic.model.hard_negatives is False


def validated(merge_at=0.95, **extra) -> dict:
    """A validation record as splink-train --validate writes it."""
    return {
        "set": "held-out.csv",
        "set_sha256": "ab" * 32,
        "labels": "true_org",
        "merge_at": merge_at,
        "precision": 0.995,
        "recall": 0.97,
        "true_pairs": 400,
        "merged_pairs": 390,
        "overlap": 0,
        **extra,
    }


@needs_splink
def test_a_model_trained_with_hard_negatives_still_merges_at_099_by_default(tmp_path):
    path, digest = write_model(tmp_path, stamp(model_dict(), hard_negatives=True))
    et = EntityType.from_dict(without_thresholds(path, digest), base_dir=tmp_path)
    assert (et.probabilistic.ask_at, et.probabilistic.merge_at) == (0.5, 0.99)
    # b1 and b2 score 0.987: asked at 0.99
    e = load(et)
    assert not together(e, "b1", "b2")
    assert any(c["a"] == "b1" for c in e.open_candidates())


@needs_splink
def test_a_model_validated_at_095_merges_at_095_by_default(tmp_path):
    path, digest = write_model(tmp_path, stamp(model_dict(), validation=validated(0.95)))
    et = EntityType.from_dict(without_thresholds(path, digest), base_dir=tmp_path)
    v = et.probabilistic.model.validation
    assert (v.set_name, v.merge_at, v.precision, v.recall) == ("held-out.csv", 0.95, 0.995, 0.97)
    assert et.probabilistic.merge_at == 0.95
    e = load(et)
    assert together(e, "b1", "b2")  # 0.987
    (pair,) = e.db.query(f"SELECT merge_at FROM {e.t.pairs} WHERE a = 'b1'")
    assert pair["merge_at"] == 0.95


def test_a_validation_at_099_or_above_does_not_raise_the_default(tmp_path):
    path, digest = write_model(tmp_path, stamp(model_dict(), validation=validated(0.995)))
    et = EntityType.from_dict(without_thresholds(path, digest), base_dir=tmp_path)
    assert et.probabilistic.merge_at == 0.99


@pytest.mark.parametrize(
    "bad",
    [
        {"precision": None},
        {"merge_at": 1.5},
        {"recall": 2},
        {"set_sha256": "not-a-hash"},
        {"true_pairs": "many"},
    ],
)
def test_a_malformed_validation_record_is_refused(tmp_path, bad):
    v = validated()
    v.update(bad)
    path, digest = write_model(tmp_path, stamp(model_dict(), validation=v))
    with pytest.raises(ConfigError, match="validation"):
        EntityType.from_dict(definition(path, digest), base_dir=tmp_path)


@needs_splink
def test_an_explicit_threshold_below_099_without_validation_warns_and_is_recorded(tmp_path, caplog):
    path, digest = write_model(tmp_path)
    d = definition(path, digest)
    d["probabilistic"]["merge_at"] = 0.95
    with pytest.warns(P.UnvalidatedThreshold, match="merge_at 0.95 is below 0.99"):
        et = EntityType.from_dict(d, base_dir=tmp_path)
    assert "records no labelled validation" in caplog.text
    assert et.probabilistic.merge_at == 0.95 and et.probabilistic.merge_at_explicit
    e = load(et)
    pairs = {(p["a"], p["b"]): p for p in e.db.query(f"SELECT * FROM {e.t.pairs}")}
    assert pairs[("b1", "b2")]["merge_at"] == 0.95  # the threshold it merged at, in the lineage
    assert pairs[("b1", "b2")]["probability"] >= 0.95


def test_an_explicit_threshold_below_the_validated_one_warns(tmp_path):
    path, digest = write_model(tmp_path, stamp(model_dict(), validation=validated(0.95)))
    d = definition(path, digest)
    d["probabilistic"]["merge_at"] = 0.9
    with pytest.warns(P.UnvalidatedThreshold, match="validation at 0.95 only"):
        EntityType.from_dict(d, base_dir=tmp_path)


@pytest.mark.parametrize("merge_at", [0.99, 0.999])
def test_a_threshold_at_or_above_the_default_does_not_warn(tmp_path, merge_at):
    import warnings

    path, digest = write_model(tmp_path)
    d = definition(path, digest)
    d["probabilistic"]["merge_at"] = merge_at
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        EntityType.from_dict(d, base_dir=tmp_path)


@needs_splink
def test_rule_merges_record_no_threshold(tmp_path):
    path, digest = write_model(tmp_path)
    e = load(EntityType.from_dict(definition(path, digest), base_dir=tmp_path), [
        rec("k1", "Alder Bakery", "EA1 1AA", "Easton", key="REG-1"),
        rec("k2", "Alder Bakery", "EA1 1AA", "Easton", key="reg-1"),
    ])  # fmt: skip
    (pair,) = e.db.query(f"SELECT rule, merge_at FROM {e.t.pairs}")
    assert pair == {"rule": "same-key", "merge_at": None}


def test_explicit_thresholds_win_over_the_defaults(tmp_path):
    path, digest = write_model(tmp_path, stamp(model_dict(), hard_negatives=True))
    d = definition(path, digest)
    d["probabilistic"].update(merge_at=0.999, ask_at=0.6)
    et = EntityType.from_dict(d, base_dir=tmp_path)
    assert (et.probabilistic.ask_at, et.probabilistic.merge_at) == (0.6, 0.999)


def test_an_ask_at_above_the_default_merge_at_is_refused(tmp_path):
    path, digest = write_model(tmp_path)
    d = without_thresholds(path, digest)
    d["probabilistic"]["ask_at"] = 0.995
    with pytest.raises(ConfigError, match="ask_at <= merge_at"):
        EntityType.from_dict(d, base_dir=tmp_path)


def test_the_hard_negatives_flag_must_be_a_boolean(tmp_path):
    path, digest = write_model(tmp_path, stamp(model_dict(), hard_negatives="yes"))
    with pytest.raises(ConfigError, match="hard_negatives"):
        EntityType.from_dict(definition(path, digest), base_dir=tmp_path)


# ---------------------------------------------------------------------- the key guard


def keyed_model() -> dict:
    """The hand model plus a registry id comparison strong enough to merge on the key alone."""
    d = model_dict()
    d["comparisons"].append(
        {
            "output_column_name": "registry_id",
            "comparison_levels": [
                level('"registry_id_l" IS NULL OR "registry_id_r" IS NULL', "null", null=True),
                level('"registry_id_l" = "registry_id_r"', "exact match", 0.999, 1e-9),
                level("ELSE", "all other comparisons", 0.05, 0.9999),
            ],
        }
    )
    d["blocking_rules_to_generate_predictions"].append(
        {"blocking_rule": 'l."registry_id" = r."registry_id"', "sql_dialect": "duckdb"}
    )
    return stamp(d)


REUSED = [  # one key, two different businesses: nothing but the key agrees
    rec("k1", "Alder Bakery", "EA1 1AA", "Easton", key="REG-1"),
    rec("k2", "Zenith Haulage", "ZE9 9ZZ", "Westmoor", key="REG-1"),
]


def guarded(tmp_path, **guard) -> EntityType:
    path, digest = write_model(tmp_path, keyed_model())
    d = definition(path, digest)
    d["match_rules"] = [{"name": "postcode", "kind": "exact", "fields": ["postcode"]}]
    d["key_guard"] = {"rules": ["postcode"], "fields": ["name", "city"], **guard}
    return EntityType.from_dict(d, base_dir=tmp_path)


@needs_splink
def test_the_key_guard_holds_model_merges_by_default(tmp_path):
    """Stated explicitly: with no setting, a pair the model would merge on a shared key whose
    other fields strongly disagree is not merged; a person is asked."""
    et = guarded(tmp_path)
    assert et.key_guard.models is True
    e = load(et, REUSED)
    (s,) = scores(e).values()
    assert s >= et.probabilistic.merge_at  # the key alone would merge them
    assert not together(e, "k1", "k2")
    (c,) = e.open_candidates()
    assert c["rule"] == "key-guard"


@needs_splink
def test_models_false_lets_the_model_merge(tmp_path):
    e = load(guarded(tmp_path, models=False), REUSED)
    assert together(e, "k1", "k2")
    assert e.open_candidates() == []  # no guarded rule matched them: nobody is asked


@needs_splink
def test_a_held_model_merge_is_asked_in_incremental_runs_too(tmp_path):
    et = guarded(tmp_path)
    inc = load(et, [])
    for r in REUSED:
        inc.add_records([r])
    assert not together(inc, "k1", "k2")
    assert [c["rule"] for c in inc.open_candidates()] == ["key-guard"]


@needs_splink
def test_the_guard_leaves_model_merges_that_agree_alone(tmp_path):
    e = load(guarded(tmp_path), [*RECORDS[:2]])
    assert together(e, "a1", "a2")


def test_a_bad_models_setting_is_refused(tmp_path):
    with pytest.raises(ConfigError, match="key_guard.models"):
        guarded(tmp_path, models="yes")


# ------------------------------------------------------------- training with hard negatives


def labelled_data(tmp_path, hard_negatives=0.3, seed=11, name="train.csv"):
    import csv
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))
    from generate import generate

    data = generate(150, seed=seed, hard_negatives=hard_negatives)
    path = tmp_path / name
    rows = [{**r, "true_org": data.truth[r["record_id"]]} for r in data.records]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return path


def training_spec(**extra) -> dict:
    d = definition()
    d["probabilistic"] = {
        "name": "org-model",
        "training": {
            "blocking": [["postcode"], ["name"], ["phone"]],
            "deterministic": [["name", "postcode"]],
            "recall": 0.7,
            "em_blocking": [["postcode"], ["name"]],
            "max_pairs": 2e4,
            "comparisons": [
                {"kind": "JaroWinklerAtThresholds", "column": "name", "args": [[0.92, 0.8]]},
                {"kind": "ExactMatch", "column": "postcode"},
                {"kind": "ExactMatch", "column": "phone"},
            ],
            **extra,
        },
    }
    return d


def test_the_generator_plants_each_kind_of_hard_negative():
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))
    from generate import HARD_NEGATIVES, generate

    plain, hn = generate(200, seed=5), generate(200, seed=5, hard_negatives=0.3)
    assert plain.records == generate(200, seed=5, hard_negatives=0).records
    assert all(hn.notes[f"hard_negative_{k}"] > 0 for k in HARD_NEGATIVES)
    assert len(set(hn.truth.values())) >= 200 + 60
    old = {r["record_id"]: r for r in plain.records}
    assert all(old[r["record_id"]] == r for r in hn.records if r["record_id"] in old)
    # look-alikes really look alike: different organisations sharing a postcode and a phone
    by_place = {}
    for r in hn.records:
        by_place.setdefault((r["postcode"], r["phone"]), set()).add(hn.truth[r["record_id"]])
    assert any(len(orgs) >= 3 for orgs in by_place.values())


@needs_splink
def test_hard_negatives_need_labels(tmp_path):
    with pytest.raises(P.ModelError, match="needs labels"):
        train(training_spec(hard_negatives=True), labelled_data(tmp_path), tmp_path / "m.json")


@needs_splink
def test_training_from_labels_records_hard_negatives_and_merges_at_099(tmp_path):
    data = labelled_data(tmp_path)
    d = training_spec(hard_negatives=True, labels="true_org")
    done = train(d, data, tmp_path / "m.json")
    assert done["hard_negatives"] is True
    meta = json.loads((tmp_path / "m.json").read_text(encoding="utf-8"))[P.META]
    assert meta["hard_negatives"] is True and meta["m_estimated_from"] == "labels"
    d["probabilistic"].update(model="m.json", model_sha256=done["sha256"])
    et = EntityType.from_dict(d, base_dir=tmp_path)
    assert et.probabilistic.merge_at == 0.99  # no validation recorded
    # EM on the same data takes the look-alikes for matches: a different name looks common
    em = train(training_spec(), data, tmp_path / "em.json")
    assert em["hard_negatives"] is False

    def name_else(path):
        m = json.loads(path.read_text(encoding="utf-8"))
        levels = m["comparisons"][0]["comparison_levels"]
        (lv,) = [x for x in levels if x["sql_condition"] == "ELSE"]
        return lv["m_probability"]

    assert name_else(tmp_path / "m.json") < name_else(tmp_path / "em.json")


# ---------------------------------------------------------------- the validation step


@needs_splink
def test_training_with_validation_records_it_inside_the_pinned_hash(tmp_path):
    data, held_out = labelled_data(tmp_path), labelled_data(tmp_path, seed=12, name="v.csv")
    d = training_spec(labels="true_org", validation={"merge_at": 0.95})
    done = train(d, data, tmp_path / "m.json", validation=held_out, validation_name="seed 12")
    v = done["validation"]
    assert v["set"] == "seed 12" and v["set_sha256"] == P.sha256(held_out)
    assert v["merge_at"] == 0.95 and v["labels"] == "true_org"
    assert 0 < v["precision"] <= 1 and 0 < v["recall"] <= 1
    assert v["merged_pairs"] > 0 and v["true_pairs"] >= v["merged_pairs"] * v["precision"]
    assert json.loads((tmp_path / "m.json").read_text(encoding="utf-8"))[P.META]["validation"] == v
    assert done["sha256"] == P.sha256(tmp_path / "m.json")
    d["probabilistic"].update(model="m.json", model_sha256=done["sha256"])
    et = EntityType.from_dict(d, base_dir=tmp_path)
    assert et.probabilistic.merge_at == 0.95  # the validated threshold is the default
    # the same numbers as the engine itself gives on the held-out set, model only
    from concilium import Engine

    e = Engine(et)
    e.load_batch(held_out)
    truth = {r["record_id"]: r["true_org"] for r in _rows(held_out)}
    merged = [k for k, p in scores(e).items() if p >= 0.95]
    right = sum(truth[a] == truth[b] for a, b in merged)
    assert (len(merged), round(right / len(merged), 6)) == (
        v["merged_pairs"],
        round(v["precision"], 6),
    )


def _rows(path):
    import csv

    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


@needs_splink
def test_validating_on_the_training_set_is_refused(tmp_path):
    data = labelled_data(tmp_path)
    with pytest.raises(P.ModelError, match="is the training set"):
        train(training_spec(labels="true_org"), data, tmp_path / "m.json", validation=data)
    copy = tmp_path / "copy.csv"
    shutil.copy(data, copy)
    with pytest.raises(P.ModelError, match="is the training set"):
        train(training_spec(labels="true_org"), data, tmp_path / "m.json", validation=copy)


@needs_splink
def test_validating_on_records_mostly_from_training_is_refused(tmp_path):
    data = labelled_data(tmp_path)
    rows = _rows(data)
    mostly = tmp_path / "mostly.csv"
    with open(mostly, "w", newline="", encoding="utf-8") as f:
        import csv

        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows[: len(rows) // 2])  # a subset: another hash, the same records
    with pytest.raises(P.ModelError, match="validate on records not used for training"):
        train(training_spec(labels="true_org"), data, tmp_path / "m.json", validation=mostly)


@needs_splink
def test_a_validation_needs_labels_and_its_file(tmp_path):
    data = labelled_data(tmp_path)
    held_out = labelled_data(tmp_path, seed=12, name="v.csv")
    with pytest.raises(P.ModelError, match="needs labels"):
        train(training_spec(), data, tmp_path / "m.json", validation=held_out)
    with pytest.raises(P.ModelError, match="--validate FILE"):
        train(training_spec(validation={"merge_at": 0.95}), data, tmp_path / "m.json")


@needs_splink
def test_splink_train_validate_on_the_command_line(tmp_path, capsys):
    import tomllib

    from concilium import cli

    def toml_value(v):
        return json.dumps(v)

    d = training_spec(labels="true_org", validation={"merge_at": 0.95})
    data, held_out = labelled_data(tmp_path), labelled_data(tmp_path, seed=12, name="v.csv")
    lines = []
    for section, table in (
        ("entity", d["entity"]),
        ("fields", d["fields"]),
        ("key", d["key"]),
        ("attributes.name", d["attributes"]["name"]),
        ("probabilistic", {"name": "org-model"}),
    ):
        lines.append(f"[{section}]")
        lines += [f"{k} = {toml_value(v)}" for k, v in table.items()]
    lines.append("[[match_rules]]")
    lines += [f"{k} = {toml_value(v)}" for k, v in d["match_rules"][0].items()]
    lines.append("[probabilistic.training]")
    t = d["probabilistic"]["training"]
    lines += [
        f"{k} = {toml_value(v)}" for k, v in t.items() if k not in ("validation", "comparisons")
    ]
    lines.append("comparisons = [" + ", ".join(
        "{" + ", ".join(f"{k} = {toml_value(v)}" for k, v in c.items()) + "}" for c in t["comparisons"]
    ) + "]")  # fmt: skip
    lines += ["[probabilistic.training.validation]", "merge_at = 0.95"]
    toml = tmp_path / "org.toml"
    toml.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert tomllib.loads(toml.read_text(encoding="utf-8"))["probabilistic"]["training"][
        "validation"
    ]
    out = tmp_path / "m.json"
    code = cli.main(
        ["splink-train", str(toml), str(data), "--out", str(out), "--validate", str(held_out)]
    )
    assert code == 0
    captured = capsys.readouterr()
    assert "# validated on v.csv at 0.95: precision" in captured.err
    assert "# merge_at defaults to 0.95" in captured.err
    assert f'model_sha256 = "{P.sha256(out)}"' in captured.out
