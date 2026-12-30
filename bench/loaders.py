"""Turn public benchmark files into the engine's input layout, with the truth beside them.

Each loader reads the raw files (untrusted data, see ``datasets.py``), writes one CSV in the
engine's layout (``record_id``, ``source``, ``observed_at`` and the dataset's own fields) and
returns the truth: the true entity of every record. Nothing here changes a value except where
noted; cleaning beyond the CSV dialect is left to the entity definition.
"""

from __future__ import annotations

import csv
import html
import re
import unicodedata
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

FEBRL_FIELDS = (
    "given_name",
    "surname",
    "street_number",
    "address_1",
    "address_2",
    "suburb",
    "postcode",
    "state",
    "date_of_birth",
    "soc_sec_id",
)
FAKE_FIELDS = ("first_name", "surname", "dob", "city", "email")


@dataclass
class Prepared:
    """A dataset in the engine's layout."""

    path: Path  # CSV with record_id, source, observed_at and the fields
    truth: dict[str, str]  # record id -> true entity
    records: list[dict[str, str | None]] = field(default_factory=list)
    extra: dict = field(default_factory=dict)


def write_csv(path: Path, rows: list[dict], columns: Iterable[str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cols = list(columns)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({c: ("" if r.get(c) is None else r[c]) for c in cols})
    return path


# ---------------------------------------------------------------------------------- Febrl

FEBRL_ID = re.compile(r"^rec-(\d+)-(org|dup-\d+)$")


def read_febrl(path: Path, source: str) -> list[dict[str, str | None]]:
    """One Febrl file. The dialect has a space after each comma, so values are stripped."""
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.reader(f, skipinitialspace=True)
        header = [h.strip() for h in next(reader)]
        if header[0] != "rec_id" or tuple(header[1:]) != FEBRL_FIELDS:
            raise ValueError(f"{path}: unexpected Febrl header {header}")
        rows = []
        for line in reader:
            if not line:
                continue
            vals = [v.strip() or None for v in line]
            rec = dict(zip(header, vals, strict=True))
            if not FEBRL_ID.match(rec["rec_id"] or ""):
                raise ValueError(f"{path}: unexpected record id {rec['rec_id']!r}")
            rows.append(
                {
                    "record_id": rec["rec_id"],
                    "source": source,
                    "observed_at": None,
                    **{k: rec[k] for k in FEBRL_FIELDS},
                }
            )
    return rows


def febrl_entity(record_id: str) -> str:
    """The true person of a Febrl record: the number in ``rec-<n>-org`` or ``rec-<n>-dup-<k>``."""
    m = FEBRL_ID.match(record_id)
    if not m:
        raise ValueError(record_id)
    return m.group(1)


def prepare_febrl(raw: dict[str, Path], which: str, out_dir: Path) -> Prepared:
    """Febrl 1, 2 and 3 are one file to deduplicate; Febrl 4 is two files (4a, 4b) to link."""
    if which == "4":
        rows = read_febrl(raw["dataset4a.csv"], "a") + read_febrl(raw["dataset4b.csv"], "b")
    else:
        rows = read_febrl(raw[f"dataset{which}.csv"], f"febrl{which}")
    cols = ["record_id", "source", "observed_at", *FEBRL_FIELDS]
    path = write_csv(out_dir / f"febrl{which}.csv", rows, cols)
    return Prepared(path, {r["record_id"]: febrl_entity(r["record_id"]) for r in rows}, rows)


# ------------------------------------------------------------------------- Splink fake_1000


def prepare_fake_1000(raw: dict[str, Path], out_dir: Path) -> Prepared:
    with open(raw["fake_1000.csv"], newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        expected = {"unique_id", "cluster", *FAKE_FIELDS}
        if set(reader.fieldnames or ()) != expected:
            raise ValueError(f"unexpected fake_1000 header {reader.fieldnames}")
        rows, truth = [], {}
        for r in reader:
            rid = f"f{int(r['unique_id']):04d}"
            truth[rid] = r["cluster"]
            rows.append(
                {
                    "record_id": rid,
                    "source": "fake_1000",
                    "observed_at": None,
                    **{k: (r[k].strip() or None) for k in FAKE_FIELDS},
                }
            )
    cols = ["record_id", "source", "observed_at", *FAKE_FIELDS]
    return Prepared(write_csv(out_dir / "fake_1000.csv", rows, cols), truth, rows)


# ----------------------------------------------------------------------------------- Book


def isbn13(isbn: str) -> str:
    """ISBN-13 for an ISBN-10 or ISBN-13 (digits, maybe ending in X); hyphens ignored."""
    s = re.sub(r"[^0-9Xx]", "", isbn).upper()
    if len(s) == 13 and s.isdigit():
        return s
    if len(s) == 10 and s[:9].isdigit():
        body = "978" + s[:9]
        total = sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(body))
        return body + str((10 - total % 10) % 10)
    raise ValueError(f"not an ISBN: {isbn!r}")


_ROLE = re.compile(
    r"\((?:author|authors|editor|editors|edt|ed|eds|translator|trans|illustrator|"
    r"foreword|introduction|compiler|contributor|with)\.?\)"
)
_PAREN = re.compile(r"\([^)]*\)|\[[^\]]*\]")
_SEP = re.compile(r";|/|\band\b|&|\bwith\b|\bedited by\b")
_MISSING = {"not available", "n/a", "na", "unknown", "various", "none"}
_SUFFIX = {"jr", "sr", "ii", "iii", "iv", "phd", "md", "dr", "prof", "mr", "mrs", "ms", "by"}


def _words(s: str) -> list[str]:
    out = []
    for w in s.split():
        w = re.sub(r"[^a-z]", "", w)
        if w and w not in _SUFFIX:
            out.append(w)
    return out


def normalise_authors(value: str | None, *, lenient: bool = False) -> tuple[str, ...]:
    """An author list in the normal form of Dong, Berti-Equille and Srivastava (VLDB 2009).

    Their form "preserves the order of the authors and the first name and last name (ignoring
    the middle name) of each author". Here: lower case, HTML entities decoded, accents dropped;
    role markers such as "(Author)" or "(Edt)" act as separators, other bracketed text is
    dropped; authors are split on ``;``, ``/``, ``and``, ``&``, ``with``; a part with commas is
    read as "Last, First" pairs unless every comma-separated part has two or more words (then
    each part is "First ... Last"); each author becomes "first last", keeping only letters.
    With ``lenient``, the first name is cut to its initial ("d knuth"), so an initial and a full
    first name agree. An empty list means no author.
    """
    if not value or value.strip().lower() in _MISSING:
        return ()
    s = html.unescape(value)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = _ROLE.sub(";", s)
    s = _PAREN.sub(" ", s)
    s = re.sub(r"\bet al\b\.?", " ", s)
    out: list[str] = []
    for piece in _SEP.split(s):
        piece = piece.strip(" ,.")
        if not piece:
            continue
        if "," in piece:
            parts = [p for p in (x.strip() for x in piece.split(",")) if _words(p)]
            if len(parts) > 1 and all(len(_words(p)) >= 2 for p in parts):
                names = [(_words(p)[0], _words(p)[-1]) for p in parts]
            else:
                names = []
                for i in range(0, len(parts), 2):
                    last = _words(parts[i])
                    first = _words(parts[i + 1]) if i + 1 < len(parts) else []
                    names.append((first[0] if first else "", last[-1] if last else ""))
        else:
            w = _words(piece)
            if not w:
                continue
            names = [(w[0], w[-1]) if len(w) > 1 else ("", w[0])]
        for first, last in names:
            if lenient:
                first = first[:1]
            out.append(f"{first} {last}".strip())
    return tuple(a for a in out if a)


def authors_text(authors: tuple[str, ...]) -> str | None:
    return "; ".join(authors) or None


def read_book_listings(zip_path: Path) -> list[dict[str, str | None]]:
    """book.txt inside book.zip: tab-separated store, ISBN, title, author list; CRLF lines."""
    with zipfile.ZipFile(zip_path) as z:
        if "book.txt" not in z.namelist():
            raise ValueError(f"{zip_path}: no book.txt")
        text = z.read("book.txt").decode("utf-8")
    rows = []
    for i, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) != 4:
            raise ValueError(f"book.txt line {i}: {len(parts)} fields, expected 4")
        store, isbn, title, authors = (p.strip() or None for p in parts)
        rows.append(
            {
                "record_id": f"l{i:05d}",
                "source": store,
                "observed_at": None,
                "isbn": isbn,
                "title": title,
                "authors": authors,
            }
        )
    return rows


def read_truth_list(path: Path) -> dict[str, str]:
    """A gold or silver file: ISBN-13, a tab, an author list; blank and junk lines skipped."""
    out = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if "\t" not in line:
            continue
        isbn, authors = line.split("\t", 1)
        try:
            out[isbn13(isbn.strip())] = authors.strip()
        except ValueError:
            continue
    return out


def prepare_book(raw: dict[str, Path], out_dir: Path) -> Prepared:
    """Listings as records; ``authors_norm`` is the paper's normal form, for the variant that
    normalises in the pipeline before the engine (as a user's ETL would)."""
    rows = read_book_listings(raw["book.zip"])
    for r in rows:
        r["authors_norm"] = authors_text(normalise_authors(r["authors"]))
    cols = ["record_id", "source", "observed_at", "isbn", "title", "authors", "authors_norm"]
    path = write_csv(out_dir / "book.csv", rows, cols)
    truth = {r["record_id"]: isbn13(r["isbn"]) for r in rows}
    return Prepared(
        path,
        truth,
        rows,
        extra={
            "gold": read_truth_list(raw["book_golden.txt"]),
            "silver": read_truth_list(raw["book_silver.txt"]),
        },
    )
