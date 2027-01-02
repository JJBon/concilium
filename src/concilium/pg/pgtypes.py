"""PostgreSQL types on the wire: OIDs, and values in text and binary format.

The metric tables' logical types (``concilium.metrics.ColumnType``) map to text, bigint,
numeric, double precision, date, timestamp and boolean. The catalog answers also send oid,
name, char, smallint, integer, real and one-dimensional arrays of them.
"""

from __future__ import annotations

import datetime as dt
import math
import re
import struct
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from .errors import INVALID_DATETIME, INVALID_PARAMETER, PgError

BOOL, BYTEA, CHAR, NAME, INT8, INT2, INT2VECTOR, INT4 = 16, 17, 18, 19, 20, 21, 22, 23
TEXT, OID, OIDVECTOR, FLOAT4, FLOAT8, UNKNOWN = 25, 26, 30, 700, 701, 705
BPCHAR, VARCHAR, DATE, TIME, TIMESTAMP, TIMESTAMPTZ = 1042, 1043, 1082, 1083, 1114, 1184
INTERVAL, NUMERIC, UUID = 1186, 1700, 2950
BOOL_ARRAY, INT2_ARRAY, INT4_ARRAY, TEXT_ARRAY, INT8_ARRAY = 1000, 1005, 1007, 1009, 1016
FLOAT8_ARRAY, OID_ARRAY, VARCHAR_ARRAY, NAME_ARRAY, CHAR_ARRAY = 1022, 1028, 1015, 1003, 1002

TYPLEN = {
    BOOL: 1, CHAR: 1, NAME: 64, INT8: 8, INT2: 2, INT4: 4, OID: 4, FLOAT4: 4, FLOAT8: 8,
    DATE: 4, TIME: 8, TIMESTAMP: 8, TIMESTAMPTZ: 8, INTERVAL: 16, UUID: 16,
}  # fmt: skip

# element type of each array type the gateway sends
ARRAY_ELEMENT = {
    BOOL_ARRAY: BOOL, INT2_ARRAY: INT2, INT4_ARRAY: INT4, TEXT_ARRAY: TEXT, INT8_ARRAY: INT8,
    FLOAT8_ARRAY: FLOAT8, OID_ARRAY: OID, VARCHAR_ARRAY: VARCHAR, NAME_ARRAY: NAME,
    CHAR_ARRAY: CHAR, INT2VECTOR: INT2, OIDVECTOR: OID,
}  # fmt: skip
ARRAY_OF = {v: k for k, v in ARRAY_ELEMENT.items() if k not in (INT2VECTOR, OIDVECTOR)}

# the logical types of concilium.metrics
COLUMN_TYPE_OID = {
    "text": TEXT, "integer": INT8, "decimal": NUMERIC, "float": FLOAT8, "date": DATE,
    "timestamp": TIMESTAMP, "boolean": BOOL,
}  # fmt: skip

# PostgreSQL's names for the types a CAST may name, to OIDs
CAST_TYPES = {
    "timestamp": TIMESTAMP, "timestamp without time zone": TIMESTAMP,
    "timestamptz": TIMESTAMPTZ, "timestamp with time zone": TIMESTAMPTZ,
    "date": DATE, "text": TEXT, "varchar": VARCHAR, "character varying": VARCHAR,
    "numeric": NUMERIC, "decimal": NUMERIC, "double precision": FLOAT8, "double": FLOAT8,
    "float8": FLOAT8, "float": FLOAT8, "real": FLOAT4, "float4": FLOAT4, "bigint": INT8,
    "int8": INT8, "integer": INT4, "int": INT4, "int4": INT4, "smallint": INT2, "int2": INT2,
    "boolean": BOOL, "bool": BOOL,
}  # fmt: skip

PG_EPOCH_DATE = dt.date(2000, 1, 1)
PG_EPOCH = dt.datetime(2000, 1, 1)


@dataclass(frozen=True)
class Field:
    """A column of a result as RowDescription describes it."""

    name: str
    oid: int
    typmod: int = -1
    table_oid: int = 0
    attnum: int = 0

    @property
    def typlen(self) -> int:
        return TYPLEN.get(self.oid, -1)


# ----------------------------------------------------------------------------- text format


def _float_text(v: float) -> str:
    if math.isnan(v):
        return "NaN"
    if math.isinf(v):
        return "Infinity" if v > 0 else "-Infinity"
    return repr(float(v))


def _array_item(x: Any, elem: int) -> str:
    if x is None:
        return "NULL"
    s = text_value(x, elem)
    if s == "" or re.search(r'[\s,{}"\\]', s) or s.upper() == "NULL":
        return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return s


def text_value(v: Any, oid: int) -> str:
    """A value in PostgreSQL's text output format (DateStyle ISO)."""
    if isinstance(v, bool):
        return "t" if v else "f"
    if oid in ARRAY_ELEMENT and isinstance(v, (list, tuple)):
        if oid in (INT2VECTOR, OIDVECTOR):
            return " ".join(str(int(x)) for x in v)
        elem = ARRAY_ELEMENT[oid]
        return "{" + ",".join(_array_item(x, elem) for x in v) + "}"
    if isinstance(v, dt.datetime):
        if v.tzinfo is not None:
            v = v.astimezone(dt.UTC).replace(tzinfo=None)
        if oid == DATE:
            return v.date().isoformat()
        s = v.isoformat(sep=" ")
        return s + "+00" if oid == TIMESTAMPTZ else s
    if isinstance(v, dt.date):
        if oid in (TIMESTAMP, TIMESTAMPTZ):
            return v.isoformat() + " 00:00:00" + ("+00" if oid == TIMESTAMPTZ else "")
        return v.isoformat()
    if isinstance(v, dt.time):
        return v.isoformat()
    if isinstance(v, float):
        return _float_text(v)
    if isinstance(v, Decimal):
        if v.is_nan():
            return "NaN"
        if v.is_infinite():
            return "Infinity" if v > 0 else "-Infinity"
        return format(v, "f")
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "\\x" + bytes(v).hex()
    if isinstance(v, (list, tuple)):
        return "{" + ",".join(_array_item(x, TEXT) for x in v) + "}"
    if oid == BOOL and isinstance(v, int):
        return "t" if v else "f"
    return str(v)


# ----------------------------------------------------------------------------- binary format


def _numeric_binary(v: Decimal) -> bytes:
    """PostgreSQL's binary numeric: base-10000 digits, weight, sign, display scale."""
    if v.is_nan():
        return struct.pack("!hhHH", 0, 0, 0xC000, 0)
    if v.is_infinite():
        return struct.pack("!hhHH", 0, 0, 0xD000 if v > 0 else 0xF000, 0)
    sign = 0x4000 if v.is_signed() and v != 0 else 0
    v = abs(v)
    exponent = v.as_tuple().exponent
    dscale = max(0, -exponent) if isinstance(exponent, int) else 0
    ip, _, fp = format(v, "f").partition(".")
    ip = ip.lstrip("0")
    ip = ip.zfill((len(ip) + 3) // 4 * 4) if ip else ""
    fp = fp + "0" * ((4 - len(fp) % 4) % 4)
    groups = [int(ip[i : i + 4]) for i in range(0, len(ip), 4)]
    weight = len(groups) - 1
    groups += [int(fp[i : i + 4]) for i in range(0, len(fp), 4)]
    while groups and groups[0] == 0:
        groups.pop(0)
        weight -= 1
    while groups and groups[-1] == 0:
        groups.pop()
    if not groups:
        weight, sign = 0, 0
    return struct.pack(f"!hhHH{len(groups)}H", len(groups), weight, sign, dscale, *groups)


def _timestamp_binary(v: Any) -> bytes:
    if isinstance(v, dt.date) and not isinstance(v, dt.datetime):
        v = dt.datetime(v.year, v.month, v.day)
    if v.tzinfo is not None:
        v = v.astimezone(dt.UTC).replace(tzinfo=None)
    d = v - PG_EPOCH
    return struct.pack("!q", (d.days * 86400 + d.seconds) * 1_000_000 + d.microseconds)


def _array_binary(v: Any, oid: int) -> bytes:
    elem = ARRAY_ELEMENT[oid]
    items = list(v)
    if not items:
        return struct.pack("!iiI", 0, 0, elem)
    has_null = any(x is None for x in items)
    out = [struct.pack("!iiIii", 1, 1 if has_null else 0, elem, len(items), 1)]
    for x in items:
        if x is None:
            out.append(struct.pack("!i", -1))
        else:
            b = binary_value(x, elem)
            out.append(struct.pack("!i", len(b)) + b)
    return b"".join(out)


def binary_value(v: Any, oid: int) -> bytes:
    """A value in PostgreSQL's binary format for ``oid``."""
    if oid == BOOL:
        return b"\x01" if v else b"\x00"
    if oid == INT2:
        return struct.pack("!h", int(v))
    if oid == INT4:
        return struct.pack("!i", int(v))
    if oid == OID:
        return struct.pack("!I", int(v))
    if oid == INT8:
        return struct.pack("!q", int(v))
    if oid == FLOAT4:
        return struct.pack("!f", float(v))
    if oid == FLOAT8:
        return struct.pack("!d", float(v))
    if oid == NUMERIC:
        return _numeric_binary(v if isinstance(v, Decimal) else Decimal(str(v)))
    if oid == DATE:
        if isinstance(v, dt.datetime):
            v = v.date()
        return struct.pack("!i", (v - PG_EPOCH_DATE).days)
    if oid in (TIMESTAMP, TIMESTAMPTZ):
        return _timestamp_binary(v)
    if oid == CHAR:
        return str(v).encode()[:1]
    if oid == BYTEA:
        return bytes(v)
    if oid in ARRAY_ELEMENT and oid not in (INT2VECTOR, OIDVECTOR):
        return _array_binary(v, oid)
    # text, varchar, name, bpchar, unknown: the UTF-8 text is the binary form
    return text_value(v, oid).encode()


def binary_supported(oid: int) -> bool:
    """Whether the gateway can send ``oid`` in binary (else it refuses a binary result)."""
    return oid in (
        BOOL, INT2, INT4, OID, INT8, FLOAT4, FLOAT8, NUMERIC, DATE, TIMESTAMP, TIMESTAMPTZ,
        CHAR, BYTEA, TEXT, VARCHAR, NAME, BPCHAR, UNKNOWN,
    ) or (oid in ARRAY_ELEMENT and oid not in (INT2VECTOR, OIDVECTOR))  # fmt: skip


def encode(v: Any, oid: int, fmt: int) -> bytes:
    return binary_value(v, oid) if fmt == 1 else text_value(v, oid).encode()


# ----------------------------------------------------------------------------- parameters

_ZONED = re.compile(
    r"(\d{4}-\d{2}-\d{2})(?:[ T](\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?))?\s*"
    r"(Z|[+-]\d{2}(?::?\d{2})?)?"
)


def parse_timestamp(s: str) -> dt.date | dt.datetime | None:
    """'2026-06-01', '2026-06-01 10:00:00.5', '2026-06-01 00:00:00+02', '2026-06-01 +00'
    (pgjdbc's unspecified date): a date, a naive UTC datetime, or None."""
    m = _ZONED.fullmatch(s.strip())
    if not m:
        return None
    day, clock, zone = m.groups()
    try:
        when = dt.datetime.fromisoformat(f"{day} {clock or '00:00:00'}")
    except ValueError:
        return None
    if zone:
        z = "+00:00" if zone == "Z" else zone
        if ":" not in z:
            z = f"{z[:3]}:{z[3:5] or '00'}"
        when = dt.datetime.fromisoformat(when.isoformat() + z).astimezone(dt.UTC)
        when = when.replace(tzinfo=None)
    if clock is None and when.time() == dt.time():
        return when.date()
    return when


def decode_param(raw: bytes | None, oid: int, fmt: int) -> Any:
    """A Bind parameter as a Python value, by its declared type (0: unspecified)."""
    if raw is None:
        return None
    try:
        if fmt == 0:
            s = raw.decode("utf-8")
            if oid in (0, UNKNOWN, DATE, TIMESTAMP, TIMESTAMPTZ):
                when = parse_timestamp(s)
                if when is not None:
                    if oid == DATE and isinstance(when, dt.datetime):
                        return when.date()
                    if oid in (TIMESTAMP, TIMESTAMPTZ) and not isinstance(when, dt.datetime):
                        return dt.datetime(when.year, when.month, when.day)
                    return when
                if oid in (DATE, TIMESTAMP, TIMESTAMPTZ):
                    raise PgError(f'invalid input syntax for type date: "{s}"', INVALID_DATETIME)
                return s
            if oid in (INT2, INT4, INT8, OID):
                return int(s)
            if oid in (FLOAT4, FLOAT8):
                return float(s)
            if oid == NUMERIC:
                return Decimal(s)
            if oid == BOOL:
                return s.strip().lower() in ("t", "true", "1", "on", "yes", "y")
            return s
        if oid == INT2:
            return struct.unpack("!h", raw)[0]
        if oid == INT4:
            return struct.unpack("!i", raw)[0]
        if oid == OID:
            return struct.unpack("!I", raw)[0]
        if oid == INT8:
            return struct.unpack("!q", raw)[0]
        if oid == FLOAT8:
            return struct.unpack("!d", raw)[0]
        if oid == FLOAT4:
            return struct.unpack("!f", raw)[0]
        if oid == BOOL:
            return raw != b"\x00"
        if oid == DATE:
            return PG_EPOCH_DATE + dt.timedelta(days=struct.unpack("!i", raw)[0])
        if oid in (TIMESTAMP, TIMESTAMPTZ):
            return PG_EPOCH + dt.timedelta(microseconds=struct.unpack("!q", raw)[0])
        if oid == NUMERIC:
            return _numeric_from_binary(raw)
        if oid in (TEXT, VARCHAR, NAME, BPCHAR, UNKNOWN, 0):
            return raw.decode("utf-8")
    except (ValueError, struct.error, InvalidOperation, UnicodeDecodeError, OverflowError):
        raise PgError(f"invalid value for a parameter of type {oid}", INVALID_PARAMETER) from None
    raise PgError(f"binary parameters of type {oid} are not supported", INVALID_PARAMETER)


def _numeric_from_binary(raw: bytes) -> Decimal:
    n, weight, sign, dscale = struct.unpack("!hhHH", raw[:8])
    if sign == 0xC000:
        return Decimal("NaN")
    digits = struct.unpack(f"!{n}H", raw[8 : 8 + 2 * n])
    v = Decimal(0)
    for i, d in enumerate(digits):
        v += Decimal(d) * (Decimal(10000) ** (weight - i))
    v = v.quantize(Decimal(1).scaleb(-dscale)) if dscale else v.to_integral_value()
    return -v if sign == 0x4000 else v


@dataclass
class Result:
    """A statement's answer: its columns (None for a command with no rows), rows and tag."""

    fields: list[Field] | None
    rows: list[tuple] | None = None
    tag: str = ""
    report: dict[str, str] | None = None  # ParameterStatus to send (after SET)

    def __post_init__(self) -> None:
        if self.rows is None:
            self.rows = []
        if not self.tag:
            self.tag = f"SELECT {len(self.rows)}" if self.fields is not None else "OK"
