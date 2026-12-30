"""Named value normalisers, declared per field in the entity definition.

A normaliser is a pipeline of named steps, applied to one text value. The engine uses a field's
normaliser everywhere it compares values of that field: in match rules, in the key guard, and in
survivorship (two values that normalise the same are one value, not a conflict). The value a
view shows is always a value as a source gave it; normal forms are only compared.

Steps are pure Python. When records are staged, the engine normalises each distinct raw value
once and keeps the result in a lookup table (``<entity>__norm_map``) that the SQL joins: plain data,
so it works on any backend without user-defined functions. A lookup entry is keyed by
``map_key``, a hash of the normaliser's steps and vocabulary files, so a changed normaliser
never reuses old normal forms.

Vocabulary steps read SKOS concept schemes from ``vocab/`` (or files named in the definition):
``vocab:<scheme>`` maps every alternative label to its concept's preferred label, so the
vocabulary, not code, says that "Ltd" and "Limited" are one thing.
"""

from __future__ import annotations

import hashlib
import html
import re
import unicodedata
from collections.abc import Callable, Iterable
from functools import cache, lru_cache
from pathlib import Path

Step = Callable[[str], str | None]


class NormaliserError(ValueError):
    """A normaliser step or vocabulary is not valid."""


# ------------------------------------------------------------------------------ vocabularies


def vocab_dir() -> Path:
    """The vocabulary folder: inside the installed package, or at the repository root."""
    packaged = Path(__file__).parent / "vocab"
    if packaged.is_dir():
        return packaged
    return Path(__file__).resolve().parents[2] / "vocab"


def builtin_schemes() -> dict[str, Path]:
    return {p.stem: p for p in sorted(vocab_dir().glob("*.ttl"))}


@cache
def read_scheme(path: Path) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """(preferred label, alternative labels) per concept of the one scheme in a SKOS file."""
    from rdflib import Graph
    from rdflib.namespace import RDF, SKOS

    g = Graph().parse(path, format="turtle")
    schemes = list(g.subjects(RDF.type, SKOS.ConceptScheme))
    if len(schemes) != 1:
        raise NormaliserError(f"{path.name}: expected one skos:ConceptScheme")
    out = []
    for c in sorted(g.subjects(SKOS.inScheme, schemes[0])):
        prefs = [str(x) for x in g.objects(c, SKOS.prefLabel)]
        if len(prefs) != 1:
            raise NormaliserError(f"{path.name}: {c} needs exactly one skos:prefLabel")
        alts = tuple(sorted(str(x) for x in g.objects(c, SKOS.altLabel)))
        out.append((prefs[0], alts))
    return tuple(out)


@cache
def read_table(path: Path) -> tuple[tuple[str, str], ...]:
    """A two-column tab-separated table (``#`` starts a comment)."""
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) != 2:
            raise NormaliserError(f"{path.name}: expected two tab-separated columns: {line!r}")
        rows.append((parts[0], parts[1]))
    return tuple(rows)


# ----------------------------------------------------------------------------- simple steps

_FOLD_EXTRA = str.maketrans(
    {"ø": "o", "Ø": "O", "đ": "d", "Đ": "D", "ł": "l", "Ł": "L", "ı": "i", "ß": "ss", "æ": "ae",
     "Æ": "AE", "œ": "oe", "Œ": "OE", "þ": "th", "Þ": "TH", "ð": "d", "Ð": "D"}
)  # fmt: skip
_DIGRAPHS = re.compile(r"ae|oe|ue|aa")
_NON_WORD = re.compile(r"[^\w&]+|_+")
_SPACES = re.compile(r"\s+")


def nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", s)


def casefold(s: str) -> str:
    return s.casefold()


def fold_accents(s: str) -> str:
    """Letters with diacritics to their base letter ("é" to "e"), plus a few that NFKD keeps
    whole ("ø" to "o", "ß" to "ss")."""
    s = unicodedata.normalize("NFKD", s.translate(_FOLD_EXTRA))
    return unicodedata.normalize("NFC", "".join(c for c in s if not unicodedata.combining(c)))


def fold_digraphs(s: str) -> str:
    """A matching key across transliteration conventions: "ae", "oe", "ue" and "aa" become one
    letter, so German "ü" written "ue" and Scandinavian "å" written "aa" meet the folded
    letter. Lossy on purpose (like a phonetic key): use it for comparison, not display."""
    return _DIGRAPHS.sub(lambda m: m.group(0)[0], s)


def punctuation(s: str) -> str:
    """Punctuation and symbols to spaces (an ampersand stays a word), spaces collapsed."""
    s = s.replace("&", " & ")
    return _SPACES.sub(" ", _NON_WORD.sub(" ", s)).strip()


def sort_words(s: str) -> str:
    return " ".join(sorted(s.split()))


def postcode(s: str) -> str:
    return re.sub(r"[^0-9A-Z]", "", nfkc(s).upper())


def ident(s: str) -> str:
    """An identifier: letters and digits only, upper case."""
    return re.sub(r"[^0-9A-Z]", "", fold_accents(nfkc(s)).upper())


_CONFUSABLE = str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1", "L": "1", "i": "1"})


def confusables(s: str) -> str:
    """In a word that holds a digit, letters typed for digits become digits (O for 0, I or l
    for 1). Words without digits are left alone."""
    return " ".join(
        w.translate(_CONFUSABLE) if any(c.isdigit() for c in w) else w for w in s.split()
    )


def strip_zeros(s: str) -> str:
    """Leading zeros of every run of digits dropped ("REG007" and "REG07" agree)."""
    return re.sub(r"(?<![0-9])0+(?=[0-9])", "", s)


def phone(s: str, country: str | None = None) -> str | None:
    """Digits only. With a country code, "+cc" or "00cc" at the start becomes the trunk "0".
    A number of only zeros is a placeholder: no value."""
    raw = nfkc(s).strip()
    d = re.sub(r"\D", "", raw)
    if country:
        if raw.startswith("+") and d.startswith(country):
            d = "0" + d[len(country) :]
        elif d.startswith("00" + country):
            d = "0" + d[2 + len(country) :]
    if not d or set(d) == {"0"}:
        return None
    return d


def isbn(s: str) -> str:
    """ISBN-13 for an ISBN-10 or ISBN-13; anything else is returned as letters and digits."""
    d = re.sub(r"[^0-9X]", "", nfkc(s).upper())
    if len(d) == 10 and d[:9].isdigit():
        body = "978" + d[:9]
        total = sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(body))
        return body + str((10 - total % 10) % 10)
    return d


# ------------------------------------------------------------------------------------ dates

_MONTHS = {
    m: i
    for i, names in enumerate(
        [
            ("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"),
            ("may",), ("jun", "june"), ("jul", "july"), ("aug", "august"),
            ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
            ("dec", "december"),
        ],
        start=1,
    )
    for m in names
}  # fmt: skip


def _ymd(y: int, m: int, d: int) -> str | None:
    import datetime

    try:
        return datetime.date(y, m, d).isoformat()
    except ValueError:
        return None


def date(s: str, order: str = "dmy") -> str:
    """A calendar date as ``YYYY-MM-DD``, read from the common written forms: ISO (with or
    without a time), ``YYYYMMDD``, ``YYYY/MM/DD``, day-month-year or month-day-year with ``/``,
    ``-`` or ``.`` (``order`` says which, ``dmy`` by default), and month names ("3 March 2001",
    "March 3, 2001"). A bare year stays a year. A value that is not a date is returned cleaned,
    so two different non-dates still differ."""
    t = nfkc(s).strip().lower()
    m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[ t].*)?", t)
    if m:
        return _ymd(int(m[1]), int(m[2]), int(m[3])) or t
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", t)
    if m:
        return _ymd(int(m[1]), int(m[2]), int(m[3])) or t
    m = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", t)
    if m:
        a, b, y = int(m[1]), int(m[2]), int(m[3])
        d, mo = (a, b) if order == "dmy" else (b, a)
        return _ymd(y, mo, d) or t
    words = re.findall(r"[a-z]+|\d+", t)
    if len(words) == 3:
        nums = [w for w in words if w.isdigit()]
        names = [w for w in words if w in _MONTHS]
        if len(nums) == 2 and len(names) == 1:
            y = next((int(n) for n in nums if len(n) == 4), None)
            d = next((int(n) for n in nums if len(n) <= 2), None)
            if y and d:
                return _ymd(y, _MONTHS[names[0]], d) or t
    if re.fullmatch(r"\d{4}", t):
        return t
    return t


# ----------------------------------------------------------------------------- person names

_HONORIFICS = {"mr", "mrs", "ms", "miss", "dr", "prof", "sir", "jr", "sr", "ii", "iii", "iv", "phd", "md"}  # fmt: skip


def _name_words(s: str) -> list[str]:
    out = []
    for w in s.split():
        w = re.sub(r"[^\w]", "", w)
        if w and w not in _HONORIFICS and not w.isdigit():
            out.append(w)
    return out


def _clean_name_text(s: str) -> str:
    return fold_accents(nfkc(html.unescape(s))).casefold()


def person_name(s: str) -> str | None:
    """One person's name as "first last": "Knuth, Donald E." and "Donald E. Knuth" agree;
    middle names, titles and suffixes are dropped."""
    t = _clean_name_text(s)
    if "," in t:
        last, _, rest = t.partition(",")
        lw, fw = _name_words(last), _name_words(rest)
        if lw and fw:
            return f"{fw[0]} {lw[-1]}"
        t = t.replace(",", " ")
    w = _name_words(t)
    if not w:
        return None
    return f"{w[0]} {w[-1]}" if len(w) > 1 else w[0]


_ROLE = re.compile(
    r"\((?:author|authors|editor|editors|edt|ed|eds|translator|trans|illustrator|"
    r"foreword|introduction|compiler|contributor|with)\.?\)"
)
_BRACKETS = re.compile(r"\([^)]*\)|\[[^\]]*\]")
_LIST_SEP = re.compile(r";|/|\band\b|&|\bwith\b|\bedited by\b")
_NO_LIST = {"not available", "n/a", "na", "unknown", "various", "none"}


def name_list(s: str, initials: bool = False) -> str | None:
    """An ordered list of person names, each as "first last", joined by "; ".

    The normal form Dong, Berti-Equille and Srivastava use for author lists (VLDB 2009): the
    order of the names is kept, and each name keeps its first and last name only. Names are
    split on ``;``, ``/``, "and", "&", "with"; role markers such as "(Author)" separate names
    and other bracketed text is dropped; a part with commas is read as "Last, First" pairs
    unless every comma-separated part has two or more words. With ``initials``, a first name
    is cut to its initial, so "D Knuth" and "Donald Knuth" agree.
    """
    t = _clean_name_text(s).strip()
    if not t or t in _NO_LIST:
        return None
    t = _ROLE.sub(";", t)
    t = _BRACKETS.sub(" ", t)
    t = re.sub(r"\bet al\b\.?", " ", t)
    out: list[str] = []
    for piece in _LIST_SEP.split(t):
        piece = piece.strip(" ,.")
        if not piece:
            continue
        if "," in piece:
            parts = [p for p in (x.strip() for x in piece.split(",")) if _name_words(p)]
            if len(parts) > 1 and all(len(_name_words(p)) >= 2 for p in parts):
                names = [(_name_words(p)[0], _name_words(p)[-1]) for p in parts]
            else:
                names = []
                for i in range(0, len(parts), 2):
                    last = _name_words(parts[i])
                    first = _name_words(parts[i + 1]) if i + 1 < len(parts) else []
                    names.append((first[0] if first else "", last[-1] if last else ""))
        else:
            w = _name_words(piece)
            if not w:
                continue
            names = [(w[0], w[-1]) if len(w) > 1 else ("", w[0])]
        for first, last in names:
            if initials:
                first = first[:1]
            name = f"{first} {last}".strip()
            if name:
                out.append(name)
    return "; ".join(out) or None


# ------------------------------------------------------------------------- vocabulary steps


def _label_pattern(labels: Iterable[str]) -> re.Pattern | None:
    labels = sorted({x for x in labels if x}, key=lambda x: (-len(x), x))
    if not labels:
        return None
    alts = "|".join(re.escape(x) for x in labels)
    return re.compile(rf"(?<!\S)(?:{alts})(?!\S)")


def _prepare_labels(labels, before: list[Step]) -> list[str]:
    out = []
    for label in labels:
        v: str | None = label
        for step in before:
            if v is None:
                break
            v = step(v)
        if v:
            out.append(v)
    return out


def _vocab_map(scheme, before: list[Step]) -> Step:
    """Alternative labels to the preferred label (labels normalised like the value so far)."""
    table: dict[str, str] = {}
    for pref, alts in scheme:
        p = _prepare_labels([pref], before)
        if not p:
            continue
        for a in _prepare_labels(alts, before):
            table.setdefault(a, p[0])
    pat = _label_pattern(table)
    if pat is None:
        return lambda s: s

    def step(s: str) -> str:
        return _SPACES.sub(" ", pat.sub(lambda m: table[m.group(0)], s)).strip()

    return step


def _vocab_drop(scheme, before: list[Step]) -> Step:
    """Every label of the scheme removed (noise words, legal forms for a matching key)."""
    labels = _prepare_labels([x for pref, alts in scheme for x in (pref, *alts)], before)
    pat = _label_pattern(labels)
    if pat is None:
        return lambda s: s
    return lambda s: _SPACES.sub(" ", pat.sub(" ", s)).strip()


def _vocab_null(scheme, before: list[Step]) -> Step:
    """No value when the whole value is a label of the scheme (placeholders such as "N/A")."""
    labels = set(_prepare_labels([x for pref, alts in scheme for x in (pref, *alts)], before))
    return lambda s: None if s.strip() in labels else s


def _translit(table) -> Step:
    pairs = dict(table)
    trans = str.maketrans({k: v for k, v in pairs.items() if len(k) == 1})
    return lambda s: s.translate(trans)


# --------------------------------------------------------------------------------- pipelines

SIMPLE: dict[str, Step] = {
    "nfkc": nfkc,
    "casefold": casefold,
    "fold_accents": fold_accents,
    "fold_digraphs": fold_digraphs,
    "punctuation": punctuation,
    "sort_words": sort_words,
    "postcode": postcode,
    "id": ident,
    "confusables": confusables,
    "strip_zeros": strip_zeros,
    "isbn": isbn,
    "person_name": person_name,
}
PARAM_STEPS = ("date", "phone", "name_list", "vocab", "drop", "null_if", "translit")
STEP_NAMES = (*SIMPLE, *PARAM_STEPS)


def _scheme(name: str, extra: dict[str, Path]):
    path = extra.get(name) or builtin_schemes().get(name)
    if path is None:
        raise NormaliserError(f"no vocabulary {name!r} (built in: {sorted(builtin_schemes())})")
    return read_scheme(path)


def build(steps: tuple[str, ...], extra_vocab: dict[str, Path] | None = None) -> Step:
    """One function for a pipeline of named steps; ``None`` (no value) stops the pipeline."""
    extra = extra_vocab or {}
    fns: list[Step] = []
    for spec in steps:
        name, _, arg = spec.partition(":")
        if name in SIMPLE and not arg:
            fns.append(SIMPLE[name])
        elif name == "date" and arg in ("", "dmy", "mdy"):
            fns.append(lambda s, o=arg or "dmy": date(s, o))
        elif name == "phone" and (not arg or arg.isdigit()):
            fns.append(lambda s, c=arg or None: phone(s, c))
        elif name == "name_list" and arg in ("", "initials"):
            fns.append(lambda s, i=bool(arg): name_list(s, initials=i))
        elif name in ("vocab", "drop", "null_if") and arg:
            make = {"vocab": _vocab_map, "drop": _vocab_drop, "null_if": _vocab_null}[name]
            fns.append(make(_scheme(arg, extra), list(fns)))
        elif name == "translit" and arg:
            path = extra.get(f"translit-{arg}") or vocab_dir() / f"translit-{arg}.tsv"
            if not path.is_file():
                raise NormaliserError(f"no transliteration table {arg!r}")
            fns.append(_translit(read_table(path)))
        else:
            raise NormaliserError(f"unknown normaliser step {spec!r}; known: {STEP_NAMES}")

    @lru_cache(maxsize=200_000)
    def run(value: str | None) -> str | None:
        v = value
        for fn in fns:
            if v is None:
                return None
            v = fn(v)
        if v is None:
            return None
        v = v.strip()
        return v or None

    return run


def identity(steps: tuple[str, ...], extra_vocab: dict[str, Path] | None = None) -> str:
    """A SHA-256 of a normaliser's steps and of the content of every vocabulary or table file
    they read: two normalisers with the same identity give the same normal forms."""
    h = hashlib.sha256("\x1f".join(steps).encode())
    extra = extra_vocab or {}
    for spec in steps:
        name, _, arg = spec.partition(":")
        path = None
        if name in ("vocab", "drop", "null_if"):
            path = extra.get(arg) or builtin_schemes().get(arg)
        elif name == "translit":
            path = extra.get(f"translit-{arg}") or vocab_dir() / f"translit-{arg}.tsv"
        if path is not None and Path(path).is_file():
            h.update(Path(path).read_bytes())
    return h.hexdigest()


def map_key(
    pipeline: str, steps: tuple[str, ...], extra_vocab: dict[str, Path] | None = None
) -> str:
    """The lookup key of a normaliser: its name plus a hash of its steps and of the content of
    every vocabulary or table file they read."""
    return f"{pipeline}:{identity(steps, extra_vocab)[:16]}"
