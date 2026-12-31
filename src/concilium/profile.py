"""Profile a raw file before writing an entity definition for it.

    concilium profile FILE [--sample N] [--examples K] [--json]

Deterministic: no model, no network, the same output for the same file. For each column it
counts how often it is filled, how many distinct values it has, the value lengths, the share that
parses as a date or timestamp, and the most common **format patterns** (each letter written
``A``, each digit ``9``, punctuation and spaces kept: ``LH1 4AB`` is ``AA9 9AA``). Then it
suggests, with a reason for each, which column is likely the record id, the source, the time a
record was observed, a business key, a pair of columns to match on when the key is missing, and
which columns look like a status. The suggestions are heuristics for a person to check, nothing
more (see ``suggest``).

No record values are shown, only counts and patterns, unless ``examples`` asks for up to that
many of each column's most common values (fine for synthetic data).

The file is read the way the engine reads one (``backend.DuckDBBackend.source_relation``): a
separate, short-lived connection runs only the reader for the given path, and the rows are copied
as text into an in-memory database opened with external access off; every statistic is SQL run
there. Work is bounded: above ``sample`` rows (default 100,000) a repeatable random sample of
that many rows is profiled, and the output says so.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .backend import DuckDBBackend, exact_file, quote_ident, quote_literal
from .sql import text_normal_form

DEFAULT_SAMPLE = 100_000
MAX_EXAMPLES = 20
SAMPLE_SEED = 7  # the sample is repeatable: the same file gives the same sample
TOP_PATTERNS = 5
PATTERN_WIDTH = 40  # a longer pattern is cut, with "..."
_PLAIN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Thresholds of the heuristics (see suggest)
DATE_SHARE = 0.9  # of the filled values parse as a date or timestamp
SOURCE_MAX_VALUES = 20
STATUS_MAX_VALUES = 10
LOW_CARDINALITY = 0.5  # distinct values per filled value, at most
KEY_DISTINCT = 0.5  # at least
KEY_UNIQUE_IN_SOURCE = 0.9  # of a source's values appear once in that source
CODE_DIGITS = 0.8  # of the values hold a digit
NAME_LETTERS, NAME_SPACES = 0.9, 0.3
CODE_SPACES = 0.5  # at most: a code is mostly one word
PAIR_FILLED, PAIR_MAX_LENGTH, PAIR_MIN_VALUES = 0.7, 20, 4
MAX_PAIRS = 3

_SOURCE_NAMES = re.compile(r"source|system|origin|feed|channel", re.I)
_TIME_NAMES = re.compile(r"updated|modified|changed|observed|as_of|timestamp|_at$|time", re.I)
_KEY_NAMES = re.compile(r"(^|_)(id|code|no|num|number|ref|key|sku|part)(_|$)|_id$|^id_", re.I)
_CONTACT_NAMES = re.compile(r"phone|tel|fax|mobile|e?mail", re.I)
_STATUS_NAMES = re.compile(r"status|state|verified|checked|confirmed", re.I)

_V = "NULLIF(TRIM({c}), '')"  # {c}: a quoted column name (quote_ident)

# The profile reads at most this many characters of a value (one more, to count the longer
# ones): the copy's memory stays bounded however long the values are. A small Parquet file can
# hold long values (dictionary encoding and compression make the file size a poor bound).
MAX_VALUE_CHARS = 1_000


def _v(col: str) -> str:
    return _V.format(c=quote_ident(col))


def _pattern_sql(expr: str) -> str:
    return f"regexp_replace(regexp_replace({expr}, '\\p{{L}}', 'A', 'g'), '[0-9]', '9', 'g')"


def _compact(expr: str) -> str:
    """Lower case, letters and digits only: ``FW-1001``, ``fw 1001`` and ``fw1001`` agree."""
    return f"NULLIF(REPLACE({text_normal_form(expr)}, ' ', ''), '')"


def _words(expr: str) -> str:
    """The engine's built-in text normal form (``sql.text_normal_form``), trimmed."""
    return f"NULLIF(TRIM({text_normal_form(expr)}), '')"


def _relation(path: Path) -> tuple[str, str]:
    lit = quote_literal(str(path))
    suffix = path.suffix.lower()
    if suffix in (".csv", ".tsv", ".txt"):
        return "CSV", f"read_csv({lit}, all_varchar = true, header = true)"
    if suffix == ".parquet":
        return "Parquet", f"read_parquet({lit})"
    if suffix in (".jsonl", ".ndjson", ".json"):
        return "JSON", f"read_json_auto({lit})"
    raise ValueError(f"cannot profile {str(path)!r}: not a CSV, Parquet or JSON file")


def _reader():
    import duckdb

    return duckdb.connect(
        ":memory:",
        config={
            "autoload_known_extensions": False,
            "autoinstall_known_extensions": False,
            "threads": 1,  # a seeded sample repeats only on one thread
        },
    )


def _row_count(reader, real: Path, rel: str) -> int:
    """The file's rows: for Parquet from its metadata, before any value is read."""
    if real.suffix.lower() == ".parquet":
        lit = quote_literal(str(real))
        return int(
            reader.execute(f"SELECT sum(num_rows) FROM parquet_file_metadata({lit})").fetchone()[0]
            or 0
        )
    return int(reader.execute(f"SELECT count(*) FROM {rel}").fetchone()[0])


def _check_rows(total: int, max_rows: int | None, name: str) -> None:
    if max_rows is not None and total > max_rows:
        raise ValueError(
            f"{name} has {total} rows, more than the {max_rows} this reader takes; nothing was read"
        )


def header_names(path: str | Path, *, within=None) -> list[str]:
    """The column names of a file, as the file has them; no value is read."""
    import duckdb

    p = Path(path)
    _relation(p)
    real = exact_file(p, within)
    _, rel = _relation(real)
    reader = _reader()
    try:
        return [d[0] for d in reader.execute(f"SELECT * FROM {rel} LIMIT 0").description]
    except duckdb.Error as e:
        first = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
        raise ValueError(f"cannot read {p.name}: {first}") from None
    finally:
        reader.close()


def measure(path: str | Path, columns, *, within=None, max_rows: int | None = None) -> dict:
    """The rows of a file and the longest value of each of ``columns`` it has, read in one
    streaming pass (no value is kept, nor returned): {"rows": n, "longest": {column: n}}. The
    MCP server checks a file with it before loading it. ``max_rows`` is checked first, from the
    Parquet metadata before any value is read."""
    import duckdb

    p = Path(path)
    _relation(p)
    real = exact_file(p, within)
    _, rel = _relation(real)
    reader = _reader()
    try:
        total = _row_count(reader, real, rel)
        _check_rows(total, max_rows, p.name)
        names = [d[0] for d in reader.execute(f"SELECT * FROM {rel} LIMIT 0").description]
        have = [c for c in dict.fromkeys(columns) if c in names]
        longest = {}
        if have:
            sel = ", ".join(
                f"max(length(CAST({quote_ident(c)} AS VARCHAR))) AS {quote_ident(c)}" for c in have
            )
            row = reader.execute(f"SELECT {sel} FROM {rel}").fetchone()
            longest = {c: int(n or 0) for c, n in zip(have, row, strict=True)}
    except duckdb.Error as e:
        first = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
        raise ValueError(f"cannot read {p.name}: {first}") from None
    finally:
        reader.close()
    return {"rows": total, "longest": longest}


def _read(
    path: Path,
    sample: int,
    within=None,
    max_rows: int | None = None,
    *,
    into: DuckDBBackend | None = None,
    table: str = "t",
    renames: dict[str, str] | None = None,
) -> tuple[DuckDBBackend, str, list[str], list[str], int, int]:
    """The file's rows (all, or a repeatable sample) copied as text into a secure in-memory
    database: (backend, format, columns, columns skipped, rows in the file, rows profiled).
    Each value is cut after MAX_VALUE_CHARS + 1 characters. ``into``: copy into this database
    (as ``table``) instead of a new one; it is left open on an error (its owner closes it).
    ``renames``: a dict to fill; then no column is skipped: one whose name is not plain is
    copied under a plain name (``plain_name``), and ``renames[plain] = original``."""
    import duckdb

    _relation(path)  # a known format, before the file is looked at
    real = exact_file(path, within)  # one regular file, never a pattern (see backend)
    fmt, rel = _relation(real)
    reader = _reader()
    db = into if into is not None else DuckDBBackend(None)
    owned = into is None
    tab = quote_ident(table)
    try:
        names = [d[0] for d in reader.execute(f"SELECT * FROM {rel} LIMIT 0").description]
        if renames is not None:
            originals = list(names)
            safe = plain_names(names)
            renames.update({n: o for n, o in zip(safe, originals, strict=True) if n != o})
            cols, skipped = safe, []
        else:
            originals = [c for c in names if _PLAIN.match(c)]
            cols, skipped = list(originals), [c for c in names if not _PLAIN.match(c)]
        if not cols:
            raise ValueError("the file has no columns with plain names")
        total = _row_count(reader, real, rel)
        _check_rows(total, max_rows, path.name)
        cut = MAX_VALUE_CHARS + 1
        sel = ", ".join(f"LEFT(CAST({_header(c)} AS VARCHAR), {cut})" for c in originals)
        query = f"SELECT {sel} FROM {rel}"
        if total > sample:
            query += f" USING SAMPLE reservoir({int(sample)} ROWS) REPEATABLE ({SAMPLE_SEED})"
        db.con.execute(
            f"CREATE TABLE {tab} AS SELECT "
            + ", ".join(f"CAST(NULL AS VARCHAR) AS {quote_ident(c)}" for c in cols)
            + " WHERE FALSE"
        )
        cur = reader.execute(query)
        while rows := cur.fetchmany(50_000):
            db.insert_rows(table, cols, rows)
    except duckdb.Error as e:
        if owned:
            db.con.close()
        first = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
        # only the first line: DuckDB's reader errors go on to quote the offending row
        raise ValueError(f"cannot read {path.name}: {first}") from None
    except BaseException:
        if owned:
            db.con.close()
        raise
    finally:
        reader.close()
    profiled = db.query(f"SELECT count(*) AS n FROM {tab}")[0]["n"]
    return db, fmt, cols, skipped, int(total), int(profiled)


def _header(name: str) -> str:
    """A column name as the file has it, double-quoted for the reader (any text: a quote in it
    is doubled, so it cannot end the name)."""
    return '"' + name.replace('"', '""') + '"'


_MF_PLAIN = re.compile(r"^[a-z][a-z0-9_]*[a-z0-9]$")


def _mf_plain(n: str) -> bool:
    """A plain name every layer takes, MetricFlow's included: lower-case letters, digits and
    single underscores, starting with a letter and ending with a letter or a digit."""
    return bool(_MF_PLAIN.match(n)) and "__" not in n


def plain_names(names: list[str]) -> list[str]:
    """A plain identifier for each column name, distinct: a plain name (``_mf_plain``) is kept;
    another is lower-cased with each run of other characters as one underscore (``Member No``
    -> ``member_no``, ``E-mail`` -> ``e_mail``, ``Signed_Up_On`` -> ``signed_up_on``), ``c_``
    before a leading digit, ``column_`` before a single letter, and a number after one that is
    taken."""
    out: list[str] = []
    taken = {n for n in names if _mf_plain(n)}
    for n in names:
        if _mf_plain(n):
            out.append(n)
            continue
        base = re.sub(r"[^a-z0-9]+", "_", n.lower()).strip("_") or "column"
        if base[0].isdigit():
            base = "c_" + base
        if len(base) == 1:
            base = "column_" + base
        name, k = base, 2
        while name in taken:
            name, k = f"{base}_{k}", k + 1
        taken.add(name)
        out.append(name)
    return out


def _column(
    db: DuckDBBackend, col: str, rows: int, examples: int, table: str = "t"
) -> dict[str, Any]:
    v = _v(col)
    t = quote_ident(table)
    s = db.query(
        f"SELECT count(v) AS filled, count(DISTINCT v) AS distinct_values, "
        f"min(length(v)) AS min_length, least(max(length(v)), {MAX_VALUE_CHARS}) AS max_length, "
        f"count(v) FILTER (WHERE length(v) > {MAX_VALUE_CHARS}) AS cut, "
        "count(v) FILTER (WHERE TRY_CAST(v AS TIMESTAMP) IS NOT NULL "
        "OR TRY_CAST(v AS DATE) IS NOT NULL) AS dates, "
        "count(v) FILTER (WHERE regexp_matches(v, '[0-9]')) AS with_digit, "
        "count(v) FILTER (WHERE regexp_matches(v, '\\p{L}')) AS with_letter, "
        "count(v) FILTER (WHERE regexp_matches(v, '\\s')) AS with_space, "
        "count(v) FILTER (WHERE TRY_CAST(v AS DOUBLE) IS NOT NULL) AS numbers, "
        f"count(DISTINCT {_pattern_sql('v')}) AS pattern_count "
        f"FROM (SELECT {v} AS v FROM {t})"
    )[0]
    filled = s["filled"]

    def share(n: int) -> float:
        return round(n / filled, 3) if filled else 0.0

    pats = db.query(
        f"SELECT {_pattern_sql('v')} AS pattern, count(*) AS n FROM (SELECT {v} AS v FROM {t}) "
        f"WHERE v IS NOT NULL GROUP BY pattern ORDER BY n DESC, pattern LIMIT {TOP_PATTERNS}"
    )
    out = {
        "column": col,
        "filled": filled,
        "fill_rate": round(filled / rows, 3) if rows else 0.0,
        "distinct": s["distinct_values"],
        "distinct_ratio": share(s["distinct_values"]),
        "min_length": s["min_length"],
        "max_length": s["max_length"],
        "longer_values": s["cut"],  # longer than MAX_VALUE_CHARS: profiled on their start
        "date_share": share(s["dates"]),
        "digit_share": share(s["with_digit"]),
        "letter_share": share(s["with_letter"]),
        "space_share": share(s["with_space"]),
        "number_share": share(s["numbers"]),
        "pattern_count": s["pattern_count"],
        "patterns": [
            {"pattern": _cut(p["pattern"]), "count": p["n"]} for p in pats if p["pattern"]
        ],
    }
    if examples:
        rows_ = db.query(
            f"SELECT v, count(*) AS n FROM (SELECT {v} AS v FROM {t}) WHERE v IS NOT NULL "
            f"GROUP BY v ORDER BY n DESC, v LIMIT {int(examples)}"
        )
        out["examples"] = [r["v"] for r in rows_]
    return out


def _cut(p: str) -> str:
    return p if len(p) <= PATTERN_WIDTH else p[:PATTERN_WIDTH] + "..."


def _across_sources(db: DuckDBBackend, exprs: list[str], src: str, table: str = "t") -> int:
    """How many values (or combinations) of ``exprs`` appear under two or more sources."""
    cols = ", ".join(f"{e} AS c{i}" for i, e in enumerate(exprs))
    keys = ", ".join(f"c{i}" for i in range(len(exprs)))
    present = " AND ".join(f"c{i} IS NOT NULL" for i in range(len(exprs)))
    return int(
        db.query(
            f"SELECT count(*) AS n FROM (SELECT {keys} FROM (SELECT {cols}, {_v(src)} AS src "
            f"FROM {quote_ident(table)}) WHERE {present} AND src IS NOT NULL GROUP BY {keys} "
            "HAVING count(DISTINCT src) > 1)"
        )[0]["n"]
    )


def _repeated_in_a_source(
    db: DuckDBBackend, exprs: list[str], src: str | None, table: str = "t"
) -> int:
    """How many values (or combinations) appear more than once within one source."""
    cols = ", ".join(f"{e} AS c{i}" for i, e in enumerate(exprs))
    keys = ", ".join(f"c{i}" for i in range(len(exprs)))
    present = " AND ".join(f"c{i} IS NOT NULL" for i in range(len(exprs)))
    s = _v(src) if src else "''"
    return int(
        db.query(
            f"SELECT count(*) AS n FROM (SELECT src, {keys} FROM (SELECT {cols}, {s} AS src "
            f"FROM {quote_ident(table)}) WHERE {present} GROUP BY src, {keys} HAVING count(*) > 1)"
        )[0]["n"]
    )


def _unique_in_source(db: DuckDBBackend, col: str, src: str | None, table: str = "t") -> float:
    s = _v(src) if src else "''"
    r = db.query(
        f"SELECT count(*) FILTER (WHERE n = 1) AS once, count(*) AS n FROM (SELECT count(*) AS n "
        f"FROM (SELECT {_v(col)} AS v, {s} AS src FROM {quote_ident(table)}) WHERE v IS NOT NULL GROUP BY src, v)"
    )[0]
    return round(r["once"] / r["n"], 3) if r["n"] else 0.0


def _n(n: int, what: str) -> str:
    return f"{n} {what}" + ("" if n == 1 else "s")


def _pct(x: float) -> str:
    return f"{round(100 * x)}%"


def suggest(
    db: DuckDBBackend, columns: list[dict], rows: int, table: str = "t"
) -> tuple[dict, list[str]]:
    """The heuristics, each suggestion with its reason; and notes. A suggestion is a starting
    point for a person, never a decision:

    - **record id**: filled on every row and unique.
    - **source**: filled on every row, 2 to 20 values, few values per row; a name like
      "source" or "system" comes first.
    - **observed at**: at least 90% of its values parse as dates or timestamps.
    - **business key**: a code (digits in at least 80% of the values, a space in at most half,
      and letters too or a fixed length of at least 5), mostly distinct, nearly unique within
      each source, and the same value found under two or more sources (as typed, or ignoring
      case and punctuation). A name that says phone or email is ranked last, with a warning.
    - **match pair**: a name-like column (letters, spaces, few digits, mostly distinct) with
      another short column of at least 4 values, where the same normalised combination is
      found under two or more sources; a combination found twice within one source is flagged
      as a possible look-alike. At most 3, the most found first.
    - **status-like**: 2 to 10 values, few values per row.
    """
    notes: list[str] = []
    out: dict[str, list[dict[str, Any]]] = {
        k: [] for k in ("record_id", "source", "observed_at", "business_keys", "match_pairs")
    }
    out["names"], out["status_like"] = [], []
    if not rows:
        return out, ["the file has no rows"]

    def low_card(c, most):
        return (
            2 <= c["distinct"] <= most
            and c["distinct_ratio"] <= LOW_CARDINALITY
            and c["date_share"] < DATE_SHARE
            and c["number_share"] < 0.9
        )

    ids = [
        c
        for c in columns
        if c["filled"] == rows and c["distinct"] == rows and c["date_share"] < DATE_SHARE
    ]
    ids.sort(key=lambda c: (not _KEY_NAMES.search(c["column"]), c["column"]))
    for c in ids[:2]:
        out["record_id"].append(
            {
                "column": c["column"],
                "reason": f"filled and unique on every row ({c['distinct']} of {rows})",
            }
        )
    record_id = ids[0]["column"] if ids else None
    if not ids:
        notes.append(
            "no column is filled and unique on every row: the records need an id of their own "
            "(add one, e.g. the source's name and the row's id in that source)"
        )

    srcs = [
        c
        for c in columns
        if c["fill_rate"] >= 0.99
        and c["column"] not in {x["column"] for x in ids[:1]}
        and (
            low_card(c, SOURCE_MAX_VALUES)
            or (_SOURCE_NAMES.search(c["column"]) and 2 <= c["distinct"] <= SOURCE_MAX_VALUES)
        )
    ]
    srcs.sort(key=lambda c: (not _SOURCE_NAMES.search(c["column"]), c["distinct"], c["column"]))
    named = bool(srcs) and bool(_SOURCE_NAMES.search(srcs[0]["column"]))
    for c in srcs[: 1 if named else 2]:
        hint = "; its name says source" if _SOURCE_NAMES.search(c["column"]) else ""
        out["source"].append(
            {
                "column": c["column"],
                "reason": f"filled on every row with only {c['distinct']} values{hint}",
            }
        )
    source = srcs[0]["column"] if srcs else None
    if not source:
        one = [c for c in columns if c["fill_rate"] >= 0.99 and c["distinct"] == 1]
        notes.append(
            "no column looks like a source (a few values, on every row): add one naming each "
            "row's system"
            + (f"; {one[0]['column']!r} has one value only (one system?)" if one else "")
        )

    times = [c for c in columns if c["filled"] and c["date_share"] >= DATE_SHARE]
    times.sort(key=lambda c: (not _TIME_NAMES.search(c["column"]), -c["fill_rate"], c["column"]))
    for c in times:
        reason = f"{_pct(c['date_share'])} of its values parse as dates or timestamps"
        if c["fill_rate"] < 1:
            reason += f"; filled on {_pct(c['fill_rate'])} of rows"
        out["observed_at"].append({"column": c["column"], "reason": reason})
    observed = times[0]["column"] if times else None
    if not times:
        notes.append(
            "no column parses as dates: most_recent cannot work until rows carry the time "
            "their source last changed them"
        )

    taken = {record_id, source, observed}
    for c in columns:
        name, d = c["column"], c
        if name in taken or not d["filled"]:
            continue
        code = (
            d["digit_share"] >= CODE_DIGITS
            and d["space_share"] <= CODE_SPACES
            and (d["letter_share"] >= 0.5 or (d["min_length"] == d["max_length"] >= 5))
        )
        if not code or d["distinct_ratio"] < KEY_DISTINCT or d["max_length"] > 40:
            continue
        unique = _unique_in_source(db, name, source, table)
        if unique < KEY_UNIQUE_IN_SOURCE:
            continue
        if source:
            raw = _across_sources(db, [_v(name)], source, table)
            compact = _across_sources(db, [_compact(_v(name))], source, table)
            if not compact:
                continue
            reason = (
                f"a code ({_n(d['pattern_count'], 'format pattern')}), {_pct(unique)} unique within "
                f"each source, and {_n(compact, 'value')} found under two or more sources"
            )
            if compact > raw:
                reason += (
                    f" ({compact - raw} of them only ignoring case and punctuation: "
                    "compare it normalised too)"
                )
        else:
            if d["distinct"] == d["filled"]:
                continue
            compact = d["filled"] - d["distinct"]
            reason = f"a code, and some values repeat ({d['distinct']} distinct in {d['filled']})"
        if d["fill_rate"] < 1:
            reason += (
                f"; filled on {_pct(d['fill_rate'])} of rows: rows without it need a rule for "
                "a missing key"
            )
        if _CONTACT_NAMES.search(name):
            reason += (
                "; its name says contact detail: different things can share one, so it is a "
                "weak key"
            )
        out["business_keys"].append(
            {
                "column": name,
                "reason": reason,
                "_rank": (bool(_CONTACT_NAMES.search(name)), not _KEY_NAMES.search(name), -compact),
            }
        )
    out["business_keys"].sort(key=lambda k: (k.pop("_rank"), k["column"]))
    keys = {k["column"] for k in out["business_keys"]}

    names = [
        c
        for c in columns
        if c["column"] not in taken | keys
        and c["filled"]
        and c["letter_share"] >= NAME_LETTERS
        and c["digit_share"] < 0.5
        and c["space_share"] >= NAME_SPACES
        and c["distinct_ratio"] >= KEY_DISTINCT
        and c["max_length"] > 5
    ]
    for c in names:
        out["names"].append(
            {
                "column": c["column"],
                "reason": f"name-like: letters and spaces, {_pct(c['distinct_ratio'])} distinct; "
                "compare it normalised (alone, a candidate rule for possible duplicates)",
            }
        )
    pairs = []
    if source:
        for n in names:
            for c in columns:
                other = c["column"]
                if (
                    other in taken
                    or other == n["column"]
                    or other in {x["column"] for x in names}
                    or c["fill_rate"] < PAIR_FILLED
                    or c["distinct"] < PAIR_MIN_VALUES
                    or (c["max_length"] or 0) > PAIR_MAX_LENGTH
                    or c["date_share"] >= DATE_SHARE
                ):
                    continue
                exprs = [_words(_v(n["column"])), _words(_v(other))]
                found = _across_sources(db, exprs, source, table)
                if not found:
                    continue
                twice = _repeated_in_a_source(db, exprs, source, table)
                reason = (
                    f"{_n(found, 'combination')} of the two, normalised, found under two or more "
                    "sources: together they may join rows with no key (when_key_missing)"
                )
                if twice:
                    reason += (
                        f"; {_n(twice, 'combination')} found twice within one source: "
                        "look-alikes may share them"
                    )
                pairs.append(
                    {"columns": [n["column"], other], "reason": reason, "_n": (-found, twice)}
                )
    pairs.sort(key=lambda p: (p.pop("_n"), p["columns"]))
    out["match_pairs"] = pairs[:MAX_PAIRS]

    status = [c for c in columns if c["column"] not in taken and low_card(c, STATUS_MAX_VALUES)]
    status.sort(key=lambda c: (not _STATUS_NAMES.search(c["column"]), c["distinct"], c["column"]))
    for c in status:
        out["status_like"].append(
            {
                "column": c["column"],
                "reason": f"only {c['distinct']} values: a status (which values mean checked?) "
                "or a category",
            }
        )
    for c in columns:
        if 0 < c["fill_rate"] < 1 and c["date_share"] >= DATE_SHARE and c["column"] == observed:
            notes.append(f"{c['column']!r} is missing on some rows: most_recent skips those")
        if c["filled"] and c["date_share"] and DATE_SHARE > c["date_share"] >= 0.5:
            notes.append(
                f"{c['column']!r}: {_pct(c['date_share'])} parse as dates; the rest have "
                "another format (see its patterns)"
            )
    return out, notes


def profile_file(
    path: str | Path,
    *,
    sample: int = DEFAULT_SAMPLE,
    examples: int = 0,
    within=None,
    max_rows: int | None = None,
) -> dict[str, Any]:
    """Profile a CSV, Parquet or JSON (lines) file: per-column statistics and suggestions
    with reasons (see the module text and ``suggest``). ``within``: directories the file must
    be in (checked right before it is read). ``max_rows``: refuse a file with more rows (for
    Parquet known from its metadata, before any value is read). A value is profiled on its
    first MAX_VALUE_CHARS characters; ``longer_values`` counts the longer ones."""
    if not isinstance(sample, int) or sample < 1:
        raise ValueError("sample: a whole number of rows, at least 1")
    if not isinstance(examples, int) or not 0 <= examples <= MAX_EXAMPLES:
        raise ValueError(f"examples: 0 to {MAX_EXAMPLES}")
    p = Path(path)
    db, fmt, cols, skipped, total, rows = _read(p, sample, within, max_rows)
    try:
        return profile_table(db, "t", path, fmt, cols, skipped, total, rows, examples)
    finally:
        db.con.close()


def profile_table(
    db: DuckDBBackend,
    table: str,
    path,
    fmt: str,
    cols: list[str],
    skipped: list[str],
    total: int,
    rows: int,
    examples: int = 0,
    renames: dict[str, str] | None = None,
) -> dict[str, Any]:
    """The profile of a file already read into ``table`` (``_read``); see ``profile_file``.
    ``renames``: plain column names given to columns whose names were not plain."""
    columns = [_column(db, c, rows, examples, table) for c in cols]
    suggestions, notes = suggest(db, columns, rows, table)
    long = [c["column"] for c in columns if c["longer_values"]]
    if long:
        notes.insert(
            0,
            f"{', '.join(long)}: some values are longer than {MAX_VALUE_CHARS} characters; "
            "they were profiled on their start (see longer_values)",
        )
    if skipped:
        notes.insert(
            0,
            f"{len(skipped)} column(s) without a plain name (letters, digits, underscores) are "
            "not profiled, and a definition cannot use them: rename them first",
        )
    if renames:
        named = ", ".join(f"{o!r} as {n}" for n, o in renames.items())
        notes.insert(0, f"columns without a plain name are profiled under one: {named}")
    return {
        "file": str(path),
        "format": fmt,
        "rows": total,
        "profiled_rows": rows,
        "sample": (
            {"rows": rows, "method": f"repeatable random sample (reservoir, seed {SAMPLE_SEED})"}
            if total > rows
            else None
        ),
        "values_shown": bool(examples),
        "columns": columns,
        "skipped_columns": skipped,
        "renamed_columns": dict(renames or {}),
        "suggestions": suggestions,
        "notes": notes,
    }


def format_profile(p: dict[str, Any]) -> str:
    """The profile as a plain table and a list of suggestions, for a person."""
    lines = []
    if p["sample"]:
        size = f"{p['rows']} rows; profiled {p['profiled_rows']}, a {p['sample']['method']}"
    else:
        size = f"{p['rows']} rows, all profiled"
    lines.append(f"Profile of {p['file']} ({p['format']}): {size}.")
    if p["values_shown"]:
        lines.append("Examples of values are shown (--examples). Use synthetic data only.")
    else:
        lines.append(
            "No values are shown, only counts and format patterns (A a letter, 9 a digit)."
        )
    lines.append("")
    head = ["column", "filled", "distinct", "length", "dates", "top patterns"]
    body = []
    for c in p["columns"]:
        length = "-" if c["min_length"] is None else f"{c['min_length']}-{c['max_length']}"
        length += "+" if c.get("longer_values") else ""
        pats = ", ".join(f"{x['pattern']} ({x['count']})" for x in c["patterns"][:3])
        if c["pattern_count"] > 3:
            pats += f", +{c['pattern_count'] - 3} more"
        body.append(
            [
                c["column"],
                _pct(c["fill_rate"]),
                f"{c['distinct']} ({c['distinct_ratio']:.2f})",
                length,
                _pct(c["date_share"]) if c["date_share"] else "-",
                pats or "-",
            ]
        )
    widths = [max(len(h), *(len(r[i]) for r in body)) for i, h in enumerate(head)]
    for row in [head, ["-" * w for w in widths], *body]:
        lines.append(
            "  " + "  ".join(x.ljust(w) for x, w in zip(row, widths, strict=True)).rstrip()
        )
    if p["values_shown"]:
        lines.append("")
        lines.append("Most common values:")
        for c in p["columns"]:
            lines.append(f"  {c['column']}: " + ", ".join(repr(v) for v in c.get("examples", [])))
    lines.append("")
    lines.append("Suggestions (heuristics: a person checks each one):")
    labels = [
        ("record_id", "record id"),
        ("source", "source"),
        ("observed_at", "observed at"),
        ("business_keys", "business key"),
        ("match_pairs", "match pair"),
        ("names", "name"),
        ("status_like", "status-like"),
    ]
    s = p["suggestions"]
    for key, label in labels:
        if not s[key]:
            lines.append(f"  {label + ':':14} none found")
        for item in s[key]:
            what = " + ".join(item["columns"]) if "columns" in item else item["column"]
            lines.append(f"  {label + ':':14} {what}: {item['reason']}")
    if p["notes"]:
        lines.append("")
        lines.append("Notes:")
        lines.extend(f"  - {n}" for n in p["notes"])
    return "\n".join(lines)
