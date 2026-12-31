"""Named normalisers, the SKOS vocabularies they read, and their use in the engine."""

import copy
import csv
import random
import sys
import tomllib
from pathlib import Path

import pytest
import sqlglot
from conftest import ORG_TYPE

from concilium import ConfigError, DuckDBBackend, Engine, EntityType, Person
from concilium import normalise as N
from concilium.backend import transpile

ORG_NAME = (
    "nfkc", "casefold", "translit:cyrillic", "fold_accents", "fold_digraphs", "punctuation",
    "null_if:placeholders", "vocab:org-abbreviations", "vocab:legal-forms",
)  # fmt: skip
ORG_KEY = (*ORG_NAME[:-1], "drop:legal-forms", "drop:noise-words", "sort_words")


def run(steps, value):
    return N.build(tuple(steps))(value)


# ---------------------------------------------------------------------------------- steps


@pytest.mark.parametrize(
    "a, b",
    [
        ("Café", "Cafe\u0301"),  # NFC and NFD
        ("Brück", "Brueck"),
        ("Østby", "Oestby"),
        ("Ålgren", "Algren"),
        ("Šorin", "Sorin"),
        ("Lefèvre", "LEFEVRE"),
        ("Жуков", "Zhukov"),
        ("Ｆｕｌｌｗｉｄｔｈ", "fullwidth"),  # NFKC
        ("St. Ives Bros & Co.", "Saint Ives Brothers and Company"),
        ("Alder Bakery Ltd.", "ALDER BAKERY LIMITED"),
        ("Elm PLC", "Elm Public Limited Company"),
    ],
)
def test_organisation_names_that_agree(a, b):
    assert run(ORG_NAME, a) == run(ORG_NAME, b)


@pytest.mark.parametrize(
    "a, b",
    [
        ("Alder Bakery", "Alder Bakery Ltd"),
        ("The Elm Bakery", "Elm Bakery, The"),
        ("Fir & Pine", "Pine and Fir"),
        ("Elm Ltd", "Elm LLP"),
    ],
)
def test_the_matching_key_drops_legal_forms_noise_and_order(a, b):
    assert run(ORG_KEY, a) == run(ORG_KEY, b)
    assert run(ORG_NAME, a) != run(ORG_NAME, b)


@pytest.mark.parametrize(
    "a, b", [("Alder Bakery", "Alder Bakeries"), ("Elm Holdings", "Elm Ltd"), ("Birch", "Larch")]
)
def test_different_names_stay_different(a, b):
    assert run(ORG_KEY, a) != run(ORG_KEY, b)


def test_vocabulary_labels_are_normalised_like_the_value():
    # "Ltd." with a dot and capitals still finds the alternative label "ltd"
    assert run(["casefold", "punctuation", "vocab:legal-forms"], "X LTD.") == "x limited"
    # without punctuation removed first, "ltd." is not the label "ltd"
    assert run(["casefold", "vocab:legal-forms"], "x ltd.") == "x ltd."


def test_placeholders_are_no_value():
    steps = ["nfkc", "casefold", "punctuation", "null_if:placeholders"]
    for v in ("N/A", "unknown", "TBC", " - ", "   "):
        assert run(steps, v) is None
    assert run(steps, "Easton") == "easton"


@pytest.mark.parametrize(
    "value, order, expected",
    [
        ("2001-03-04", "dmy", "2001-03-04"),
        ("2001-03-04 10:30:00", "dmy", "2001-03-04"),
        ("20010304", "dmy", "2001-03-04"),
        ("2001/3/4", "dmy", "2001-03-04"),
        ("04/03/2001", "dmy", "2001-03-04"),
        ("03/04/2001", "mdy", "2001-03-04"),
        ("4.3.2001", "dmy", "2001-03-04"),
        ("4 March 2001", "dmy", "2001-03-04"),
        ("March 4, 2001", "dmy", "2001-03-04"),
        ("4 Mar 2001", "dmy", "2001-03-04"),
        ("1998", "dmy", "1998"),
        ("31/02/2001", "dmy", "31/02/2001"),  # not a date: kept, cleaned
        ("soon", "dmy", "soon"),
    ],
)
def test_dates(value, order, expected):
    assert run([f"date:{order}"], value) == expected


def test_phone_postcode_id_isbn():
    assert run(["phone"], "(0100) 000-001") == "0100000001"
    assert run(["phone:44"], "+44 100 000001") == "0100000001"
    assert run(["phone:44"], "0044 100 000001") == "0100000001"
    assert run(["phone"], "0000 000000") is None
    assert run(["postcode"], "ea1 1aa") == run(["postcode"], "EA11AA") == "EA11AA"
    ids = ["id", "confusables", "strip_zeros"]
    assert {run(ids, v) for v in ("REG-001", "reg 001", "REG-OO1", "REG-01", "REG 1")} == {"REG1"}
    assert run(ids, "REG-0l1") == "REG11"
    assert run(["confusables"], "OLIVE O1") == "OLIVE 01"  # words without digits untouched
    assert run(["isbn"], "0-201-89683-4") == run(["isbn"], "978-0-201-89683-1") == "9780201896831"


def test_person_names():
    assert run(["person_name"], "Knuth, Donald E.") == "donald knuth"
    assert run(["person_name"], "Dr. Donald Ervin Knuth") == "donald knuth"
    assert run(["person_name"], "Knuth") == "knuth"


def test_name_lists_keep_order_and_drop_middle_names():
    nl = ["name_list"]
    assert run(nl, "Knuth, Donald E.; Graham, Ronald L.") == "donald knuth; ronald graham"
    assert run(nl, "Donald E. Knuth and Ronald Graham") == "donald knuth; ronald graham"
    assert run(nl, "Graham, Ronald; Knuth, Donald") == "ronald graham; donald knuth"
    assert run(nl, "Smith, John (Editor), Brown, Ann (Author)") == "john smith; ann brown"
    assert run(nl, "Not Available") is None
    assert run(["name_list:initials"], "Donald Knuth") == run(["name_list:initials"], "D. Knuth")


def test_name_list_agrees_with_the_benchmark_scorer():
    # the scorer in bench/loaders.py implements the same paper's normal form on its own
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))
    import loaders

    for v in (
        "Knuth, Donald E.; Graham, Ronald L.",
        "Smith, John (Editor), Brown, Ann (Author)",
        "Jos&eacute; Garc&iacute;a and Ann-Marie O'Neil",
        "Brown, Ann, Smith, John",
        "Kernighan, Brian W., Ritchie, Dennis M.",
    ):
        assert run(["name_list"], v) == loaders.authors_text(loaders.normalise_authors(v))


def test_unknown_steps_and_vocabularies_are_rejected():
    for bad in (["soundex"], ["vocab:no-such-scheme"], ["date:ymd"], ["translit:klingon"]):
        with pytest.raises(N.NormaliserError):
            N.build(tuple(bad))


def test_the_lookup_key_changes_with_the_steps():
    assert N.map_key("n", ("casefold",)) != N.map_key("n", ("casefold", "punctuation"))
    assert N.map_key("n", ("casefold",)) == N.map_key("n", ("casefold",))


# ----------------------------------------------------------------------------- vocabularies


@pytest.mark.parametrize("name", sorted(N.builtin_schemes()))
def test_each_vocabulary_is_one_scheme_with_unambiguous_labels(name):
    scheme = N.read_scheme(N.builtin_schemes()[name])
    assert scheme
    prefs = [p for p, _ in scheme]
    assert len(prefs) == len(set(prefs)), "one concept per preferred label"
    alts = [a for _, al in scheme for a in al]
    assert len(alts) == len(set(alts)), "an alternative label names one concept"
    assert not set(alts) & set(prefs), "a label is preferred or alternative, not both"


def test_the_cyrillic_table_covers_the_russian_alphabet():
    table = dict(N.read_table(N.vocab_dir() / "translit-cyrillic.tsv"))
    assert set("абвгдеёжзийклмнопрстуфхцчшщъыьэюя") <= set(table)


# ------------------------------------------------------------------------- in the engine


def org_definition(**extra) -> dict:
    with open(ORG_TYPE, "rb") as f:
        d = tomllib.load(f)
    d["normalisers"] = {"org_name": list(ORG_NAME), "org_key": list(ORG_KEY)}
    d["normalise"]["fields"] = {
        "name": "org_name",
        "postcode": ["postcode"],
        "phone": ["nfkc", "punctuation", "null_if:placeholders", "phone"],
        "registry_id": ["id", "confusables", "strip_zeros"],
    }
    rule = next(r for r in d["match_rules"] if r["name"] == "name-postcode")
    rule["normalise"] = {"name": "org_key"}
    d.update(copy.deepcopy(extra))
    return d


def org(**extra) -> EntityType:
    return EntityType.from_dict(org_definition(**extra))


def rec(rid, key, name, postcode=None, phone=None, source="crm", when="2026-01-01", **kw):
    return {
        "record_id": rid,
        "source": source,
        "registry_id": key,
        "name": name,
        "postcode": postcode,
        "phone": phone,
        "status": "confirmed",
        "updated_at": when,
        **kw,
    }


def test_rules_compare_in_the_fields_normal_form():
    e = Engine(org())
    e.add_records(
        [
            rec("a1", "REG-001", "Brück Bakery", "EA1 1AA"),
            rec("a2", None, "Brueck Bakery Ltd", "ea11aa", when="2026-02-01"),
            rec("a3", "REG-OO1", "Bruck Bakery", "EA1 1AA", when="2026-03-01"),
        ]
    )
    assert e.entity_of("a1") == e.entity_of("a2") == e.entity_of("a3")
    pairs = {(r["a"], r["b"]): r["rule"] for r in e.db.query(f"SELECT * FROM {e.t.pairs}")}
    assert pairs[("a1", "a3")] == "normalised-key"
    assert pairs[("a1", "a2")] == "name-postcode"


def test_spellings_of_one_value_are_not_a_conflict():
    e = Engine(org())
    e.add_records(
        [
            rec("a1", "REG-1", "Alder Bakery Ltd", phone="0100 000001"),
            rec("a2", "REG-1", "ALDER BAKERY LIMITED", phone="(0100) 000-001", when="2026-02-01"),
        ]
    )
    rows = {r["attribute"]: r for r in e.view("current", e.entity_of("a1"))}
    assert rows["name"]["status"] == rows["phone"]["status"] == "settled"
    assert rows["name"]["value"] == "ALDER BAKERY LIMITED"  # as a source wrote it
    assert e.lineage("current", e.entity_of("a1"), "name") == ["a1", "a2"]


def test_a_placeholder_is_no_claim():
    e = Engine(org())
    e.add_records(
        [
            rec("a1", "REG-1", "Alder", phone="0100 000001"),
            rec("a2", "REG-1", "Alder", phone="N/A", when="2026-02-01"),
            rec("a3", "REG-1", "Alder", phone="0000 000000", when="2026-03-01"),
        ]
    )
    rows = {r["attribute"]: r for r in e.view("current", e.entity_of("a1"))}
    assert rows["phone"]["value"] == "0100 000001"
    assert e.lineage("current", e.entity_of("a1"), "phone") == ["a1"]


def test_a_person_may_answer_in_another_spelling_of_a_claimed_value():
    e = Engine(org())
    e.add_records(
        [
            rec("a1", "REG-1", "Alder Bakery", founded_year="1998"),
            rec("a2", "REG-1", None, founded_year="1999"),
            rec("a3", "REG-1", "Birch Ltd", source="registry"),  # same time: recency ties
        ]
    )
    name = next(
        c for c in e.open_conflicts() if c["attribute"] == "name" and c["view"] == "current"
    )
    e.resolve(
        name["conflict_id"],
        value="BIRCH LIMITED",
        decided_by=Person("s1"),
        question="Which name is right?",
    )
    row = next(r for r in e.view("current", e.entity_of("a1")) if r["attribute"] == "name")
    assert (row["value"], row["status"]) == ("BIRCH LIMITED", "decided")
    assert e.lineage("current", e.entity_of("a1"), "name") == ["a3"]
    with pytest.raises(ValueError):
        e.resolve(
            next(c for c in e.open_conflicts() if c["view"] == "current")["conflict_id"],
            value="2001",
            decided_by=Person("s1"),
            question="Which year?",
        )


def test_normal_forms_are_computed_once_per_distinct_value():
    e = Engine(org())
    e.add_records([rec(f"a{i}", "REG-1", "Alder Bakery") for i in range(5)])
    rows = e.db.query(f"SELECT fn, raw, norm FROM {e.t.norm_map} WHERE raw = 'Alder Bakery'")
    assert {r["norm"] for r in rows} == {"alder bakery"}
    assert len(rows) == 2  # one per normaliser that reads the name (org_name, org_key)


def test_a_vocabulary_file_named_in_the_definition(tmp_path):
    (tmp_path / "trades.ttl").write_text(
        "@prefix skos: <http://www.w3.org/2004/02/skos/core#> .\n"
        "<urn:t> a skos:ConceptScheme .\n"
        '<urn:t:bakery> a skos:Concept ; skos:inScheme <urn:t> ; skos:prefLabel "bakery" ;\n'
        '    skos:altLabel "bakehouse", "boulangerie" .\n',
        encoding="utf-8",
    )
    d = org_definition()
    d["normalisers"]["trade"] = ["casefold", "punctuation", "vocab:trades"]
    d["normalise"]["fields"]["name"] = "trade"
    d["normalise"]["vocab"] = ["trades.ttl"]
    et = EntityType.from_dict(d, base_dir=tmp_path)
    e = Engine(et)
    e.add_records([rec("a1", "REG-1", "Alder Bakehouse"), rec("a2", "REG-1", "alder bakery")])
    rows = {r["attribute"]: r for r in e.view("current", e.entity_of("a1"))}
    assert rows["name"]["status"] == "settled"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["normalisers"].update(bad=["soundex"]),
        lambda d: d["normalisers"].update({"bad name": ["casefold"]}),
        lambda d: d["normalisers"].update(empty=[]),
        lambda d: d["normalise"]["fields"].update(name="no_such_normaliser"),
        lambda d: d["normalise"]["fields"].update(nosuchfield=["casefold"]),
        lambda d: d["normalise"]["fields"].update(name=3),
        lambda d: d["normalise"].update(vocab=["missing.ttl"]),
        lambda d: d["match_rules"][0].update(normalise={"registry_id": "org_key"}),  # exact rule
        lambda d: d["match_rules"][2].update(normalise={"city": "org_key"}),  # not in the rule
        lambda d: d["match_rules"][2].update(normalise={"name": "nope"}),
        lambda d: d.update(keyless={"bridges": "maybe"}),
    ],
)
def test_rejects_bad_normaliser_definitions(mutate):
    d = org_definition()
    mutate(d)
    with pytest.raises(ConfigError):
        EntityType.from_dict(d)


def _batch_and_orders(et, records, tmp_path):
    path = tmp_path / "r.csv"
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=et.input_columns(), extrasaction="ignore")
        w.writeheader()
        w.writerows(records)
    batch = Engine(et)
    batch.load_batch(path)
    for seed in (None, "reverse", 1, 2):
        order = list(records)
        if seed == "reverse":
            order.reverse()
        elif seed is not None:
            random.Random(seed).shuffle(order)
        inc = Engine(et)
        for r in order:
            inc.add_record(r)
        assert inc.snapshot(canonical=True) == batch.snapshot(canonical=True), seed
    return batch


def test_incremental_equals_batch_with_normalisers(tmp_path):
    records = [
        rec("a1", "REG-001", "Brück Bakery", "EA1 1AA", "0100 000001"),
        rec("a2", None, "Brueck Bakery Ltd", "ea11aa", "N/A", when="2026-02-01"),
        rec("a3", "REG-OO1", "Bruck Bakery", "EA1 1AA", when="2026-03-01"),
        rec("b1", "REG-002", "Жуков & Co", "WE2 2BB", source="registry"),
        rec("b2", None, "Zhukov and Company", "WE2 2BB", source="web", when="2026-02-01"),
    ]
    batch = _batch_and_orders(org(), records, tmp_path)
    assert batch.entity_of("b1") == batch.entity_of("b2")


# ------------------------------------------------------------------------- keyless bridges

BRIDGE = [
    rec("o1", "REG-10", "Elm Joinery", "EL1 1AA", source="registry"),
    rec("o2", "REG-11", "Elm Joinery Ltd", "EL1 1AA", source="registry", when="2026-02-01"),
    rec("k1", None, "Elm Joinery", "EL1 1AA", source="web", when="2026-03-01"),
]


def test_a_keyless_record_does_not_bridge_two_keys():
    plain = Engine(org(keyless={"bridges": "merge"}))
    plain.add_records(BRIDGE)
    assert plain.entity_of("o1") == plain.entity_of("o2")  # the glue: two keys joined

    e = Engine(org(keyless={"bridges": "ask"}))
    e.add_records(BRIDGE)
    assert len({e.entity_of(r) for r in ("o1", "o2", "k1")}) == 3
    (group,) = [i for i in e.steward_queue() if i["kind"] == "candidate_group"]
    assert group["records"] == ["k1", "o1", "o2"]  # one item: which of the two, or neither?
    bridge = [i for i in group["pairs"] if i["rule"] == "keyless-bridge"]
    assert {(i["a"], i["b"]) for i in bridge} == {("k1", "o1"), ("k1", "o2")}
    assert "has no registry_id" in bridge[0]["question"]


def test_one_key_is_not_a_bridge():
    e = Engine(org(keyless={"bridges": "ask"}))
    e.add_records(BRIDGE[:1] + BRIDGE[2:])
    assert e.entity_of("o1") == e.entity_of("k1")


def test_incremental_equals_batch_with_bridges(tmp_path):
    records = BRIDGE + [
        rec("k2", None, "Elm Joinery", "EL1 1AA", source="crm", when="2026-04-01"),
        rec("o3", "REG-10", "Elm Joinery", "EL1 1AA", source="crm", when="2026-05-01"),
    ]
    batch = _batch_and_orders(org(keyless={"bridges": "ask"}), records, tmp_path)
    assert batch.entity_of("o1") == batch.entity_of("o3") != batch.entity_of("o2")


def test_normaliser_and_bridge_sql_transpiles_to_spark():
    log: list[str] = []
    e = Engine(org(keyless={"bridges": "ask"}), DuckDBBackend(log=log))
    e.add_records(BRIDGE)
    e.steward_queue()
    assert any("organisation__norm_map" in s for s in log)
    for statement in log:
        sqlglot.parse_one(transpile(statement, "spark"), read="spark")
