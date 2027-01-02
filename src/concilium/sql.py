"""SQL generation for the pipeline steps.

Every function returns a canonical (DuckDB dialect) SELECT. Nothing here runs SQL; the engine
hands these to a backend. Identifiers come from a validated EntityType; values are quoted with
``quote_literal``.
"""

from __future__ import annotations

from functools import lru_cache

from .backend import quote_ident as qi
from .backend import quote_literal as q
from .config import (
    AGREEMENT,
    CANNOT_LINK,
    CORRECTION,
    CORRECTS,
    GOLDEN_COLUMNS,
    GOLDEN_SUFFIXES,
    KEY_GUARD,
    KEYLESS_BRIDGE,
    LOOKALIKE,
    NORM_PREFIX,
    EntityType,
    MatchRule,
    View,
    datatype_kind,
)

# the one strict cast (concilium.datatypes), under the engine's names for it
from .datatypes import instant_sql as instant
from .datatypes import sql_type
from .datatypes import strict_sql as typed

# The built-in text normal form keeps the letters, marks and digits of every script (Unicode
# classes, as DuckDB's regular expressions read them): "Ωμέγα" stays "ωμέγα", and "Bäcker" and
# "Böcker" stay two names. Folding accents is a choice a definition makes with a normaliser
# (the ``fold_accents`` step), never the default.
WORD_CHARS = r"\p{L}\p{M}\p{N}"


def text_normal_form(expr: str) -> str:
    """Unicode NFC, lower case, every run of characters that are not letters, marks or digits
    to one space (no trimming)."""
    return (
        f"REGEXP_REPLACE(LOWER(NFC_NORMALIZE(CAST({expr} AS VARCHAR))), '[^{WORD_CHARS}]+', ' ', "
        "'g')"
    )


@lru_cache(maxsize=1)
def _ident_table() -> tuple[tuple[str, str], ...]:
    """Every character outside ASCII whose identifier normal form is not empty (about 1,900),
    from the Python normaliser itself, grouped by what it becomes: ("A", "ÀÁÂ..."), ("SS",
    "ß..."), about 220 groups."""
    from .normalise import ident

    groups: dict[str, list[str]] = {}
    for c in range(0x80, 0x110000):
        if 0xD800 <= c <= 0xDFFF:
            continue
        v = ident(chr(c))
        if v:
            groups.setdefault(v, []).append(chr(c))
    return tuple((v, "".join(cs)) for v, cs in sorted(groups.items()))


# text that is all ASCII (where the identifier normal form is a plain regular expression)
ASCII_RE = "[\\x00-\\x7F]*"


def ident_ascii_sql(expr: str) -> str:
    """The identifier normal form of ASCII text (``ident_sql`` without its other-text part,
    which costs some 60 ms to plan in each query that holds it): for text known to be ASCII."""
    return f"NULLIF(regexp_replace(upper(CAST({expr} AS VARCHAR)), '[^0-9A-Z]', '', 'g'), '')"


def ident_sql(expr: str) -> str:
    """The identifier normal form (normaliser step ``id``: letters and digits only, upper
    case, accents folded, compatibility forms such as fullwidth or circled digits to their
    plain letter or digit) in SQL, empty as NULL. ASCII text takes a plain regular expression;
    other text is put in NFC and mapped character by character through the Python normaliser's
    own table (``_ident_table``: one ``regexp_replace`` per text the characters become), so the
    two agree (tests/fixtures/ident-cases.csv). It uses no lambda, MAP or long ``translate``:
    their syntax, results or speed differ between DuckDB versions (1.1 to 2.0). They differ only
    where NFKC composes a compatibility character with a combining mark that follows it, which
    no identifier written by a system holds."""
    x = f"CAST({expr} AS VARCHAR)"
    ascii_ = f"regexp_replace(upper({x}), '[^0-9A-Z]', '', 'g')"
    groups = _ident_table()
    nfc = f"nfc_normalize({x})"
    mapped = nfc
    for v, chars in groups:
        mapped = f"regexp_replace({mapped}, {q('[' + chars + ']')}, {q(v)}, 'g')"
    # text with none of those characters skips the replacements; then only ASCII letters and
    # digits stay
    every = q("[" + "".join(chars for _, chars in groups) + "]")
    rest = (
        f"upper(regexp_replace(CASE WHEN regexp_matches({nfc}, {every}) THEN {mapped} ELSE "
        f"{nfc} END, '[^0-9A-Za-z]', '', 'g'))"
    )
    return (
        f"NULLIF(CASE WHEN {x} IS NULL THEN NULL WHEN regexp_full_match({x}, {q(ASCII_RE)}) "
        f"THEN {ascii_} ELSE {rest} END, '')"
    )


def norm(expr: str, et: EntityType) -> str:
    """Normalised text: the built-in text normal form, configured word replacements."""
    s = f"' ' || TRIM({text_normal_form(expr)}) || ' '"
    for old, new in et.replacements:
        s = f"REPLACE({s}, {q(' ' + old + ' ')}, {q(' ' + new + ' ' if new else ' ')})"
    return f"NULLIF(TRIM({s}), '')"


def tuple_id(*parts: str) -> str:
    """SQL for the MD5 of a tuple of text values, each length-prefixed, so that no two tuples
    give the same text (the values may hold any character, '|' too). A NULL part gives NULL."""
    return "MD5(" + " || ".join(f"LENGTH({p}) || ':' || {p}" for p in parts) + ")"


def _clean(col: str) -> str:
    """A source value as the engine keeps it: text, trimmed, empty as NULL."""
    return f"NULLIF(TRIM(CAST({col} AS VARCHAR)), '')"


clean = _clean


def staged_raw(et: EntityType, relation: str, extra: tuple[str, ...] = ()) -> str:
    """Source rows in the engine's record layout, before normal forms are added (and the
    ``extra`` columns of the relation, as they are)."""
    src = "s"
    key_parts = [_clean(f"{src}.{qi(k)}") for k in et.key_fields]
    all_present = " AND ".join(f"{p} IS NOT NULL" for p in key_parts)
    key_raw = " || '|' || ".join(key_parts)
    if et.status:
        vals = ", ".join(q(v) for v in et.confirmed_values)
        confirmed = f"COALESCE({_clean(src + '.' + qi(et.status))} IN ({vals}), FALSE)"
    else:
        confirmed = "TRUE"
    corrects = _clean(f"{src}.{qi(et.corrects)}") if et.corrects else "CAST(NULL AS VARCHAR)"
    cols = [
        f"{_clean(src + '.' + qi(et.record_id))} AS record_id",
        f"{_clean(src + '.' + qi(et.source))} AS source",
        f"{instant(_clean(src + '.' + qi(et.observed_at)))} AS observed_at",
        f"{confirmed} AS confirmed",
        f"{corrects} AS corrects",
        f"CASE WHEN {all_present} THEN {key_raw} END AS key_raw",
    ]
    cols += [f"{_clean(src + '.' + qi(c))} AS {qi(c)}" for c in et.compared_fields()]
    cols += [f"{src}.{qi(c)}" for c in extra]
    return f"SELECT {', '.join(cols)} FROM {relation} AS {src}"


UNPARSED_TIME = "does not parse as a timestamp"


def unparsed_times(et: EntityType, relation: str, now) -> str:
    """The source rows whose observed_at is given but does not parse as a timestamp (staging
    keeps it empty): their record ids, for ``<type>__intake_issues``."""
    t = _clean(f"s.{qi(et.observed_at)}")
    stamp = f"CAST({q(now.isoformat(sep=' '))} AS TIMESTAMP)"
    return (
        f"SELECT {_clean('s.' + qi(et.record_id))} AS record_id, {q(et.observed_at)} AS field, "
        f"{q(UNPARSED_TIME)} AS issue, {stamp} AS first_seen FROM {relation} s WHERE {t} IS NOT "
        f"NULL AND {instant(t)} IS NULL"
    )


def staged_records(et: EntityType, raw: str, norm_map: str, keys: dict[str, str]) -> str:
    """Staged rows with their normal forms: the key's, and every column of
    ``EntityType.norm_columns``. A declared normaliser's normal form comes from the lookup table
    (``keys`` maps a normaliser name to its lookup key); the built-in one is computed here."""
    joins, cols, by_col = [], [], {}
    for i, (col, f, n) in enumerate(et.norm_columns()):
        if n is None:
            expr = norm(f"r.{qi(f)}", et)
        else:
            m = f"m{i}"
            joins.append(
                f"LEFT JOIN {norm_map} {m} ON {m}.fn = {q(keys[n])} AND {m}.raw = r.{qi(f)}"
            )
            expr = f"{m}.norm"
        cols.append(f"{expr} AS {col}")
        by_col[col] = expr
    parts = [by_col[et.norm_column(k)] for k in et.key_fields]
    present = " AND ".join(f"r.{qi(k)} IS NOT NULL" for k in et.key_fields)
    joined = " || '|' || ".join(parts)
    key_norm = f"CASE WHEN {present} THEN {joined} END AS key_norm"
    return f"SELECT r.*, {key_norm}, {', '.join(cols)} FROM {raw} r {' '.join(joins)}"


def record_columns(et: EntityType) -> list[str]:
    """The columns of the records table, in order: ``staged_raw``'s, then ``staged_records``'
    normal forms. Records are inserted by these names, never by position."""
    raw = ["record_id", "source", "observed_at", "confirmed", "corrects", "key_raw"]
    return raw + et.compared_fields() + ["key_norm"] + [c for c, _, _ in et.norm_columns()]


def norm_inputs(et: EntityType, raw: str, norm_map: str, keys: dict[str, str]) -> str:
    """Distinct (lookup key, raw value) pairs in staged rows that the lookup table lacks."""
    parts = []
    for _, f, n in et.norm_columns():
        if n is not None:
            parts.append(
                f"SELECT DISTINCT {q(keys[n])} AS fn, {qi(f)} AS raw FROM {raw} WHERE {qi(f)} IS "
                "NOT NULL"
            )
    if not parts:
        return ""
    return (
        f"SELECT DISTINCT u.fn, u.raw FROM ({' UNION ALL '.join(parts)}) u WHERE NOT EXISTS "
        f"(SELECT 1 FROM {norm_map} m WHERE m.fn = u.fn AND m.raw = u.raw) ORDER BY u.fn, u.raw"
    )


def _col(field: str, rule: MatchRule, et: EntityType) -> str:
    return field if rule.kind == "exact" else et.norm_column(field, rule.normaliser_for(field))


def _cmp(alias: str, field: str, rule: MatchRule, et: EntityType) -> str:
    return f"{alias}.{qi(_col(field, rule, et))}"


# ------------------------------------------------------------------ block sizes
#
# A block is the set of records with equal, non-null values on the columns a rule (or one of
# the model's blocking rules) compares; a rule compares only pairs inside a block, so a block of
# n records costs n(n-1)/2 comparisons. A block bigger than ``max_block_size`` is recorded in
# <entity>__oversized_blocks and no rule compares pairs inside it (other rules still can),
# except a rule on the business key alone (``key_rule``): an exact key match is never dropped
# for block size, so it links each record of the block to the block's first record (n - 1
# pairs, the same entity).
# Records are never removed, so a block that was too big stays too big: batch and incremental
# runs skip the same blocks.


def _block(alias: str, cols) -> str:
    """The block a record is in, for these columns: their values as one text, or NULL."""
    vals = [f"CAST({alias}.{qi(c)} AS VARCHAR)" for c in cols]
    if len(vals) == 1:
        return vals[0]
    nulls = " OR ".join(f"{v} IS NULL" for v in vals)
    return f"CASE WHEN {nulls} THEN NULL ELSE CONCAT_WS(CHR(31), {', '.join(vals)}) END"


def block_id(cols) -> str:
    return "+".join(cols)


def not_oversized(et: EntityType, cols, alias: str, alias_cols=None) -> str:
    """True unless the record ``alias`` is in an oversized block for ``cols`` (the staged
    columns; ``alias_cols`` names them on ``alias`` when it is a projection)."""
    return (
        f"NOT EXISTS (SELECT 1 FROM {et.table('oversized_blocks')} o WHERE o.block_id = "
        f"{q(block_id(cols))} AND o.block = {_block(alias, alias_cols or cols)})"
    )


def blocks(et: EntityType) -> dict[str, tuple[tuple[str, ...], list[str]]]:
    """Every kind of block the definition compares in: block id -> (staged columns, the rules
    that compare in it)."""
    out: dict[str, tuple[tuple[str, ...], list[str]]] = {}
    for r in et.match_rules + et.candidate_rules:
        cols = tuple(_col(f, r, et) for f in r.fields)
        out.setdefault(block_id(cols), (cols, []))[1].append(r.name)
    return out  # a matcher's blocking is its own (Splink's): not capped here


def oversized_blocks(et: EntityType, records: str, new: str, known: str, now: str) -> str:
    """Blocks of the records in ``new`` that, counted over all ``records``, have more than
    ``max_block_size`` records and are not in ``known`` yet."""
    parts = []
    by_name = {r.name: r for r in et.match_rules}
    for bid, (cols, rules) in blocks(et).items():
        blk = _block("x", cols)
        # a key rule still links the block's records, each to its first: said so by its name
        named = [
            f"{n} (on the key: each record linked to the block's first)"
            if n in by_name and key_rule(by_name[n], et)
            else n
            for n in rules
        ]
        parts.append(  # distinct records: the versions of one record count once
            f"SELECT {q(bid)} AS block_id, blk AS block, COUNT(DISTINCT record_id) AS size, "
            f"{q(', '.join(named))} AS rules, {now} AS first_seen FROM (SELECT x.record_id, "
            f"{blk} AS blk FROM {records} x) b WHERE blk IS NOT NULL AND blk IN (SELECT "
            f"{_block('n', cols)} FROM {new} n) AND blk NOT IN (SELECT block FROM {known} WHERE "
            f"block_id = {q(bid)}) GROUP BY blk HAVING COUNT(DISTINCT record_id) > "
            f"{int(et.max_block_size)}"
        )
    if not parts:
        v = "CAST(NULL AS VARCHAR)"
        return (
            f"SELECT {v} AS block_id, {v} AS block, CAST(NULL AS BIGINT) AS size, {v} AS rules, "
            "CAST(NULL AS TIMESTAMP) AS first_seen WHERE FALSE"
        )
    return " UNION ALL ".join(parts)


def in_blocks(et: EntityType, records: str, oversized: str) -> str:
    """The records whose values put them in one of the blocks listed in ``oversized``."""
    parts = [
        f"SELECT x.record_id FROM {records} x WHERE {_block('x', cols)} IN (SELECT block FROM "
        f"{oversized} WHERE block_id = {q(bid)})"
        for bid, (cols, _) in blocks(et).items()
    ]
    return " UNION ".join(parts) or "SELECT CAST(NULL AS VARCHAR) AS record_id WHERE FALSE"


def key_rule(rule: MatchRule, et: EntityType) -> bool:
    """A rule on the business key alone (no rule for a missing key, no guard): an exact key
    match it makes is never dropped for block size; in an oversized block it links each record
    to one record of the block (``match_pairs``)."""
    return (
        rule in et.match_rules
        and not rule.when_key_missing
        and set(rule.fields) == set(et.key_fields)
        and not (et.key_guard and rule.name in et.key_guard.rules)
        and not (et.lookalike_guard and rule.name in et.lookalike_guard.rules)
    )


def _rule_join(
    rule: MatchRule,
    et: EntityType,
    a: str = "a",
    b: str = "b",
    *,
    guard: bool = True,
    capped: bool = True,
) -> str:
    conds = [f"{_cmp(a, f, rule, et)} = {_cmp(b, f, rule, et)}" for f in rule.fields]
    if capped:
        conds.append(not_oversized(et, tuple(_col(f, rule, et) for f in rule.fields), a))
    if rule.when_key_missing:
        conds.append(f"({a}.key_raw IS NULL OR {b}.key_raw IS NULL)")
    if guard and et.key_guard and rule.name in et.key_guard.rules:
        conds.append(f"NOT {guard_fires(et, a, b)}")
    if guard and et.lookalike_guard and rule.name in et.lookalike_guard.rules:
        conds.append(f"NOT {lookalike_fires(et, a, b)}")
    return " AND ".join(conds)


def word_overlap(x: str, y: str) -> str:
    """Jaccard similarity of the sets of words of two normalised texts (0 to 1)."""
    xs, ys = f"STRING_SPLIT({x}, ' ')", f"STRING_SPLIT({y}, ' ')"
    return (
        f"(ARRAY_LENGTH(LIST_INTERSECT({xs}, {ys})) * 1.0 / "
        f"ARRAY_LENGTH(LIST_DISTINCT(LIST_CONCAT({xs}, {ys}))))"
    )


def char_similarity(x: str, y: str) -> str:
    """One minus the edit distance over the longer length (0 to 1)."""
    return f"(1.0 - LEVENSHTEIN({x}, {y}) * 1.0 / GREATEST(LENGTH({x}), LENGTH({y})))"


def _similar(x: str, y: str, measure: str, agree_at: float, chars_at: float) -> str:
    """Two present normalised texts agree: equal, or close under the measure (see KeyGuard)."""
    words = f"{word_overlap(x, y)} >= {agree_at}"
    chars = f"{char_similarity(x, y)} >= {chars_at}"
    sims = {"words": [words], "chars": [chars], "best": [words, chars], "exact": []}[measure]
    close = "".join(f" OR {sim}" for sim in sims)
    return f"({x} = {y}{close})"


def _guard_terms(et: EntityType, a: str, b: str) -> list[tuple[str, str, str]]:
    """Per guard field: (field, both present, the two values agree)."""
    g = et.key_guard
    out = []
    for group, f in zip(g.fields, g.labels, strict=True):
        x, y = (_group_text(t, group) for t in (a, b))
        present = f"({x} IS NOT NULL AND {y} IS NOT NULL)"
        agree = f"({present} AND {_similar(x, y, g.measure(f), g.agree_at, g.chars_at)})"
        out.append((f, present, agree))
    return out


def _lookalike_terms(et: EntityType, a: str, b: str) -> list[tuple[str, str, str, str, str]]:
    """Per name field and contact entry of the look-alike guard: (kind, label, both present,
    agree, the field group for display)."""
    g = et.lookalike_guard

    def col(alias: str, f: str) -> str:
        return f"{alias}.{et.norm_column(f, g.normaliser_for(f))}"

    out = []
    for group, label in zip(g.names, g.name_labels, strict=True):
        x, y = (_group_text(t, group, col) for t in (a, b))
        present = f"({x} IS NOT NULL AND {y} IS NOT NULL)"
        agree = f"({present} AND {_similar(x, y, g.measure(label), g.agree_at, g.chars_at)})"
        out.append(("name", label, present, agree, group))
    for alts, label in zip(g.contact, g.contact_labels, strict=True):
        presents, agrees = [], []
        for f in alts:
            x, y = col(a, f), col(b, f)
            p = f"({x} IS NOT NULL AND {y} IS NOT NULL)"
            presents.append(p)
            agrees.append(
                f"({p} AND {_similar(x, y, g.measure(f, 'exact'), g.agree_at, g.chars_at)})"
            )
        out.append(
            ("contact", label, f"({' OR '.join(presents)})", f"({' OR '.join(agrees)})", alts)
        )
    return out


def lookalike_fires(et: EntityType, a: str = "a", b: str = "b") -> str:
    """True when two records' names strongly disagree while every shared contact detail agrees
    (see LookalikeGuard)."""
    terms = _lookalike_terms(et, a, b)
    names = [t for t in terms if t[0] == "name"]
    compared = " + ".join(f"(CASE WHEN {p} THEN 1 ELSE 0 END)" for _, _, p, _, _ in names)
    agreeing = " + ".join(f"(CASE WHEN {ag} THEN 1 ELSE 0 END)" for _, _, _, ag, _ in names)
    contact = " AND ".join(ag for kind, _, _, ag, _ in terms if kind == "contact")
    return f"(({compared}) >= 1 AND ({agreeing}) = 0 AND {contact})"


def lookalike_evidence(et: EntityType, records: str, rec_a: str, rec_b: str) -> str:
    """For one pair: each name field's and contact entry's two values and whether they agree."""
    parts = []
    for i, (kind, label, _, ag, group) in enumerate(_lookalike_terms(et, "a", "b")):
        raw = (_group_raw("a", group), _group_raw("b", group))
        if kind == "contact" and len(group) > 1:  # alternatives: show each one's values
            raw = tuple(
                "NULLIF(CONCAT_WS(' / ', " + ", ".join(f"{t}.{qi(f)}" for f in group) + "), '')"
                for t in ("a", "b")
            )
        parts.append(
            f"SELECT {q(kind)} AS kind, {q(label)} AS field, {raw[0]} AS value_a, "
            f"{raw[1]} AS value_b, COALESCE({ag}, FALSE) AS agrees, {i} AS pos FROM {records} a, "
            f"{records} b WHERE a.record_id = {q(rec_a)} AND b.record_id = {q(rec_b)}"
        )
    return " UNION ALL ".join(parts) + " ORDER BY pos"


def _not_same_key(a: str, b: str) -> str:
    return f"NOT COALESCE({a}.key_norm = {b}.key_norm, FALSE)"


# ------------------------------------------------------------------ corrections
#
# A record whose ``corrects`` names another record is linked to it (rule ``corrects``): it
# joins the entity of the record it corrects, whether or not it repeats the key or any other
# field. When both records carry a key and the keys differ, the link is ambiguous (the
# correction names one record and carries another's key): it merges nothing and a person is
# asked (rule ``correction``). A correction whose record is not loaded links to nothing until
# that record arrives (``Engine.dangling_corrections``).


def _corrects(c: str, t: str) -> str:
    """Record ``c`` corrects record ``t`` (never NULL: safe under NOT and OR)."""
    return f"COALESCE({_corrects_on(c, t)}, FALSE)"


def _corrects_on(c: str, t: str) -> str:
    """Record ``c`` corrects record ``t``, as a join condition: an equality, so that the join is
    a hash join (a NULL there is no match, as FALSE is). The COALESCE of ``_corrects`` made
    every correction join compare every pair of records."""
    return f"{t}.record_id = {c}.corrects AND {c}.record_id <> {t}.record_id"


def _keys_differ(a: str, b: str) -> str:
    return f"COALESCE({a}.key_norm <> {b}.key_norm, FALSE)"


def ambiguous_corrections(et: EntityType, records: str) -> str:
    """Corrections whose key differs from the key of the record they correct. Such a record
    merges with no keyed record: its correction link and its links to keyed records are asked
    about (rule ``correction``), as a keyless bridge's links are."""
    if not et.corrects:
        return "SELECT CAST(NULL AS VARCHAR) AS k WHERE FALSE"
    return (
        f"SELECT DISTINCT c.record_id AS k FROM {records} c JOIN {records} t ON "
        f"{_corrects_on('c', 't')} WHERE {_keys_differ('c', 't')}"
    )


def _held_correction(a: str, b: str, amb: str) -> str:
    """A link between an ambiguous correction and a keyed record."""
    return (
        f"(({a}.record_id IN (SELECT k FROM {amb}) AND {b}.key_raw IS NOT NULL) OR "
        f"({b}.record_id IN (SELECT k FROM {amb}) AND {a}.key_raw IS NOT NULL))"
    )


def corrected(a: str, b: str) -> str:
    """One of the two records corrects the other, unambiguously (their keys do not differ)."""
    return f"(({_corrects(a, b)} OR {_corrects(b, a)}) AND NOT {_keys_differ(a, b)})"


def _group_text(alias: str, group: tuple[str, ...], col=None) -> str:
    col = col or (lambda t, f: f"{t}.{NORM_PREFIX}{f}")
    if len(group) == 1:
        return col(alias, group[0])
    parts = ", ".join(col(alias, f) for f in group)
    return f"NULLIF(CONCAT_WS(' ', {parts}), '')"


def _group_raw(alias: str, group: tuple[str, ...]) -> str:
    if len(group) == 1:
        return f"{alias}.{qi(group[0])}"
    return f"NULLIF(CONCAT_WS(' ', {', '.join(f'{alias}.{qi(f)}' for f in group)}), '')"


def guard_fires(et: EntityType, a: str = "a", b: str = "b") -> str:
    """True when two records' other identifying fields strongly disagree (see KeyGuard)."""
    g = et.key_guard
    terms = _guard_terms(et, a, b)
    compared = " + ".join(f"(CASE WHEN {p} THEN 1 ELSE 0 END)" for _, p, _ in terms)
    agreeing = " + ".join(f"(CASE WHEN {ag} THEN 1 ELSE 0 END)" for _, _, ag in terms)
    return f"(({compared}) >= {g.min_compared} AND ({agreeing}) <= {g.max_agreeing})"


def guard_evidence(et: EntityType, records: str, rec_a: str, rec_b: str) -> str:
    """For one pair: each guard field's two values and whether they agree (for the question)."""
    parts = [
        f"SELECT {q(f)} AS field, {_group_raw('a', grp)} AS value_a, "
        f"{_group_raw('b', grp)} AS value_b, "
        f"COALESCE({ag}, FALSE) AS agrees, {i} AS pos FROM {records} a, {records} b "
        f"WHERE a.record_id = {q(rec_a)} AND b.record_id = {q(rec_b)}"
        for i, ((f, _, ag), grp) in enumerate(
            zip(_guard_terms(et, "a", "b"), et.key_guard.fields, strict=True)
        )
    ]
    return " UNION ALL ".join(parts) + " ORDER BY pos"


def _keyless_rules(et: EntityType) -> list[MatchRule]:
    return [r for r in et.match_rules if r.when_key_missing]


def bridges(et: EntityType, scope: str, records: str) -> str:
    """Records with no key that the rules for missing keys, or the probabilistic tier's merges,
    link to records of two or more different keys. Checked for the records in scope and their
    keyless partners, against all records, so the answer does not depend on which records are
    being recomputed."""
    ask = et.keyless_bridges == "ask"
    rules = _keyless_rules(et) if ask else []
    pr = et.probabilistic if ask else None
    if not rules and not pr:  # a correction links one key at most: no bridge on its own
        return "SELECT CAST(NULL AS VARCHAR) AS k WHERE FALSE"
    near_parts = [
        f"SELECT a.record_id FROM {records} a JOIN {scope} b ON a.record_id <> b.record_id "
        f"AND {_rule_join(r, et, guard=False)} WHERE a.key_raw IS NULL"
        for r in rules
    ]
    if pr:  # keyless records the model merges with a record in scope
        merged = f"({evidence(et, scope, records)}) s WHERE probability >= {_num(pr.merge_at)}"
        near_parts += [
            f"SELECT a FROM {merged} AND key_raw_l IS NULL",
            f"SELECT b FROM {merged} AND key_raw_r IS NULL",
        ]
    near = " UNION ".join(near_parts)
    keyless = f"(SELECT record_id FROM {scope} WHERE key_raw IS NULL UNION {near})"
    links = [
        f"SELECT a.record_id AS k, COALESCE(b.key_norm, b.key_raw) AS key FROM {records} a "
        f"JOIN {records} b ON a.record_id <> b.record_id AND {_rule_join(r, et, guard=False)} "
        f"WHERE a.key_raw IS NULL AND b.key_raw IS NOT NULL AND a.record_id IN {keyless}"
        for r in rules
    ]
    if pr:
        left = f"(SELECT * FROM {records} WHERE record_id IN {keyless})"
        links.append(
            "SELECT CASE WHEN s.key_raw_l IS NULL THEN s.a ELSE s.b END AS k, "
            f"COALESCE(o.key_norm, o.key_raw) AS key FROM ({evidence(et, left, records)}) s "
            f"JOIN {records} o ON o.record_id = CASE WHEN s.key_raw_l IS NULL THEN s.b ELSE s.a END "
            f"WHERE s.probability >= {_num(pr.merge_at)} AND "
            "(s.key_raw_l IS NULL) <> (s.key_raw_r IS NULL)"
        )
    if et.corrects:  # the key of the record a keyless correction names counts as a link
        links.append(
            f"SELECT a.record_id AS k, COALESCE(b.key_norm, b.key_raw) AS key FROM {records} a "
            f"JOIN {records} b ON {_corrects_on('a', 'b')} WHERE a.key_raw IS NULL AND b.key_raw IS "
            f"NOT NULL AND a.record_id IN {keyless}"
        )
    union = " UNION ".join(links)
    return f"SELECT k FROM ({union}) l GROUP BY k HAVING COUNT(DISTINCT key) >= 2"


def _not_bridged(a: str, b: str, bridge_table: str) -> str:
    return (
        f"NOT ({a}.record_id IN (SELECT k FROM {bridge_table}) OR "
        f"{b}.record_id IN (SELECT k FROM {bridge_table}))"
    )


def match_pairs(
    et: EntityType, scope: str, bridge_table: str | None = None, ambiguous: str | None = None
) -> str:
    """Pairs of records in scope that a match rule says are the same; first rule wins.

    With ``bridge_table``, the rules for missing keys link no record listed in it. A correction
    is linked to the record it corrects (rule ``corrects``) before any rule."""
    parts = []
    if et.corrects:
        parts.append(
            "SELECT LEAST(c.record_id, t.record_id) AS a, GREATEST(c.record_id, t.record_id) AS b, "
            f"{q(CORRECTS)} AS rule, -1 AS prio, CAST(NULL AS DOUBLE) AS probability, "
            "CAST(NULL AS VARCHAR) AS model_sha256, CAST(NULL AS DOUBLE) AS merge_at FROM "
            f"{scope} c JOIN {scope} t ON {_corrects_on('c', 't')} WHERE NOT "
            f"{_keys_differ('c', 't')}"
        )
    for i, r in enumerate(et.match_rules):
        join = _rule_join(r, et)
        if bridge_table and r.when_key_missing:
            join += f" AND {_not_bridged('a', 'b', bridge_table)}"
        if ambiguous:
            join += f" AND NOT {_held_correction('a', 'b', ambiguous)}"
        parts.append(
            f"SELECT a.record_id AS a, b.record_id AS b, {q(r.name)} AS rule, {i} AS prio, "
            "CAST(NULL AS DOUBLE) AS probability, CAST(NULL AS VARCHAR) AS model_sha256, "
            "CAST(NULL AS DOUBLE) AS merge_at "
            f"FROM {scope} a JOIN {scope} b ON a.record_id < b.record_id AND {join}"
        )
        if key_rule(r, et):  # an oversized block of one key: each record to its first one
            cols = tuple(_col(f, r, et) for f in r.fields)
            blk = _block("x", cols)
            held = f" AND NOT {_held_correction('m', 'x', ambiguous)}" if ambiguous else ""
            parts.append(
                f"SELECT m.record_id AS a, x.record_id AS b, {q(r.name)} AS rule, {i} AS prio, "
                "CAST(NULL AS DOUBLE) AS probability, CAST(NULL AS VARCHAR) AS model_sha256, "
                "CAST(NULL AS DOUBLE) AS merge_at FROM (SELECT blk, MIN(record_id) AS record_id "
                f"FROM (SELECT x.record_id, {blk} AS blk FROM {scope} x WHERE NOT "
                f"{not_oversized(et, cols, 'x')}) GROUP BY blk) f JOIN {scope} m ON "
                f"m.record_id = f.record_id JOIN {scope} x ON {blk} = f.blk AND x.record_id > "
                f"f.record_id{held}"
            )
    pr = et.probabilistic
    if pr:  # after every deterministic rule: a rule that already merges keeps the pair
        guard = ""
        if et.key_guard and et.key_guard.models:  # by default: as for rules, a shared key with
            # strong disagreement goes to a person, whatever the model's probability
            guard = (
                f" AND NOT EXISTS (SELECT 1 FROM {scope} ga JOIN {scope} gb ON "
                f"ga.record_id = s.a AND gb.record_id = s.b AND ga.key_norm = gb.key_norm AND "
                f"{guard_fires(et, 'ga', 'gb')})"
            )
        lg = et.lookalike_guard
        if lg and lg.models:  # names disagree, contact details agree: a person decides
            guard += (
                f" AND NOT EXISTS (SELECT 1 FROM {scope} la JOIN {scope} lb ON "
                f"la.record_id = s.a AND lb.record_id = s.b AND {_not_same_key('la', 'lb')} AND "
                f"{lookalike_fires(et, 'la', 'lb')})"
            )
        parts.append(
            f"SELECT a, b, {q(pr.name)} AS rule, {len(et.match_rules)} AS prio, probability, "
            f"model_sha256, {_num(pr.merge_at)} AS merge_at "
            f"FROM ({evidence(et, scope, scope, within=True)}) s "
            f"WHERE probability >= {_num(pr.merge_at)}{_prob_key_missing(pr)}{guard}"
            + (
                f" AND s.a NOT IN (SELECT k FROM {bridge_table}) AND s.b NOT IN "
                f"(SELECT k FROM {bridge_table})"
                if bridge_table
                else ""
            )
            + (
                f" AND NOT ((s.a IN (SELECT k FROM {ambiguous}) AND key_raw_r IS NOT NULL) OR "
                f"(s.b IN (SELECT k FROM {ambiguous}) AND key_raw_l IS NOT NULL))"
                if ambiguous
                else ""
            )
        )
    union = " UNION ALL ".join(parts)
    return (
        "SELECT a, b, rule, probability, model_sha256, merge_at FROM (SELECT a, b, rule, "
        "probability, model_sha256, merge_at, ROW_NUMBER() OVER "
        f"(PARTITION BY a, b ORDER BY prio) AS rn FROM ({union}) u) p WHERE rn = 1"
    )


def _num(x: float) -> str:
    return format(float(x), ".17e")  # a DOUBLE literal that reads back to the same value


def _asked(et: EntityType) -> str:
    """The evidence the pipeline reads: at or above ask_at (pairs kept below it, with
    ``keep_below_ask``, are for explanations only)."""
    return f"e.probability >= {_num(et.probabilistic.ask_at)}"


def evidence(et: EntityType, scope: str, records: str, *, within: bool = False) -> str:
    """The matcher's pairs (at or above ask_at, ``a < b``) with a record in ``scope`` (both, with
    ``within``), with each record's key (``key_raw_l``, ``key_raw_r``)."""
    ev = et.table("evidence")
    cols = (
        "SELECT e.a, e.b, e.probability, e.explanation, e.model_sha256, l.key_raw AS key_raw_l, "
        "r.key_raw AS key_raw_r FROM "
    )
    if within:
        return (
            f"{cols}{ev} e JOIN {scope} l ON l.record_id = e.a JOIN {scope} r ON r.record_id = e.b "
            f"WHERE {_asked(et)}"
        )
    s = f"(SELECT record_id FROM {scope})"
    return (
        f"{cols}{ev} e JOIN {records} l ON l.record_id = e.a JOIN {records} r ON "
        f"r.record_id = e.b WHERE (e.a IN {s} OR e.b IN {s}) AND {_asked(et)}"
    )


def _prob_key_missing(pr) -> str:
    return " AND (key_raw_l IS NULL OR key_raw_r IS NULL)" if pr.when_key_missing else ""


def touching_records(et: EntityType, new: str, records: str) -> str:
    """Record ids that share any match or candidate comparison key with the new records."""
    parts = [f"SELECT record_id FROM {new}"]
    for r in et.match_rules + et.candidate_rules:
        # ignore when_key_missing: a superset is safe
        loose = MatchRule(r.name, r.kind, r.fields, False, r.normalise)
        # a key rule links in an oversized block too: its records are touched
        join = _rule_join(loose, et, guard=False, capped=not key_rule(r, et))
        parts.append(f"SELECT b.record_id FROM {new} a JOIN {records} b ON {join}")
    if et.probabilistic:  # the matcher's pairs with a new record (given before this runs)
        ev, n = et.table("evidence"), f"(SELECT record_id FROM {new})"
        parts.append(
            f"SELECT CASE WHEN e.a IN {n} THEN e.b ELSE e.a END FROM {ev} e WHERE (e.a IN {n} "
            f"OR e.b IN {n}) AND {_asked(et)}"
        )
    if et.corrects:  # the records a new record corrects, and those that correct it
        for c, t in (("a", "b"), ("b", "a")):  # two equi-joins, not one join on an OR
            parts.append(
                f"SELECT b.record_id FROM {new} a JOIN {records} b ON {_corrects_on(c, t)}"
            )
    return " UNION ".join(parts)


def in_force(d: str, decisions: str) -> str:
    """A decision no later decision supersedes (``Engine.revise``)."""
    return f"NOT EXISTS (SELECT 1 FROM {decisions} sup WHERE sup.supersedes = {d}.decision_id)"


def person_links(scope: str, decisions: str) -> str:
    """The latest person decision on each pair of records in scope: 'same' or 'different'."""
    lo, hi = "LEAST(d.rec_a, d.rec_b)", "GREATEST(d.rec_a, d.rec_b)"
    return (
        f"SELECT a, b, value FROM (SELECT {lo} AS a, {hi} AS b, d.value, ROW_NUMBER() OVER "
        f"(PARTITION BY {lo}, {hi} ORDER BY d.decided_at DESC, d.decision_id DESC) AS rn "
        f"FROM {decisions} d WHERE d.kind = 'person' AND d.item_type = 'candidate' AND "
        f"{in_force('d', decisions)} AND "
        f"d.rec_a IN (SELECT record_id FROM {scope}) AND d.rec_b IN (SELECT record_id FROM "
        f"{scope})) x WHERE rn = 1"
    )


def candidates(
    et: EntityType,
    records: str,
    ents: str,
    scope_ids: str,
    bridge_table: str | None = None,
    held: str | None = None,
    ambiguous: str | None = None,
) -> str:
    """Possible duplicates: a candidate rule pairs two records that ended in different entities.

    With a key guard or a look-alike guard, a pair the guard kept apart is always a candidate,
    even when other links put both records in one entity: a person is asked either way.
    """
    none = "CAST(NULL AS DOUBLE) AS probability, CAST(NULL AS VARCHAR) AS explanation"
    if (
        not et.candidate_rules
        and not et.key_guard
        and not et.lookalike_guard
        and not bridge_table
        and not et.probabilistic
        and not held
        and not et.corrects
    ):
        return (
            "SELECT CAST(NULL AS VARCHAR) AS candidate_id, CAST(NULL AS VARCHAR) AS a, "
            f"CAST(NULL AS VARCHAR) AS b, CAST(NULL AS VARCHAR) AS rule, {none} WHERE FALSE"
        )
    scope = f"(SELECT * FROM {records} WHERE record_id IN (SELECT record_id FROM {scope_ids}))"
    # an explicit, unambiguous correction link needs no guard's question
    not_corrected = f" AND NOT {corrected('a', 'b')}" if et.corrects else ""
    parts = [
        f"SELECT LEAST(a.record_id, b.record_id) AS a, GREATEST(a.record_id, b.record_id) AS b, "
        f"{q(r.name)} AS rule, {i} AS prio, {none} "
        f"FROM {scope} a JOIN {records} b ON a.record_id <> b.record_id AND {_rule_join(r, et)}"
        for i, r in enumerate(et.candidate_rules)
    ]
    pr = et.probabilistic
    if pr:  # between the two thresholds: a person decides, with the model's explanation
        parts.append(
            f"SELECT a, b, {q(pr.name)} AS rule, -1 AS prio, probability, explanation FROM "
            f"({evidence(et, scope, records)}) s WHERE probability >= "
            f"{_num(pr.ask_at)} AND probability < {_num(pr.merge_at)}"
            f"{_prob_key_missing(pr)}"
        )
    if et.key_guard:
        for r in et.match_rules:
            if r.name in et.key_guard.rules:
                join = _rule_join(r, et, guard=False)
                parts.append(
                    "SELECT LEAST(a.record_id, b.record_id) AS a, "
                    f"GREATEST(a.record_id, b.record_id) AS b, {q(KEY_GUARD)} AS rule, -3 AS prio, "
                    f"{none} FROM {scope} a JOIN {records} b ON a.record_id <> b.record_id AND {join} "
                    f"AND {guard_fires(et, 'a', 'b')}{not_corrected}"
                )
    if pr and et.key_guard and et.key_guard.models:  # a model merge the guard held
        parts.append(
            f"SELECT a, b, {q(KEY_GUARD)} AS rule, -3 AS prio, {none} FROM "
            f"({evidence(et, scope, records)}) s JOIN {records} ga ON "
            f"ga.record_id = s.a JOIN {records} gb ON gb.record_id = s.b WHERE s.probability >= "
            f"{_num(pr.merge_at)} AND ga.key_norm = gb.key_norm AND "
            f"{guard_fires(et, 'ga', 'gb')}{_prob_key_missing(pr)}"
            + (f" AND NOT {corrected('ga', 'gb')}" if et.corrects else "")
        )
    lg = et.lookalike_guard
    if lg:
        for r in et.match_rules:
            if r.name in lg.rules:
                join = _rule_join(r, et, guard=False)
                parts.append(
                    "SELECT LEAST(a.record_id, b.record_id) AS a, "
                    f"GREATEST(a.record_id, b.record_id) AS b, {q(LOOKALIKE)} AS rule, "
                    f"-4 AS prio, {none} FROM {scope} a JOIN {records} b ON "
                    f"a.record_id <> b.record_id AND {join} AND {lookalike_fires(et, 'a', 'b')}"
                    f"{not_corrected}"
                )
    if pr and lg and lg.models:  # a model merge the look-alike guard held
        parts.append(
            f"SELECT a, b, {q(LOOKALIKE)} AS rule, -4 AS prio, {none} FROM "
            f"({evidence(et, scope, records)}) s JOIN {records} la ON "
            f"la.record_id = s.a JOIN {records} lb ON lb.record_id = s.b WHERE s.probability >= "
            f"{_num(pr.merge_at)} AND {_not_same_key('la', 'lb')} AND "
            f"{lookalike_fires(et, 'la', 'lb')}{_prob_key_missing(pr)}"
            + (f" AND NOT {corrected('la', 'lb')}" if et.corrects else "")
        )
    if bridge_table:
        in_scope = f"(SELECT record_id FROM {scope_ids})"
        for r in _keyless_rules(et):
            parts.append(
                "SELECT LEAST(a.record_id, b.record_id) AS a, "
                f"GREATEST(a.record_id, b.record_id) AS b, {q(KEYLESS_BRIDGE)} AS rule, "
                f"-2 AS prio, {none} FROM {records} a JOIN {records} b ON a.record_id <> b.record_id AND "
                f"{_rule_join(r, et, guard=False)} WHERE a.key_raw IS NULL AND b.key_raw IS NOT "
                f"NULL AND a.record_id IN (SELECT k FROM {bridge_table}) AND "
                f"(a.record_id IN {in_scope} OR b.record_id IN {in_scope})"
            )
    if bridge_table and pr:  # the model's merges a bridge record was held from
        parts.append(
            "SELECT LEAST(a, b) AS a, GREATEST(a, b) AS b, "
            f"{q(KEYLESS_BRIDGE)} AS rule, -2 AS prio, {none} FROM "
            f"({evidence(et, scope, records)}) s WHERE probability >= "
            f"{_num(pr.merge_at)} AND ((key_raw_l IS NULL AND key_raw_r IS NOT NULL AND a IN "
            f"(SELECT k FROM {bridge_table})) OR (key_raw_r IS NULL AND key_raw_l IS NOT NULL AND "
            f"b IN (SELECT k FROM {bridge_table})))"
        )
    if et.corrects:  # a correction that names one record and carries another key: ask
        for c, t in (("a", "b"), ("b", "a")):  # two equi-joins, not one join on an OR
            parts.append(
                "SELECT LEAST(a.record_id, b.record_id) AS a, "
                f"GREATEST(a.record_id, b.record_id) AS b, {q(CORRECTION)} AS rule, -6 AS prio, "
                f"{none} FROM {scope} a JOIN {records} b ON {_corrects_on(c, t)} AND "
                f"{_keys_differ('a', 'b')}"
            )
    if ambiguous:  # its links to keyed records, held
        for r in et.match_rules:
            parts.append(
                "SELECT LEAST(a.record_id, b.record_id) AS a, "
                f"GREATEST(a.record_id, b.record_id) AS b, {q(CORRECTION)} AS rule, -6 AS prio, "
                f"{none} FROM {scope} a JOIN {records} b ON a.record_id <> b.record_id AND "
                f"{_rule_join(r, et, guard=False)} AND {_held_correction('a', 'b', ambiguous)}"
            )
        if pr:
            parts.append(
                f"SELECT a, b, {q(CORRECTION)} AS rule, -6 AS prio, {none} FROM "
                f"({evidence(et, scope, records)}) s WHERE probability >= "
                f"{_num(pr.merge_at)} AND ((a IN (SELECT k FROM {ambiguous}) AND key_raw_r "
                f"IS NOT NULL) OR (b IN (SELECT k FROM {ambiguous}) AND key_raw_l IS NOT NULL))"
            )
    if held:  # links that would join records a person decided are different
        parts.append(
            f"SELECT a, b, {q(CANNOT_LINK)} AS rule, -5 AS prio, CAST(NULL AS DOUBLE) AS "
            f"probability, explanation FROM {held}"
        )
    union = " UNION ALL ".join(parts)
    # a held link is its own question, apart from any earlier one about the same pair
    held_id = (
        f"CASE WHEN p.rule = {q(CANNOT_LINK)} THEN {q(CANNOT_LINK + '|')} || "
        "SPLIT_PART(p.explanation, CHR(31), 1) || '|' ELSE '' END"
    )
    return (
        f"SELECT {tuple_id(held_id, 'p.a', 'p.b')} AS candidate_id, p.a, p.b, p.rule, "
        "p.probability, "
        "p.explanation FROM (SELECT a, b, rule, probability, explanation, "
        f"ROW_NUMBER() OVER (PARTITION BY a, b ORDER BY prio) AS rn FROM ({union}) u) p "
        f"JOIN {ents} ea ON ea.record_id = p.a JOIN {ents} eb ON eb.record_id = p.b "
        f"WHERE p.rn = 1 AND (ea.entity_id <> eb.entity_id OR p.rule IN "
        f"({q(KEY_GUARD)}, {q(LOOKALIKE)}))"
    )


_SURV_COLS = "view, entity_id, attribute, record_id, source, value, nvalue, observed_at"


def _metric(rule: str, et: EntityType) -> str:
    if rule == "correction_supersedes":
        return "CASE WHEN superseded THEN 1 ELSE 0 END"
    if rule == "confirmed_beats_proposed":
        return "CASE WHEN confirmed THEN 0 ELSE 1 END"
    if rule == "source_precedence":
        if not et.source_precedence:
            return "0"
        whens = " ".join(f"WHEN {q(s)} THEN {i}" for i, s in enumerate(et.source_precedence))
        return f"CASE source {whens} ELSE {len(et.source_precedence)} END"
    if rule == "most_recent":
        return "observed_at DESC NULLS LAST"
    if rule == "most_sources":
        return "score DESC"
    if rule == "ranked_sources":
        worst = max((r for _, r, _ in et.source_ranking), default=0) + 1
        whens = " ".join(f"WHEN {q(s)} THEN {r}" for s, r, _ in et.source_ranking)
        return f"CASE source {whens} ELSE {worst} END"
    raise ValueError(rule)


def _vote_weight(et: EntityType) -> str:
    """One source's vote for most_sources, as an exact decimal (sums do not depend on order)."""
    if et.trust_from_ranking:
        pairs, default = [(s, t) for s, _, t in et.source_ranking], "0.5"
    elif et.source_trust:
        pairs, default = list(et.source_trust), "1"
    else:
        return "CAST(1 AS DECIMAL(18, 6))"
    whens = " ".join(f"WHEN {q(s)} THEN CAST({w} AS DECIMAL(18, 6))" for s, w in pairs)
    return f"CASE source {whens} ELSE CAST({default} AS DECIMAL(18, 6)) END"


def survivors(et: EntityType, scope: str, ents: str) -> str:
    """For each view, entity and attribute: the candidates no survivorship rule removed.

    Rules run in the declared order until the remaining candidates agree. Each keeps its
    best-ranked candidates. ``rule`` is the last rule that reduced the number of distinct values;
    if none did, the candidates agreed from the start. Once they agree, no record is dropped, so
    every agreeing record stays in the value's lineage.
    """
    blocks = []
    for view in et.views:
        for attr in et.attributes:
            blocks.append(_survivor_chain(et, view, attr.name, attr.survivorship, scope, ents))
    return " UNION ALL ".join(f"SELECT * FROM ({b}) v{i}" for i, b in enumerate(blocks))


def _claims_base(et, view: View, attr: str, scope: str, ents: str) -> str:
    """Every claim on one attribute in one view, before any survivorship rule."""
    ncol = et.norm_column(attr)
    # a value whose normal form is empty (a placeholder, only punctuation) is no claim
    where = f"r.{ncol} IS NOT NULL" + (" AND r.confirmed" if view.only_confirmed else "")
    return (
        f"SELECT {q(view.name)} AS view, e.entity_id, {q(attr)} AS attribute, r.record_id, "
        f"r.source, r.{qi(attr)} AS value, r.{ncol} AS nvalue, r.observed_at, "
        "r.confirmed, (x.cid IS NOT NULL) AS superseded, CAST(NULL AS VARCHAR) AS rule "
        f"FROM {scope} r JOIN {ents} e ON e.record_id = r.record_id "
        # superseded: a record of the same entity corrects it, with a value for the attribute.
        # A correction kept apart (another key: asked about) supersedes nothing, so that batch
        # and incremental runs agree whatever the scope holds.
        f"LEFT JOIN (SELECT DISTINCT c.corrects AS cid, ec.entity_id AS eid FROM {scope} c "
        f"JOIN {ents} ec ON ec.record_id = c.record_id WHERE c.corrects IS NOT NULL "
        f"AND c.{qi(attr)} IS NOT NULL) x ON x.cid = r.record_id AND x.eid = e.entity_id "
        f"WHERE {where}"
    )


def all_claims(et: EntityType, scope: str, ents: str) -> str:
    """Every claim of every view and attribute, before survivorship (``survivors``' columns)."""
    return " UNION ALL ".join(
        f"SELECT {_SURV_COLS}, rule FROM ({_claims_base(et, view, a.name, scope, ents)}) b{i}"
        for i, (view, a) in enumerate((v, a) for v in et.views for a in et.attributes)
    )


def _survivor_chain(et, view: View, attr: str, rules, scope: str, ents: str) -> str:
    base = _claims_base(et, view, attr, scope, ents)
    cols = _SURV_COLS + ", confirmed, superseded"
    ctes = [f"c0 AS ({base})"]
    for k, rule in enumerate(rules, start=1):
        p = f"c{k - 1}"
        part = "PARTITION BY entity_id"
        if rule == "most_sources":
            # a value's score: the votes of the distinct sources giving it (in normal form)
            ctes.append(
                f"w{k} AS (SELECT {cols}, rule, ROW_NUMBER() OVER (PARTITION BY entity_id, "
                f"nvalue, source ORDER BY record_id) AS sn FROM {p})"
            )
            ctes.append(
                f"s{k} AS (SELECT {cols}, rule, SUM(CASE WHEN sn = 1 THEN {_vote_weight(et)} "
                f"ELSE 0 END) OVER (PARTITION BY entity_id, nvalue) AS score FROM w{k})"
            )
            p = f"s{k}"
        ctes.append(
            f"r{k} AS (SELECT {cols}, rule, DENSE_RANK() OVER ({part} ORDER BY {_metric(rule, et)}) "
            f"AS rk, DENSE_RANK() OVER ({part} ORDER BY nvalue) AS dn FROM {p})"
        )
        ctes.append(f"d{k} AS (SELECT {cols}, rule, rk, MAX(dn) OVER ({part}) AS nd FROM r{k})")
        ctes.append(
            f"f{k} AS (SELECT {cols}, rule, nd, DENSE_RANK() OVER ({part} ORDER BY nvalue) AS dn2 "
            f"FROM d{k} WHERE rk = 1 OR nd = 1)"
        )
        ctes.append(
            f"c{k} AS (SELECT {cols}, CASE WHEN MAX(dn2) OVER ({part}) < nd THEN {q(rule)} "
            f"ELSE rule END AS rule FROM f{k})"
        )
    last = f"c{len(rules)}"
    return f"WITH {', '.join(ctes)} SELECT {_SURV_COLS}, rule FROM {last}"


def groups(surv: str) -> str:
    """One row per view, entity and attribute, with a conflict id when values still differ: the
    MD5 of the view, entity, attribute and the set of distinct values, each length-prefixed."""
    part = "LENGTH(nvalue) || ':' || nvalue"
    return (
        "SELECT view, entity_id, attribute, COUNT(DISTINCT nvalue) AS nd, MAX(rule) AS rule, "
        "CASE WHEN COUNT(DISTINCT nvalue) > 1 THEN "
        + tuple_id(
            "view", "entity_id", "attribute", f"STRING_AGG(DISTINCT {part}, '' ORDER BY {part})"
        )
        + " END AS conflict_id "
        f"FROM {surv} GROUP BY view, entity_id, attribute"
    )


def latest_decisions(decisions: str, aliases: str, ents: str) -> str:
    """For each view, entity and attribute of the entities in ``ents``: the latest person's
    decision in force on it (kept with the entity's stable id, followed through aliases after
    a merge)."""
    eid = "COALESCE(al.entity_id, d.entity_id)"
    return (
        "SELECT view, entity_id, attribute, decision_id, value, nvalue FROM (SELECT d.view, "
        f"{eid} AS entity_id, d.attribute, d.decision_id, d.value, d.nvalue, ROW_NUMBER() OVER "
        f"(PARTITION BY d.view, {eid}, d.attribute ORDER BY d.decided_at DESC, d.decision_id "
        f"DESC) AS rn FROM {decisions} d LEFT JOIN {aliases} al ON al.alias_id = d.entity_id "
        f"WHERE d.kind = 'person' AND d.item_type = 'conflict' AND {in_force('d', decisions)}) "
        f"x WHERE rn = 1 AND entity_id IN (SELECT entity_id FROM {ents})"
    )


def _holds(surv: str, d: str, decision_claims: str) -> str:
    """Decision ``d`` holds on the claims in ``surv``: its value is still claimed, and every
    claim with another value is one the person saw, the same record with the same value."""
    same = f"s.view = {d}.view AND s.entity_id = {d}.entity_id AND s.attribute = {d}.attribute"
    return (
        f"(EXISTS (SELECT 1 FROM {surv} s WHERE {same} AND s.nvalue = {d}.nvalue) AND NOT EXISTS "
        f"(SELECT 1 FROM {surv} s WHERE {same} AND s.nvalue <> {d}.nvalue AND NOT EXISTS "
        f"(SELECT 1 FROM {decision_claims} c WHERE c.decision_id = {d}.decision_id AND "
        "c.record_id = s.record_id AND c.nvalue = s.nvalue)))"
    )


def reopened_claims(surv: str, claims: str, latest: str, decision_claims: str) -> str:
    """The claims that put a person's decision back in front of them when the claims changed
    under it (a new claim with another value, a claim whose value changed) and a survivorship
    rule set the chosen value aside: the chosen value's claims are brought back among the
    survivors, so the question reopens with the earlier decision beside it, rather than a rule
    overturning the decision with no question. ``claims``: every claim before survivorship."""
    same = "c.view = d.view AND c.entity_id = d.entity_id AND c.attribute = d.attribute"
    return (
        f"SELECT c.view, c.entity_id, c.attribute, c.record_id, c.source, c.value, c.nvalue, "
        f"c.observed_at, c.rule FROM {claims} c JOIN {latest} d ON {same} AND c.nvalue = d.nvalue "
        f"WHERE NOT {_holds(surv, 'd', decision_claims)} AND NOT EXISTS (SELECT 1 FROM {surv} s "
        "WHERE s.view = c.view AND s.entity_id = c.entity_id AND s.attribute = c.attribute AND "
        "s.nvalue = d.nvalue)"  # only when no survivor carries the chosen value any more
    )


def applied_decisions(grp: str, surv: str, latest: str, decision_claims: str) -> str:
    """For each conflicting view, entity and attribute, the person's decision that holds.

    The decision holds while the claims are the ones the person decided on: its value is still
    claimed, and every claim with another value is a claim the person saw, the same record with
    the same value (a record whose value changed since is a claim they did not see). A new
    record that agrees with the chosen value keeps it; a new record with another value, or a
    changed value, reopens the question (the queue then shows the earlier decision).
    """
    return (
        "SELECT d.view, d.entity_id, d.attribute, d.decision_id, d.value, d.nvalue FROM "
        f"{latest} d JOIN {grp} g ON g.view = d.view AND g.entity_id = d.entity_id AND "
        f"g.attribute = d.attribute WHERE g.nd > 1 AND {_holds(surv, 'd', decision_claims)}"
    )


def view_values(et: EntityType, surv: str, grp: str, applied: str, previous: str, now: str) -> str:
    """The value of each attribute in each view, the rule or decision behind it, and its status.
    ``applied`` holds the person's decisions that still hold (``applied_decisions``)."""
    rep = (
        "SELECT view, entity_id, attribute, value, nvalue FROM (SELECT view, entity_id, "
        "attribute, value, nvalue, "
        "ROW_NUMBER() OVER (PARTITION BY view, entity_id, attribute ORDER BY observed_at DESC "
        f"NULLS LAST, record_id DESC) AS rn FROM {surv}) s WHERE rn = 1"
    )
    new = (
        "SELECT g.view, g.entity_id, g.attribute, "
        "CASE WHEN g.nd = 1 THEN rp.value ELSE d.value END AS value, "
        "CASE WHEN g.nd = 1 THEN rp.nvalue ELSE d.nvalue END AS nvalue, "
        f"CASE WHEN g.nd = 1 THEN COALESCE(g.rule, {q(AGREEMENT)}) END AS rule, "
        "d.decision_id, "
        "CASE WHEN g.nd = 1 THEN 'settled' WHEN d.decision_id IS NOT NULL THEN 'decided' "
        "ELSE 'conflict' END AS status, g.conflict_id "
        f"FROM {grp} g JOIN ({rep}) rp ON rp.view = g.view AND rp.entity_id = g.entity_id "
        f"AND rp.attribute = g.attribute LEFT JOIN {applied} d ON d.view = g.view "
        "AND d.entity_id = g.entity_id AND d.attribute = g.attribute"
    )
    return (
        "SELECT n.view, n.entity_id, n.attribute, n.value, n.rule, n.decision_id, n.status, "
        f"n.conflict_id, COALESCE(p.changed_at, {now}) AS changed_at, n.nvalue, "
        f"{', '.join(typed_columns(et, 'n.value', 'n.attribute'))} FROM ({new}) n "
        f"LEFT JOIN {previous} p ON p.view = n.view AND p.entity_id = n.entity_id "
        "AND p.attribute = n.attribute AND p.status = n.status "
        "AND COALESCE(p.value, '') = COALESCE(n.value, '')"
    )


# ------------------------------------------------------------------ references
#
# A reference field names a thing of another entity type (or of this one) in the same store.
# <type>__references resolves each reference to the referenced type's stable entity id when it
# is read, so a merge or a split of the referenced type moves the reference with no recompute:
# a record id or a key is looked up in the referenced type's current entities, an entity id
# through its aliases.

REFERENCE_STATUSES = ("resolved", "not_found", "ambiguous", "type_missing", "incomparable")


def references(type_name: str, refs: list[dict]) -> str:
    """Every reference of the type's records: record_id, field, referenced_type, entity_id,
    resolved_by (record_id, key, entity_id or alias; NULL unless resolved) and status (see
    ``REFERENCE_STATUSES``). ``refs``: per reference field its ``field``, ``type``, ``by`` and
    ``state`` (``ok``, ``type_missing`` or ``incomparable``: keys the two types do not normalise
    the same way, or a key of several fields)."""
    records = f"{type_name}__records"
    parts = []
    for r in refs:
        f, t, by, state = r["field"], r["type"], r["by"], r["state"]
        col = f"r.{qi(NORM_PREFIX + f) if by == 'key' else qi(f)}"
        head = f"SELECT r.record_id, {q(f)} AS field, {q(t)} AS referenced_type, "
        where = f" WHERE r.{qi(f)} IS NOT NULL"
        if state != "ok":
            parts.append(
                f"{head}CAST(NULL AS VARCHAR) AS entity_id, CAST(NULL AS VARCHAR) AS resolved_by, "
                f"{q(state)} AS status FROM {records} r{where}"
            )
            continue
        ents = f"{t}__entities"
        if by == "record_id" and r.get("normalise") == "id":  # both in the identifier form
            m = (
                f"(SELECT rid, MIN(entity_id) AS entity_id, COUNT(DISTINCT entity_id) AS n FROM "
                f"(SELECT {ident_sql('record_id')} AS rid, entity_id FROM {ents}) x WHERE rid IS "
                "NOT NULL GROUP BY rid)"
            )
            on = f"m.rid = {ident_sql(col)}"
            eid = "CASE WHEN m.n = 1 THEN m.entity_id END"
            how = "CASE WHEN m.n = 1 THEN 'record_id' END"
            status = (
                "CASE WHEN m.n IS NULL THEN 'not_found' WHEN m.n > 1 THEN 'ambiguous' "
                "ELSE 'resolved' END"
            )
        elif by == "record_id":
            m = f"{ents}"
            on = f"m.record_id = {col}"
            eid, how = "m.entity_id", "CASE WHEN m.entity_id IS NOT NULL THEN 'record_id' END"
            status = "CASE WHEN m.entity_id IS NULL THEN 'not_found' ELSE 'resolved' END"
        elif by == "key":  # a key held apart in several entities (the key guard) is ambiguous
            m = (
                f"(SELECT x.key_norm, MIN(e.entity_id) AS entity_id, COUNT(DISTINCT e.entity_id) "
                f"AS n FROM {t}__records x JOIN {ents} e ON e.record_id = x.record_id WHERE "
                "x.key_norm IS NOT NULL GROUP BY x.key_norm)"
            )
            on = f"m.key_norm = {col}"
            eid, how = "CASE WHEN m.n = 1 THEN m.entity_id END", "CASE WHEN m.n = 1 THEN 'key' END"
            status = (
                "CASE WHEN m.n IS NULL THEN 'not_found' WHEN m.n > 1 THEN 'ambiguous' "
                "ELSE 'resolved' END"
            )
        else:  # an entity id it issued: in use, or absorbed by a merge (an alias)
            m = (
                f"(SELECT DISTINCT entity_id AS id, entity_id FROM {ents} UNION ALL SELECT "
                f"a.alias_id, a.entity_id FROM {t}__aliases a WHERE a.entity_id IN (SELECT "
                f"entity_id FROM {ents}))"
            )
            on = f"m.id = {col}"
            eid = "m.entity_id"
            how = "CASE WHEN m.id = m.entity_id THEN 'entity_id' WHEN m.id IS NOT NULL THEN 'alias' END"
            status = "CASE WHEN m.id IS NULL THEN 'not_found' ELSE 'resolved' END"
        parts.append(
            f"{head}{eid} AS entity_id, {how} AS resolved_by, {status} AS status FROM {records} r "
            f"LEFT JOIN {m} m ON {on}{where}"
        )
    return " UNION ALL ".join(parts)


# ------------------------------------------------------------------ typed values
#
# An attribute may declare a datatype. Its text form stays what is matched, chosen, shown and
# traced; the typed form sits next to it. A text casts only when it is written plainly in that
# type, under the one strict cast of ``concilium.datatypes`` (``typed`` is its ``strict_sql``):
# integer ``-12``; decimal(p,s) ``12.5`` with at most s digits after the point and p - s
# before it; date ``2026-01-31``; timestamp in ISO 8601 (``2026-01-31T10:00+05:00``, in UTC; a
# date alone at midnight); boolean true/false, t/f, yes/no, y/n, 1/0 in any case. Any other
# text has no typed form, and is counted (``Engine.cast_failures``).

# one typed column per kind of datatype in <type>__values, so one table holds them all
TYPED_COLUMNS = {
    "integer": ("value_integer", "BIGINT"),
    "decimal": ("value_decimal", "DECIMAL(38, 18)"),
    "date": ("value_date", "DATE"),
    "timestamp": ("value_timestamp", "TIMESTAMP"),
    "boolean": ("value_boolean", "BOOLEAN"),
}


def typed_columns(et: EntityType, value: str, attribute: str) -> list[str]:
    """The typed columns of a view value (``TYPED_COLUMNS``): each attribute's typed form in
    the column of its kind, NULL in the others."""
    out = []
    for kind, (col, typ) in TYPED_COLUMNS.items():
        whens = " ".join(
            f"WHEN {q(a.name)} THEN CAST({typed(value, a.datatype)} AS {typ})"
            for a in et.typed_attributes
            if datatype_kind(a.datatype) == kind
        )
        out.append(
            f"CASE {attribute} {whens} END AS {col}" if whens else f"CAST(NULL AS {typ}) AS {col}"
        )
    return out


def lineage(et: EntityType, surv: str, values: str) -> str:
    """The source records behind each value: survivors that carry the chosen value."""
    return (
        "SELECT DISTINCT s.view, s.entity_id, s.attribute, s.record_id FROM "
        f"{surv} s JOIN {values} v ON v.view = s.view AND v.entity_id = s.entity_id "
        "AND v.attribute = s.attribute WHERE v.value IS NOT NULL AND s.nvalue = v.nvalue"
    )


def conflicts(values: str) -> str:
    """Every conflict, with the person's decision that holds for it (NULL while it is open)."""
    return (
        f"SELECT conflict_id, view, entity_id, attribute, decision_id FROM {values} "
        "WHERE conflict_id IS NOT NULL"
    )


def conflict_claims(surv: str, grp: str) -> str:
    return (
        "SELECT g.conflict_id, s.record_id, s.source, s.value, s.nvalue FROM "
        f"{surv} s JOIN {grp} g ON g.view = s.view AND g.entity_id = s.entity_id "
        "AND g.attribute = s.attribute WHERE g.conflict_id IS NOT NULL"
    )


# ------------------------------------------------------------------ golden satellites
#
# <type>__golden_<view>: the golden history of each stable entity id, the documented output
# that a warehouse (dbt) reads. A row holds every attribute's value in its datatype, its text
# (for a typed attribute), its status, the rule or the person's decision behind it, and the
# records behind it (lineage), with two times (issue #34):
#
# - business time (business_from, business_to): when the row was true at the sources. The row
#   true at a business instant b is what survivorship (the same rules, the same decisions of
#   people) gives over what the sources had said by b: each record as its latest version
#   observed at or before b (a record with no observed_at counts at every instant). The rows
#   change only at the sources' observed_at; the first starts at the entity's earliest
#   observed_at (NULL: no record of it has one), the last has no end.
# - processing time (valid_from, valid_to): when Concilium held the row. A row is valid from
#   the operation that made it until the one that changed any of it, its business times
#   included (valid_to NULL while held); a merged-away or retired entity's rows end.
#
# The rows Concilium holds now (valid_to NULL) are the business history as known now, one row
# per business period; the current golden row is the one of them with no business_to. A record
# that arrives late (observed before others) changes the business history: the rows it changes
# end in processing time and their successors start, so what Concilium held before is kept.

GOLDEN_TIMES = ("valid_from", "valid_to")
BUSINESS_TIMES = ("business_from", "business_to")
# the current golden row of each entity, as Concilium holds it now
CURRENT_ROW = "valid_to IS NULL AND business_to IS NULL"


def golden_layout(et: EntityType) -> list[tuple[str, str]]:
    """The columns of a golden satellite and their SQL types, in order."""
    # the names are config.GOLDEN_COLUMNS and GOLDEN_SUFFIXES, which no attribute may take
    cols = [("entity_id", "VARCHAR"), ("valid_from", "TIMESTAMP"), ("valid_to", "TIMESTAMP"),
            ("business_from", "TIMESTAMP"), ("business_to", "TIMESTAMP")]  # fmt: skip
    types = {"__text": "VARCHAR", "__status": "VARCHAR", "__rule": "VARCHAR",
             "__decision_id": "VARCHAR", "__records": "VARCHAR[]"}  # fmt: skip
    for a in et.attributes:
        cols.append((a.name, sql_type(a.datatype)))
        cols += [
            (f"{a.name}{x}", types[x])
            for x in GOLDEN_SUFFIXES
            if x != "__text" or a.datatype != "text"
        ]
    assert [c for c, _ in cols[:5]] == list(GOLDEN_COLUMNS)
    return cols


# Business history: survivorship runs once over every (entity, business instant) at once. Each
# instant of an entity is a key ``k`` (its rank, 10 digits); a record as of that instant is the
# record id with "@k" after it, in an entity id with "@k" after it, so that the survivorship,
# the decisions and the lineage above run unchanged, each instant apart from the others.
_AT = 11  # the length of "@" and the key


def _at(expr: str, key: str = "p.k") -> str:
    return f"({expr} || '@' || {key})"


def unkeyed(expr: str) -> str:
    """An id with its business instant's key taken off."""
    return f"LEFT({expr}, LENGTH({expr}) - {_AT})"


def business_points(versions: str, ents: str) -> str:
    """Each entity's business instants: the distinct observed_at of its records' versions
    (NULL alone when none has one), each with its key ``k``."""
    timed = (
        f"SELECT DISTINCT e.entity_id, v.observed_at AS b FROM {versions} v JOIN {ents} e ON "
        "e.record_id = v.record_id WHERE v.observed_at IS NOT NULL"
    )
    return (
        "SELECT entity_id, b, LPAD(CAST(ROW_NUMBER() OVER (PARTITION BY entity_id ORDER BY b) "
        f"AS VARCHAR), {_AT - 1}, '0') AS k FROM ({timed} UNION ALL SELECT DISTINCT entity_id, "
        f"CAST(NULL AS TIMESTAMP) FROM {ents} WHERE entity_id NOT IN (SELECT entity_id FROM "
        f"({timed}) t)) x"
    )


def business_scope(versions: str, ents: str, points: str, columns: list[str]) -> str:
    """Every record as of each business instant of its entity (its latest version observed then
    or before; an untimed one always), its id and the id it corrects keyed by the instant, and
    ``_entity``, its entity's id keyed the same way."""
    cols = ", ".join(
        _at("v.record_id") + " AS record_id" if c == "record_id"
        else f"CASE WHEN v.corrects IS NOT NULL THEN {_at('v.corrects')} END AS corrects"
        if c == "corrects" else f"v.{qi(c)}"
        for c in columns
    )  # fmt: skip
    return (
        f"SELECT {cols}, {_at('p.entity_id')} AS _entity FROM {points} p JOIN {ents} e ON "
        f"e.entity_id = p.entity_id JOIN {versions} v ON v.record_id = e.record_id WHERE "
        "p.b IS NULL OR v.observed_at IS NULL OR v.observed_at <= p.b QUALIFY ROW_NUMBER() OVER "
        "(PARTITION BY p.entity_id, p.k, v.record_id ORDER BY v.observed_at DESC NULLS LAST) = 1"
    )


def business_decisions(latest: str, points: str) -> str:
    """The person's decisions in force (``latest_decisions``), at each business instant: a
    decision says what is true, so it holds at every instant where the claims are ones the
    person saw (the same test as now, ``applied_decisions``)."""
    return (
        f"SELECT l.view, {_at('l.entity_id')} AS entity_id, l.attribute, l.decision_id, "
        f"l.value, l.nvalue FROM {latest} l JOIN {points} p ON p.entity_id = l.entity_id"
    )


def business_decision_claims(decision_claims: str, latest: str, points: str) -> str:
    """The claims each decision in force saw, at each business instant of its entity."""
    return (
        f"SELECT c.decision_id, {_at('c.record_id')} AS record_id, c.nvalue FROM "
        f"{decision_claims} c JOIN {latest} l ON l.decision_id = c.decision_id JOIN {points} p "
        "ON p.entity_id = l.entity_id"
    )


def business_lineage(lineage: str) -> str:
    """The lineage at each business instant, with the records' own ids."""
    return (
        f"SELECT view, entity_id, attribute, {unkeyed('record_id')} AS record_id FROM ({lineage}) x"
    )


def business_history(et: EntityType, rows: str, points: str) -> str:
    """The business history from the golden rows at each instant (``rows``: ``golden_rows``
    over the keyed entities): one row per run of equal rows, valid in business time from the
    run's first instant to the next run's (NULL: no end)."""
    data = [c for c, _ in golden_layout(et) if c not in (*GOLDEN_COLUMNS,)]
    w = "PARTITION BY entity_id ORDER BY b"
    same = " AND ".join(f"LAG({qi(c)}) OVER ({w}) IS NOT DISTINCT FROM {qi(c)}" for c in data)
    keep = ", ".join(qi(c) for c in ["entity_id", *data])
    starts = (
        f"CASE WHEN ROW_NUMBER() OVER ({w}) > 1 AND {same} THEN 0 ELSE 1 END"
        if data
        else (f"CASE WHEN ROW_NUMBER() OVER ({w}) > 1 THEN 0 ELSE 1 END")
    )
    at = (
        f"SELECT g.* EXCLUDE (entity_id), p.entity_id, p.b FROM ({rows}) g JOIN {points} p ON "
        f"{_at('p.entity_id')} = g.entity_id"
    )
    return (
        f"SELECT {keep}, b AS business_from, LEAD(b) OVER ({w}) AS business_to FROM (SELECT *, "
        f"{starts} AS starts FROM ({at}) a) r WHERE starts = 1"
    )


def golden_rows(et: EntityType, view: str, values: str, lineage: str, ents: str) -> str:
    """One row per entity in ``ents``: the view's values, typed, with what is behind each (no
    valid_from, valid_to, business_from and business_to)."""
    lin = (
        "(SELECT entity_id, attribute, LIST(record_id ORDER BY record_id) AS recs FROM "
        f"{lineage} WHERE view = {q(view)} GROUP BY entity_id, attribute)"
    )
    cols = ["e.entity_id"]
    for a in et.attributes:
        w = f"v.attribute = {q(a.name)}"
        cols.append(
            f"MAX(CASE WHEN {w} THEN CAST({typed('v.value', a.datatype)} AS "
            f"{sql_type(a.datatype)}) END) AS {qi(a.name)}"
        )
        if a.datatype != "text":
            cols.append(f"MAX(CASE WHEN {w} THEN v.value END) AS {qi(a.name + '__text')}")
        for what, expr in (("status", "v.status"), ("rule", "v.rule"),
                           ("decision_id", "v.decision_id"), ("records", "l.recs")):  # fmt: skip
            cols.append(f"MAX(CASE WHEN {w} THEN {expr} END) AS {qi(a.name + '__' + what)}")
    return (
        f"SELECT {', '.join(cols)} FROM (SELECT DISTINCT entity_id FROM {ents}) e LEFT JOIN "
        f"{values} v ON v.entity_id = e.entity_id AND v.view = {q(view)} LEFT JOIN {lin} l ON "
        "l.entity_id = v.entity_id AND l.attribute = v.attribute GROUP BY e.entity_id"
    )
