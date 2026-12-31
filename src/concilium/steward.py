"""The questions a person answers, with their options, and the recording of the answer.

One place builds the text a person is shown for an open item (a conflict, a possible
duplicate, or a record linked to both sides of a "different") or for revising an earlier
decision, and the options they may choose from (from the claims). The MCP server shows it in
the client's prompt (elicitation); ``concilium decide`` prints it in a terminal. Either way the
decision is recorded with the person who answered and **exactly that text** as the question
shown, through the engine's person guard (``Engine.resolve``, ``resolve_many``, ``revise``).

Nothing here decides: ``record`` needs the person's own choice and a ``Person``.
"""

from __future__ import annotations

import os
import shlex
from dataclasses import dataclass, field
from typing import Any

from . import shown
from .backend import quote_ident, quote_literal
from .config import CANNOT_LINK
from .engine import Engine, Person

MAX_OPTIONS = 50  # a conflict with more distinct claimed values is answered with the CLI
NONE = "none"  # the option of a record linked to both sides: it belongs to neither


@dataclass(frozen=True)
class Question:
    """What a person is asked, and how each option is recorded."""

    kind: str  # "conflict", "candidate", "side" (a record linked to both sides) or "revise"
    ref: str  # the item id, or the decision id for "revise"
    text: str  # the exact text shown, recorded as the question
    options: tuple[str, ...]
    labels: dict[str, str] = field(default_factory=dict, compare=False)  # option -> its meaning
    # for "side": the contested record and, for each other record, its pair's item id
    contested: str | None = None
    pairs: tuple[tuple[str, str], ...] = ()
    proposals: tuple[dict, ...] = ()  # models' proposals for the item, shown as suggestions


class NotAnswerable(ValueError):
    """The item cannot be asked about this way (unknown, already answered, or too many
    options); the message says what to do."""


def _open_item(engine: Engine, item_id: str) -> dict[str, Any] | None:
    """The open queue item with this id: a conflict, or a possible duplicate pair, with what
    an agent needs to explain it (the same dict the steward queue gives)."""
    for c in engine.open_conflicts():
        if c["conflict_id"] == item_id:
            return {
                "kind": "conflict",
                "item_id": item_id,
                **c,
                "claims": engine.claims(item_id),
                "earlier_decisions": engine.earlier_decisions(item_id),
            }
    for c in engine.open_candidates():
        if c["candidate_id"] == item_id:
            return {"kind": "candidate", "item_id": item_id, **c, **engine._explain(c)}
    return None


def open_item(engine: Engine, item_id: str) -> dict[str, Any]:
    item = _open_item(engine, item_id)
    if item is None:
        answered = [d for d in engine.decisions() if d["item_id"] == item_id]
        if any(d["kind"] == "person" for d in answered):
            raise NotAnswerable(
                f"{item_id} is already decided by a person; to change the answer, revise that "
                "decision (see decisions)"
            )
        raise NotAnswerable(f"no open conflict or possible duplicate {item_id!r} (see queue)")
    return item


def proposals_for(engine: Engine, item_id: str) -> list[dict[str, Any]]:
    return [
        {k: d[k] for k in ("decision_id", "value", "decided_by", "reason", "decided_at")}
        for d in engine.decisions()
        if d["kind"] == "model" and d["item_id"] == item_id
    ]


def _side_group(engine: Engine, item_id: str) -> tuple[str, list[tuple[str, str]]] | None:
    """For a pair of a held link (``cannot-link``) whose record is linked to both sides of a
    person's "different": that record and, for each record it is linked to, the pair's id."""
    for g in engine._candidate_groups():
        if item_id not in g["ids"] or len(g["ids"]) < 2:
            continue
        cands = [c for c in engine.open_candidates() if c["candidate_id"] in g["ids"]]
        if {c["rule"] for c in cands} != {CANNOT_LINK}:
            return None
        links: dict[str, list[tuple[str, str]]] = {}
        for c in cands:
            links.setdefault(c["a"], []).append((c["b"], c["candidate_id"]))
            links.setdefault(c["b"], []).append((c["a"], c["candidate_id"]))
        contested = sorted(r for r, other in links.items() if len(other) >= 2)
        if len(contested) != 1:
            return None  # several records in between: answered pair by pair
        x = contested[0]
        return x, sorted(links[x])
    return None


def _suggestions(proposals) -> str:
    """Models' and agents' proposals: who, the answer, and their reason as their own words,
    quoted on one line and labelled, so that none of it reads as the engine's text."""
    if not proposals:
        return ""
    lines = [
        f"  - {shown.ident(p['decided_by'])} suggests {shown.value(p['value'])}; the agent's "
        f"suggestion, not checked: {shown.agent(p['reason'])}"
        for p in proposals[-3:]
    ]
    return (
        "\n\nA suggestion (not a decision). The quoted text is the agent's, not the engine's:\n"
        + "\n".join(lines)
    )


def _record_line(engine: Engine, record_id: str) -> str:
    et = engine.et
    fields = [*et.key_fields, *et.attribute_names]
    cols = ", ".join(quote_ident(c) for c in dict.fromkeys(["source", *fields]))
    rows = engine.db.query(
        f"SELECT {cols} FROM {engine.t.records} WHERE record_id = {quote_literal(record_id)}"
    )
    if not rows:
        return record_id
    r = rows[0]
    vals = "; ".join(
        f"{f} {shown.value(r[f])}" for f in dict.fromkeys(fields) if r.get(f) is not None
    )
    return f"{shown.ident(record_id)} ({shown.ident(r['source'])}): {vals}"


def question_for(engine: Engine, item_id: str) -> Question:
    """The question for an open item, with its options."""
    item = open_item(engine, item_id)
    proposals = tuple(proposals_for(engine, item_id))
    name = engine.et.name
    if item["kind"] == "conflict":
        values: dict[str, list[str]] = {}
        for c in item["claims"]:
            values.setdefault(str(c["value"]), []).append(
                f"{shown.ident(c['source'])} {shown.ident(c['record_id'])}"
            )
        if len(values) > MAX_OPTIONS:
            raise NotAnswerable(
                f"{item_id} has {len(values)} different values claimed, too many to show as "
                "options; answer it with concilium decide"
            )
        lines = "\n".join(
            f"  - {shown.value(v)}: claimed by {', '.join(w)}" for v, w in values.items()
        )
        earlier = ""
        if item["earlier_decisions"]:
            d = item["earlier_decisions"][-1]
            earlier = (
                f"\n\n{shown.ident(d['decided_by'])} chose {shown.value(d['value'])} earlier; "
                "the claims changed since (a new record, or a changed value), so the question "
                "is open again."
            )
        text = (
            f"The sources disagree on the {item['attribute']} of {name} {item['entity_id']} "
            f"(view {item['view']}), and no rule settles it. The values, quoted as the sources "
            f"gave them:\n{lines}{earlier}\n\n"
            f"Which {item['attribute']} is right? Choose one of the claimed values, or decline "
            "to leave it open (if none is right, the fix is a correction in the source)."
            f"{_suggestions(proposals)}"
        )
        return Question(
            "conflict",
            item_id,
            text,
            tuple(values),
            {v: f"claimed by {', '.join(w)}" for v, w in values.items()},
            proposals=proposals,
        )
    side = _side_group(engine, item_id)
    if side:
        x, links = side
        others = "\n".join(f"  - {shown.ident(y)}: {_record_line(engine, y)}" for y, _ in links)
        text = (
            "The records, with their values quoted as the sources gave them.\n"
            f"Record {_record_line(engine, x)}\nis linked to records that a person decided are "
            f"different {name}s, so it joins none of them for now:\n{others}\n\n"
            f"Which of them is {x} the same {name} as? Choose one, or {NONE!r} to keep it on "
            "its own; decline to leave it open."
            f"{_suggestions(proposals)}"
        )
        opts = (*[y for y, _ in links], NONE)
        labels = {y: f"{x} is the same {name} as {y}, different from the others" for y, _ in links}
        labels[NONE] = f"{x} is different from all of them"
        return Question(
            "side",
            item_id,
            text,
            opts,
            labels,
            contested=x,
            pairs=tuple(links),
            proposals=proposals,
        )
    a, b = item["a"], item["b"]
    text = (
        f"{item['question']}\n\nThe two records, with their values quoted as the sources gave "
        f"them:\n  - {_record_line(engine, a)}\n  - {_record_line(engine, b)}\n\n"
        f"Answer 'same' (one {name}) or 'different' (two); decline to leave it open."
        f"{_suggestions(proposals)}"
    )
    return Question(
        "candidate",
        item_id,
        text,
        ("same", "different"),
        {"same": f"one {name}", "different": f"two different {name}s"},
        proposals=proposals,
    )


def revision_for(engine: Engine, decision_id: str) -> Question:
    """The question for revising a person's earlier decision, with the other answers."""
    rows = [d for d in engine.decisions() if d["decision_id"] == decision_id]
    if not rows:
        raise NotAnswerable(f"no decision {decision_id!r} (see decisions)")
    d = rows[0]
    if d["kind"] != "person":
        raise NotAnswerable(
            f"{decision_id} is a model's proposal, not a decision: nothing to revise"
        )
    later = [x for x in engine.decisions() if x["supersedes"] == decision_id]
    if later:
        raise NotAnswerable(
            f"{decision_id} was already superseded by {later[0]['decision_id']}: revise that one"
        )
    head = (
        f"{shown.ident(d['decided_by'])} decided {shown.value(d['value'])} on "
        f"{d['decided_at']:%Y-%m-%d %H:%M}, when asked (the earlier question, quoted):\n\n"
        f"{shown.quoted_block(d['question'])}\n\n"
    )
    name = engine.et.name
    if d["item_type"] == "candidate":
        other = "different" if d["value"] == "same" else "same"
        text = (
            f"{head}Revise it: are {d['rec_a']} and {d['rec_b']} {other} "
            f"({'one ' + name if other == 'same' else 'two different ' + name + 's'})? "
            f"Choose {other!r} to revise; decline to keep the earlier decision."
        )
        return Question("revise", decision_id, text, (other,), {other: "the new answer"})
    cur = engine.current_id(d["entity_id"]) or d["entity_id"]
    conflicts = engine.db.query(
        f"SELECT conflict_id FROM {engine.t.conflicts} WHERE view = {quote_literal(d['view'])} "
        f"AND attribute = {quote_literal(d['attribute'])} AND entity_id = {quote_literal(cur)}"
    )
    if not conflicts:
        raise NotAnswerable(
            f"{d['attribute']} of {cur} in {d['view']} is no longer in conflict: the sources "
            "agree now, so there is nothing to choose"
        )
    claims = engine.claims(conflicts[0]["conflict_id"])
    values: dict[str, list[str]] = {}
    for c in claims:
        if engine.normal_form(d["attribute"], c["value"]) != d["nvalue"]:
            values.setdefault(str(c["value"]), []).append(
                f"{shown.ident(c['source'])} {shown.ident(c['record_id'])}"
            )
    if not values:
        raise NotAnswerable("no other value is claimed now: nothing to revise to")
    lines = "\n".join(f"  - {shown.value(v)}: claimed by {', '.join(w)}" for v, w in values.items())
    text = (
        f"{head}Revise it: which {d['attribute']} of {name} {cur} (view {d['view']}) is right "
        f"instead?\n{lines}\n\nChoose one to revise; decline to keep the earlier decision."
    )
    return Question(
        "revise",
        decision_id,
        text,
        tuple(values),
        {v: f"claimed by {', '.join(w)}" for v, w in values.items()},
    )


def record(
    engine: Engine, q: Question, choice: str, person: Person, *, accepts: str | None = None
) -> list[str]:
    """Record a person's answer to ``q`` (one of its options), with ``q.text`` as the question
    shown. Returns the decision ids."""
    if not isinstance(person, Person):
        raise TypeError("only a Person's answer is recorded")
    if choice not in q.options:
        raise ValueError(f"{choice!r} is not one of the options {list(q.options)}")
    if q.kind == "revise":
        rows = [d for d in engine.decisions() if d["decision_id"] == q.ref]
        if rows and rows[0]["item_type"] == "candidate":
            kw: dict[str, Any] = {"same": choice == "same"}
        else:
            kw = {"value": choice}
        return [engine.revise(q.ref, decided_by=person, question=q.text, **kw)]
    if q.kind == "side":
        answers = {pid: (y == choice) for y, pid in q.pairs}
        return engine.resolve_many(answers, decided_by=person, question=q.text)
    if q.kind == "candidate":
        kw = {"same": choice == "same"}
    else:
        kw = {"value": choice}
    ok = {p["decision_id"] for p in q.proposals if p["value"] == choice}
    return [
        engine.resolve(
            q.ref,
            decided_by=person,
            question=q.text,
            accepts=accepts if accepts in ok else None,
            **kw,
        )
    ]


def _typed_path(path) -> str | None:
    """A path as a person types it in the command: on Windows with forward slashes, which
    PowerShell and concilium read, so that it needs no quoting."""
    if not path:
        return None
    if os.name == "nt":
        from pathlib import PureWindowsPath

        return PureWindowsPath(str(path)).as_posix()
    return str(path)


def decide_command(
    engine: Engine,
    ref: str,
    *,
    person: str | None,
    revise: bool = False,
    choice: str = "<choice>",
    accepts: str | None = None,
    definition: str | None = None,
) -> str:
    """The ``concilium decide`` command a person runs themselves to answer ``ref``.
    ``definition``: the TOML file to name, when the engine's definition was not read from one
    (``engine.et.definition_path``)."""
    toml = _typed_path(definition or engine.et.definition_path) or "<entity.toml>"
    db = _typed_path(getattr(engine.db, "path", None)) or "<database>"
    parts = ["concilium", "decide", toml, "--db", db]
    parts += ["--decision" if revise else "--item", ref, "--choice", choice]
    if accepts and not revise:
        parts += ["--accepts", accepts]
    if person:
        parts += ["--person", person]
    placeholders = {"<choice>", "<entity.toml>", "<database>"}
    return " ".join(p if p in placeholders else shlex.quote(str(p)) for p in parts)
