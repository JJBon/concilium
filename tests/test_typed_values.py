"""Typed values next to the text form: an attribute may declare a datatype; the text stays what
is matched, chosen, shown and traced, and the view values gain a typed column. A text that does
not cast is counted per attribute, never shown. Made-up loans."""

from decimal import Decimal

import pytest
from rdflib import XSD, Literal

from concilium import DefinitionChanged, DuckDBBackend, Engine, EntityType
from concilium.config import ConfigError
from concilium.ontology import MDM, validate


def loan_type(types=True, **over) -> EntityType:
    def a(dt):
        spec = {"survivorship": ["source_precedence", "most_recent"]}
        if types:
            spec["datatype"] = dt
        return spec

    d = {
        "entity": {"name": "loan"},
        "fields": {"record_id": "id", "source": "system", "observed_at": "at"},
        "key": {"fields": ["loan_no"]},
        "match_rules": [{"name": "key", "kind": "normalised", "fields": ["loan_no"]}],
        "sources": {"precedence": ["desk", "web"]},
        "attributes": {"days": a("integer"), "fee": a("decimal(8,2)"), "loaned_on": a("date"),
                       "returned": a("boolean"), "seen": a("timestamp"), "note": a("text")},
        "views": [{"name": "current"}],
    }  # fmt: skip
    d.update(over)
    return EntityType.from_dict(d)


def rec(i, key, system="desk", at="2026-01-01", **kw):
    return {"id": i, "system": system, "loan_no": key, "at": at, **kw}


RECORDS = [
    rec("1", "L1", days="14", fee="1.50", loaned_on="2026-02-03", returned="Yes",
        seen="2026-02-03 10:00", note="ok"),
    rec("2", "L1", system="web", days="14.0", fee="1.5", loaned_on="2026-02-03"),
    rec("3", "L2", days="1.5", fee="1.234", loaned_on="3 Feb 2026", returned="maybe", seen="soon"),
    rec("4", "L3", days="-7", fee="-.5", loaned_on="2026-02-30", returned="0", seen="2026-02-03"),
]  # fmt: skip


def values(e: Engine, key: str) -> dict:
    ent = e.entity_of(key)
    return {
        r["attribute"]: r
        for r in e.db.query(f"SELECT * FROM {e.t.values} WHERE entity_id = '{ent}'")
    }


def test_each_datatype_casts_plain_text_only():
    e = Engine(loan_type())
    e.add_records(RECORDS)
    v = values(e, "1")
    assert v["days"]["value_integer"] == 14
    assert v["fee"]["value_decimal"] == Decimal("1.5")
    assert str(v["loaned_on"]["value_date"]) == "2026-02-03"
    assert v["returned"]["value_boolean"] is True
    assert str(v["seen"]["value_timestamp"]) == "2026-02-03 10:00:00"
    assert all(v["note"][c] is None for c in ("value_integer", "value_decimal", "value_date"))
    bad = values(e, "3")  # no rounding, no guessing: 1.5 days, a fee with three decimals
    assert bad["days"]["value"] == "1.5" and bad["days"]["value_integer"] is None
    assert bad["fee"]["value_decimal"] is None and bad["loaned_on"]["value_date"] is None
    assert bad["returned"]["value_boolean"] is None and bad["seen"]["value_timestamp"] is None
    odd = values(e, "4")
    assert odd["days"]["value_integer"] == -7 and odd["fee"]["value_decimal"] == Decimal("-0.5")
    assert odd["loaned_on"]["value_date"] is None  # 30 February
    assert odd["returned"]["value_boolean"] is False
    assert str(odd["seen"]["value_timestamp"]) == "2026-02-03 00:00:00"


def test_cast_failures_are_counted_per_attribute_never_shown():
    e = Engine(loan_type())
    e.add_records(RECORDS)
    fails = {f["attribute"]: f for f in e.cast_failures()}
    assert fails["days"] == {"attribute": "days", "datatype": "integer", "records": 2,
                             "values": {"current": 1}}  # fmt: skip
    assert fails["loaned_on"]["records"] == 2 and fails["loaned_on"]["values"] == {"current": 2}
    assert "note" not in fails
    assert e.uncast_records("days") == ["2", "3"]  # "14.0" and "1.5"
    assert e.stats()["uncast_values"] == sum(sum(f["values"].values()) for f in fails.values())
    text = repr(e.cast_failures())
    assert "1.234" not in text and "maybe" not in text


def test_the_text_form_matches_and_chooses_as_before(tmp_path):
    typed, plain = Engine(loan_type()), Engine(loan_type(types=False))
    typed.add_records(RECORDS)
    plain.add_records(RECORDS)

    def text_only(snap):  # the golden satellites differ: typed columns and their texts
        return {t: rows for t, rows in snap.items() if "__golden_" not in t}

    assert text_only(typed.snapshot()) == text_only(plain.snapshot())
    assert "uncast_values" not in plain.stats()


def test_the_export_carries_typed_literals():
    e = Engine(loan_type())
    e.add_records(RECORDS)
    g = e.to_rdf()
    conforms, report = validate(g)
    assert conforms, report
    typed = {o for o in g.objects(None, MDM.typedValue)}
    assert Literal(14, datatype=XSD.integer) in typed
    assert Literal(Decimal("1.50"), datatype=XSD.decimal) in typed
    assert Literal("2026-02-03", datatype=XSD.date) in typed
    assert Literal(True, datatype=XSD.boolean) in typed
    assert Literal("2026-02-03T10:00:00", datatype=XSD.dateTime) in typed


@pytest.mark.parametrize(
    "dt", ["decimal(40,2)", "decimal(8,9)", "decimal(30,2)", "decimal(8)", "money", 3, "int"]
)
def test_a_datatype_is_one_of_the_known_ones(dt):
    with pytest.raises(ConfigError, match="datatype"):
        loan_type(attributes={"fee": {"survivorship": [], "datatype": dt}})


def test_attribute_settings_and_names():
    with pytest.raises(ConfigError, match="unknown settings"):
        loan_type(attributes={"fee": {"survivorship": [], "type": "integer"}})
    with pytest.raises(ConfigError, match="double underscore"):
        loan_type(attributes={"fee__text": {"survivorship": []}})
    assert (
        loan_type(attributes={"fee": {"datatype": " Decimal( 8, 2 ) "}}).datatype_of("fee")
        == "decimal(8,2)"
    )


def test_a_changed_datatype_is_a_changed_definition(tmp_path):
    path = tmp_path / "s.duckdb"
    Engine(loan_type(), DuckDBBackend(path)).add_records(RECORDS)
    other = loan_type(attributes={"days": {"survivorship": ["most_recent"], "datatype": "text"}})
    with pytest.raises(DefinitionChanged, match="datatypes"):
        Engine(other, DuckDBBackend(path))


def test_a_store_made_before_typed_values_opens_and_gains_them(tmp_path):
    path = tmp_path / "s.duckdb"
    e = Engine(loan_type(types=False), DuckDBBackend(path))
    e.add_records(RECORDS)
    for c in ("value_integer", "value_decimal", "value_date", "value_timestamp", "value_boolean"):
        e.db.con.execute(f"ALTER TABLE loan__values DROP COLUMN {c}")
    e.db.con.close()
    again = Engine(loan_type(types=False), DuckDBBackend(path))
    assert "value_boolean" in again.db.columns("loan__values")
    again.add_records([rec("9", "L9", days="3")])
    assert again.view("current", again.entity_of("9"))[0]["value"] == "3"


# the cast table of review 3 (p03): what each datatype takes, and what it refuses
CASTS = {
    "timestamp": [
        ("2026-01-31 10:00:00", "2026-01-31 10:00:00"),
        ("2026-01-31T10:00:00+05:00", "2026-01-31 05:00:00"),  # converted to UTC
        ("2026-01-31T10:00:00Z", "2026-01-31 10:00:00"),
        ("2026-01-31 10:00:00-08", "2026-01-31 18:00:00"),
        ("2026-01-31T23:30-0130", "2026-02-01 01:00:00"),
        ("2026-01-31T10:00:00.123456", "2026-01-31 10:00:00.123456"),
        ("2026-01-31", "2026-01-31 00:00:00"),  # a date is its midnight, UTC
        ("  2026-01-31 10:00  ", "2026-01-31 10:00:00"),
        ("2026-01-31 10:00:00 UTC", None),  # not ISO 8601
        ("infinity", None),
        ("-infinity", None),
        ("epoch", None),
        ("now", None),
        ("2026-01-31 10:00:00.1234567", None),  # a 7th digit would be cut off
        ("2026-01-31 24:00:00", None),
        ("2026-01-31 10:00:60", None),
        ("2026-02-30 10:00", None),
        ("20260131", None),
        ("2026-1-5", None),
        ("2026-01-31+05:00", None),  # an offset needs a time
    ],
    "date": [("2026-02-30", None), ("2026-01-31", "2026-01-31"), (" 2026-01-31 ", "2026-01-31"),
             ("2026-1-5", None), ("2026-01-31T10:00", None)],
    "integer": [("007", "7"), ("+5", "5"), ("-0", "0"), ("9223372036854775808", None),
                ("1_000", None), ("1.5", None), ("1e3", None)],
    "decimal(8,2)": [("1.234", None), ("123456.78", "123456.78"), ("1234567.8", None),
                     ("-.5", "-0.50"), ("5.", "5.00"), ("0000000000001.25", "1.25"),
                     ("1e3", None), ("١٢", None)],
    "decimal(2,2)": [("0.5", "0.50"), ("1.5", None), ("00.12", "0.12")],
    "boolean": [("TRUE", "True"), ("Yes", "True"), ("1", "True"), ("0", "False"), ("on", None),
                ("2", None)],
}  # fmt: skip


@pytest.mark.parametrize(
    "datatype,text,want", [(dt, t, w) for dt, cases in CASTS.items() for t, w in cases]
)
def test_the_cast_table(datatype, text, want):
    import duckdb

    from concilium.sql import typed

    con = duckdb.connect()
    got = con.execute(f"SELECT {typed('v', datatype)} FROM (SELECT ?::VARCHAR AS v)", [text])
    value = got.fetchone()[0]
    assert (None if value is None else str(value)) == want


def test_a_store_made_before_typed_values_opened_read_only(tmp_path):
    """Review 3 (p25): to_rdf failed on such a store opened read-only (the typed columns are
    added only when the store may be written)."""
    path = tmp_path / "s.duckdb"
    e = Engine(loan_type(types=False), DuckDBBackend(path))
    e.add_records(RECORDS)
    for c in ("value_integer", "value_decimal", "value_date", "value_timestamp", "value_boolean"):
        e.db.con.execute(f"ALTER TABLE loan__values DROP COLUMN {c}")
    e.db.con.close()
    ro = Engine(loan_type(types=False), DuckDBBackend(path, read_only=True))
    assert len(ro.to_rdf()) > 0 and ro.stats()["entities"] >= 1
    assert "value_boolean" not in ro.db.columns("loan__values")  # nothing written


def test_uncast_records_of_an_unknown_attribute_says_so():
    """Review 3 (p23): a bare StopIteration, which a generator would swallow."""
    e = Engine(loan_type())
    with pytest.raises(ValueError, match="no attribute 'nope'; its attributes are"):
        e.uncast_records("nope")
    with pytest.raises(ValueError, match="no view 'nope'; its views are current"):
        e.golden("nope")
