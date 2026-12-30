"""The datatypes of a model, and the strict casts that decide whether a text is one.

A model's attributes and checks use only these datatypes: ``text``, ``integer``,
``decimal(p,s)`` with 1 <= p <= 38 and 0 <= s <= p, ``date``, ``timestamp`` and ``boolean``. A
text casts to one only plainly, never by guessing:

- **integer**: optional sign and digits (``12``, ``-0``), within 64 bits; not ``12.0``, ``1e3``;
- **decimal(p,s)**: optional sign, digits, an optional point and digits (``.5`` too), with at
  most p - s digits before the point (leading zeros aside) and at most s after it; no rounding,
  no exponent, no ``nan`` or ``inf``;
- **date**: ISO 8601 ``YYYY-MM-DD``, a real day (not ``2026-1-5``, ``2026-02-30``, ``infinity``);
- **timestamp**: ISO 8601 ``YYYY-MM-DDThh:mm[:ss[.ffffff]]`` (``T`` or a space), hours 00-23,
  with an optional offset ``Z``, ``+hh``, ``+hhmm`` or ``+hh:mm``: a time with an offset is
  converted to UTC; one without is taken as written. Refused: ``24:00``, seconds 60, more than 6
  fractional digits, ``epoch``, ``infinity``, a zone name (``UTC``);
- **boolean**: ``true``/``false``, ``t``/``f``, ``yes``/``no``, ``y``/``n``, ``1``/``0``, in any
  case.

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

DATE_RE = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"
TIMESTAMP_RE = (
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}[T ]([01][0-9]|2[0-3]):[0-5][0-9]"
    r"(:[0-5][0-9](\.[0-9]{1,6})?)?(Z|[+-]([01][0-9]|2[0-3])(:?[0-5][0-9])?)?$"
)
INTEGER_RE = r"^[+-]?[0-9]+$"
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


def strict_sql(expr: str, datatype: str) -> str:
    """SQL for the typed value of a text under the strict cast (NULL when it does not cast)."""
    dt = parse_datatype(datatype)
    t = f"TRIM(CAST({expr} AS VARCHAR))"
    if dt == "text":
        return f"CAST({expr} AS VARCHAR)"
    if dt == "integer":
        return (
            f"CASE WHEN regexp_full_match({t}, {_q(INTEGER_RE)}) THEN TRY_CAST({t} AS BIGINT) END"
        )
    if dt.startswith("decimal"):
        p, sc = (int(x) for x in dt[len("decimal(") : -1].split(","))
        whole = f"ltrim(regexp_extract({t}, '^[+-]?([0-9]*)', 1), '0')"
        frac = f"regexp_extract({t}, '\\.([0-9]*)$', 1)"
        return (
            f"CASE WHEN regexp_full_match({t}, {_q(NUMBER_RE)}) AND length({whole}) <= {p - sc} "
            f"AND length({frac}) <= {sc} THEN TRY_CAST({t} AS DECIMAL({p},{sc})) END"
        )
    if dt == "date":
        return f"CASE WHEN regexp_full_match({t}, {_q(DATE_RE)}) THEN TRY_CAST({t} AS DATE) END"
    if dt == "timestamp":
        local = (
            f"TRY_CAST(substr({t}, 1, 10) || ' ' || "
            f"regexp_extract({t}, '^.{{10}}[T ]([0-9:.]+)', 1) AS TIMESTAMP)"
        )
        off = f"regexp_extract({t}, '([+-][0-9:]+)$', 1)"
        digits = f"replace(substr({off}, 2), ':', '')"
        minutes = (
            f"CASE WHEN {off} = '' THEN 0 ELSE (CASE WHEN left({off}, 1) = '-' THEN -1 ELSE 1 "
            f"END) * (CAST(substr({digits}, 1, 2) AS INTEGER) * 60 + CASE WHEN "
            f"length({digits}) = 4 THEN CAST(substr({digits}, 3, 2) AS INTEGER) ELSE 0 END) END"
        )
        return (
            f"CASE WHEN regexp_full_match({t}, {_q(TIMESTAMP_RE)}) "
            f"THEN {local} - to_minutes(CAST({minutes} AS BIGINT)) END"
        )
    if dt == "boolean":
        yes = ", ".join(_q(x) for x in _TRUE)
        no = ", ".join(_q(x) for x in _FALSE)
        return f"CASE WHEN lower({t}) IN ({yes}) THEN TRUE WHEN lower({t}) IN ({no}) THEN FALSE END"
    raise ValueError(dt)  # pragma: no cover
