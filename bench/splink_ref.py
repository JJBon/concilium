"""The reference point: a standard Splink model per matching dataset, on DuckDB.

Not tuned and not meant to be beaten: out-of-the-box comparisons for names, dates, numbers and
addresses, a few blocking rules, then the usual training (the probability that two random
records match from deterministic rules, u by random sampling, m by expectation maximisation).
The settings are written out in the report by ``describe``.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path

import duckdb
import splink.comparison_library as cl
from splink import DuckDBAPI, Linker, SettingsCreator, block_on

THRESHOLDS = (0.5, 0.95)  # 0.5: match weight 0; 0.95: the threshold in Splink's own examples


@dataclass(frozen=True)
class Model:
    name: str
    comparisons: tuple
    blocking: tuple
    deterministic: tuple
    recall: float
    em_rules: tuple
    text: str  # how the report describes it


FEBRL = Model(
    name="febrl",
    comparisons=(
        cl.NameComparison("given_name"),
        cl.NameComparison("surname"),
        cl.DateOfBirthComparison("date_of_birth", input_is_string=True, datetime_format="%Y%m%d"),
        cl.DamerauLevenshteinAtThresholds("soc_sec_id", [1, 2]),
        cl.ExactMatch("street_number").configure(term_frequency_adjustments=True),
        cl.LevenshteinAtThresholds("address_1", [1, 3]),
        cl.JaroWinklerAtThresholds("suburb", [0.9]),
        cl.ExactMatch("postcode").configure(term_frequency_adjustments=True),
        cl.ExactMatch("state"),
    ),
    blocking=(
        block_on("given_name"),
        block_on("surname"),
        block_on("date_of_birth"),
        block_on("soc_sec_id"),
        block_on("postcode"),
    ),
    deterministic=(block_on("soc_sec_id"), block_on("given_name", "surname", "date_of_birth")),
    recall=0.8,
    em_rules=(block_on("date_of_birth"), block_on("given_name", "surname")),
    text=(
        "Comparisons: NameComparison(given_name), NameComparison(surname), "
        "DateOfBirthComparison(date_of_birth, %Y%m%d), DamerauLevenshteinAtThresholds(soc_sec_id, "
        "[1, 2]), ExactMatch(street_number, tf), LevenshteinAtThresholds(address_1, [1, 3]), "
        "JaroWinklerAtThresholds(suburb, [0.9]), ExactMatch(postcode, tf), ExactMatch(state). "
        "Blocking for prediction: given_name OR surname OR date_of_birth OR soc_sec_id OR "
        "postcode. Training: probability two random records match from soc_sec_id and "
        "(given_name, surname, date_of_birth) with recall 0.8; u by random sampling "
        "(max_pairs 1e7, seed 1); m by EM blocked on date_of_birth, then on (given_name, "
        "surname)."
    ),
)

FAKE_1000 = Model(
    name="fake_1000",
    comparisons=(
        cl.NameComparison("first_name"),
        cl.JaroAtThresholds("surname"),
        cl.DateOfBirthComparison("dob", input_is_string=True),
        cl.ExactMatch("city").configure(term_frequency_adjustments=True),
        cl.EmailComparison("email"),
    ),
    blocking=(
        block_on("first_name"),
        block_on("surname"),
        block_on("dob"),
        block_on("email"),
    ),
    deterministic=(block_on("first_name", "surname"),),
    recall=0.7,
    em_rules=(block_on("first_name", "surname"), block_on("email")),
    text=(
        "The comparisons and training of Splink's own quick-start example on this dataset, "
        "with wider blocking (the example's blocking, (first_name, dob) OR surname, admits only "
        "38% of the true pairs here and gave recall 0.43). Comparisons: "
        "NameComparison(first_name), JaroAtThresholds(surname), DateOfBirthComparison(dob), "
        "ExactMatch(city, tf), EmailComparison(email). Blocking for prediction: first_name OR "
        "surname OR dob OR email. Training: probability two random records match from (first_name, surname) "
        "with recall 0.7; u by random sampling (max_pairs 1e7, seed 1); m by EM blocked on "
        "(first_name, surname), then on email."
    ),
)


def run(model: Model, csv_path: Path, *, link_sources: tuple[str, str] | None = None) -> dict:
    """Train and predict; return the clusters at each threshold and the time taken.

    With ``link_sources``, the records of the two sources are linked (``link_only``);
    otherwise the file is deduplicated.
    """
    logging.getLogger("splink").setLevel(logging.WARNING)
    t0 = time.perf_counter()
    con = duckdb.connect()
    lit = str(csv_path).replace("'", "''")
    con.execute(f"CREATE TABLE src AS SELECT * FROM read_csv('{lit}', all_varchar = true)")
    db = DuckDBAPI(con)
    if link_sources:
        a, b = link_sources
        con.execute(f"CREATE TABLE src_a AS SELECT * FROM src WHERE source = '{a}'")
        con.execute(f"CREATE TABLE src_b AS SELECT * FROM src WHERE source = '{b}'")
        tables = [
            db.register("src_a", dataset_display_name="a"),
            db.register("src_b", dataset_display_name="b"),
        ]
        link_type = "link_only"
    else:
        tables = db.register("src", dataset_display_name="src")
        link_type = "dedupe_only"
    settings = SettingsCreator(
        link_type=link_type,
        unique_id_column_name="record_id",
        comparisons=list(model.comparisons),
        blocking_rules_to_generate_predictions=list(model.blocking),
        retain_matching_columns=False,
    )
    linker = Linker(tables, settings, log_level=logging.WARNING)
    linker.training.estimate_probability_two_random_records_match(
        list(model.deterministic), recall=model.recall
    )
    linker.training.estimate_u_using_random_sampling(max_pairs=1e7, seed=1)
    for rule in model.em_rules:
        linker.training.estimate_parameters_using_expectation_maximisation(rule)
    pred = linker.inference.predict(threshold_match_probability=min(THRESHOLDS))
    clusters = {}
    for th in THRESHOLDS:
        c = linker.clustering.cluster_pairwise_predictions_at_threshold(
            pred, threshold_match_probability=th
        )
        rows = c.as_duckdbpyrelation().select("record_id, cluster_id").fetchall()
        clusters[th] = {str(r): str(cl_) for r, cl_ in rows}
    seconds = time.perf_counter() - t0
    return {"clusters": clusters, "seconds": seconds, "settings": model.text}
