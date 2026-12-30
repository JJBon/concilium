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
  share of A's rows whose value is found. Where a column's values are found in several files,
  the share found in any of them;
- **pairs found together**: a name-like column and another column whose combination, normalised,
  is found in two files (a rule for rows without a key).

Counts and ratios only: no record value is in the output unless ``examples`` asks for some (in
the per-file profiles; synthetic data only). Deterministic, no model, no network: the files are
read the way ``profile`` reads one (a short-lived reader for each path, the rows copied as text
into an in-memory database with external access off), each into its own table.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .backend import DuckDBBackend, quote_ident
from .profile import (
    _KEY_NAMES,
    CODE_DIGITS,
    CODE_SPACES,
    DATE_SHARE,
    DEFAULT_SAMPLE,
    NAME_LETTERS,
    NAME_SPACES,
    _pct,
    _read,
    _v,
    _words,
    format_profile,
    profile_file,
)

MAX_FILES = 20
MIN_FOUND = 2  # an inclusion is reported when at least this many values are found
NUMBER_SHARE = 0.98  # of the filled values parse as numbers: a numeric column
CATEGORY_VALUES = 10
MAX_ROW_ID_COLUMNS = 12  # columns tried in pairs for a unique row id
SHAPES = ("date", "email", "decimal", "code", "integer", "name", "category", "text")
# shapes compared with each other for inclusions (an id may be a code or a whole number)
_COMPARABLE = {"code": "id", "integer": "id", "email": "email", "name": "name", "text": "text"}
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
    v = _v(col)
    r = db.query(
        "SELECT count(v) AS filled, "
        "count(v) FILTER (WHERE regexp_matches(v, '^[+-]?[0-9]+$')) AS integers, "
        "count(v) FILTER (WHERE regexp_matches(v, '^[+-]?[0-9]*\\.[0-9]+$')) AS decimals, "
        "count(v) FILTER (WHERE regexp_matches(v, '^[^@\\s]+@[^@\\s]+$')) AS emails, "
        "count(v) FILTER (WHERE regexp_matches(v, '[0-9]:[0-9]')) AS with_time, "
        "max(length(regexp_extract(v, '^[+-]?([0-9]*)', 1))) FILTER "
        "(WHERE regexp_matches(v, '^[+-]?[0-9]*\\.?[0-9]+$')) AS int_digits, "
        "max(length(regexp_extract(v, '\\.([0-9]+)$', 1))) FILTER "
        "(WHERE regexp_matches(v, '^[+-]?[0-9]*\\.[0-9]+$')) AS scale "
        f"FROM (SELECT {v} AS v FROM {quote_ident(table)})"
    )[0]
    f = r["filled"]

    def share(n):
        return round(n / f, 3) if f else 0.0

    return {
        "integer_share": share(r["integers"]),
        "decimal_share": share(r["decimals"]),
        "email_share": share(r["emails"]),
        "time_share": share(r["with_time"]),
        "integer_digits": int(r["int_digits"] or 0),
        "scale": int(r["scale"] or 0),
    }


def _shape(c: dict[str, Any], x: dict[str, Any]) -> tuple[str, str]:
    """The column's shape and the datatype a model would give it."""
    if not c["filled"]:
        return "text", "text"
    numeric = x["integer_share"] + x["decimal_share"]
    if c["date_share"] >= DATE_SHARE:
        return "date", ("timestamp" if x["time_share"] >= 0.5 else "date")
    if x["email_share"] >= 0.9:
        return "email", "text"
    if numeric >= NUMBER_SHARE and x["decimal_share"] > 0:
        scale = x["scale"]
        return "decimal", f"decimal({max(8, x['integer_digits'] + scale + 2)},{scale})"
    code = (
        c["digit_share"] >= CODE_DIGITS
        and c["space_share"] <= CODE_SPACES
        and (c["letter_share"] >= 0.5 or (c["min_length"] == c["max_length"] >= 5))
    )
    if code:
        return "code", "text"
    if x["integer_share"] >= NUMBER_SHARE:
        return "integer", "integer"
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


def _inclusion(db, a: dict, x: str, b: dict, y: str) -> dict[str, Any] | None:
    ta, tb = quote_ident(a["table"]), quote_ident(b["table"])
    r = db.query(
        f"WITH ra AS (SELECT {_words(_v(x))} AS v, {_v(x)} AS raw FROM {ta}), "
        f"rb AS (SELECT DISTINCT {_words(_v(y))} AS v FROM {tb}), "
        f"rawb AS (SELECT DISTINCT {_v(y)} AS raw FROM {tb}) "
        "SELECT (SELECT count(DISTINCT v) FROM ra) AS distinct_values, "
        "(SELECT count(*) FROM (SELECT DISTINCT v FROM ra WHERE v IS NOT NULL) JOIN rb USING (v)) "
        "AS found, "
        "(SELECT count(*) FROM ra WHERE v IS NOT NULL) AS rows_filled, "
        "(SELECT count(*) FROM ra JOIN rb USING (v)) AS rows_found, "
        "(SELECT count(DISTINCT ra.v) FROM ra JOIN rawb ON ra.raw = rawb.raw) AS exact"
    )[0]
    found = int(r["found"])
    if found < MIN_FOUND:
        return None
    distinct, filled = int(r["distinct_values"]), int(r["rows_filled"])
    return {
        "from": {"file": a["name"], "column": x},
        "to": {"file": b["name"], "column": y},
        "distinct": distinct,
        "found": found,
        "share": round(found / distinct, 3) if distinct else 0.0,
        "rows": filled,
        "rows_found": int(r["rows_found"]),
        "rows_share": round(int(r["rows_found"]) / filled, 3) if filled else 0.0,
        "found_only_normalised": found - int(r["exact"]),
    }


def _found_in_any(db, a: dict, x: str, targets: list[tuple[dict, str]]) -> dict[str, Any]:
    ta = quote_ident(a["table"])
    union = " UNION ".join(
        f"SELECT {_words(_v(y))} AS v FROM {quote_ident(b['table'])}" for b, y in targets
    )
    r = db.query(
        f"WITH ra AS (SELECT {_words(_v(x))} AS v FROM {ta} WHERE {_words(_v(x))} IS NOT NULL), "
        f"u AS (SELECT DISTINCT v FROM ({union}) WHERE v IS NOT NULL) "
        "SELECT (SELECT count(DISTINCT v) FROM ra) AS distinct_values, "
        "(SELECT count(*) FROM (SELECT DISTINCT v FROM ra) JOIN u USING (v)) AS found, "
        "(SELECT count(*) FROM ra) AS rows_filled, "
        "(SELECT count(*) FROM ra JOIN u USING (v)) AS rows_found"
    )[0]
    d, f = int(r["distinct_values"]), int(r["rows_filled"])
    return {
        "from": {"file": a["name"], "column": x},
        "in": [{"file": b["name"], "column": y} for b, y in targets],
        "found": int(r["found"]),
        "share": round(int(r["found"]) / d, 3) if d else 0.0,
        "rows_found": int(r["rows_found"]),
        "rows_share": round(int(r["rows_found"]) / f, 3) if f else 0.0,
    }


def _together(db, a, cols_a, b, cols_b) -> dict[str, Any]:
    ta, tb = quote_ident(a["table"]), quote_ident(b["table"])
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
    paths = [Path(p) for p in paths]
    if not paths:
        raise ValueError("no files to profile")
    if len(paths) > MAX_FILES:
        raise ValueError(f"at most {MAX_FILES} files at once")
    taken: set[str] = set()
    files: list[dict[str, Any]] = []
    db = DuckDBBackend(None)
    try:
        for i, path in enumerate(paths):
            single = profile_file(
                path, sample=sample, examples=examples, within=within, max_rows=max_rows
            )
            table = f"f{i}"
            _, _, cols, _, total, rows = _read(path, sample, within, max_rows, into=db, table=table)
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
            f["records"] = f["versions"]["records"] if f["versions"] else rows
            files.append(f)

        inclusions = []
        for a in files:
            for b in files:
                if a is b:
                    continue
                for x, ix in a["columns"].items():
                    if not _comparable(ix):
                        continue
                    for y, iy in b["columns"].items():
                        if _COMPARABLE.get(iy["shape"]) != _COMPARABLE[ix["shape"]]:
                            continue
                        if not _comparable(iy):
                            continue
                        found = _inclusion(db, a, x, b, y)
                        if found:
                            inclusions.append(found)
        inclusions.sort(
            key=lambda i: (
                i["from"]["file"],
                i["from"]["column"],
                -i["share"],
                i["to"]["file"],
                i["to"]["column"],
            )
        )
        by_name = {f["name"]: f for f in files}
        any_found = []
        groups: dict[tuple[str, str], list[tuple[dict, str]]] = {}
        for i in inclusions:
            groups.setdefault((i["from"]["file"], i["from"]["column"]), []).append(
                (by_name[i["to"]["file"]], i["to"]["column"])
            )
        for (fa, x), targets in groups.items():
            if len({t[0]["name"] for t in targets}) > 1:
                any_found.append(_found_in_any(db, by_name[fa], x, targets))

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
                    for o in others[:4]:
                        t = _together(
                            db,
                            a,
                            [n["from"]["column"], o["from"]["column"]],
                            b,
                            [n["to"]["column"], o["to"]["column"]],
                        )
                        if t["found"]:
                            together.append(t)
    finally:
        db.con.close()
    for f in files:
        f.pop("table")
    return {
        "files": files,
        "inclusions": inclusions,
        "found_in_any": any_found,
        "together": together,
        "values_shown": bool(examples),
    }


def _comparable(info: dict[str, Any]) -> bool:
    if info["shape"] not in _COMPARABLE or not info["filled"]:
        return False
    if info["shape"] == "integer" and info["integer_digits"] < 4:
        return False  # small numbers (days, counts) match by chance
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
            if i["found_only_normalised"]:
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
    return "\n".join(out)
