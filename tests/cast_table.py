"""The one cast table (issue #5): what each datatype takes from a text, and what it refuses.

``concilium.datatypes.strict_sql`` is the only implementation of the strict cast; the engine
(``concilium.sql.typed``), the profiler (``model suggest``) and the generated dbt project's
staging all use it. Each row: (datatype, text, the value as DuckDB writes it as text, or None
when the text does not cast). Reviews 2 and 3 (p03, p13) found the cases.
"""

CASTS = {
    "timestamp": [
        ("2026-01-31 10:00:00", "2026-01-31 10:00:00"),
        ("2026-01-31T10:00:00", "2026-01-31 10:00:00"),
        ("2026-01-31t10:00:00", "2026-01-31 10:00:00"),
        ("2026-01-31 10:00", "2026-01-31 10:00:00"),
        ("2026-01-31T10:00:00+05:00", "2026-01-31 05:00:00"),  # converted to UTC
        ("2026-01-31T10:00:00Z", "2026-01-31 10:00:00"),
        ("2026-01-31T10:00:00z", "2026-01-31 10:00:00"),
        ("2026-01-31 10:00:00-08", "2026-01-31 18:00:00"),
        ("2026-01-31T23:30-0130", "2026-02-01 01:00:00"),
        ("2026-01-31T10:00:00.123456", "2026-01-31 10:00:00.123456"),
        ("2026-01-31T10:00:00.123456Z", "2026-01-31 10:00:00.123456"),
        ("2026-01-31", "2026-01-31 00:00:00"),  # a date is its midnight, UTC
        ("  2026-01-31 10:00  ", "2026-01-31 10:00:00"),
        ("2026-01-31 10:00:00 UTC", None),  # not ISO 8601
        ("infinity", None),
        ("-infinity", None),
        ("epoch", None),
        ("now", None),
        ("2026-01-31 10:00:00.1234567", None),  # a 7th digit would be cut off
        ("2026-01-31 24:00:00", None),
        ("2026-01-31 10:60:00", None),
        ("2026-01-31 10:00:60", None),
        ("2026-02-30 10:00", None),
        ("20260131", None),
        ("2026-1-5", None),
        ("2026-01-31+05:00", None),  # an offset needs a time
    ],
    "date": [
        ("2026-01-31", "2026-01-31"),
        (" 2026-01-31 ", "2026-01-31"),
        ("2026-02-30", None),
        ("2026-1-5", None),
        ("2026-01-31T10:00", None),
        ("infinity", None),
    ],
    "integer": [
        ("12", "12"),
        ("007", "7"),
        ("+5", "5"),
        ("-0", "0"),
        ("9223372036854775808", None),
        ("1_000", None),
        ("12.0", None),
        ("1.5", None),
        ("1e3", None),
    ],
    "decimal(8,2)": [
        ("123456.78", "123456.78"),
        ("-.5", "-0.50"),
        ("5.", "5.00"),
        ("0000000000001.25", "1.25"),
        ("1.234", None),
        ("1234567.8", None),
        ("1e3", None),
        (".", None),
        ("nan", None),
        ("inf", None),
        ("١٢", None),
    ],
    "decimal(4,2)": [
        ("12.25", "12.25"),
        ("012.25", "12.25"),
        (".5", "0.50"),
        ("123.25", None),
        ("12.255", None),
        ("nan", None),
    ],
    "decimal(2,2)": [("0.5", ".50"), ("00.12", ".12"), ("1.5", None)],  # DuckDB writes no 0
    "decimal(3,0)": [("123", "123"), ("12.", "12"), ("1.5", None), ("1234", None)],
    "boolean": [
        ("TRUE", "true"),
        ("Yes", "true"),
        ("y", "true"),
        ("1", "true"),
        ("F", "false"),
        ("no", "false"),
        ("0", "false"),
        ("on", None),
        ("maybe", None),
        ("2", None),
    ],
    "text": [(" a b ", " a b "), ("", "")],
}

ROWS = [(dt, text, want) for dt, cases in CASTS.items() for text, want in cases]
