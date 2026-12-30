"""The built-in normal form keeps the letters and digits of every script (review 2, item 1).

It used to keep only ``a-z`` and ``0-9``: "Bäcker" and "Böcker" both became "b cker" and
merged with their values reported as agreement, and a name written only in Greek had no normal
form, so it was no claim and vanished from views and lineage. Synthetic, invented names only.
"""

import warnings

import pytest

from concilium import Engine, EntityType
from concilium.config import ConfigError


def _type(**extra):
    d = {
        "entity": {"name": "org"},
        "fields": {"record_id": "record_id", "source": "source", "observed_at": "updated_at"},
        "key": {"fields": ["reg"]},
        "match_rules": [
            {"name": "exact-key", "kind": "exact", "fields": ["reg"]},
            {
                "name": "name-city",
                "kind": "normalised",
                "fields": ["name", "city"],
                "when_key_missing": True,
            },
        ],
        "attributes": {
            "name": {"survivorship": ["most_recent"]},
            "city": {"survivorship": ["most_recent"]},
        },
        "views": [{"name": "current"}],
    }
    d.update(extra)
    return EntityType.from_dict(d)


def _rec(rid, source, name, city, when="2026-01-01", reg=None):
    return {
        "record_id": rid,
        "source": source,
        "reg": reg,
        "name": name,
        "city": city,
        "updated_at": when,
    }


@pytest.fixture
def engine():
    warnings.simplefilter("ignore")
    e = Engine(_type())
    e.add_records(
        [
            _rec("a", "s1", "Bäcker", "Zürich"),
            _rec("b", "s2", "Böcker", "Zärich", "2026-01-02"),
            _rec("c", "s1", "Ωμέγα", "Αθήνα"),
            _rec("d", "s2", "ΩΜΈΓΑ", "αθήνα", "2026-01-02"),
            _rec("e", "s1", "Вереск", "Тверь"),
            _rec("f", "s1", "東京商店", "大阪"),
        ]
    )
    return e


def test_normal_form_keeps_every_script(engine):
    assert engine.normal_form("name", "Bäcker") == "bäcker"
    assert engine.normal_form("name", "Böcker") == "böcker"
    assert engine.normal_form("name", "Ωμέγα!") == "ωμέγα"
    assert engine.normal_form("name", "Вереск-Тверь") == "вереск тверь"
    assert engine.normal_form("name", "東京 商店") == "東京 商店"
    assert engine.normal_form("name", "e\u0301te\u0301") == "\u00e9t\u00e9"  # NFC
    assert engine.normal_form("name", "!!--") is None  # punctuation only is still no claim


def test_accented_names_do_not_merge(engine):
    assert engine.entity_of("a") != engine.entity_of("b")


def test_case_still_folds_in_other_scripts(engine):
    assert engine.entity_of("c") == engine.entity_of("d")  # Ωμέγα / ΩΜΈΓΑ, Αθήνα / αθήνα


@pytest.mark.parametrize(
    ("rid", "values"),
    [
        ("c", {"name": "ΩΜΈΓΑ", "city": "αθήνα"}),
        ("e", {"name": "Вереск", "city": "Тверь"}),
        ("f", {"name": "東京商店", "city": "大阪"}),
    ],
)
def test_non_latin_values_are_in_views_and_lineage(engine, rid, values):
    eid = engine.entity_of(rid)
    got = {r["attribute"]: r["value"] for r in engine.view("current", eid)}
    assert got == values
    for attr in values:
        assert engine.lineage("current", eid, attr)  # every value traces to a record
    assert rid in engine.lineage("current", eid, "name")


def test_a_differing_accent_is_a_conflict():
    e2 = Engine(_type(attributes={"name": {"survivorship": []}, "city": {"survivorship": []}}))
    e2.add_records(
        [
            _rec("a", "s1", "Bäcker", "Zürich", reg="K1"),
            _rec("b", "s2", "Böcker", "Zürich", "2026-01-02", reg="K1"),
        ]
    )
    assert [c["attribute"] for c in e2.open_conflicts()] == ["name"]


def test_accent_folding_is_opt_in():
    t = _type(
        normalisers={"folded": ["nfkc", "fold_accents", "casefold", "punctuation"]},
        normalise={"fields": {"name": "folded", "city": "folded"}},
    )
    e = Engine(t)
    e.add_records([_rec("a", "s1", "Bäcker", "Zürich"), _rec("b", "s2", "Backer", "Zurich")])
    assert e.entity_of("a") == e.entity_of("b")


def test_word_replacements_in_any_script():
    t = _type(normalise={"replace": {"ΟΕ": "", "Gesellschaft": "ges"}})
    e = Engine(t)
    assert e.normal_form("name", "Ωμέγα ΟΕ") == "ωμέγα"
    with pytest.raises(ConfigError, match="words"):
        _type(normalise={"replace": {"a-b": "c"}})
