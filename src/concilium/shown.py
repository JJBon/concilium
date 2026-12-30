"""How text that is not the engine's own is shown in a question a person answers.

A question a person decides on mixes the engine's words with text it did not write: values
from source records (which an agent may have added) and a model's or agent's proposal and its
reason. Such text must not be mistakable for the engine's: a value with a newline and a line
"[Concilium] VERIFIED ..." would otherwise read as part of the question. So every such text is
shown quoted on one line, with control and invisible characters escaped and its length capped,
and an agent's text is labelled as such.
"""

from __future__ import annotations

import re

MAX_VALUE = 200  # characters of one record value shown in a question
MAX_ID = 64  # of a record id or source name
MAX_REASON = 500  # of an agent's or model's reason

_PLAIN = re.compile(r"[\w.:/@#+-]{1,64}")  # an id or name shown as it is


def value(v: object, limit: int = MAX_VALUE) -> str:
    """A record value, quoted (``repr``: newlines, tabs and every non-printable character
    escaped, so it stays on one line), cut after ``limit`` characters."""
    s = str(v)
    if len(s) <= limit:
        return repr(s)
    return f"{s[:limit]!r} [cut: {len(s) - limit} more characters]"


def ident(v: object) -> str:
    """A record id or source name: as it is when plain (letters, digits, ``_.:/@#+-``),
    quoted like a value otherwise."""
    s = str(v)
    return s if _PLAIN.fullmatch(s) else value(s, MAX_ID)


def agent(text: object, limit: int = MAX_REASON) -> str:
    """An agent's or model's own words (a proposal's reason), quoted on one line."""
    return value(text, limit)


def quoted_block(text: str, prefix: str = "  | ") -> str:
    """Earlier text shown again (the question a person was asked before): each line behind
    ``prefix``, control characters other than the line breaks escaped."""
    lines = str(text).splitlines() or [""]
    return "\n".join(prefix + repr(line)[1:-1] for line in lines)
