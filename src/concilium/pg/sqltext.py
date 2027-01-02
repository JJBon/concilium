"""The tool's SQL text: splitting a simple-protocol message into statements, parsing one with
SQLGlot as PostgreSQL, and putting extended-protocol parameters in as typed literals.

Parameters are never pasted into the SQL text: ``$n`` is parsed as a placeholder node, and each
node is replaced with a literal node of the parameter's type (a string, a number, a boolean,
NULL, or a string cast to date or timestamp). The tree is what the gateway reads afterwards.
"""

from __future__ import annotations

import datetime as dt
import math
import re
from decimal import Decimal
from typing import Any

import sqlglot
from sqlglot import exp

from .errors import INVALID_PARAMETER, SYNTAX_ERROR, PgError


def split_statements(sql: str) -> list[str]:
    """Split on semicolons outside quotes ('', E'', "", $tag$...$tag$) and comments."""
    out: list[str] = []
    buf: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":
            escaped = i > 0 and sql[i - 1] in "eE" and (i < 2 or not _ident_char(sql[i - 2]))
            j = i + 1
            while j < n:
                if escaped and sql[j] == "\\":
                    j += 2
                    continue
                if sql[j] == "'":
                    if j + 1 < n and sql[j + 1] == "'":
                        j += 2
                        continue
                    break
                j += 1
            buf.append(sql[i : j + 1])
            i = j + 1
            continue
        if ch == '"':
            j = i + 1
            while j < n:
                if sql[j] == '"':
                    if j + 1 < n and sql[j + 1] == '"':
                        j += 2
                        continue
                    break
                j += 1
            buf.append(sql[i : j + 1])
            i = j + 1
            continue
        if ch == "$" and (i == 0 or not _ident_char(sql[i - 1])):
            m = re.match(r"\$([A-Za-z_][A-Za-z0-9_]*)?\$", sql[i:])
            if m:
                tag = m.group(0)
                j = sql.find(tag, i + len(tag))
                j = n if j == -1 else j + len(tag)
                buf.append(sql[i:j])
                i = j
                continue
        if sql.startswith("--", i):
            j = sql.find("\n", i)
            j = n if j == -1 else j
            buf.append(sql[i:j])
            i = j
            continue
        if sql.startswith("/*", i):
            depth, j = 1, i + 2
            while j < n and depth:
                if sql.startswith("/*", j):
                    depth, j = depth + 1, j + 2
                elif sql.startswith("*/", j):
                    depth, j = depth - 1, j + 2
                else:
                    j += 1
            buf.append(sql[i:j])
            i = j
            continue
        if ch == ";":
            _flush(buf, out)
            buf = []
        else:
            buf.append(ch)
        i += 1
    _flush(buf, out)
    return out


def _ident_char(c: str) -> bool:
    return c.isalnum() or c == "_"


def _flush(buf: list[str], out: list[str]) -> None:
    s = "".join(buf).strip()
    if s and strip_comments(s).strip():
        out.append(s)


def strip_comments(s: str) -> str:
    return re.sub(r"--[^\n]*|/\*.*?\*/", " ", s, flags=re.S)


def first_words(sql: str, n: int = 3) -> list[str]:
    """The statement's first words, upper case, after comments."""
    return strip_comments(sql).upper().split()[:n]


# SQLGlot does not read a keyword as a bare alias (Metabase: "... AS select"): quote it first
_KEYWORD_ALIAS = re.compile(
    r"(?i)\bas\s+(select|insert|update|delete|table|default|group|order|limit)\b(?=\s*[,)\n])"
)


def parse(sql: str) -> exp.Expression:
    """One statement, parsed as PostgreSQL."""
    text = _KEYWORD_ALIAS.sub(lambda m: f'AS "{m.group(1)}"', sql)
    try:
        trees = [t for t in sqlglot.parse(text, read="postgres") if t is not None]
    except sqlglot.errors.ParseError as e:
        first = str(e).splitlines()[0] if str(e) else "cannot parse"
        raise PgError(f"syntax error: {first}", SYNTAX_ERROR) from None
    except sqlglot.errors.TokenError as e:
        raise PgError(f"syntax error: {e}", SYNTAX_ERROR) from None
    if len(trees) != 1:
        raise PgError(
            "cannot insert multiple commands into a prepared statement"
            if len(trees) > 1
            else "empty statement",
            SYNTAX_ERROR,
        )
    return trees[0]


def parameter_numbers(tree: exp.Expression) -> list[int]:
    """The $n numbers in the statement, in order of first use."""
    seen: list[int] = []
    for node in tree.find_all(exp.Parameter):
        n = _param_number(node)
        if n is not None and n not in seen:
            seen.append(n)
    return seen


def _param_number(node: exp.Parameter) -> int | None:
    inner = node.this
    text = inner.name if isinstance(inner, exp.Expression) else str(inner)
    return int(text) if str(text).isdigit() else None


def literal(value: Any) -> exp.Expression:
    """A parameter's value as a literal node: no SQL text is built from it."""
    if value is None:
        return exp.Null()
    if isinstance(value, bool):
        return exp.Boolean(this=value)
    if isinstance(value, int):
        return exp.Literal.number(str(value))
    if isinstance(value, float):
        if not math.isfinite(value):
            raise PgError("a parameter is not a finite number", INVALID_PARAMETER)
        return exp.Literal.number(repr(value))
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise PgError("a parameter is not a finite number", INVALID_PARAMETER)
        return exp.Literal.number(format(value, "f"))
    if isinstance(value, dt.datetime):
        if value.tzinfo is not None:
            value = value.astimezone(dt.UTC).replace(tzinfo=None)
        return exp.cast(
            exp.Literal.string(value.isoformat(sep=" ")), exp.DataType.build("TIMESTAMP")
        )
    if isinstance(value, dt.date):
        return exp.cast(exp.Literal.string(value.isoformat()), exp.DataType.build("DATE"))
    if isinstance(value, str):
        if "\x00" in value:
            raise PgError("a parameter holds a NUL character", INVALID_PARAMETER)
        return exp.Literal.string(value)
    raise PgError(f"a parameter of type {type(value).__name__} is not supported", INVALID_PARAMETER)


def bind(tree: exp.Expression, params: list[Any] | None) -> exp.Expression:
    """The tree with each $n replaced by the literal of parameter n (NULL when ``params`` is
    None: the shape of a statement for Describe)."""
    if not any(True for _ in tree.find_all(exp.Parameter)):
        return tree

    def sub(node: exp.Expression) -> exp.Expression:
        if isinstance(node, exp.Parameter):
            n = _param_number(node)
            if n is None:
                return node
            if params is None:
                return exp.Null()
            if n < 1 or n > len(params):
                raise PgError(f"there is no parameter ${n}", INVALID_PARAMETER)
            return literal(params[n - 1])
        return node

    return tree.copy().transform(sub)
