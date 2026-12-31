"""The datatypes of a model, and the one strict cast that decides whether a text is one.

A model's attributes and checks use only these datatypes: ``text``, ``integer``,
``decimal(p,s)`` with 1 <= p <= 38 and 0 <= s <= p, ``date``, ``timestamp`` and ``boolean``. A
text casts to one only plainly, never by guessing (spaces around it aside):

- **integer**: optional sign and digits (``12``, ``-0``, ``007``), within 64 bits; not
  ``12.0``, ``1e3``, ``1_000``;
- **decimal(p,s)**: optional sign, digits, an optional point and digits (``.5`` and ``5.``
  too), with at most p - s digits before the point (leading zeros aside) and at most s after
  it; no rounding, no exponent, no ``nan`` or ``inf``;
- **date**: ISO 8601 ``YYYY-MM-DD``, a real day (not ``2026-1-5``, ``2026-02-30``, ``infinity``);
- **timestamp**: ISO 8601 ``YYYY-MM-DD``, optionally followed by ``T`` (or ``t`` or a space)
  and ``hh:mm[:ss[.ffffff]]``, hours 00-23, then an optional offset ``Z``, ``+hh``, ``+hhmm``
  or ``+hh:mm``: a time with an offset is converted to UTC; one without is taken as UTC, and a
  date alone is its midnight, UTC. Refused: ``24:00``, seconds 60, more than 6 fractional
  digits, an offset with no time, ``epoch``, ``infinity``, a zone name (``UTC``);
- **boolean**: ``true``/``false``, ``t``/``f``, ``yes``/``no``, ``y``/``n``, ``1``/``0``, in any
  case.

This is the only implementation of the rule (issue #5): the profiler (``model suggest``), the
engine's typed values (``concilium.sql.typed`` is ``strict_sql``), and the generated dbt
project's staging (``concilium.model_dbt``) all call ``strict_sql``, and ``sql_type`` gives the
SQL type each datatype is cast to, which the dbt contracts declare. One cast table tests it
(``tests/cast_table.py``).

``model suggest`` gives a column a datatype only if every non-empty value casts this way;
otherwise it stays ``text``, and the check's evidence says how many would cast.
"""

from __future__ import annotations

import re

from .config import ConfigError

DATATYPES = ("text", "integer", "decimal(p,s)", "date", "timestamp", "boolean")
MAX_PRECISION = 38
_DECIMAL = re.compile(r"^decimal\(\s*([0-9]{1,3})\s*,\s*([0-9]{1,3})\s*\)$")
# the same rule as a regular expression, for the SHACL shapes (s <= p is a SPARQL constraint)
DATATYPE_PATTERN = (
    r"^(text|integer|date|timestamp|boolean|decimal\(([1-9]|[12][0-9]|3[0-8]),"
    r"([0-9]|[12][0-9]|3[0-8])\))$"
)

DATE_RE = "[0-9]{4}-[0-9]{2}-[0-9]{2}"
INTEGER_RE = "[+-]?[0-9]+"
NUMBER_RE = r"^[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)$"
_TRUE = ("true", "t", "yes", "y", "1")
_FALSE = ("false", "f", "no", "n", "0")


def parse_datatype(spec: object) -> str:
    """A datatype in its canonical text, or ``ConfigError`` naming the allowed ones."""
    allowed = ", ".join(DATATYPES)
    if not isinstance(spec, str):
        raise ConfigError(f"datatype: one of {allowed}, not {spec!r}")
    s = spec.strip().lower()
    m = _DECIMAL.match(s)
    if m:
        p, sc = int(m.group(1)), int(m.group(2))
        if not (1 <= p <= MAX_PRECISION and 0 <= sc <= p):
            raise ConfigError(
                f"datatype {spec!r}: decimal(p,s) needs 1 <= p <= {MAX_PRECISION} and 0 <= s <= p"
            )
        return f"decimal({p},{sc})"
    if s in DATATYPES and s != "decimal(p,s)":
        return s
    raise ConfigError(f"datatype {spec!r} is not one of {allowed}")


def decimal_for(int_digits: int, scale: int, headroom: int = 2) -> str | None:
    """The decimal for values with up to ``int_digits`` digits before the point and ``scale``
    after it, with some room to grow (at least decimal(8,s)); None when it needs more than 38."""
    need = max(1, int_digits + scale)
    if need > MAX_PRECISION:
        return None
    p = min(MAX_PRECISION, max(8, need + headroom))
    return f"decimal({p},{scale})"


def _q(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def sql_type(datatype: str) -> str:
    """The SQL type a datatype is cast to (``decimal(8,2)`` -> ``DECIMAL(8, 2)``)."""
    dt = parse_datatype(datatype)
    if dt.startswith("decimal"):
        p, sc = dt[len("decimal(") : -1].split(",")
        return f"DECIMAL({int(p)}, {int(sc)})"
    return _SQL_TYPES[dt]


_SQL_TYPES = {
    "text": "VARCHAR",
    "integer": "BIGINT",
    "date": "DATE",
    "timestamp": "TIMESTAMP",
    "boolean": "BOOLEAN",
}

# An ISO 8601 date or date-time: YYYY-MM-DD, then optionally T (or a space) and hh:mm, :ss and
# up to 6 fractional digits (microseconds: no rounding), then optionally an offset (Z, +05:00,
# +0500, -08). Hours 00 to 23 (no 24:00), no leap second, nothing else (infinity, epoch, names
# of zones, a day or month of one digit).
ISO_INSTANT = (
    "[0-9]{4}-[0-9]{2}-[0-9]{2}(?:[Tt ](?:[01][0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9](?:\\.[0-9]"
    "{1,6})?)?(?:[Zz]|[+-](?:[01][0-9]|2[0-3])(?::?[0-5][0-9])?)?)?"
)


def instant_sql(t: str) -> str:
    """The UTC TIMESTAMP of a trimmed text ``t`` written as ISO 8601 (``ISO_INSTANT``), NULL for
    anything else: a value with an offset is converted to UTC, one without is taken as UTC."""
    base = f"REGEXP_EXTRACT({t}, '^([0-9-]{{10}}(?:[Tt ][0-9:.]+)?)', 1)"
    off = f"REGEXP_EXTRACT({t}, '[Tt ][0-9:.]+([Zz]|[+-][0-9:]+)$', 1)"
    hours = f"TRY_CAST(SUBSTRING({off}, 2, 2) AS BIGINT)"
    mins = (
        f"COALESCE(TRY_CAST(NULLIF(REGEXP_EXTRACT({off}, '^[+-][0-9]{{2}}:?([0-9]{{2}})$', 1), "
        "'') AS BIGINT), 0)"
    )
    shift = (
        f"CASE WHEN {off} IN ('', 'Z', 'z') THEN 0 WHEN {off} LIKE '-%' THEN -({hours} * 60 + "
        f"{mins}) ELSE {hours} * 60 + {mins} END"
    )
    return (
        f"CASE WHEN REGEXP_FULL_MATCH({t}, {_q(ISO_INSTANT)}) THEN TRY_CAST(REPLACE(REPLACE("
        f"{base}, 'T', ' '), 't', ' ') AS TIMESTAMP) - TO_MINUTES({shift}) END"
    )


def strict_sql(expr: str, datatype: str) -> str:
    """SQL for the typed value of a text under the strict cast (NULL when it does not cast)."""
    dt = parse_datatype(datatype)
    t = f"TRIM(CAST({expr} AS VARCHAR))"
    if dt == "text":
        return f"CAST({expr} AS VARCHAR)"
    if dt == "integer":
        return (
            f"CASE WHEN REGEXP_FULL_MATCH({t}, {_q(INTEGER_RE)}) THEN TRY_CAST({t} AS BIGINT) END"
        )
    if dt.startswith("decimal"):
        p, sc = (int(x) for x in dt[len("decimal(") : -1].split(","))
        frac = f"(\\.[0-9]{{0,{sc}}})?" if sc else "(\\.)?"
        pattern = f"[+-]?0*[0-9]{{0,{p - sc}}}{frac}"
        return (
            f"CASE WHEN REGEXP_FULL_MATCH({t}, {_q(pattern)}) AND REGEXP_MATCHES({t}, '[0-9]') "
            f"THEN TRY_CAST({t} AS {sql_type(dt)}) END"
        )
    if dt == "date":
        return f"CASE WHEN REGEXP_FULL_MATCH({t}, {_q(DATE_RE)}) THEN TRY_CAST({t} AS DATE) END"
    if dt == "timestamp":
        return instant_sql(t)
    if dt == "boolean":
        yes = ", ".join(_q(x) for x in _TRUE)
        no = ", ".join(_q(x) for x in _FALSE)
        return f"CASE WHEN LOWER({t}) IN ({yes}) THEN TRUE WHEN LOWER({t}) IN ({no}) THEN FALSE END"
    raise ValueError(dt)  # pragma: no cover
