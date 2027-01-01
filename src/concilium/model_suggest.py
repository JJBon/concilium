"""Suggest a Data Vault model for several files: ``concilium model suggest``.

    concilium model suggest FILE... [--questions questions.md] [--name NAME] [--out model.toml]

Deterministic rules on the cross-file profile (``crossprofile.profile_files``); no model call,
no network. Each element of the draft ``model.toml`` carries a ``why`` taken from the measured
evidence; where the evidence is weak the element carries an ``ask`` (a question for the person)
instead of a silent choice. The rules (docs/design/modelling.md, section 6):

- **transaction file**: a unique row id, a date, numbers, and code columns that repeat (many
  rows per value): its rows are events, never updated; it becomes a **transaction link**, its
  other columns (and its row id) the link's payload. A file with no date but two such columns
  is lines of something (invoice lines), a transaction file too;
- **hub of a transaction file's id**: a transaction file whose row id other files point to (an
  invoice number named by lines, credit notes and accruals) keys a hub of that id, which its own
  link and theirs join; a transaction file that names another one so carries an ``ask`` about
  matching the two by amount and date as well (issue #22: a link between two transactions is
  not built), never an element of a kind that does not exist;
- **hub of a transaction's own id**: a transaction file that would point to one hub only (a
  link joins two or more) gets a hub keyed by its row id, with an ``ask`` whether it is one;
- **hub** of the other files: a code or email column, unique per record and mostly filled in
  each file, whose normalised values are found in two or more files; the file with the most
  records names the hub. A file whose key no other entity file shares is keyed by the column
  other files point to (a customer's tax id), its record id when none is. Where the key is
  missing on some rows, a name-like column and another one found together in both files are
  suggested as the rule for a missing key;
- **reference** of a transaction file: a repeating column whose values are found among a hub's
  columns (its key, or a record id of one of its sources: then ``refers_to`` names them), on
  all rows of both files. Found for 95% of rows or more is strong; between 5% and 95% the
  reference is kept with an ``ask``; a code column found nowhere (or for fewer than 5% of rows)
  is a **hub of its own** (the thing the events point to), asked about when found at all;
- **key normal form**: code-shaped values found in another file only once separators are
  removed (``999.000.013``, ``999 000 013``, ``999000013``; the cross-file profile counts both
  forms): the hub's key is compared in the identifier normal form (``normalise = { key = "id" }``)
  and its why gives the counts; a ``refers_to`` column found so, and the sources whose record ids
  it names, say the same;
- **satellite**: the descriptive columns of one hub from one source; versions of a record show
  which columns change, and columns that change apart are asked about;
- **point-in-time table**: a hub with more than one satellite, or with versions;
- **information marts** (issue #41): a dimension per hub, on its golden view current, type 1,
  with its satellites' attributes by name but the personal ones (a hub with no satellite: its
  stable ids only); a fact per link, with its payload and its satellites' attributes but its hub
  references and personal ones. No ask: the why names where the columns come from, the roles
  and the grain, and asks whether they are the columns consumers need (as one_row_per does);
- **metric** (only with ``questions``): a question asking for a count, sum or average, matched
  by its words to a measure of a transaction link; a draft for the person, since a question's
  meaning cannot be measured; a rate needs two measures and is asked about;
- **checks**: each attribute's datatype and whether it is filled on every row today. A datatype
  other than text only when every filled value casts strictly to it (``datatypes``: ISO 8601
  dates and timestamps, plain whole numbers and decimals); the why gives the strict share.

No record value is written: the evidence is counts, shares and column names.
"""

from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path
from typing import Any

from .crossprofile import MAX_GRAIN_SIZE, _comparable, profile_files
from .model import MAX_QUESTIONS_BYTES, dump_model, parse_model, read_questions
from .profile import DEFAULT_SAMPLE, _pct

STRONG = 0.95  # a reference found for this share of rows or more needs no question
WEAK = 0.5  # below this share a reference is weak (kept, with a question)
FLOOR = 0.05  # below this share a column is not taken as a reference (a hub of its own, asked)
MIN_SHARED = 3  # values found in two files for a shared key
REPEATS = 1.5  # rows per value, at least, for a column to point at something
KEY_UNIQUE = 0.95  # of a key's values held by one record only
KEY_FILLED = 0.5

_WORD = re.compile(r"[a-z]+")
# column names that look like a person's contact or identity: drafted as personal, so never a
# dimension of the semantic layer (the person can take one out of the list)
_PERSONAL = re.compile(
    r"(^|_)(e_?mail|mail|phone|mobile|cell|tel|telephone|fax|address|street|postcode|post_code|"
    r"zip|zipcode|birth|birthday|birthdate|dob|ssn|passport|national_id|iban|first_name|"
    r"last_name|surname|full_name|given_name|family_name)($|_)"
)


def _personal(attrs: dict[str, Any], why: str) -> tuple[list[str], str]:
    """The attributes whose names look personal, and the why with the reason."""
    found = [c for c in attrs if _PERSONAL.search(c.lower())]
    if found:
        why += (
            f"; {', '.join(found)} look{'s' if len(found) == 1 else ''} personal (contact or "
            "identity): personal, so never a dimension of the semantic layer"
        )
    return found, why


_AGG_WORDS = [  # (aggregation, phrases); the first that matches wins
    ("rate", ("rate", "share of", "percentage", "percent", "proportion", "fraction")),
    ("average", ("average", "mean", "typical")),
    ("count", ("how many", "number of", "count")),
    ("sum", ("how much", "total", "sum of", "amount")),
]
_GRAINS = {
    "day": ("each day", "per day", "daily", "by day", "a day"),
    "week": ("each week", "per week", "weekly", "by week", "a week"),
    "month": ("each month", "per month", "monthly", "by month", "a month"),
    "quarter": ("each quarter", "per quarter", "quarterly", "by quarter"),
    "year": ("each year", "per year", "yearly", "annually", "by year", "a year"),
}
_DURATION_ASKED = {"long", "last", "duration", "lasting"}
_DURATION_COLUMNS = {"day", "days", "duration", "hour", "hours", "minute", "minutes", "week"}
_TIME_COLUMN = re.compile(r"updated|modified|changed|observed|as_of|_at$|timestamp", re.I)


def singular(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith("s") and not word.endswith("ss") and len(word) > 3:
        return word[:-1]
    return word


def _plural(word: str) -> str:
    if word.endswith("y") and word[-2:-1] not in "aeiou":
        return word[:-1] + "ies"
    return word if word.endswith("s") else word + "s"


def _stems(text: str) -> set[str]:
    return {singular(w) for w in _WORD.findall(text.lower())}


def _name_stems(name: str) -> set[str]:
    return {singular(w) for w in name.lower().split("_") if w}


def _hub_name(column: str) -> str:
    return re.sub(r"_(code|no|num|number|id|ref|key)$", "", column.lower()) or column


def _and(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _n(n: int, what: str, plural: str | None = None) -> str:
    return f"{n} {what if n == 1 else (plural or what + 's')}"


class _Suggester:
    def __init__(self, cp: dict[str, Any], questions: dict[str, str], relative_to: Path | None):
        self.cp = cp
        self.files = {f["name"]: f for f in cp["files"]}
        self.questions = questions
        self.relative_to = relative_to
        self.inclusions = cp["inclusions"]
        self.unanswered: list[str] = []
        self.referenced: dict[str, list[str]] = {}  # hub: the references that point to it
        # hub: the inclusions in the identifier normal form that its key is found by
        self.id_keys: dict[str, list[dict[str, Any]]] = {}
        self.id_record_ids: set[str] = set()  # sources whose record ids are referred to so

    # ------------------------------------------------------------------ helpers

    def col(self, f: str, c: str) -> dict[str, Any]:
        return self.files[f]["columns"][c]

    def inc(self, fa: str, x: str, fb: str | None = None) -> list[dict[str, Any]]:
        return [
            i
            for i in self.inclusions
            if i["from"]["file"] == fa
            and i["from"]["column"] == x
            and (fb is None or i["to"]["file"] == fb)
        ]

    def any_found(self, fa: str, x: str, targets: list[tuple[str, str]]) -> float | None:
        want = {(f, c) for f, c in targets}
        for a in self.cp["found_in_any"]:
            got = {(t["file"], t["column"]) for t in a["in"]}
            if a["from"] == {"file": fa, "column": x} and want <= got and len(want) == len(got):
                return a["rows_share"]
        return None

    # ------------------------------------------------------------------ files

    def is_transaction(self, f: dict[str, Any]) -> tuple[bool, list[str]]:
        """Events: a unique row id, numbers, columns that point to things, and a date (or, for
        lines of something, such as invoice lines, two columns that point to things)."""
        rid = f["record_key"] or []
        if len(rid) != 1 or f["version_time"] or not f["numbers"]:
            return False, []
        found = {
            i["from"]["column"]
            for i in self.inclusions
            if i["from"]["file"] == f["name"] and i["found"] >= MIN_SHARED
        }
        refs = [
            c
            for c, i in f["columns"].items()
            if c not in rid
            and i["shape"] in ("code", "integer")
            and _comparable(c, i)
            and (i["records_per_value"] >= REPEATS or c in found)
        ]
        if not f["dates"] and len(refs) < 2:
            return False, []
        return bool(refs), refs

    def key_candidates(self, f: dict[str, Any]) -> list[str]:
        return [
            c
            for c, i in f["columns"].items()
            if i["shape"] in ("code", "email")
            and i["fill_rate"] >= KEY_FILLED
            and i["per_record_unique"] >= KEY_UNIQUE
            and c != f["version_time"]
        ]

    # ------------------------------------------------------------------ the model

    def suggest(self, name: str, questions_file: str | None) -> dict[str, Any]:
        tx, entity = {}, []
        for f in self.cp["files"]:
            ok, refs = self.is_transaction(f)
            if ok:
                tx[f["name"]] = refs
            else:
                entity.append(f["name"])
        groups = self.hub_groups(entity)
        hubs, sats = [], []
        hub_of_file: dict[str, dict[str, Any]] = {}
        for g in groups:
            h = self.hub(g)
            hubs.append(h)
            for fname in g["files"]:
                hub_of_file[fname] = h
        # a transaction file whose record id other files point to (invoices, from their lines
        # and credit notes): its record id is also the key of a hub, the thing they name
        headers: dict[str, dict[str, Any]] = {}
        for t in tx:
            h = self.header_hub(t, hubs)
            if h:
                headers[t] = h
                hubs.append(h)
        links = []
        for t, refs in tx.items():
            link, new_hubs = self.transaction_link(t, refs, hubs, groups, headers)
            hubs += new_hubs
            links.append(link)
        taken = {h["name"] for h in hubs}
        for lk in links:  # a link and a hub cannot share a name
            if lk["name"] in taken:
                base = "_".join([lk["name"], *(h for h in lk["hubs"] if h != lk["name"])])
                lk["name"] = base if base not in taken else f"{base}_link"
            taken.add(lk["name"])
        for h in hubs:
            outside = h.pop("_outside", None)
            if outside and h["name"] in self.referenced:
                rest = h["ask"].replace(outside, "").strip()
                if rest:
                    h["ask"] = rest
                else:
                    h.pop("ask")
                h["why"] = h["why"].replace(
                    f"; no other file shares a key with {g_main(h)}",
                    f"; no other file shares a key with {g_main(h)}, but "
                    + ", ".join(self.referenced[h["name"]])
                    + " point to it",
                )
        for h in hubs:
            self.id_key(h)
            self.personal_key(h)
        for g, h in zip(groups, hubs, strict=False):
            for fname in g["files"]:
                sats.append(self.satellite(h, g, fname))
        sources = [self.source(f, f["name"] in tx) for f in self.cp["files"]]
        bv = self.business_vault(hubs, sats)
        metrics = self.metrics(links) if self.questions else []
        checks = self.checks(sats, links)
        for h in hubs:
            h.pop("_group", None)
            h.pop("_header", None)
        dimensions, facts = self.marts(hubs, links, sats)
        model: dict[str, Any] = {"name": name}
        if questions_file:
            model["questions"] = questions_file
        for e in hubs + links:
            qs = self.mentioned(e["name"])
            if qs:
                e["answers"] = qs
        return {
            "model": model,
            "sources": sources,
            "hubs": [self.order(h, "hub") for h in hubs],
            "links": [self.order(lk, "link") for lk in links],
            "satellites": sats,
            "business_vault": bv,
            "dimensions": dimensions,
            "facts": facts,
            "metrics": metrics,
            "checks": checks,
        }

    @staticmethod
    def order(e: dict[str, Any], kind: str) -> dict[str, Any]:
        keys = {
            "hub": [
                "name",
                "business_key",
                "sources",
                "key_columns",
                "when_key_missing",
                "normalise",
                "personal",
            ],
            "link": [
                "name",
                "hubs",
                "kind",
                "from",
                "refers_to",
                "normalise",
                "payload",
                "personal",
                "one_row_per",
            ],
        }[kind]
        tail = ["answers", "why", "ask"]
        out = {k: e[k] for k in keys if k in e}
        out.update({k: e[k] for k in tail if k in e})
        out.update({k: v for k, v in e.items() if k not in out})
        return out

    def mentioned(self, name: str) -> list[str]:
        want = _name_stems(name)
        return [q for q, text in self.questions.items() if want <= _stems(text)]

    # ------------------------------------------------------------------ hubs

    def hub_groups(self, entity: list[str]) -> list[dict[str, Any]]:
        """Entity files joined by a shared key: [{files, key: {file: column}, edges}]."""
        cand = {f: set(self.key_candidates(self.files[f])) for f in entity}
        edges = []
        for i in self.inclusions:
            fa, x, fb, y = (
                i["from"]["file"],
                i["from"]["column"],
                i["to"]["file"],
                i["to"]["column"],
            )
            if fa in cand and fb in cand and x in cand[fa] and y in cand[fb] and fa < fb:
                if i["found"] >= MIN_SHARED:
                    edges.append(i)
        parent = {f: f for f in entity}

        def root(f):
            while parent[f] != f:
                f = parent[f]
            return f

        # the strongest shared column joins files first; one key column per file
        edges.sort(key=lambda i: (-i["found"], i["from"]["file"], i["from"]["column"]))
        chosen: dict[str, str] = {}
        used = []
        for e in edges:
            fa, x, fb, y = (
                e["from"]["file"],
                e["from"]["column"],
                e["to"]["file"],
                e["to"]["column"],
            )
            if chosen.get(fa, x) != x or chosen.get(fb, y) != y:
                continue
            chosen[fa], chosen[fb] = x, y
            parent[root(fa)] = root(fb)
            used.append(e)
        groups: dict[str, list[str]] = {}
        for f in entity:
            groups.setdefault(root(f), []).append(f)
        out = []
        for files in groups.values():
            files.sort(key=lambda f: (-self.files[f]["records"], f))
            key = {f: chosen[f] for f in files if f in chosen}
            if not key:
                best = self.own_key(files[0])
                if best:
                    key = {files[0]: best}
            out.append(
                {
                    "files": files,
                    "key": key,
                    "edges": [
                        e for e in used if e["from"]["file"] in files or e["to"]["file"] in files
                    ],
                }
            )
        out.sort(key=lambda g: g["files"][0])
        return out

    def own_key(self, f: str) -> str | None:
        """The file's key: of its record id and key candidates, the one other files point to
        for the most rows; the record id when none is pointed to."""
        rid = self.files[f]["record_key"] or []
        cands = self.key_candidates(self.files[f])
        order = [c for c in dict.fromkeys(rid + cands) if c in self.files[f]["columns"]]
        if not order:
            return None
        pointed = {
            c: max(
                (
                    i["rows_share"]
                    for i in self.inclusions
                    if i["to"] == {"file": f, "column": c}
                    and i["from"]["file"] != f
                    and i["found"] >= MIN_SHARED
                ),
                default=0.0,
            )
            for c in order
        }
        return max(order, key=lambda c: (pointed[c], -order.index(c)))

    def hub(self, g: dict[str, Any]) -> dict[str, Any]:
        main = g["files"][0]
        name = singular(main)
        key = g["key"]
        if not key:
            return {
                "name": name,
                "business_key": [],
                "sources": [main],
                "why": f"{main}: no column looks like a key (a code or email, unique per record)",
                "ask": f"Which column of {main} identifies a {name}?",
                "_group": g,
            }
        kname = key.get(main) or next(iter(key.values()))
        h: dict[str, Any] = {"name": name, "business_key": [kname], "sources": g["files"]}
        other = {f: [c] for f, c in key.items() if c != kname}
        if other:
            h["key_columns"] = other
        parts = []
        for f in g["files"]:
            c = key.get(f)
            if not c:
                continue
            i = self.col(f, c)
            unit = self.files[f]
            filled = _pct(i["fill_rate"])
            parts.append(
                f"{f}.{c} is {'an email' if i['shape'] == 'email' else 'a code'}, filled on "
                f"{filled} of {unit['rows']} rows, held by one record per value"
                + (f" ({i['values_shared']} shared)" if i["values_shared"] else "")
            )
        why = "; ".join(parts)
        asks = []
        if g["edges"]:
            e = max(g["edges"], key=lambda e: e["found"])
            why += f"; {e['found']} values found in both {e['from']['file']} and {e['to']['file']}"
            if e.get("form") == "id":
                self.id_keys.setdefault(name, []).append(e)
            elif e["found_only_normalised"]:
                why += (
                    f" ({e['found_only_normalised']} of them only in the engine's normal form: "
                    "compare it normalised)"
                )
            why += self.not_keys(g, key)
        else:
            why += f"; no other file shares a key with {main}"
            if len(self.files) > 1:
                h["_outside"] = f"Is {main}.{kname} known outside {main}, or only there?"
                asks.append(h["_outside"])
        missing = [f for f in g["files"] if key.get(f) and self.col(f, key[f])["fill_rate"] < 1]
        for f in missing:
            rule = self.missing_key_rule(f, g, key)
            rows = round(self.files[f]["rows"] * (1 - self.col(f, key[f])["fill_rate"]))
            if rule:
                cols, t = rule
                h["when_key_missing"] = cols
                why += (
                    f"; {_n(rows, f'{f} row')} without {key[f]}: {' + '.join(cols)} together are "
                    f"found in both {t['files'][0]} and {t['files'][1]} for "
                    f"{_n(t['found'], 'combination')}, none held by two records of "
                    f"{t['files'][0]}: a rule for a missing key"
                )
            else:
                asks.append(f"{_n(rows, f'{f} row')} have no {key[f]}: how should they be matched?")
        h["why"] = why
        if asks:
            h["ask"] = " ".join(asks)
        h["_group"] = g
        return h

    def personal_key(self, h: dict[str, Any]) -> None:
        """A hub whose key looks personal (its name says contact or identity, as a personal
        attribute's does, or its values are emails): the key part is drafted as personal, so
        the key stays in the vault and the key crosswalk, never a column of a mart."""
        found = []
        for k in h["business_key"]:
            cols = [(f, c) for f in h.get("sources", [])
                    for kk, c in zip(h["business_key"], self.key_of(h, f), strict=False)
                    if kk == k and c in self.files[f]["columns"]]  # fmt: skip
            emails = any(self.col(f, c).get("shape") == "email" for f, c in cols)
            if _PERSONAL.search(k.lower()) or emails:
                found.append(k)
        if found:
            h["personal"] = found
            h["why"] += (
                f"; its key {', '.join(found)} look{'s' if len(found) == 1 else ''} personal "
                "(contact or identity): personal, so it stays in the vault and the key crosswalk "
                f"{h['name']}_keys, and a dimension of the hub shows its stable entity id, not the key"
            )

    def id_key(self, h: dict[str, Any]) -> None:
        """A hub whose key is found, by another file, only once separators are removed (codes
        written with and without them): its key is compared in the identifier normal form,
        with the counts in its why."""
        found = [i for i in self.id_keys.get(h["name"], []) if i["found_only_id"] > 0]
        if not found or len(h["business_key"]) != 1:
            return
        i = max(found, key=lambda i: (i["rows_found"], i["found_only_id"]))
        h["normalise"] = {h["business_key"][0]: "id"}
        h["why"] += (
            f"; the {i['distinct_as_text']} values of {i['from']['file']}.{i['from']['column']} "
            f"are {i['distinct']} once separators are removed, and {i['found']} of those are "
            f"found in {i['to']['file']}.{i['to']['column']} ({i['found_as_text']} before): "
            "codes written with and without separators, so the key is compared in the identifier "
            "normal form (normalise = id: letters and digits only, upper case)"
        )

    def not_keys(self, g: dict[str, Any], key: dict[str, str]) -> str:
        """Why the other columns found in both files are not the key."""
        notes = []
        seen = set()
        for i in self.inclusions:
            fa, x = i["from"]["file"], i["from"]["column"]
            if fa not in g["files"] or i["to"]["file"] not in g["files"] or x == key.get(fa):
                continue
            if x in seen:
                continue
            seen.add(x)
            c = self.col(fa, x)
            if c["shape"] == "name":
                held = [
                    (self.col(f, x)["values_shared"], f)
                    for f in g["files"]
                    if x in self.files[f]["columns"] and self.col(f, x)["values_shared"]
                ]
                text = f"{x} is a name"
                if held:
                    n, f = max(held)
                    text += f" ({_n(n, 'value')} held by several records of {f})"
                notes.append(text)
            elif c["shape"] not in ("code", "email"):
                notes.append(f"{x} is not a code")
            elif c["per_record_unique"] < KEY_UNIQUE:
                notes.append(f"{x} repeats across records")
        return ("; not the key: " + ", ".join(notes)) if notes else ""

    def missing_key_rule(self, f: str, g: dict[str, Any], key: dict[str, str]):
        keycols = set(key.values())
        best = None
        for t in self.cp["together"]:
            if t["files"][0] != f and t["files"][1] != f:
                continue
            if not set(t["files"]) <= set(g["files"]):
                continue
            mine = t["columns"][t["files"].index(f)]
            if keycols & set(mine) or t["shared_by_records"]:
                continue
            if best is None or t["found"] > best[1]["found"]:
                best = (mine, t)
        if best is None:
            return None
        # report it from the other file's side, so "none held by two records" is about it
        mine, t = best
        for t2 in self.cp["together"]:
            if t2["files"] == [t["files"][1], t["files"][0]] and t2["columns"] == [
                t["columns"][1],
                t["columns"][0],
            ]:
                if t2["shared_by_records"]:
                    return None
                if t["files"][0] == f:
                    t = t2
        return list(mine), t

    # ------------------------------------------------------------------ links

    def header_hub(self, t: str, hubs: list[dict[str, Any]]) -> dict[str, Any] | None:
        """The hub of a transaction file whose record id other files point to (an invoice
        number named by invoice lines, credit notes and accruals): keyed by that record id."""
        f = self.files[t]
        rid = f["record_key"][0]
        pointing = [
            i
            for i in self.inclusions
            if i["to"] == {"file": t, "column": rid}
            and i["from"]["file"] != t
            and i["found"] >= MIN_SHARED
            and i["rows_share"] >= FLOOR
        ]
        if not pointing:
            return None
        hname = self.free_name(_hub_name(rid) if _hub_name(rid) != rid else singular(t), hubs)
        part = hname if hname not in f["columns"] else f"{hname}_key"
        pointing.sort(key=lambda i: (-i["rows_share"], i["from"]["file"], i["from"]["column"]))
        why = (
            f"{t}.{rid} is unique on every row ({f['rows']} of {f['rows']}) and other files point "
            "to it: "
            + ", ".join(
                f"{i['rows_found']} of {i['rows']} rows of {i['from']['file']}.{i['from']['column']}"
                f" ({_pct(i['rows_share'])})"
                for i in pointing
            )
            + f" are found in it: the {hname} they name, a hub keyed by {t}.{rid} (named {part} "
            f"in the hub); no file describes {_plural(hname)} apart, so it has no satellite"
        )
        return {
            "name": hname,
            "business_key": [part],
            "sources": [t],
            "key_columns": {t: [rid]},
            "why": why,
            "_header": t,
        }

    @staticmethod
    def free_name(name: str, hubs: list[dict[str, Any]]) -> str:
        taken = {h["name"] for h in hubs}
        out, n = name, 2
        while out in taken:
            out, n = f"{name}_{n}", n + 1
        return out

    def transaction_link(self, t, refs, hubs, groups, headers=None):
        f = self.files[t]
        name = singular(t)
        hub_names, cols, refers, notes, asks, new_hubs = [], [], {}, [], [], []
        normalise: dict[str, str] = {}
        headers = headers or {}
        by_hub = {}
        for h, g in zip(hubs, groups, strict=False):
            for fname in g["files"]:
                by_hub[fname] = h
        for src, h in headers.items():
            if src != t:
                by_hub[src] = h
        rid = f["record_key"][0]
        own = headers.get(t)
        if own:  # its rows are the hub's records: its record id is the hub's key
            hub_names.append(own["name"])
            cols.append(rid)
            notes.append(f"{rid} is the key of the hub {own['name']} (other files point to it)")
        for c in refs:
            info = self.col(t, c)
            found = [
                i
                for i in self.inc(t, c)
                if i["to"]["file"] in by_hub and self.can_refer(by_hub[i["to"]["file"]], i)
            ]
            per_hub: dict[str, list[dict[str, Any]]] = {}
            for i in found:
                per_hub.setdefault(by_hub[i["to"]["file"]]["name"], []).append(i)
            best_hub, best_share, best = None, 0.0, []
            for hname, incs in per_hub.items():
                # one target column per file: the one found for most rows
                one = {}
                for i in sorted(incs, key=lambda i: -i["rows_share"]):
                    one.setdefault(i["to"]["file"], i)
                incs = list(one.values())
                share = (
                    self.any_found(t, c, [(i["to"]["file"], i["to"]["column"]) for i in incs])
                    if len(incs) > 1
                    else incs[0]["rows_share"]
                )
                if share is None:
                    share = max(i["rows_share"] for i in incs)
                if share > best_share:
                    best_hub, best_share, best = hname, share, incs
            if best_hub and best_share >= FLOOR:
                h = next(x for x in hubs if x["name"] == best_hub)
                hub_names.append(best_hub)
                cols.append(c)
                keyed = {(fn, k) for fn in h.get("sources", []) for k in self.key_of(h, fn)}
                targets = [(i["to"]["file"], i["to"]["column"]) for i in best]
                parts = [
                    f"{i['rows_found']} of {i['rows']} rows of {t} ({_pct(i['rows_share'])}) "
                    f"found in {i['to']['file']}.{i['to']['column']}"
                    for i in sorted(best, key=lambda i: -i["rows_share"])
                ]
                if not set(targets) <= keyed:
                    refers[c] = [f"{fn}.{k}" for fn, k in targets]
                    if any(i.get("form") == "id" for i in best):
                        normalise[c] = "id"
                        self.id_record_ids |= {fn for fn, _ in targets}
                else:
                    self.id_keys.setdefault(best_hub, []).extend(
                        i for i in best if i.get("form") == "id"
                    )
                text = f"{c} points to {best_hub}: " + ", ".join(parts)
                if len(best) > 1:
                    text += f", {_pct(best_share)} in any of them"
                if best_share < WEAK:
                    text += " (a weak reference: fewer than half its rows)"
                notes.append(text)
                if best_share >= STRONG:
                    self.referenced.setdefault(best_hub, []).append(
                        f"{_pct(best_share)} of the rows of {t}.{c}"
                    )
                other = h.get("_header")
                # a transaction that names another transaction (lines without a date are the
                # other's lines, not a transaction to match to it)
                if other and other != t and f["dates"]:
                    asks.append(
                        f"{t}.{c} names rows of {other}, another transaction file, by "
                        f"{self.files[other]['record_key'][0]}: the draft links them by that "
                        f"number alone, through the hub {best_hub}. Matching {t} to {other} by "
                        "amount and date as well (a link between two transactions, issue #22) is "
                        "not modelled yet: is the number enough for now?"
                    )
                weakest = min(i["rows_share"] for i in best)
                if best_share < STRONG:
                    asks.append(
                        f"Only {_pct(best_share)} of {t}.{c} is found among the {best_hub}s: "
                        f"is it a reference to {best_hub}, and what are the other rows?"
                    )
                elif len(best) > 1 and weakest < STRONG:
                    small = min(best, key=lambda i: i["rows_share"])
                    asks.append(
                        f"{small['rows_found']} rows of {t} ({_pct(small['rows_share'])}) point to "
                        f"{small['to']['file']}.{small['to']['column']}, not to "
                        + ", ".join(
                            f"{i['to']['file']}.{i['to']['column']}" for i in best if i is not small
                        )
                        + f": are those {best_hub}s too (the hub {best_hub} includes "
                        f"{small['to']['file']}), or should those {t} be kept apart?"
                    )
                continue
            # found nowhere: the thing the rows point to is a hub of its own, unless the column
            # looks personal (a phone that repeats is a person's contact, not a thing: issue
            # #49); it stays in the payload, drafted as personal
            if _PERSONAL.search(c.lower()) or info.get("shape") == "email":
                notes.append(
                    f"{c} repeats ({info['records_per_value']:.1f} rows per value) but looks "
                    "personal (contact or identity): not drafted as a hub"
                )
                continue
            hname = _hub_name(c)
            if any(x["name"] == hname for x in hubs + new_hubs):
                hname = f"{hname}_{t}"
            weak = (
                f"; only {_pct(best_share)} of its rows are found in a {best_hub} column, too few "
                "for a reference"
                if best_hub
                else ""
            )
            new_hubs.append(
                {
                    "name": hname,
                    "business_key": [c],
                    "sources": [t],
                    "why": (
                        f"{t}.{c} is a code ({_n(info['distinct'], 'value')} on "
                        f"{info['filled']} rows of {t}, {info['records_per_value']:.1f} rows per "
                        f"value) found in no other file{weak}: the thing {t} point to; no file "
                        f"describes {_plural(hname)} yet, so the hub has no satellite"
                    ),
                    **(
                        {"ask": f"Is {t}.{c} a {hname}, or a reference to a {best_hub}?"}
                        if best_hub
                        else {}
                    ),
                }
            )
            hub_names.append(hname)
            cols.append(c)
            notes.append(f"{c} points to {hname} (a code that repeats)")
        if len(hub_names) < 2:  # a link joins two or more hubs: the events' own id is a key
            hname = self.free_name(
                _hub_name(rid) if _hub_name(rid) != rid else name, hubs + new_hubs
            )
            part = hname if hname not in f["columns"] else f"{hname}_key"
            new_hubs.append(
                {
                    "name": hname,
                    "business_key": [part],
                    "sources": [t],
                    "key_columns": {t: [rid]},
                    "why": (
                        f"{t} points to {_n(len(hub_names), 'hub')} only, and a link joins two or "
                        f"more: {t}.{rid} is unique on every row ({f['rows']} of {f['rows']}), so "
                        f"each row is a {hname} of its own, keyed by it (named {part} in the hub)"
                    ),
                    "ask": (
                        f"Is {t}.{rid} a business key of its own (the hub {hname}), or are the "
                        f"rows of {t} events of "
                        + (" and ".join(hub_names) or "nothing else")
                        + " alone (then they describe it, and the draft should not keep this "
                        "hub)?"
                    ),
                }
            )
            hub_names.insert(0, hname)
            cols.insert(0, rid)
        # its record id stays in the payload: the row's own id, also when it keys a hub
        payload = {c: i["datatype"] for c, i in f["columns"].items() if c not in cols or c == rid}
        nums = [c for c in f["numbers"] if c in payload]
        dates = [c for c in f["dates"] if c in payload]
        dated = f"with a date ({', '.join(dates)})" if dates else "with no date"
        what = (
            "events that are never updated"
            if dates
            else "lines of something, never updated (no date, two columns that point to things)"
        )
        why = (
            f"{t}: {rid} is unique on every row ({f['rows']} of {f['rows']}), {dated}, numbers "
            f"({', '.join(nums)}) and columns that repeat: {what}; " + "; ".join(notes)
        )
        link: dict[str, Any] = {
            "name": name,
            "hubs": hub_names,
            "kind": "transaction",
            "from": {"source": t, "columns": cols},
        }
        if refers:
            link["refers_to"] = refers
        if normalise:
            link["normalise"] = normalise
        link["payload"] = payload
        personal, why = _personal(payload, why)
        if personal:
            link["personal"] = personal
        parts = {c: (h if hub_names.count(h) == 1 else c) for c, h in zip(cols, hub_names,
                                                                           strict=True)}  # fmt: skip
        parts.update({c: c for c in payload if c not in parts})
        grain, why = self.one_row_per(f, parts, set(cols), why)
        if grain:
            link["one_row_per"] = grain
        link["why"] = why
        if asks:
            link["ask"] = " ".join(asks)
        return link, new_hubs

    def can_refer(self, h: dict[str, Any], i: dict[str, Any]) -> bool:
        """A column can point to a hub through a column of one of its sources that is the
        hub's key there, or that source's record id (``refers_to``); any other column is no
        reference to the hub."""
        fn, col = i["to"]["file"], i["to"]["column"]
        if col in self.key_of(h, fn):
            return True
        return (self.files[fn]["record_key"] or []) == [col]

    def key_of(self, h: dict[str, Any], f: str) -> list[str]:
        return (h.get("key_columns") or {}).get(f, h["business_key"])

    # ------------------------------------------------------------------ satellites

    def satellite(self, h: dict[str, Any], g: dict[str, Any], fname: str) -> dict[str, Any]:
        f = self.files[fname]
        skip = set(f["record_key"] or []) | {f["version_time"], self.observed_at(f)}
        skip |= set(self.key_of(h, fname))
        attrs = {c: i["datatype"] for c, i in f["columns"].items() if c not in skip}
        why = (
            f"descriptive columns of {h['name']} in {fname} ({', '.join(attrs)}), "
            f"{f['records']} records"
        )
        ask = None
        v = f["versions"]
        if v:
            changed = {c: n for c, n in v["changed"].items() if c in attrs and n}
            why += (
                f"; {v['records_with_versions']} of {v['records']} records have more than one "
                f"version (by {f['version_time']})"
            )
            if changed:
                why += ": changed " + ", ".join(f"{c} on {n}" for c, n in changed.items())
                still = [c for c in attrs if c not in changed]
                if still:
                    why += f", never {', '.join(still)}"
            groups = [[c for c in grp if c in attrs] for grp in v["together"]]
            groups = [grp for grp in groups if grp]
            if len(groups) > 1:
                ask = (
                    "These columns change apart ("
                    + "; ".join(" + ".join(grp) for grp in groups)
                    + "): one satellite, or one per rate of change?"
                )
        personal, why = _personal(attrs, why)
        sat: dict[str, Any] = {
            "name": f"{h['name']}_{fname}",
            "parent": h["name"],
            "source": fname,
            "attributes": attrs,
        }
        if personal:
            sat["personal"] = personal
        key = self.key_of(h, fname)
        grain, why = self.one_row_per(f, {c: c for c in attrs}, set(), why,
                                      parent=(h["name"], key))  # fmt: skip
        if grain:
            sat["one_row_per"] = grain
        sat["why"] = why
        if ask:
            sat["ask"] = ask
        return sat

    # ------------------------------------------------------------------ what one row is

    def one_row_per(self, f, parts, refs, why, parent=None) -> tuple[list[str] | None, str]:
        """What one row of an element from file ``f`` is (``one_row_per``), and the why with
        the reason: of the file's unique column sets (``crossprofile``: the smallest sets no two
        current rows share), the smallest made of the element's columns (``parts``: column ->
        the name one_row_per gives it), the one with the most hub references first (``refs``,
        or the ``parent``'s key columns: (name, columns)). None found: the record id, when it
        is one of the element's columns (or the parent's key), which names each row."""
        key = list(f["record_key"] or [])
        u = f.get("unique_sets") or {"sets": [], "rows": 0}
        best = None
        for i, st in enumerate(u["sets"]):
            cols = st["columns"]
            names, n_refs = [], 0
            rest = set(cols)
            if parent and set(parent[1]) <= rest:
                names.append(parent[0])
                n_refs += 1
                rest -= set(parent[1])
            if not rest <= set(parts):
                continue
            for c in cols:
                if c in rest:
                    names.append(parts[c])
                    n_refs += c in refs
            rank = (len(names), -n_refs, i)
            if best is None or rank < best[0]:
                best = (rank, names, st)
        if best:
            _, names, st = best
            cols = st["columns"]
            them = "it" if len(cols) == 1 else "them"
            held = f"{st['rows']} of {u['rows']}" if st["rows"] < u["rows"] else f"all {st['rows']}"
            why += (
                f"; one row per {_and(names)}: {' + '.join(cols)} "
                f"{'is' if len(cols) == 1 else 'are together'} unique on {held} current rows "
                f"of {f['name']} that have {them} (a sample can be unique by chance: is that "
                "what one row is?)"
            )
            return names, why
        if len(key) == 1 and (key[0] in parts or (parent and parent[1] == key)):
            name = parent[0] if parent and parent[1] == key else parts[key[0]]
            tried = u.get("tried") or []
            why += (
                f"; one row per {name}: {key[0]} names each row of {f['name']}, and no set of up "
                f"to {MAX_GRAIN_SIZE} of its other key-like columns"
                + (f" ({', '.join(tried)})" if tried else "")
                + " is unique on its current rows"
            )
            return [name], why
        return None, why

    # ------------------------------------------------------------------ sources

    def observed_at(self, f: dict[str, Any]) -> str | None:
        if f["version_time"]:
            return f["version_time"]
        dates = [c for c in f["dates"] if self.col(f["name"], c)["fill_rate"] == 1]
        dates.sort(key=lambda c: (not _TIME_COLUMN.search(c), c))
        return dates[0] if dates else None

    def path(self, f: dict[str, Any]) -> str:
        p = Path(f["file"])
        if self.relative_to is not None:
            try:
                return Path(os.path.relpath(p.resolve(), self.relative_to.resolve())).as_posix()
            except ValueError:  # another drive
                return p.as_posix()
        return p.as_posix()

    def source(self, f: dict[str, Any], transaction: bool) -> dict[str, Any]:
        key = f["record_key"] or []
        obs = self.observed_at(f)
        if f["version_time"]:
            v = f["versions"]
            why = (
                f"{f['rows']} rows; {' + '.join(key + [f['version_time']])} is unique on every "
                f"row: {' + '.join(key)} names a record ({v['records']} records, "
                f"{v['records_with_versions']} with more than one version)"
            )
        elif key:
            why = f"{f['rows']} rows; {' + '.join(key)} is unique on every row"
        else:
            why = f"{f['rows']} rows; no column or pair of columns is unique on every row"
        if obs:
            i = self.col(f["name"], obs)
            ts = i["iso_timestamp_share"] > i["iso_date_share"]
            kind = "ISO 8601 timestamps" if ts else "ISO 8601 dates"
            share = i["iso_timestamp_share"] if ts else i["iso_date_share"]
            why += f"; {obs} casts strictly as {kind} on {_pct(share)} of its values"
            if transaction and not f["version_time"]:
                why += " (the time of each event)"
        renamed = f["renamed_columns"]
        if renamed:
            why += "; columns without a plain name are kept under one: " + ", ".join(
                f"{o!r} as {n}" for n, o in renamed.items()
            )
        s: dict[str, Any] = {"name": f["name"], "file": self.path(f)}
        s["record_id"] = key[0] if len(key) == 1 else key
        if obs:
            s["observed_at"] = obs
        if f["version_time"]:  # one row per version of a record: keep them as versions
            s["versions"] = f["version_time"]
        if renamed:
            s["columns"] = dict(renamed)
        if f["name"] in self.id_record_ids and len(key) == 1:
            s["normalise"] = {key[0]: "id"}
            why += (
                f"; other files refer to its {key[0]} written with and without separators: "
                "compared in the identifier normal form (normalise = id)"
            )
        s["why"] = why
        if not key:
            s["ask"] = f"Which column identifies a row of {f['name']}? None is unique."
        return s

    # ------------------------------------------------------------------ business vault

    def business_vault(self, hubs, sats) -> list[dict[str, Any]]:
        out = []
        for h in hubs:
            mine = [s for s in sats if s["parent"] == h["name"]]
            versioned = [s["source"] for s in mine if self.files[s["source"]]["version_time"]]
            if len(mine) < 2 and not versioned:
                continue
            why = f"{h['name']} has {_n(len(mine), 'satellite')} ({', '.join(s['name'] for s in mine)})"
            if versioned:
                v = self.files[versioned[0]]["versions"]
                why += (
                    f" and {v['records_with_versions']} of its {versioned[0]} records have more "
                    "than one version"
                )
            why += ": a point-in-time table gives each one's version as of a date"
            out.append({"pit": [h["name"]], "bridges": [], "why": why})
        return out

    # ------------------------------------------------------------------ information marts

    def marts(self, hubs, links, sats) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Draft information marts (issue #41): a dimension per hub and a fact per link, each
        a projection a person checks (the question is in its why, as for one_row_per)."""
        used_by: dict[str, list[str]] = {}
        for lk in links:
            for h in dict.fromkeys(lk["hubs"]):
                used_by.setdefault(h, []).append(lk["name"])
        dims = [self.dimension(h, [s for s in sats if s["parent"] == h["name"]],
                               used_by.get(h["name"], [])) for h in hubs]  # fmt: skip
        facts = [self.fact(lk, [s for s in sats if s["parent"] == lk["name"]]) for lk in links]
        return dims, facts

    @staticmethod
    def dimension(h: dict[str, Any], sats: list[dict[str, Any]], facts: list[str]) -> dict:
        """The hub's golden view, current, type 1: its satellites' attributes, one column per
        name (the golden view reconciles an attribute by name, whatever satellite it came
        from), in the satellites' order; a name personal in any of them is left out, since the
        column would show every satellite's value of it."""
        where: dict[str, list[str]] = {}
        personal: set[str] = set()
        for s in sats:
            for a in s["attributes"]:
                where.setdefault(a, []).append(s["name"])
            personal |= set(s.get("personal", []))
        columns = [a for a in where if a not in personal]
        hn = h["name"]
        key = [k for k in h["business_key"] if k not in h.get("personal", [])]
        if not sats:
            why = f"the hub {hn} has no satellite: its dimension holds its stable entity ids" + (
                f" and its business key ({', '.join(key)})" if key else " only"
            )
        elif columns:
            why = (
                f"the hub {hn}'s reconciled attributes, one column per name as its golden view "
                "current reconciles them: "
                + ", ".join(f"{a} (from {_and(where[a])})" for a in columns)
            )
        else:
            why = f"every attribute of the hub {hn}'s satellites is personal: its stable entity ids only"
        if h.get("personal"):
            why += (
                f"; its business key ({', '.join(h['personal'])}) is personal: the dimension "
                f"shows the stable entity id, not the key (the key crosswalk {hn}_keys has every "
                "record's)"
            )
        left = [a for a in where if a in personal]
        if left:
            why += (
                f"; {_n(len(left), 'personal attribute')} left out ({', '.join(left)}): a "
                "personal attribute is never a column of a mart"
            )
        if facts:
            why += f"; used by the fact{'s' if len(facts) > 1 else ''} {_and(facts)}"
        why += (
            "; history type 1 (the current golden row of each entity), the default: type 2 "
            "(every golden row) is opt-in (are these the columns consumers need?)"
        )
        return {"name": hn, "hub": hn, "view": "current", "columns": columns,
                "history": "type1", "why": why}  # fmt: skip

    @staticmethod
    def fact(lk: dict[str, Any], sats: list[dict[str, Any]]) -> dict[str, Any]:
        """The link at its grain: its payload columns and its satellites' attributes, but its
        hub references (the fact uses those through its dimensions' roles) and personal ones;
        ``satellite.attribute`` where a name is in more than one of its satellites. A name is a
        column once only: a satellite attribute named like a payload column is left out (the
        plain name is the payload's), and of two satellites' the first is kept."""
        refs = list(lk["from"]["columns"])
        personal = set(lk.get("personal", []))
        columns = [c for c in lk["payload"] if c not in refs and c not in personal]
        left_refs = [c for c in lk["payload"] if c in refs]
        left = [c for c in lk["payload"] if c in personal and c not in refs]
        count: dict[str, int] = {}
        for s in sats:
            for a in s["attributes"]:
                count[a] = count.get(a, 0) + 1
        taken = set(lk["payload"]) | set(refs)  # a plain name is the payload's, personal or not
        for s in sats:
            for a in s["attributes"]:
                if a in s.get("personal", []):
                    left.append(f"{s['name']}.{a}")
                elif a not in taken:
                    columns.append(f"{s['name']}.{a}" if count[a] > 1 else a)
                    taken.add(a)
        kind = "transaction link" if lk["kind"] == "transaction" else "link"
        grain = lk.get("one_row_per")
        why = f"the {kind} {lk['name']} at its grain: " + (
            f"one row per {_and(grain)} (the link's one_row_per)"
            if grain
            else "one row of the fact is one row of the link, which declares no one_row_per yet"
        )
        if columns:
            why += f"; its columns {_and(columns)}"
        roles = []
        for h, c in zip(lk["hubs"], refs, strict=True):
            role = h if lk["hubs"].count(h) == 1 else c
            roles.append(f"{h} as {role} (through {c})")
        why += "; it uses the dimension " + _and(roles)
        for c in left_refs:
            h = lk["hubs"][refs.index(c)]
            why += (
                f"; {c} is left out: it is the link's reference to the hub {h}, which the fact "
                f"uses through the dimension {h}"
            )
        if left:
            why += (
                f"; {_n(len(left), 'personal column')} left out ({', '.join(left)}): a personal "
                "column is never a column of a mart"
            )
        why += " (are these the columns consumers need?)"
        return {"name": lk["name"], "link": lk["name"], "columns": columns, "why": why}

    # ------------------------------------------------------------------ metrics

    def metrics(self, links) -> list[dict[str, Any]]:
        out = []
        tx = [lk for lk in links if lk["kind"] == "transaction"]
        hubs_named = {h for lk in links for h in lk["hubs"]}
        for qid, text in self.questions.items():
            low = " " + re.sub(r"[^a-z ]+", " ", text.lower()) + " "
            low = re.sub(r"\s+", " ", low)
            agg, word = None, None
            for a, phrases in _AGG_WORDS:
                for p in phrases:
                    if f" {p} " in low:
                        agg, word = a, p
                        break
                if agg:
                    break
            if not agg:
                self.unanswered.append(
                    f"{qid} asks for no count, sum, average or rate: no metric"
                    + self.answered_by(qid)
                )
                continue
            if agg == "rate":
                self.unanswered.append(
                    f"{qid} asks for a rate ({word!r}): a rate divides two measures; write it "
                    "as a ratio of two metrics with the person"
                )
                continue
            stems = _stems(text)
            m = self.match_measure(qid, text, stems, agg, tx)
            if m is None:
                continue
            link, column, evidence = m
            grain = next((g for g, ps in _GRAINS.items() if any(f" {p} " in low for p in ps)), None)
            f = self.files[link["from"]["source"]]
            dates = [c for c in link["payload"] if c in f["dates"]]
            by = [
                h
                for h in sorted(hubs_named)
                if re.search(rf"\b(by|per|for each|each) {re.escape(h)}s?\b", low)
            ]
            if agg == "count":
                mname = _plural(link["name"])
            elif agg == "average":
                mname = f"average_{link['name']}_{column}"
            else:
                mname = _plural(column)
            if grain:
                mname += f"_per_{grain}"
            while any(x["name"] == mname for x in out):
                mname += "_" + qid.lower()
            article = "an" if agg[0] in "aeiou" else "a"
            why = (
                f"{qid} asks \u201c{text}\u201d: \u201c{word}\u201d is {article} {agg}; {evidence}"
            )
            metric: dict[str, Any] = {
                "name": mname,
                "question": qid,
                "measure": {"link": link["name"], "column": column, "agg": agg},
            }
            ask = None
            if len(dates) == 1:
                metric["time"] = dates[0]
                why += f"; in time by {dates[0]}, the date of each {link['name']}"
            elif dates:
                ask = f"Which date places a {link['name']} in time: {', '.join(dates)}?"
            if grain:
                metric["grain"] = grain
                why += f", by {grain}"
            if by:
                metric["by"] = by
                why += f"; by {', '.join(by)}, a hub the {link['name']} link joins"
            metric["draft"] = True
            metric["why"] = why
            if ask:
                metric["ask"] = ask
            out.append(metric)
        return out

    def answered_by(self, qid: str) -> str:
        names = []
        stems = _stems(self.questions[qid])
        for f in self.cp["files"]:
            h = singular(f["name"])
            if h in stems:
                names.append(h)
        return (
            f" (about {', '.join(sorted(set(names)))}: the hub and its satellites)" if names else ""
        )

    def match_measure(self, qid, text, stems, agg, tx):
        if not tx:
            self.unanswered.append(f"{qid} asks for a {agg}, but no file is a transaction file")
            return None
        named = [lk for lk in tx if lk["name"] in stems]
        if agg == "count":
            if len(named) != 1:
                self.unanswered.append(
                    f"{qid} asks for a count of something that is not one transaction link "
                    f"({', '.join(lk['name'] for lk in tx)}): write it with the person"
                )
                return None
            lk = named[0]
            f = self.files[lk["from"]["source"]]
            rid = f["record_key"][0]
            return (
                lk,
                rid,
                (f"a count of {rid}, unique on every {lk['name']} ({f['rows']} of {f['rows']})"),
            )
        scored = []
        for lk in tx:
            f = self.files[lk["from"]["source"]]
            for c in lk["payload"]:
                if c not in f["numbers"]:
                    continue
                cs = _name_stems(c)
                score = len(cs & stems)
                hit = " ".join(w for w in c.lower().split("_") if singular(w) in stems)
                why = f"{c} matches \u201c{hit}\u201d in the question" if score else ""
                if not score and stems & _DURATION_ASKED and cs & _DURATION_COLUMNS:
                    score = 1
                    why = f"{c} is a duration, and the question asks how long"
                if score:
                    score += 0.5 if lk in named else 0
                    scored.append((score, lk, c, why))
        scored.sort(key=lambda s: -s[0])
        if not scored or (len(scored) > 1 and scored[0][0] == scored[1][0]):
            options = ", ".join(f"{lk['name']}.{c}" for _, lk, c, _ in scored) or "none"
            self.unanswered.append(
                f"{qid} asks for a {agg}, but no one measure matches its words "
                f"(candidates: {options}): choose it with the person"
            )
            return None
        _, lk, c, why = scored[0]
        f = self.files[lk["from"]["source"]]
        i = self.col(f["name"], c)
        kind = "a whole number" if i["shape"] == "integer" else "a decimal"
        return lk, c, f"{why}; {kind} on {_pct(i['fill_rate'])} of the rows of {f['name']}"

    # ------------------------------------------------------------------ checks

    def checks(self, sats, links) -> list[dict[str, Any]]:
        out = []
        for owner, attrs, fname in [(s["name"], s["attributes"], s["source"]) for s in sats] + [
            (lk["name"], lk["payload"], lk["from"]["source"]) for lk in links
        ]:
            f = self.files[fname]
            for a, dt in attrs.items():
                i = self.col(fname, a)
                required = i["fill_rate"] == 1
                why = f"filled on {_pct(i['fill_rate'])} of {f['rows']} rows; " + _cast_why(i, dt)
                c: dict[str, Any] = {"target": f"{owner}.{a}", "datatype": dt, "required": required}
                if f["record_key"] == [a] and not f["version_time"]:
                    c["unique"] = True
                    why += "; unique on every row"
                c["why"] = why
                out.append(c)
        return out


def g_main(h: dict[str, Any]) -> str:
    return h["_group"]["files"][0]


def _digits(n: int) -> str:
    return "1 digit" if n == 1 else f"{n} digits"


def _cast_why(i: dict[str, Any], dt: str) -> str:
    """The strict share behind a datatype (``datatypes``), or why a column is kept as text."""
    if dt == "date":
        return f"{_pct(i['iso_date_share'])} cast strictly as ISO 8601 dates (YYYY-MM-DD)"
    if dt == "timestamp":
        return f"{_pct(i['iso_timestamp_share'])} cast strictly as ISO 8601 timestamps"
    if dt == "integer":
        return f"{_pct(i['integer_share'])} cast strictly as whole numbers"
    if dt.startswith("decimal"):
        return (
            f"{_pct(i['number_share'])} cast strictly as {dt}: at most "
            f"{_digits(i['integer_digits'])} before the point and {i['scale']} after it"
        )
    shape = i["shape"]
    if shape == "date" or i.get("date_share", 0) >= 0.5:
        iso = max(i["iso_date_share"], i["iso_timestamp_share"])
        kind = "dates" if i["iso_date_share"] >= i["iso_timestamp_share"] else "timestamps"
        return (
            f"they look like dates, but {_pct(iso)} as ISO 8601 {kind} cast strictly: text "
            "until every value does"
        )
    if shape in ("integer", "decimal"):
        if i["scale"] > 18 or i["integer_digits"] > 20:
            return (
                f"numbers with up to {_digits(i['integer_digits'])} before the point and "
                f"{i['scale']} after it, more than a decimal the engine keeps (20 and 18): text"
            )
        return f"{_pct(i['number_share'])} cast strictly as numbers: text until every value does"
    return "text"


def suggest_model(
    paths,
    *,
    questions: str | Path | None = None,
    name: str | None = None,
    relative_to: str | Path | None = None,
    sample: int = DEFAULT_SAMPLE,
    examples: int = 0,
    within=None,
    max_rows: int | None = None,
    questions_max_bytes: int = MAX_QUESTIONS_BYTES,
    questions_suffixes: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """A draft model for the files (see the module text): {"model": the TOML data, "toml": its
    text, "asks": the open questions, "unanswered": questions no metric answers, "profile":
    the cross-file profile}. ``relative_to``: the directory the model file will be in (file
    paths are written relative to it). Nothing is written."""
    paths = [Path(p) for p in paths]
    qtext: dict[str, str] = {}
    qfile = None
    if questions is not None:
        qp = Path(questions)
        qtext = read_questions(qp, max_bytes=questions_max_bytes, suffixes=questions_suffixes)
        if not qtext:
            raise ValueError(f"{qp.name} has no numbered questions (lines like Q1: ...)")
        qfile = qp.as_posix()
        if relative_to is not None:
            try:
                qfile = Path(os.path.relpath(qp.resolve(), Path(relative_to).resolve())).as_posix()
            except ValueError:  # on another drive (Windows): its full path
                qfile = qp.resolve().as_posix()
    cp = profile_files(paths, sample=sample, examples=examples, within=within, max_rows=max_rows)
    if name is None:
        parent = paths[0].resolve().parent.name
        name = re.sub(r"[^a-z0-9_]+", "_", parent.lower()).strip("_") or "model"
        if name[0].isdigit():
            name = "m_" + name
    s = _Suggester(cp, qtext, Path(relative_to) if relative_to is not None else None)
    data = s.suggest(name, qfile)
    files = ", ".join(Path(f["file"]).name for f in cp["files"])
    header = [
        f"Draft model by `concilium model suggest` from {files}"
        + (f" and {Path(questions).name}" if questions else "")
        + ".",
        "Every element has a why: the measured fact behind it (counts and shares, no values).",
        "An ask is a question the evidence could not settle; metrics are drafts (draft = true),",
        "since a question's meaning cannot be measured. Nothing is accepted yet: check each",
        'element, edit it, and set accepted_by = "<your name>" on the ones you accept.',
        "Check it with: concilium model check <this file>",
    ]
    text = dump_model(data, header)
    asks = []
    for section in ("sources", "hubs", "links", "satellites", "metrics"):
        for e in data[section]:
            if e.get("ask"):
                asks.append({"element": f"{section[:-1]} {e['name']}", "ask": e["ask"]})
    # the draft has the form of a model file (its paths are relative to relative_to)
    parse_model(tomllib.loads(text), base_dir=Path(relative_to) if relative_to else None)
    return {
        "model": data,
        "toml": text,
        "asks": asks,
        "unanswered": s.unanswered,
        "profile": cp,
    }


def format_suggestion(s: dict[str, Any]) -> str:
    """A short summary of a suggestion for a person (the TOML is the full draft)."""
    d = s["model"]
    lines = [f"Draft model {d['model']['name']!r}:"]
    for h in d["hubs"]:
        lines.append(f"  hub {h['name']}: key {' + '.join(h['business_key']) or '?'}")
    for lk in d["links"]:
        lines.append(f"  {lk['kind']} link {lk['name']}: {' - '.join(lk['hubs'])}")
    for sat in d["satellites"]:
        lines.append(
            f"  satellite {sat['name']} of {sat['parent']}: {', '.join(sat['attributes'])}"
        )
    for b in d["business_vault"]:
        lines.append(f"  point-in-time for {', '.join(b['pit'])}")
    for dm in d.get("dimensions", []):
        hub = next((h for h in d["hubs"] if h["name"] == dm["hub"]), {})
        key = [k for k in hub.get("business_key", []) if k not in hub.get("personal", [])]
        lines.append(
            f"  dimension {dm['name']} of {dm['hub']}: "
            + (", ".join(dm["columns"]) or ("its stable entity ids and key " + ", ".join(key)
                                            if key else "its stable entity ids only"))
        )  # fmt: skip
    for f in d.get("facts", []):
        lines.append(f"  fact {f['name']} of {f['link']}: {', '.join(f['columns'])}")
    for m in d["metrics"]:
        lines.append(
            f"  metric {m['name']} ({m['question']}, draft): {m['measure']['agg']} of "
            f"{m['measure']['link']}.{m['measure']['column']}"
        )
    lines.append(f"  {len(d['checks'])} data checks")
    if s["asks"]:
        lines.append("Questions for the person:")
        lines += [f"  - {a['element']}: {a['ask']}" for a in s["asks"]]
    if s["unanswered"]:
        lines.append("Questions with no metric:")
        lines += [f"  - {u}" for u in s["unanswered"]]
    return "\n".join(lines)
