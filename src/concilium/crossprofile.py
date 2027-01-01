"""Profile several files together, before modelling them as a Data Vault.

    concilium profile FILE FILE... [--sample N] [--examples K] [--json]

Each file is profiled as ``concilium profile`` does (``profile.profile_file``), and then, across
the files:

- **shapes and datatypes** of each column: a date or timestamp, an integer, a decimal (with its
  digits and scale), an email, a code, a name, a category or other text;
- **candidate unique row ids**: a column, or a pair of columns, filled and unique on every row;
  when the pair is an id and a time, the rows are **versions** of a record, and the columns
  that changed between versions, and which change together, are counted;
- **inclusion dependencies**: of the distinct values of column X in file A, how many are found
  among the values of column Y in file B, compared in the engine's text normal form (lower case,
  punctuation as spaces), with how many were found only in that form and not as typed; and the
  share of A's rows whose value is found. Two id-like columns (codes, whole numbers) are also
  compared in the identifier normal form (letters and digits only, upper case:
  ``sql.ident_sql``); where it finds more values, the inclusion is counted in it
  (``form = "id"``, with how many were found only so). Where a column's values are found in
  several files, the share found in any of them;
- **what one row may be**: the smallest sets of up to three columns (codes, emails, dates,
  key-named whole numbers; not the record id) that no two current rows share, among the rows
  that have them all (``unique_sets``);
- **pairs found together**: a name-like column and another column whose combination, normalised,
  is found in two files (a rule for rows without a key).

Counts and ratios only: no record value is in the output unless ``examples`` asks for some (in
the per-file profiles; synthetic data only). Deterministic, no model, no network: the files are
read the way ``profile`` reads one (a short-lived reader for each path, the rows copied as text
into an in-memory database with external access off), each into its own table.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from .backend import DuckDBBackend, quote_ident, quote_literal
from .datatypes import NUMBER_RE, decimal_for, strict_sql
from .profile import (
    _KEY_NAMES,
    CODE_DIGITS,
    CODE_SPACES,
    DATE_SHARE,
    DEFAULT_SAMPLE,
    MAX_EXAMPLES,
    NAME_LETTERS,
    NAME_SPACES,
    _pct,
    _read,
    _v,
    _words,
    format_profile,
    profile_table,
)
from .sql import ASCII_RE, ident_ascii_sql, ident_sql

MAX_FILES = 20
MIN_FOUND = 2  # an inclusion is reported when at least this many values are found
NUMBER_SHARE = 0.98  # of the filled values parse as numbers: a numeric column
CATEGORY_VALUES = 10
MAX_ROW_ID_COLUMNS = 12  # columns tried in pairs for a unique row id
# what one row is: at most this many columns tried, in sets of at most this many, filled on at
# least this share of the current rows
MAX_GRAIN_COLUMNS, MAX_GRAIN_SIZE, GRAIN_FILLED = 8, 3, 0.5
SHAPES = ("date", "email", "decimal", "code", "integer", "name", "category", "text")
# shapes compared with each other for inclusions (an id may be a code or a whole number)
_COMPARABLE = {"code": "id", "integer": "id", "email": "email", "name": "name", "text": "text"}
_KINDS = ("id", "email", "name", "text")
MAX_COLUMN_PAIRS = 2000  # pairs of columns compared across all the files, the likeliest first
MAX_TOGETHER = 4  # columns tried with a name, per pair of files
# the phase 2 engine keeps at most this many digits after and before the point
ENGINE_SCALE, ENGINE_DIGITS = 18, 20
_PLAIN_NAME = re.compile(r"[^a-z0-9_]+")


def source_name(path: Path, taken: set[str]) -> str:
    """A plain name for a file: its stem, lower case, other characters as underscores."""
    base = _PLAIN_NAME.sub("_", path.stem.lower()).strip("_") or "file"
    if base[0].isdigit():
        base = "f_" + base
    name, n = base, 2
    while name in taken:
        name, n = f"{base}_{n}", n + 1
    taken.add(name)
    return name


def _extras(db: DuckDBBackend, table: str, col: str) -> dict[str, Any]:
    """Shares under the strict casts of ``datatypes`` (a datatype is given only when every
    filled value casts), and the digits of the numbers."""
    v = _v(col)
    number = f"regexp_full_match(v, {quote_literal(NUMBER_RE)})"
    r = db.query(
        "SELECT count(v) AS filled, "
        f"count(v) FILTER (WHERE {strict_sql('v', 'integer')} IS NOT NULL) AS integers, "
        f"count(v) FILTER (WHERE {number}) AS numbers, "
        f"count(v) FILTER (WHERE {number} AND contains(v, '.')) AS decimals, "
        "count(v) FILTER (WHERE regexp_matches(v, '^[^@\\s]+@[^@\\s]+$')) AS emails, "
        f"count(v) FILTER (WHERE {strict_sql('v', 'date')} IS NOT NULL) AS dates, "
        f"count(v) FILTER (WHERE {strict_sql('v', 'timestamp')} IS NOT NULL) AS timestamps, "
        "max(length(ltrim(regexp_extract(v, '^[+-]?([0-9]*)', 1), '0'))) FILTER "
        f"(WHERE {number}) AS int_digits, "
        f"max(length(regexp_extract(v, '\\.([0-9]*)$', 1))) FILTER (WHERE {number}) AS scale, "
        f"min(length(i)) FILTER (WHERE a) AS id_min, max(length(i)) FILTER (WHERE a) AS id_max, "
        "count(v) FILTER (WHERE NOT a) AS other "
        f"FROM (SELECT v, a, CASE WHEN a THEN {ident_ascii_sql('v')} END AS i FROM "
        f"(SELECT v, regexp_full_match(v, {quote_literal(ASCII_RE)}) AS a FROM "
        f"(SELECT {v} AS v FROM {quote_ident(table)})))"
    )[0]
    f = r["filled"]
    if r["other"]:
        # the full identifier form only for a column with text other than ASCII: it costs some
        # 60 ms to plan, and a wide file has many columns
        o = db.query(
            f"SELECT min(length(i)) AS id_min, max(length(i)) AS id_max FROM (SELECT "
            f"{ident_sql('v')} AS i FROM (SELECT {v} AS v FROM {quote_ident(table)}) WHERE NOT "
            f"regexp_full_match(v, {quote_literal(ASCII_RE)}))"
        )[0]
        for k, pick in (("id_min", min), ("id_max", max)):
            r[k] = pick((x for x in (r[k], o[k]) if x is not None), default=None)

    def share(n):
        return round(n / f, 3) if f else 0.0

    return {
        "integer_share": share(r["integers"]),
        "number_share": share(r["numbers"]),
        "decimal_share": share(r["decimals"]),
        "email_share": share(r["emails"]),
        "iso_date_share": share(r["dates"]),
        "iso_timestamp_share": share(r["timestamps"]),
        "integer_digits": int(r["int_digits"] or 0),
        "scale": int(r["scale"] or 0),
        # the length of the values in the identifier normal form (letters and digits only)
        "id_min_length": int(r["id_min"] or 0),
        "id_max_length": int(r["id_max"] or 0),
    }


def _shape(c: dict[str, Any], x: dict[str, Any]) -> tuple[str, str]:
    """The column's shape and the datatype a model would give it: a datatype other than text
    only when every filled value casts strictly to it (``datatypes``)."""
    if not c["filled"]:
        return "text", "text"
    iso = max(x["iso_date_share"], x["iso_timestamp_share"])
    if iso >= DATE_SHARE:
        if x["iso_date_share"] == 1:
            return "date", "date"
        return "date", ("timestamp" if x["iso_timestamp_share"] == 1 else "text")
    if c["date_share"] >= DATE_SHARE:
        return "text", "text"  # dates, but not ISO 8601 (2026-1-5): text until they are
    if x["email_share"] >= 0.9:
        return "email", "text"
    if x["number_share"] >= NUMBER_SHARE and x["decimal_share"] > 0:
        fits = x["scale"] <= ENGINE_SCALE and x["integer_digits"] <= ENGINE_DIGITS
        dt = decimal_for(x["integer_digits"], x["scale"]) if fits else None
        return "decimal", (dt if dt and x["number_share"] == 1 else "text")
    # a code: mostly digits, mostly one word, and letters too or one length (as written, or
    # without its separators: 999.000.013, 999 000 013 and 999000013 are one code written three
    # ways)
    code = (
        c["digit_share"] >= CODE_DIGITS
        and c["space_share"] <= CODE_SPACES
        and (
            c["letter_share"] >= 0.5
            or (c["min_length"] == c["max_length"] >= 5)
            or (x["id_min_length"] == x["id_max_length"] >= 5)
        )
    )
    if code:
        return "code", "text"
    if x["integer_share"] >= NUMBER_SHARE:
        return "integer", ("integer" if x["integer_share"] == 1 else "text")
    if (
        c["letter_share"] >= NAME_LETTERS
        and c["digit_share"] < 0.5
        and c["space_share"] >= NAME_SPACES
    ):
        return "name", "text"
    if 2 <= c["distinct"] <= CATEGORY_VALUES and c["distinct_ratio"] <= 0.5:
        return "category", "text"
    return "text", "text"


def _row_ids(db, table, cols, info, rows) -> list[dict[str, Any]]:
    """Columns, or pairs of columns, filled and unique on every row; ids and times first. A
    single column must look like an id (a code, a whole number, or a name that says id): a
    phone or a name can be unique in a small file by chance."""
    if not rows:
        return []
    single = [
        c
        for c in cols
        if info[c]["filled"] == rows
        and info[c]["distinct"] == rows
        and (info[c]["shape"] in ("code", "integer") or _KEY_NAMES.search(c))
    ]
    single.sort(key=lambda c: (not _KEY_NAMES.search(c), c))
    reason = f"filled and unique on every row ({rows} of {rows})"
    out = [{"columns": [c], "reason": reason} for c in single]
    if out:
        return out[:3]
    tried = [
        c
        for c in cols
        if info[c]["fill_rate"] == 1 and info[c]["shape"] not in ("decimal", "category")
    ]
    tried.sort(key=lambda c: (not _KEY_NAMES.search(c), info[c]["shape"] == "date", c))
    tried = tried[:MAX_ROW_ID_COLUMNS]
    pairs = []
    t = quote_ident(table)
    for i, a in enumerate(tried):
        for b in tried[i + 1 :]:
            n = db.query(f"SELECT count(*) AS n FROM (SELECT DISTINCT {_v(a)}, {_v(b)} FROM {t})")[
                0
            ]["n"]
            if n == rows:
                pairs.append([a, b])

    def rank(p):
        dated = [c for c in p if info[c]["shape"] == "date"]
        keyed = [c for c in p if _KEY_NAMES.search(c)]
        return (not (dated and keyed), not dated, not keyed, p)

    pairs.sort(key=rank)
    return [
        {"columns": p, "reason": f"together filled and unique on every row ({rows} of {rows})"}
        for p in pairs[:3]
    ]


def _record_key(row_ids, info) -> tuple[list[str] | None, str | None]:
    """The columns that name a record, and the time that tells its versions apart (if any)."""
    if not row_ids:
        return None, None
    cols = row_ids[0]["columns"]
    if len(cols) == 1:
        return cols, None
    dated = [c for c in cols if info[c]["shape"] == "date"]
    if len(dated) == 1 and len(cols) == 2:
        return [c for c in cols if c != dated[0]], dated[0]
    return cols, None


def _key_sql(key: list[str] | None) -> str:
    if not key:
        return "rowid"
    if len(key) == 1:
        return _v(key[0])
    return "[" + ", ".join(_v(k) for k in key) + "]"


def _per_record(db, table, col, key) -> tuple[int, int, float]:
    """(the column's distinct normalised values, how many of them more than one record holds,
    the records per value: above 1 when values repeat across records)."""
    t = quote_ident(table)
    k = _key_sql(key)
    r = db.query(
        "SELECT count(*) AS values_, count(*) FILTER (WHERE n > 1) AS shared, sum(n) AS held "
        f"FROM (SELECT count(DISTINCT k) AS n FROM (SELECT {_words(_v(col))} AS v, {k} AS k "
        f"FROM {t}) WHERE v IS NOT NULL GROUP BY v)"
    )[0]
    values = int(r["values_"])
    if not values:
        return 0, 0, 0.0
    return values, int(r["shared"]), round((r["held"] or 0) / values, 3)


def _versions(db, table, cols, key, time) -> dict[str, Any]:
    t = quote_ident(table)
    k = _key_sql(key)
    head = db.query(
        "SELECT count(*) AS records, count(*) FILTER (WHERE n > 1) AS versioned FROM "
        f"(SELECT {k} AS k, count(*) AS n FROM {t} GROUP BY k)"
    )[0]
    changed, sets = {}, {}
    for c in cols:
        if c in key or c == time:
            continue
        r = db.query(
            "SELECT count(*) AS n, md5(coalesce(string_agg(CAST(k AS VARCHAR), '|' ORDER BY "
            "CAST(k AS VARCHAR)), '')) AS h FROM (SELECT k FROM (SELECT "
            f"{k} AS k, COALESCE({_v(c)}, chr(0)) AS v FROM {t}) GROUP BY k "
            "HAVING count(DISTINCT v) > 1)"
        )[0]
        changed[c] = int(r["n"])
        if r["n"]:
            sets.setdefault(r["h"], []).append(c)
    return {
        "records": int(head["records"]),
        "records_with_versions": int(head["versioned"]),
        "changed": changed,
        "together": sorted(sorted(g) for g in sets.values()),
        "never_changed": sorted(c for c, n in changed.items() if not n),
    }


def _unique_sets(db, table, cols, info, key, time) -> dict[str, Any]:
    """What one row of the file may be (``model suggest`` drafts ``one_row_per`` from it): the
    smallest sets of columns, of up to MAX_GRAIN_SIZE, whose values (in the engine's text normal
    form) no two current rows share, among the rows that have them all (at least half of them).
    The current rows are each record's latest version when the file has versions. The columns
    tried are at most MAX_GRAIN_COLUMNS codes, emails, dates and whole numbers named like a key
    (key names first), the record id left out (it is unique by itself); a set that holds one
    already found is not tried. Counts only."""
    from itertools import combinations

    skip = set(key or []) | {time}
    cand = [
        c
        for c in cols
        if c not in skip
        and info[c]["fill_rate"] >= GRAIN_FILLED
        and (
            info[c]["shape"] in ("code", "email", "date")
            or (info[c]["shape"] == "integer" and _KEY_NAMES.search(c))
        )
    ]
    cand.sort(key=lambda c: not _KEY_NAMES.search(c))  # stable: the file's order otherwise
    cand = cand[:MAX_GRAIN_COLUMNS]
    t = quote_ident(table)
    current = f"SELECT * FROM {t}"
    if time and key:
        ids = ", ".join(_v(k) for k in key)
        current += f" QUALIFY row_number() OVER (PARTITION BY {ids} ORDER BY {_v(time)} DESC) = 1"
    rows = int(db.query(f"SELECT count(*) AS n FROM ({current})")[0]["n"])
    found: list[dict[str, Any]] = []
    for size in range(1, MAX_GRAIN_SIZE + 1):
        for combo in combinations(cand, size):
            if any(set(f["columns"]) <= set(combo) for f in found):
                continue
            exprs = [f"{_words(_v(c))} AS c{i}" for i, c in enumerate(combo)]
            filled = " AND ".join(f"c{i} IS NOT NULL" for i in range(len(combo)))
            r = db.query(
                f"WITH x AS (SELECT * FROM (SELECT {', '.join(exprs)} FROM ({current})) "
                f"WHERE {filled}) SELECT (SELECT count(*) FROM x) AS n, "
                "(SELECT count(*) FROM (SELECT DISTINCT * FROM x)) AS d"
            )[0]
            n, d = int(r["n"]), int(r["d"])
            if n >= 2 and n == d and n >= GRAIN_FILLED * rows:
                found.append({"columns": list(combo), "rows": n})
    return {"rows": rows, "tried": cand, "sets": found}


def _candidates(f: dict[str, Any]) -> list[str]:
    return [c for c, i in f["columns"].items() if _comparable(c, i)]


def _id_values(db: DuckDBBackend, i: int, cols: list[str]) -> dict[str, dict]:
    """The distinct values of the id-like ``cols`` (codes and whole numbers) in the identifier
    normal form (``w``{i}: column, identifier form, rows), from the values as written in
    ``r``{i}; per column, its distinct identifier forms and filled rows."""
    keep = ", ".join(quote_literal(c) for c in cols) or "NULL"
    other = db.query(
        f"SELECT count(*) AS n FROM r{i} WHERE c IN ({keep}) AND NOT "
        f"regexp_full_match(raw, {quote_literal(ASCII_RE)})"
    )[0]["n"]
    # the full identifier form only if some value is not ASCII (see _extras)
    form = ident_sql("raw") if other else ident_ascii_sql("raw")
    db.con.execute(
        f"CREATE TABLE w{i} AS SELECT c, v, sum(n) AS n FROM (SELECT c, {form} AS v, "
        f"n FROM r{i} WHERE c IN ({keep})) WHERE v IS NOT NULL GROUP BY c, v"
    )
    rows = db.query(f"SELECT c, count(*) AS d, sum(n) AS n FROM w{i} GROUP BY c")
    out = {c: {"distinct": 0, "rows": 0} for c in cols}
    for r in rows:
        out[r["c"]] = {"distinct": int(r["d"]), "rows": int(r["n"] or 0)}
    return out


def _values(db: DuckDBBackend, i: int, table: str, cols: list[str]) -> dict[str, dict]:
    """The distinct values of ``cols`` over all of a file's rows, normalised (``v``{i}: column,
    normal form, rows) and as written (``r``{i}: column, normal form, raw value); per column,
    its distinct normal forms and filled rows."""
    t = quote_ident(table)
    if not cols:
        parts = "SELECT CAST(NULL AS VARCHAR) AS c, CAST(NULL AS VARCHAR) AS v, " + (
            "CAST(NULL AS VARCHAR) AS raw WHERE FALSE"
        )
    else:
        parts = " UNION ALL ".join(
            f"SELECT {quote_literal(c)} AS c, {_words(_v(c))} AS v, {_v(c)} AS raw FROM {t}"
            for c in cols
        )
    db.con.execute(
        f"CREATE TABLE r{i} AS SELECT c, v, raw, count(*) AS n FROM ({parts}) "
        "WHERE v IS NOT NULL GROUP BY c, v, raw"
    )
    db.con.execute(f"CREATE TABLE v{i} AS SELECT c, v, sum(n) AS n FROM r{i} GROUP BY c, v")
    rows = db.query(f"SELECT c, count(*) AS d, sum(n) AS n FROM v{i} GROUP BY c")
    out = {c: {"distinct": 0, "rows": 0} for c in cols}
    for r in rows:
        out[r["c"]] = {"distinct": int(r["d"]), "rows": int(r["n"] or 0)}
    return out


def _pairs(files: list[dict[str, Any]], cands: dict[str, list[str]]) -> list[tuple]:
    """Every candidate pair of columns (fa, x, fb, y): of two files, of the same kind of value;
    the likeliest first (ids, then emails, names and other text; the same name or a key-like
    name before the others)."""
    out = []
    for a in files:
        for b in files:
            if a is b:
                continue
            for x in cands[a["name"]]:
                kx = _COMPARABLE[a["columns"][x]["shape"]]
                for y in cands[b["name"]]:
                    if _COMPARABLE[b["columns"][y]["shape"]] != kx:
                        continue
                    rank = (
                        _KINDS.index(kx),
                        x != y,
                        not (_KEY_NAMES.search(x) or _KEY_NAMES.search(y)),
                    )
                    out.append((rank, a["name"], x, b["name"], y))
    out.sort()
    return [p[1:] for p in out]


def _inclusions(db, files, pairs, totals, id_totals) -> tuple[list[dict[str, Any]], int]:
    """For each pair, the distinct values of x found among those of y, on all rows of both
    files: one query for the found values and one for those found as written, per pair of
    files, and for two id-like columns (codes, whole numbers) one more in the identifier normal
    form. Where that form finds more values (they collide only once separators are removed),
    the inclusion is counted in it (``form``: ``id``, else ``text``), with ``found_as_text``
    and ``found_only_id``."""
    index = {f["name"]: k for k, f in enumerate(files)}
    db.con.execute("CREATE TABLE pairs (fa VARCHAR, x VARCHAR, fb VARCHAR, y VARCHAR)")
    db.insert_rows("pairs", ["fa", "x", "fb", "y"], pairs)
    out, queries = [], 0
    for fa, fb in sorted({(p[0], p[2]) for p in pairs}):
        ia, ib = index[fa], index[fb]
        on = f"p.fa = {quote_literal(fa)} AND p.fb = {quote_literal(fb)}"
        found = db.query(
            f"SELECT p.x, p.y, count(*) AS found, sum(a.n) AS rows_found FROM v{ia} a "
            f"JOIN v{ib} b ON a.v = b.v JOIN pairs p ON {on} AND p.x = a.c AND p.y = b.c "
            "GROUP BY p.x, p.y"
        )
        exact = db.query(
            f"SELECT p.x, p.y, count(DISTINCT a.v) AS exact FROM r{ia} a JOIN "
            f"(SELECT DISTINCT c, raw FROM r{ib}) b ON a.raw = b.raw "
            f"JOIN pairs p ON {on} AND p.x = a.c AND p.y = b.c GROUP BY p.x, p.y"
        )
        queries += 2
        same = {(r["x"], r["y"]): int(r["exact"]) for r in exact}
        text = {(r["x"], r["y"]): r for r in found}
        ids = {}
        if any(p[1] in id_totals[fa] and p[3] in id_totals[fb] for p in pairs if p[0] == fa
               and p[2] == fb):  # fmt: skip
            ids = {
                (r["x"], r["y"]): r
                for r in db.query(
                    f"SELECT p.x, p.y, count(*) AS found, sum(a.n) AS rows_found FROM w{ia} a "
                    f"JOIN w{ib} b ON a.v = b.v JOIN pairs p ON {on} AND p.x = a.c AND "
                    "p.y = b.c GROUP BY p.x, p.y"
                )
            }
            queries += 1
        for xy in sorted(set(text) | set(ids)):
            n = int(text[xy]["found"]) if xy in text else 0
            m = int(ids[xy]["found"]) if xy in ids else 0
            x, y = xy
            if max(n, m) < MIN_FOUND:
                continue
            form = "id" if m > n else "text"
            t = (id_totals if form == "id" else totals)[fa][x]
            r = ids[xy] if form == "id" else text[xy]
            found_n = m if form == "id" else n
            rows_found = int(r["rows_found"])
            inc = {
                "from": {"file": fa, "column": x},
                "to": {"file": fb, "column": y},
                "distinct": t["distinct"],
                "found": found_n,
                "share": round(found_n / t["distinct"], 3) if t["distinct"] else 0.0,
                "rows": t["rows"],
                "rows_found": rows_found,
                "rows_share": round(rows_found / t["rows"], 3) if t["rows"] else 0.0,
                "found_only_normalised": max(found_n - same.get(xy, 0), 0),
                "form": form,
            }
            if form == "id":
                inc["found_as_text"] = n
                inc["distinct_as_text"] = totals[fa][x]["distinct"]
                inc["found_only_id"] = m - n
            out.append(inc)
    return out, queries


def _found_in_any(db, files, groups, totals, forms=None) -> tuple[list[dict[str, Any]], int]:
    """For each column found in several files, its values found in any of them: one query per
    file the columns are in, and per normal form (``forms``: a column whose inclusions are
    counted in the identifier form is compared in it)."""
    forms = forms or {}
    text = {k: v for k, v in groups.items() if forms.get(k) != "id"}
    ident = {k: v for k, v in groups.items() if forms.get(k) == "id"}
    out, queries = _found_in_any_form(db, files, text, totals, "v")
    more, n = _found_in_any_form(db, files, ident, forms.get("_id_totals", {}), "w")
    return out + more, queries + n


def _found_in_any_form(db, files, groups, totals, prefix) -> tuple[list[dict[str, Any]], int]:
    index = {f["name"]: k for k, f in enumerate(files)}
    if not groups:
        return [], 0
    table = f"anyof_{prefix}"
    rows = [(fa, x, fb, y) for (fa, x), targets in groups.items() for fb, y in targets]
    db.con.execute(f"CREATE TABLE {table} (fa VARCHAR, x VARCHAR, fb VARCHAR, y VARCHAR)")
    db.insert_rows(table, ["fa", "x", "fb", "y"], rows)
    out, queries = [], 0
    for fa in sorted({fa for fa, _ in groups}):
        lit = quote_literal(fa)
        union = " UNION ".join(
            f"SELECT g.x, b.v FROM {table} g JOIN {prefix}{index[fb]} b ON g.fa = {lit} AND "
            f"g.fb = {quote_literal(fb)} AND b.c = g.y"
            for fb in sorted({fb for (a, _), ts in groups.items() if a == fa for fb, _ in ts})
        )
        found = db.query(
            f"SELECT a.c AS x, count(*) AS found, sum(a.n) AS rows_found FROM {prefix}{index[fa]} a "
            f"JOIN ({union}) u ON a.c = u.x AND a.v = u.v GROUP BY a.c"
        )
        queries += 1
        got = {r["x"]: r for r in found}
        for (a, x), targets in groups.items():
            if a != fa:
                continue
            t = totals[fa][x]
            n = int(got[x]["found"]) if x in got else 0
            rows_found = int(got[x]["rows_found"] or 0) if x in got else 0
            out.append(
                {
                    "from": {"file": fa, "column": x},
                    "in": [{"file": b, "column": y} for b, y in targets],
                    "found": n,
                    "share": round(n / t["distinct"], 3) if t["distinct"] else 0.0,
                    "rows_found": rows_found,
                    "rows_share": round(rows_found / t["rows"], 3) if t["rows"] else 0.0,
                }
            )
    return out, queries


def _together(db, a, cols_a, b, cols_b) -> dict[str, Any]:
    ta, tb = quote_ident(a["full_table"]), quote_ident(b["full_table"])
    ea = ", ".join(f"{_words(_v(c))} AS c{i}" for i, c in enumerate(cols_a))
    eb = ", ".join(f"{_words(_v(c))} AS c{i}" for i, c in enumerate(cols_b))
    present = " AND ".join(f"c{i} IS NOT NULL" for i in range(len(cols_a)))
    keys = ", ".join(f"c{i}" for i in range(len(cols_a)))
    ka = _key_sql(a["record_key"])
    r = db.query(
        f"WITH xa AS (SELECT DISTINCT {keys} FROM (SELECT {ea} FROM {ta}) WHERE {present}), "
        f"xb AS (SELECT DISTINCT {keys} FROM (SELECT {eb} FROM {tb}) WHERE {present}) "
        "SELECT (SELECT count(*) FROM xa JOIN xb USING (" + keys + ")) AS found, "
        f"(SELECT count(*) FROM (SELECT {keys} FROM (SELECT {ea}, {ka} AS k FROM {ta}) "
        f"WHERE {present} GROUP BY {keys} HAVING count(DISTINCT k) > 1)) AS shared"
    )[0]
    return {
        "files": [a["name"], b["name"]],
        "columns": [list(cols_a), list(cols_b)],
        "found": int(r["found"]),
        "shared_by_records": int(r["shared"]),  # in the first file: look-alikes may share them
    }


def profile_files(
    paths,
    *,
    sample: int = DEFAULT_SAMPLE,
    examples: int = 0,
    within=None,
    max_rows: int | None = None,
) -> dict[str, Any]:
    """Profile files one by one and across each other (see the module text). ``within`` and
    ``max_rows`` as for ``profile_file``."""
    if not isinstance(sample, int) or sample < 1:
        raise ValueError("sample: a whole number of rows, at least 1")
    if not isinstance(examples, int) or not 0 <= examples <= MAX_EXAMPLES:
        raise ValueError(f"examples: 0 to {MAX_EXAMPLES}")
    paths = [Path(p) for p in paths]
    if not paths:
        raise ValueError("no files to profile")
    if len(paths) > MAX_FILES:
        raise ValueError(f"at most {MAX_FILES} files at once")
    check_distinct_files(paths)
    taken: set[str] = set()
    files: list[dict[str, Any]] = []
    notes: list[str] = []
    db = DuckDBBackend(None)
    try:
        for i, path in enumerate(paths):
            table = f"f{i}"
            renames: dict[str, str] = {}
            _, fmt, cols, skipped, total, rows = _read(
                path, sample, within, max_rows, into=db, table=table, renames=renames
            )
            single = profile_table(
                db, table, path, fmt, cols, skipped, total, rows, examples, renames
            )
            stats = {c["column"]: c for c in single["columns"]}
            info: dict[str, dict[str, Any]] = {}
            for c in cols:
                x = _extras(db, table, c)
                shape, datatype = _shape(stats[c], x)
                info[c] = {
                    "shape": shape,
                    "datatype": datatype,
                    "filled": stats[c]["filled"],
                    "fill_rate": stats[c]["fill_rate"],
                    "distinct": stats[c]["distinct"],
                    "distinct_ratio": stats[c]["distinct_ratio"],
                    "date_share": stats[c]["date_share"],
                    **x,
                }
            row_ids = _row_ids(db, table, cols, info, rows)
            key, time = _record_key(row_ids, info)
            f = {
                "name": source_name(path, taken),
                "file": str(path),
                "table": table,
                "rows": total,
                "profiled_rows": rows,
                "renamed_columns": renames,
                "row_ids": row_ids,
                "record_key": key,
                "version_time": time,
                "columns": info,
                "dates": [c for c in cols if info[c]["shape"] == "date"],
                "numbers": [c for c in cols if info[c]["shape"] in ("integer", "decimal")],
                "profile": single,
            }
            for c in cols:
                values, shared, held = _per_record(db, table, c, key)
                info[c]["values_shared"] = shared  # held by more than one record
                info[c]["per_record_unique"] = round(1 - shared / values, 3) if values else 0.0
                info[c]["records_per_value"] = held
            f["versions"] = _versions(db, table, cols, key, time) if time else None
            f["unique_sets"] = _unique_sets(db, table, cols, info, key, time)
            f["records"] = f["versions"]["records"] if f["versions"] else rows
            if renames:
                named = ", ".join(f"{o!r} as {n}" for n, o in renames.items())
                notes.append(f"{f['name']}: columns without a plain name, kept as {named}")
            if rows < total:
                notes.append(
                    f"{f['name']}: the shapes and per-record counts are from a sample of {rows} "
                    f"of {total} rows; the values compared across files are from all rows"
                )
            files.append(f)

        # the values compared across files: all rows, the candidate columns only
        cands = {f["name"]: _candidates(f) for f in files}
        totals, id_totals = {}, {}
        for i, (f, path) in enumerate(zip(files, paths, strict=True)):
            full = f["table"]
            if f["profiled_rows"] < f["rows"]:
                full = f"all{i}"
                _read(path, f["rows"], within, max_rows, into=db, table=full, renames={})
            f["full_table"] = full
            totals[f["name"]] = _values(db, i, full, cands[f["name"]])
            id_like = [c for c in cands[f["name"]] if _COMPARABLE[f["columns"][c]["shape"]] == "id"]
            id_totals[f["name"]] = _id_values(db, i, id_like)
        pairs = _pairs(files, cands)
        skipped_pairs = pairs[MAX_COLUMN_PAIRS:]
        pairs = pairs[:MAX_COLUMN_PAIRS]
        if skipped_pairs:
            kinds: dict[str, int] = {}
            for fa, x, _, _ in skipped_pairs:
                k = _COMPARABLE[next(f for f in files if f["name"] == fa)["columns"][x]["shape"]]
                kinds[k] = kinds.get(k, 0) + 1
            notes.append(
                f"{len(skipped_pairs)} of {len(pairs) + len(skipped_pairs)} pairs of columns "
                f"were not compared (at most {MAX_COLUMN_PAIRS}; the likeliest, ids first, "
                "were): "
                + ", ".join(
                    f"{n} of {k}"
                    for k, n in sorted(kinds.items(), key=lambda kv: _KINDS.index(kv[0]))
                )
            )
        inclusions, queries = _inclusions(db, files, pairs, totals, id_totals)
        inclusions.sort(
            key=lambda i: (
                i["from"]["file"],
                i["from"]["column"],
                -i["share"],
                i["to"]["file"],
                i["to"]["column"],
            )
        )
        groups: dict[tuple[str, str], list[tuple[str, str]]] = {}
        for i in inclusions:
            groups.setdefault((i["from"]["file"], i["from"]["column"]), []).append(
                (i["to"]["file"], i["to"]["column"])
            )
        groups = {k: ts for k, ts in groups.items() if len({t[0] for t in ts}) > 1}
        forms: dict[Any, Any] = {
            (i["from"]["file"], i["from"]["column"]): "id" for i in inclusions if i["form"] == "id"
        }
        forms["_id_totals"] = id_totals
        any_found, n = _found_in_any(db, files, groups, totals, forms)
        queries += n

        together = []
        for a in files:
            for b in files:
                if a is b:
                    continue
                names = [
                    i
                    for i in inclusions
                    if i["from"]["file"] == a["name"]
                    and i["to"]["file"] == b["name"]
                    and a["columns"][i["from"]["column"]]["shape"] == "name"
                ]
                others = [
                    i
                    for i in inclusions
                    if i["from"]["file"] == a["name"]
                    and i["to"]["file"] == b["name"]
                    and a["columns"][i["from"]["column"]]["shape"] != "name"
                ]
                for n in names[:1]:
                    for o in others[:MAX_TOGETHER]:
                        t = _together(
                            db,
                            a,
                            [n["from"]["column"], o["from"]["column"]],
                            b,
                            [n["to"]["column"], o["to"]["column"]],
                        )
                        queries += 1
                        if t["found"]:
                            together.append(t)
    finally:
        db.con.close()
    for f in files:
        f.pop("table")
        f.pop("full_table", None)
    return {
        "files": files,
        "inclusions": inclusions,
        "found_in_any": any_found,
        "together": together,
        "comparisons": {
            "column_pairs": len(pairs),
            "max_column_pairs": MAX_COLUMN_PAIRS,
            "skipped_column_pairs": len(skipped_pairs),
            "queries": queries,
        },
        "notes": notes,
        "values_shown": bool(examples),
    }


def check_distinct_files(paths) -> None:
    """Refuse a file named twice (``a.csv`` and ``./a.csv``, or a link to it): it would be
    compared with itself."""
    seen: dict[str, Path] = {}
    for p in paths:
        real = os.path.realpath(p)
        if real in seen:
            raise ValueError(f"{p} is named twice (as {seen[real]} too): name each file once")
        seen[real] = Path(p)


def _comparable(col: str, info: dict[str, Any]) -> bool:
    """A column worth comparing across files: an id, an email, a name or other text; a small
    whole number only when its name says it is an id, or its values are unique (days and
    counts match by chance)."""
    if info["shape"] not in _COMPARABLE or not info["filled"]:
        return False
    if info["shape"] == "integer" and info["integer_digits"] < 4:
        return bool(_KEY_NAMES.search(col)) or info["distinct"] == info["filled"]
    return True


def format_profiles(p: dict[str, Any]) -> str:
    """The profiles as text for a person: each file's, then what was found across them."""
    out = []
    for f in p["files"]:
        out.append(format_profile(f["profile"]))
        out.append("")
    out.append("Across the files (values compared in the engine's normal form):")
    for f in p["files"]:
        ids = "; ".join(" + ".join(r["columns"]) for r in f["row_ids"]) or "none"
        line = f"  {f['name']}: {f['rows']} rows; unique row id: {ids}"
        if f["versions"]:
            v = f["versions"]
            line += (
                f"; {v['records']} records by {' + '.join(f['record_key'])}, "
                f"{v['records_with_versions']} with more than one version (by "
                f"{f['version_time']})"
            )
            ch = ", ".join(f"{c} on {n}" for c, n in v["changed"].items() if n)
            if ch:
                line += f"; changed: {ch}"
        out.append(line)
        shapes = ", ".join(f"{c} {i['datatype']} ({i['shape']})" for c, i in f["columns"].items())
        out.append(f"    columns: {shapes}")
    if p["inclusions"]:
        out.append("  Inclusions (distinct values of the first found among the second):")
        for i in p["inclusions"]:
            line = (
                f"    {i['from']['file']}.{i['from']['column']} in "
                f"{i['to']['file']}.{i['to']['column']}: {i['found']} of {i['distinct']} "
                f"values ({_pct(i['share'])}), {i['rows_found']} of {i['rows']} rows "
                f"({_pct(i['rows_share'])})"
            )
            if i.get("form") == "id":
                line += (
                    f"; {i['found_only_id']} only once separators are removed (the identifier "
                    "normal form)"
                )
            elif i["found_only_normalised"]:
                line += f"; {i['found_only_normalised']} only in the normal form"
            out.append(line)
    for a in p["found_in_any"]:
        where = ", ".join(f"{t['file']}.{t['column']}" for t in a["in"])
        out.append(
            f"  {a['from']['file']}.{a['from']['column']} found in any of {where}: "
            f"{a['rows_found']} rows ({_pct(a['rows_share'])})"
        )
    for t in p["together"]:
        out.append(
            f"  {' + '.join(t['columns'][0])} in {t['files'][0]} and "
            f"{' + '.join(t['columns'][1])} in {t['files'][1]}: {t['found']} combinations "
            f"found in both; {t['shared_by_records']} shared by two records of {t['files'][0]}"
        )
    if p.get("notes"):
        out.append("  Notes:")
        out += [f"    - {n}" for n in p["notes"]]
    return "\n".join(out)
