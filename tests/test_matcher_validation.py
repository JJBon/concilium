"""A validation record for a matcher whose pairs are passed in (maintainer, step 3 decision 1).

``concilium validate-matcher`` computes the matcher's precision and recall at a threshold on a
held-out labelled set, from its pairs on that set and the set's true clusters, with the set's
name and hash and the overlap with the matcher's training records; the record is a sidecar
file the definition pins by hash. Only then may ``merge_at`` default below 0.99; without one it
stays 0.99 and a lower one warns.
"""

import csv
import json
import warnings

import pytest
from test_pairs import PAIRS, ext
from test_probabilistic import RECORDS, rec, together

from concilium import ConfigError, Engine, EntityType
from concilium import matching as P
from concilium.cli import main
from concilium.matching import UnvalidatedThreshold

# the held-out set: RECORDS with each record's true organisation (a and b are one each; c, d not)
TRUTH = {"a1": "A", "a2": "A", "b1": "B", "b2": "B", "c1": "C1", "c2": "C2", "d1": "D1", "d2": "D2"}
# the matcher's pairs on it: a1-a2 at 0.996, b1-b2 at 0.987, c1-c2 at 0.589, d1-d2 at 0.453
TRAINING = [
    rec("t1", "Fir Garage", "FI5 5FF", "Fairport"),
    rec("t2", "Fir Garages", "FI5 5FF", "Fairport"),
    rec("t3", "Gum Studio", "GU6 6GG", "Glenrock"),
]


def write_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return path


@pytest.fixture
def files(tmp_path):
    labelled = [{**r, "true_org": TRUTH[r["record_id"]]} for r in RECORDS]
    return {
        "records": write_csv(tmp_path / "held-out.csv", labelled),
        "pairs": write_csv(tmp_path / "pairs.csv", PAIRS),
        "training": write_csv(tmp_path / "training.csv", TRAINING),
    }


def definition(**extra) -> dict:
    from test_probabilistic import definition as base

    d = base()
    d["probabilistic"] = {
        "name": "org-model",
        "matcher": "acme-matcher",
        "matcher_version": "2.1",
        **extra,
    }
    return d


def validate(files, tmp_path, merge_at=0.98, **kw):
    return P.validate_matcher(
        definition(),
        files["records"],
        files["pairs"],
        labels="true_org",
        training=files["training"],
        out=tmp_path / "acme-validation.json",
        merge_at=merge_at,
        **kw,
    )


def pinned(tmp_path, done, **extra) -> EntityType:
    d = definition(validation="acme-validation.json", validation_sha256=done["sha256"], **extra)
    return EntityType.from_dict(d, base_dir=tmp_path)


def test_the_record_gives_precision_and_recall_at_the_threshold(files, tmp_path):
    done = validate(files, tmp_path)
    v = done["validation"]
    # at 0.98, a1-a2 and b1-b2 merge, both true; the set has 2 true pairs
    assert (v["merged_pairs"], v["true_pairs"], v["precision"], v["recall"]) == (2, 2, 1.0, 1.0)
    assert v["format"] == P.VALIDATION_FORMAT
    assert (v["matcher"], v["matcher_version"], v["model_sha256"]) == ("acme-matcher", "2.1", None)
    assert v["set"] == "held-out.csv" and v["set_sha256"] == P.sha256(files["records"])
    assert v["pairs_sha256"] == P.sha256(files["pairs"])
    assert v["training_sha256"] == P.sha256(files["training"])
    assert v["overlap"] == 0 and v["labels"] == "true_org"
    assert done["sha256"] == P.sha256(tmp_path / "acme-validation.json")
    # at 0.99 only a1-a2 merges: recall over every true pair of the set, given or not
    v = validate(files, tmp_path, merge_at=0.99)["validation"]
    assert (v["merged_pairs"], v["precision"], v["recall"]) == (1, 1.0, 0.5)


def test_a_pinned_record_lets_merge_at_default_to_its_threshold(files, tmp_path):
    et = pinned(tmp_path, validate(files, tmp_path))
    assert et.probabilistic.merge_at == 0.98 and not et.probabilistic.merge_at_explicit
    assert et.probabilistic.validation.precision == 1.0
    e = Engine(et)
    e.add_records(RECORDS, pairs=PAIRS)
    assert together(e, "a1", "a2") and together(e, "b1", "b2")  # 0.987 merges at 0.98
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # no warning: the threshold is validated
        pinned(tmp_path, validate(files, tmp_path))


def test_a_threshold_below_the_validated_one_warns(files, tmp_path):
    done = validate(files, tmp_path)
    with pytest.warns(UnvalidatedThreshold, match="validation record is at 0.98 only"):
        et = pinned(tmp_path, done, merge_at=0.95)
    assert et.probabilistic.merge_at == 0.95


def test_without_a_record_merge_at_is_099_and_a_lower_one_warns():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert ext().probabilistic.merge_at == 0.99
    with pytest.warns(UnvalidatedThreshold, match="no validation record"):
        assert ext(merge_at=0.9).probabilistic.merge_at == 0.9


def test_a_record_validated_above_099_leaves_the_default_at_099(files, tmp_path):
    done = validate(files, tmp_path, merge_at=0.995)
    assert pinned(tmp_path, done).probabilistic.merge_at == 0.99


def test_an_unpinned_or_changed_record_is_refused(files, tmp_path):
    done = validate(files, tmp_path)
    with pytest.raises(ConfigError, match="must pin it"):
        EntityType.from_dict(definition(validation="acme-validation.json"), base_dir=tmp_path)
    path = tmp_path / "acme-validation.json"
    d = json.loads(path.read_text(encoding="utf-8"))
    d["precision"] = 0.5
    path.write_text(json.dumps(d), encoding="utf-8")
    with pytest.raises(ConfigError, match="has SHA-256"):
        pinned(tmp_path, done)


@pytest.mark.parametrize(
    "change", [{"matcher_version": "2.2"}, {"model_sha256": "cd" * 32}, {"matcher": "other"}]
)
def test_a_record_of_another_matcher_version_or_model_is_refused(files, tmp_path, change):
    done = validate(files, tmp_path)
    d = definition(validation="acme-validation.json", validation_sha256=done["sha256"])
    d["probabilistic"].update(change)
    with pytest.raises(ConfigError, match="validate this matcher again"):
        EntityType.from_dict(d, base_dir=tmp_path)


def test_a_malformed_record_is_refused(files, tmp_path):
    path = tmp_path / "acme-validation.json"
    validate(files, tmp_path)
    d = json.loads(path.read_text(encoding="utf-8"))
    d["pairs_sha256"] = "nope"
    path.write_text(json.dumps(d), encoding="utf-8")
    with pytest.raises(ConfigError, match="pairs_sha256 must be a SHA-256"):
        pinned(tmp_path, {"sha256": P.sha256(path)})
    path.write_text(json.dumps({"format": "something-else"}), encoding="utf-8")
    with pytest.raises(ConfigError, match="not a validation record"):
        pinned(tmp_path, {"sha256": P.sha256(path)})


def test_a_splink_model_cannot_take_a_sidecar_record(tmp_path):
    d = definition()
    d["probabilistic"] = {"name": "m", "model": "m.json", "validation": "v.json"}
    with pytest.raises(ConfigError, match="records its validation in its file"):
        EntityType.from_dict(d, base_dir=tmp_path)


def test_the_training_set_or_an_overlapping_set_is_refused(files, tmp_path):
    with pytest.raises(P.ModelError, match="is the training set"):
        validate({**files, "training": files["records"]}, tmp_path)
    overlapping = write_csv(tmp_path / "overlap.csv", [*TRAINING, *RECORDS[:2]])
    with pytest.raises(P.ModelError, match="equal training records"):
        validate({**files, "training": overlapping}, tmp_path)


def test_bad_inputs_are_refused(files, tmp_path):
    with pytest.raises(P.ModelError, match="no column 'colour'"):
        P.validate_matcher(
            definition(),
            files["records"],
            files["pairs"],
            labels="colour",
            training=files["training"],
            out=tmp_path / "v.json",
        )
    with pytest.raises(P.ModelError, match="merge_at must be in"):
        validate(files, tmp_path, merge_at=0.3)
    with pytest.raises(P.ModelError, match="nothing to measure"):
        validate(files, tmp_path, merge_at=0.999)
    with pytest.raises(P.ModelError, match="for a matcher whose pairs are passed in"):
        P.validate_matcher(
            {k: v for k, v in definition().items() if k != "probabilistic"},
            files["records"],
            files["pairs"],
            labels="true_org",
            training=files["training"],
            out=tmp_path / "v.json",
        )


def test_the_validate_matcher_command(files, tmp_path, capsys):
    toml = tmp_path / "entity.toml"
    toml.write_text(TOML, encoding="utf-8")
    out = tmp_path / "acme-validation.json"
    code = main(
        [
            "validate-matcher",
            str(toml),
            str(files["records"]),
            "--pairs",
            str(files["pairs"]),
            "--labels",
            "true_org",
            "--training",
            str(files["training"]),
            "--merge-at",
            "0.98",
            "--out",
            str(out),
        ]
    )
    assert code == 0
    printed = capsys.readouterr()
    assert f'validation_sha256 = "{P.sha256(out)}"' in printed.out
    assert "precision 1.0000, recall 1.0000" in printed.err


TOML = """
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
matcher = "acme-matcher"
matcher_version = "2.1"
"""
