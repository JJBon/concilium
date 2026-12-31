"""Loaders, scoring and dataset registry of the public benchmark, on tiny made-up fixtures.

The downloaded datasets are never used here: CI does not fetch them.
"""

import sys
import zipfile
from pathlib import Path

import pytest

BENCH = Path(__file__).resolve().parents[1] / "bench"
sys.path.insert(0, str(BENCH))

import datasets  # noqa: E402
import loaders  # noqa: E402
import public  # noqa: E402
import scoring  # noqa: E402

from concilium import EntityType  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "public"


# ------------------------------------------------------------------------------- loaders


def test_febrl_dialect_is_stripped_and_truth_comes_from_the_id(tmp_path):
    prep = loaders.prepare_febrl({"dataset3.csv": FIX / "febrl_tiny.csv"}, "3", tmp_path)
    first = prep.records[0]
    assert first["given_name"] == "alma" and first["record_id"] == "rec-1-org"
    assert prep.records[2]["soc_sec_id"] is None  # empty value after the space
    assert prep.records[0]["address_2"] is None
    assert prep.truth == {
        "rec-1-org": "1",
        "rec-1-dup-0": "1",
        "rec-1-dup-1": "1",
        "rec-2-org": "2",
        "rec-2-dup-0": "2",
        "rec-3-org": "3",
    }
    header = prep.path.read_text(encoding="utf-8").splitlines()[0]
    assert header.startswith("record_id,source,observed_at,given_name")


def test_febrl_4_links_two_sources(tmp_path):
    raw = {"dataset4a.csv": FIX / "febrl_tiny.csv", "dataset4b.csv": FIX / "febrl_tiny.csv"}
    prep = loaders.prepare_febrl(raw, "4", tmp_path)
    assert [r["source"] for r in prep.records] == ["a"] * 6 + ["b"] * 6


def test_febrl_rejects_an_unexpected_header(tmp_path):
    bad = tmp_path / "bad.csv"
    bad.write_text("id, name\nrec-1-org, x\n", encoding="utf-8")
    with pytest.raises(ValueError, match="header"):
        loaders.read_febrl(bad, "x")


def test_fake_1000_loader(tmp_path):
    prep = loaders.prepare_fake_1000({"fake_1000.csv": FIX / "fake_tiny.csv"}, tmp_path)
    assert [r["record_id"] for r in prep.records] == ["f0000", "f0001", "f0002", "f0003"]
    assert prep.truth["f0002"] == "0" and prep.truth["f0003"] == "1"
    assert prep.records[1]["city"] is None


def test_isbn13():
    assert loaders.isbn13("0201853949") == "9780201853940"
    assert loaders.isbn13("9780201853940") == "9780201853940"
    assert loaders.isbn13("0-201-85394-9") == "9780201853940"
    with pytest.raises(ValueError):
        loaders.isbn13("12345")


@pytest.mark.parametrize(
    ("value", "strict", "lenient"),
    [
        ("Knuth, Donald E.", ("donald knuth",), ("d knuth",)),
        ("Donald Ervin Knuth", ("donald knuth",), ("d knuth",)),
        ("o'leary, timothy j.;  o'leary, linda i.;  ", ("timothy oleary", "linda oleary"), None),
        ("Jim Melton, Alan R. Simon", ("jim melton", "alan simon"), None),
        ("Dean, C. Neville (Edt)/ Hinchey, Michael", ("c dean", "michael hinchey"), None),
        (
            "Donahoo, Michael J. (Author) Calvert, Kenneth L. (Author)",
            ("michael donahoo", "kenneth calvert"),
            None,
        ),
        ("Harvey M. Deitel and Paul J. Deitel", ("harvey deitel", "paul deitel"), None),
        ("andrew conry-murray; vincent weafer", ("andrew conrymurray", "vincent weafer"), None),
        ("Marcel Gagn&eacute;", ("marcel gagne",), None),
        ("Knuth", ("knuth",), ("knuth",)),
        ("Not Available", (), ()),
        (None, (), ()),
    ],
)
def test_normalise_authors(value, strict, lenient):
    assert loaders.normalise_authors(value) == strict
    if lenient is not None:
        assert loaders.normalise_authors(value, lenient=True) == lenient


def test_normal_form_is_stable():
    for v in ("Knuth, Donald E.", "Jim Melton, Alan R. Simon", "Knuth"):
        once = loaders.normalise_authors(v)
        assert loaders.normalise_authors(loaders.authors_text(once)) == once


def _book_files(tmp_path: Path) -> dict[str, Path]:
    listing = (
        "StoreA\t0201853949\tArt of Computer Programming\tKnuth, Donald E.\r\n"
        "StoreB\t0201853949\tThe Art of Computer Programming\tDonald Ervin Knuth\r\n"
        "StoreC\t0201853949\tArt of Computer Programming\tKnuth\r\n"
        "StoreA\t9781558608597\tPolicy-Based Network Management\tJohn C. Strassner\r\n"
        "StoreB\t9781558608597\tPolicy-Based Network Management\tStrassner, John\r\n"
        "StoreC\t9781558608597\tPolicy-Based Network Management\tNot Available\r\n"
    )
    z = tmp_path / "book.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("book.txt", listing)
    gold = tmp_path / "book_golden.txt"
    gold.write_text("9780201853940\tknuth, donald e.;  \r\n\r\n", encoding="utf-8", newline="")
    silver = tmp_path / "book_silver.txt"
    silver.write_text(
        "9780201853940\tdonald knuth\r\n9781558608597\tjohn c strassner\r\nx\r\n",
        encoding="utf-8",
        newline="",
    )
    return {"book.zip": z, "book_golden.txt": gold, "book_silver.txt": silver}


def test_book_loader(tmp_path):
    prep = loaders.prepare_book(_book_files(tmp_path), tmp_path / "out")
    assert len(prep.records) == 6
    assert prep.records[0]["authors_norm"] == "donald knuth"
    assert prep.records[5]["authors_norm"] is None
    assert prep.truth["l00001"] == "9780201853940"
    assert prep.extra["gold"] == {"9780201853940": "knuth, donald e.;"}
    assert set(prep.extra["silver"]) == {"9780201853940", "9781558608597"}


def test_book_variants_end_to_end(tmp_path):
    prep = loaders.prepare_book(_book_files(tmp_path), tmp_path / "out")
    raw = public.run_fusion("book-raw", prep)
    assert raw["gold"]["items_with_conflict"] == 1 and raw["gold"]["answered"] == 0
    assert raw["gold"]["truth_among_conflict_values"] == 1
    norm = public.run_fusion("book-normalised", prep)
    # "donald knuth" twice and "knuth" once still disagree; Strassner agrees once normalised
    assert norm["silver"]["answered"] == 1 and norm["silver"]["correct"] == 1
    prec = public.run_fusion("book-precedence", prep)
    assert prec["silver"]["answered"] == 2 and prec["silver"]["items_with_conflict"] == 0
    vote = public.run_vote(prep)
    assert vote["silver"]["correct"] == 2


def test_engine_on_febrl_fixture(tmp_path):
    prep = loaders.prepare_febrl({"dataset3.csv": FIX / "febrl_tiny.csv"}, "3", tmp_path)
    key = public.run_engine_matching(
        EntityType.from_toml(BENCH / "entities" / "febrl-key.toml"), prep
    )
    # rec-1-dup-1 has no key, so names and birth date merge it; rec-2-dup-0 has another number
    assert key["matching"]["correct_pairs"] == 3 and key["matching"]["precision"] == 1.0
    assert key["queue"]["items"] == 1 and key["queue"]["true_items"] == 1  # the rec-2 pair
    rules = public.run_engine_matching(
        EntityType.from_toml(BENCH / "entities" / "febrl-rules.toml"), prep
    )
    assert rules["matching"]["recall"] == 1.0 and rules["matching"]["precision"] == 1.0
    inc = public.run_incremental(
        EntityType.from_toml(BENCH / "entities" / "febrl-key.toml"), prep, 2
    )
    assert inc["equals_batch"]


def test_every_entity_definition_parses():
    import tomllib

    from concilium import trust

    for path in (BENCH / "entities").glob("*.toml"):
        with open(path, "rb") as f:
            d = tomllib.load(f)
        if "ranking" in d.get("sources", {}):  # the runner computes and pins the ranking
            d = trust.without_ranking(d)
        EntityType.from_dict(d, base_dir=path.parent)


def test_the_runner_estimates_and_pins_a_ranking(tmp_path):
    rows = [
        {"record_id": f"l{i}{s}", "source": s, "observed_at": None, "isbn": str(i),
         "title": None, "authors": "Ann Brown" if s != "d" else "Bea Black", "authors_norm": None}
        for i in range(3) for s in "abcd"
    ]  # fmt: skip
    path = loaders.write_csv(tmp_path / "book.csv", rows, list(rows[0]))
    prep = loaders.Prepared(path, {r["record_id"]: r["isbn"] for r in rows}, rows)
    et = public.book_entity_type("book-ranked", prep)
    assert [s for s, rank, _ in et.source_ranking if rank == 1] == ["a", "b", "c"]


# ------------------------------------------------------------------------------- scoring


def test_matching_scores():
    truth = {"a": "1", "b": "1", "c": "1", "d": "2", "e": "3"}
    pred = {"a": "x", "b": "x", "c": "y", "d": "y", "e": "z"}
    m = scoring.matching(pred, truth)
    assert (m["true_pairs"], m["predicted_pairs"], m["correct_pairs"]) == (3, 2, 1)
    assert m["precision"] == 0.5 and m["recall"] == pytest.approx(1 / 3)
    assert m["f1"] == pytest.approx(0.4)
    assert m["exact_clusters"] == 1  # only {e}
    assert m["merged_clusters"] == 1  # y holds entities 1 and 2
    assert m["split_entities"] == 1  # entity 1 is in x and y
    with pytest.raises(ValueError):
        scoring.matching({"a": "x"}, truth)


def test_queue_scores():
    truth = {"a": "1", "b": "1", "c": "1", "d": "2"}
    pred = {"a": "x", "b": "x", "c": "y", "d": "z"}
    q = scoring.queue(pred, truth, [("b", "c"), ("c", "d")])
    assert q["items"] == 2 and q["true_items"] == 1
    assert q["missed_true_pairs"] == 2  # a-c and b-c
    assert q["missed_pairs_in_queue_as_items"] == 1  # b-c
    assert q["missed_pairs_recovered_if_accepted"] == 2  # accepting b-c also joins a-c
    assert q["recall_if_accepted"] == 1.0 and q["precision_if_accepted"] == 1.0


def test_fusion_scores():
    def norm(v):
        return tuple(v.split()) if v else ()

    chosen = {"b1": "x y", "b2": None, "b3": "q", "b4": "z"}
    conflicts = {"b2": ["m", "n"], "b3": []}
    truth = {"b1": "x  y", "b2": "n", "b3": "r", "b9": "w"}
    f = scoring.fusion(chosen, conflicts, truth, norm)
    assert f["items"] == 3  # b9 is not in the data
    assert (f["answered"], f["correct"]) == (2, 1)
    assert f["accuracy"] == pytest.approx(1 / 3)
    assert f["items_with_conflict"] == 1 and f["truth_among_conflict_values"] == 1
    assert f["mean_distinct_values_per_conflict"] == 2


def test_majority_vote_counts_each_source_once():
    def norm(v):
        return (v,) if v else ()

    claims = [("b", "s1", "x"), ("b", "s1", "x"), ("b", "s1", "x"), ("b", "s2", "y")]
    claims += [("b", "s3", "y"), ("c", "s1", None), ("c", "s2", "z")]
    assert scoring.majority_vote(claims, norm) == {"b": ("y",), "c": ("z",)}


# ------------------------------------------------------------------------------ registry


def test_registry_has_licence_credit_and_flag():
    for d in datasets.DATASETS.values():
        assert d.licence and d.credit and d.page.startswith("https://")
        if "unclear" in d.licence.lower() or "no licence" in d.licence.lower():
            assert not d.ci
    table = datasets.licence_table()
    assert all(d.title in table for d in datasets.DATASETS.values())


def test_verify_rejects_a_changed_file(tmp_path):
    (tmp_path / "a.csv").write_text("x\n", encoding="utf-8")
    good = datasets.Dataset(
        "t",
        "t",
        "matching",
        "https://example.org",
        "MIT",
        "-",
        "-",
        True,
        (datasets.File("a.csv", "https://example.org/a.csv", datasets.sha256(tmp_path / "a.csv")),),
    )
    assert datasets.verify(good, tmp_path)["a.csv"] == tmp_path / "a.csv"
    (tmp_path / "a.csv").write_text("y\n", encoding="utf-8")
    with pytest.raises(datasets.ChecksumError):
        datasets.verify(good, tmp_path)


def test_fetch_refuses_unpinned_files(tmp_path, monkeypatch):
    monkeypatch.setenv("CONCILIUM_DATA", str(tmp_path))
    with pytest.raises(datasets.ChecksumError):
        datasets.fetch(datasets.DATASETS["abt_buy"])
    assert not (tmp_path / "abt_buy").exists()


def test_data_root_reads_the_old_cache_until_a_new_one_exists(tmp_path, monkeypatch):
    for var in ("CONCILIUM_DATA", "MEDMDM_DATA"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # the home folder on Windows
    new, old = tmp_path / ".cache" / "concilium-data", tmp_path / ".cache" / "med-mdm-data"
    assert datasets.data_root() == new  # nothing cached: the documented default
    old.mkdir(parents=True)
    assert datasets.data_root() == old  # fetched before the rename: not fetched again
    new.mkdir()
    assert datasets.data_root() == new
    monkeypatch.setenv("MEDMDM_DATA", str(tmp_path / "x"))
    assert datasets.data_root() == tmp_path / "x"
    monkeypatch.setenv("CONCILIUM_DATA", str(tmp_path / "y"))
    assert datasets.data_root() == tmp_path / "y"


# --------------------------------------------------------- the two kinds of model training


def test_fake_1000_halves_split_people_not_pairs(tmp_path, monkeypatch):
    def fake_verify(d):
        return {"fake_1000.csv": FIX / "fake_tiny.csv"}

    monkeypatch.setattr(public.datasets, "verify", fake_verify)
    monkeypatch.setattr(public, "_prepared_dir", lambda name: tmp_path)
    full = public.prepare("fake_1000", None)
    a, b = public.prepare("fake_1000", "A"), public.prepare("fake_1000", "B")
    assert sorted(a.truth) + sorted(b.truth) == sorted(a.truth | b.truth) == sorted(full.truth)
    assert not set(a.truth.values()) & set(b.truth.values())  # no true pair crosses the halves
    assert a.path.name == "fake_1000-A.csv" and b.path.read_text(encoding="utf-8").startswith(
        "record_id,"
    )


def test_a_labelled_training_file_carries_the_true_entity(tmp_path):
    prep = loaders.prepare_febrl({"dataset3.csv": FIX / "febrl_tiny.csv"}, "3", tmp_path)
    path = public.labelled(prep)
    import csv

    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert {r["record_id"]: r[public.LABELS] for r in rows} == prep.truth


def test_every_benchmark_definition_names_a_known_training_set():
    for _, (_, _, configs, _, _) in public.MATCHING.items():
        for cfg in configs:
            name, _, tag = cfg.partition("~")[0].partition("@")[0].partition(":")
            assert (public.ENTITIES / f"{name}.toml").is_file(), cfg
            assert not tag or tag in public.TRAINING_SETS, cfg
