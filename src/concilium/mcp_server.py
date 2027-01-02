"""Concilium's MCP server: the engine's agent interface (optional extra ``concilium[mcp]``).

    concilium mcp --entity <entity.toml> --db <state.duckdb> --person "<name>" [--allow-dir DIR]
                  [--read-only] [--strict]

Built on the official MCP Python SDK (``mcp`` 2.x: ``MCPServer``, formerly ``FastMCP``), over
stdio. The database and the entity type are fixed when the server starts; the agent cannot
point it at another database or definition, and ``load`` and ``profile`` read files only from
the directories given with ``--allow-dir`` (none of them is offered with ``--read-only``;
``model_suggest`` reads files the same way). See
docs/mcp.md.

**The agent never makes a person's decision.** ``resolve`` and ``revise`` ask the **person**,
through the client, with MCP elicitation: the client shows the question and its options (from
the claims), and only the person's answer is recorded, with ``decided_by`` the person the
server was started for (``--person`` or ``CONCILIUM_PERSON``) and the question exactly as shown.
No tool takes a person's name: a call that passes ``decided_by``, ``person`` or any argument a
tool does not declare is refused. A model may ``propose`` (a suggestion with a reason, which
changes nothing). A client without elicitation gets the ``concilium decide`` command the
person can run themselves. **Strict mode** (``--strict`` or ``CONCILIUM_STRICT=1``, the
recommended setting beyond the tutorial) never records through a tool, even with elicitation:
``resolve`` and ``revise`` return the question, the options and that command, for the person to
type. For the local stdio server the person's identity is the server's own configuration; a
remote (HTTP) deployment must take it from the authenticated session (OAuth), which this server
does not do.
"""

import sys
import warnings
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal

try:
    from mcp.server.mcpserver import (
        AcceptedElicitation,
        CancelledElicitation,
        Context,
        DeclinedElicitation,
        Elicit,
        MCPServer,
        Resolve,
    )
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.types import CallToolResult, TextContent, ToolAnnotations
    from pydantic import BaseModel, Field, create_model
except ImportError as e:  # pragma: no cover
    raise ImportError(
        "the MCP server needs the optional extra: pip install 'concilium[mcp]'"
    ) from e

from . import __version__
from .backend import GLOB_CHARS, DuckDBBackend, WriterBusy, quote_ident
from .config import ConfigError, EntityType
from .engine import Engine, GuardError, MatcherChanged, Model, Person
from .matching import BlockingTooLarge, ModelError
from .model_suggest import format_suggestion, suggest_model
from .profile import DEFAULT_SAMPLE, measure, profile_file
from .steward import NotAnswerable, Question, decide_command, question_for, record, revision_for

STRICT_ENV = "CONCILIUM_STRICT"  # 1, true, yes or on: strict mode (see Settings.strict)

# Limits on what a tool call may carry or return
MAX_ID = 200  # an item, decision, entity, record id or attribute name
MAX_TEXT = 2_000  # a proposal's reason
MAX_VALUE = 10_000  # one field of a record
MAX_RECORDS = 1_000  # records in one add_records call
MAX_PAIRS = 10_000  # pairs in one add_records call
MAX_PAGE = 100  # queue items or decisions in one page
MAX_LINEAGE = 100  # records listed behind one value
MAX_FILE_BYTES = 500 * 1024 * 1024  # a file load reads
# rows of a file load or profile reads: a small Parquet file can hold many rows, and long
# values, so the size on disk is a poor bound. Load checks each value against MAX_VALUE too.
MAX_FILE_ROWS = 5_000_000
MAX_SAMPLE = 1_000_000  # rows profile reads (a repeatable sample above that)
MAX_EXAMPLES = 5  # example values per column profile returns
FILE_SUFFIXES = (".csv", ".tsv", ".parquet", ".json", ".jsonl", ".ndjson")
QUESTION_SUFFIXES = (".md", ".txt")  # the questions file model_suggest reads
MAX_QUESTIONS_BYTES = 64 * 1024
MAX_MODEL_FILES = 20  # files in one model_suggest call
MAX_METRIC_ROWS = 10_000  # rows one metric call returns (the answer says when it was cut)
MAX_METRIC_ITEMS = 20  # metrics, group-by columns, filters or orders in one metric call
# arguments that would name who decides; refused with a message saying why
IDENTITY_ARGS = {"decided_by", "person", "by", "who", "user", "steward", "proposed_by", "as_person"}
_KNOWN_ERRORS = (
    NotAnswerable,
    ConfigError,
    ModelError,
    GuardError,
    WriterBusy,
    MatcherChanged,
    BlockingTooLarge,
    ValueError,
    KeyError,
    PermissionError,
)

Id = Annotated[str, Field(min_length=1, max_length=MAX_ID)]
Outcome = AcceptedElicitation[Any] | DeclinedElicitation | CancelledElicitation
RecordValue = Annotated[str | int | float | None, Field(union_mode="left_to_right")]


@dataclass(frozen=True)
class Settings:
    """What the server is fixed to when it starts."""

    entity: Path
    db: Path
    person: str | None = None  # who answers the decision prompts: never from a tool call
    allow_dirs: tuple[Path, ...] = ()
    read_only: bool = False
    agent: str = "mcp-agent"  # proposals are recorded as Model(agent)
    # strict: no tool records a decision, even with elicitation; resolve and revise return the
    # question, the options and the concilium decide command for the person to type
    strict: bool = False
    max_file_bytes: int = MAX_FILE_BYTES
    max_file_rows: int = MAX_FILE_ROWS
    cwd: Path = field(default_factory=Path.cwd)
    # the built dbt project whose metrics list_metrics and metric read (concilium build), and
    # the model to check it against (model check --dbt; default: the one beside it); no
    # metric tools without it
    dbt: Path | None = None
    model: Path | None = None


@dataclass
class Prepared:
    """A question for the person, built from the engine's state when the call runs."""

    question: Question
    schema: type[BaseModel]


def _clean(x: Any) -> Any:
    """Plain JSON values (dates as ISO text)."""
    if isinstance(x, dict):
        return {str(k): _clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, set)):
        return [_clean(v) for v in x]
    if isinstance(x, (datetime, date)):
        return x.isoformat(sep=" ") if isinstance(x, datetime) else x.isoformat()
    if isinstance(x, Decimal):
        return float(x)
    return x


def _error(e: BaseException) -> ToolError:
    """A clear message for the model, never a stack trace."""
    if isinstance(e, KeyError):
        msg = str(e.args[0]) if e.args else "not found"
    else:
        msg = str(e)
    return ToolError(msg or type(e).__name__)


def _answer_schema(q: Question) -> type[BaseModel]:
    """The elicitation form: one choice among the question's options."""
    desc = "; ".join(f"{o}: {q.labels[o]}" for o in q.options if o in q.labels)
    return create_model(
        "Answer",
        choice=(
            Literal[tuple(q.options)],  # type: ignore[valid-type]
            Field(title="Your answer", description=desc[:MAX_TEXT] or None),
        ),
    )


def _supports_elicitation(ctx: Context) -> bool:
    caps = ctx.client_capabilities
    el = caps.elicitation if caps is not None else None
    return el is not None and (el.form is not None or el.url is None)


class Concilium:
    """The engine the server is fixed to, and what its tools do."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.et = EntityType.from_toml(settings.entity)
        if not settings.read_only:
            settings.db.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self.open():
                pass
        except (ValueError, WriterBusy):
            raise
        except Exception as e:
            if settings.read_only:
                raise ValueError(
                    f"{settings.db} holds no state for {self.et.name} yet: load it first, "
                    "without --read-only"
                ) from e
            raise

    @contextmanager
    def open(self) -> Iterator[Engine]:
        """The engine on the database, for one tool call. The file is closed after each call,
        so that a person can run ``concilium decide`` (another process) while the server
        runs: DuckDB lets one process at a time open a file for writing."""
        backend = DuckDBBackend(
            self.settings.db,
            read_only=self.settings.read_only,
            read_within=self.settings.allow_dirs,  # checked again right before a file is read
        )
        try:
            yield Engine(self.et, backend)
        finally:
            backend.con.close()

    # ------------------------------------------------------------------ helpers

    def person(self) -> Person:
        p = (self.settings.person or "").strip()
        if not p:
            raise ToolError(
                "this server has no person configured to answer decisions: start it with "
                "--person NAME (or CONCILIUM_PERSON). The agent cannot name one."
            )
        return Person(p)

    def allowed_file(self, path: str, suffixes: tuple[str, ...] = FILE_SUFFIXES) -> Path:
        dirs = [d.resolve() for d in self.settings.allow_dirs]
        if not dirs:
            raise ToolError(
                "loading files is off: the server was started without --allow-dir, so it reads "
                "no file an agent names"
            )
        p = Path(path)
        if not p.is_absolute():
            p = self.settings.cwd / p
        if GLOB_CHARS & set(path):  # the reader would take it as a pattern (see exact_file)
            raise ToolError(f"{path!r}: a path with * ? [ ] {{ or }} is refused")
        p = p.resolve()  # symlinks followed, so a link cannot lead outside
        if GLOB_CHARS & set(str(p)):
            raise ToolError(f"{path!r} leads to a path with * ? [ ] {{ or }}: refused")
        if not any(p == d or p.is_relative_to(d) for d in dirs):
            raise ToolError(
                f"{path!r} is not in a directory this server may read ("
                + ", ".join(str(d) for d in dirs)
                + ")"
            )
        if p.suffix.lower() not in suffixes:
            raise ToolError(f"{path!r}: only {', '.join(suffixes)} files are read")
        if not p.is_file():
            raise ToolError(f"no file {path!r} in the allowed directories")
        if p.stat().st_size > self.settings.max_file_bytes:
            raise ToolError(
                f"{path!r} is larger than {self.settings.max_file_bytes // 2**20} MB, the "
                "limit this server reads"
            )
        return p

    def bounded(self, path: Path) -> None:
        """A file to load: at most max_file_rows rows (for Parquet from its metadata, before
        any value is read), and no value the definition reads longer than MAX_VALUE characters
        (the add_records limit), checked in one streaming pass before the load copies it in."""
        try:
            got = measure(
                path,
                self.et.input_columns(),
                within=self.settings.allow_dirs,
                max_rows=self.settings.max_file_rows,
            )
        except (ValueError, OSError) as e:
            raise _error(e) from None
        long = [c for c, n in got["longest"].items() if n > MAX_VALUE]
        if long:
            raise ToolError(
                f"{path.name}: column(s) {', '.join(long)} hold values longer than {MAX_VALUE} "
                "characters, the limit of one value; nothing was loaded"
            )

    def summary(self, e: Engine) -> dict[str, Any]:
        return {
            "entity_type": e.et.name,
            "database": str(self.settings.db),
            "read_only": self.settings.read_only,
            "strict": self.settings.strict,
            "person": self.settings.person,
            **e.stats(),
            "queue_items": e.queue_size(),
        }

    def records(self, e: Engine, ids: list[str]) -> list[dict[str, Any]]:
        from .backend import quote_literal

        if not ids:
            return []
        et = e.et
        fields = list(dict.fromkeys([*et.key_fields, *et.attribute_names]))
        cols = ", ".join(
            quote_ident(c)
            for c in ["record_id", "source", "observed_at", "confirmed", "corrects", *fields]
        )
        lits = ", ".join(quote_literal(i) for i in ids[:MAX_LINEAGE])
        return e.db.query(
            f"SELECT {cols} FROM {e.t.records} WHERE record_id IN ({lits}) ORDER BY record_id"
        )

    def entity_id(self, e: Engine, ref: str) -> str:
        cur = e.current_id(ref)
        if cur:
            return cur
        of = e.entity_of(ref)
        if of:
            return of
        raise KeyError(f"no entity or record {ref!r}")

    def entity(self, e: Engine, ref: str) -> dict[str, Any]:
        eid = self.entity_id(e, ref)
        recs = e.records_of(eid)
        views = {}
        for v in e.et.views:
            rows = e.view(v.name, eid)
            for r in rows:
                lin = e.lineage(v.name, eid, r["attribute"])
                r["lineage"] = lin[:MAX_LINEAGE]
                r["lineage_count"] = len(lin)
            views[v.name] = rows
        lines = [f"{e.et.name} {eid}: {len(recs)} record(s): {', '.join(recs[:20])}"]
        for name, rows in views.items():
            lines.append(f"view {name}:")
            for r in rows:
                how = r["rule"] or (f"decision {r['decision_id']}" if r["decision_id"] else "")
                status = f", {r['status']}" if r["status"] and r["status"] != "resolved" else ""
                lines.append(
                    f"  {r['attribute']} = {r['value']!r} ({how}{status}; from "
                    f"{', '.join(r['lineage'][:5])}{'...' if r['lineage_count'] > 5 else ''})"
                )
        return {
            "text": "\n".join(lines),
            "entity_id": eid,
            "records": recs[:MAX_LINEAGE],
            "record_count": len(recs),
            "views": views,
            "history": e.entity_history(eid),
        }

    def why_value(self, e: Engine, ref: str, attribute: str, view: str) -> dict[str, Any]:
        if attribute not in e.et.attribute_names:
            raise KeyError(f"{attribute!r} is not an attribute of {e.et.name}")
        if view not in {v.name for v in e.et.views}:
            raise KeyError(f"no view {view!r}")
        eid = self.entity_id(e, ref)
        rows = [r for r in e.view(view, eid) if r["attribute"] == attribute]
        if not rows:
            raise KeyError(f"{eid} has no {attribute} in {view}")
        row = rows[0]
        lin = e.lineage(view, eid, attribute)
        recs = self.records(e, lin)
        decision = None
        if row["decision_id"]:
            d = [x for x in e.decisions() if x["decision_id"] == row["decision_id"]]
            decision = d[0] if d else None
        surv = next(a.survivorship for a in e.et.attributes if a.name == attribute)
        if decision:
            how = (
                f"chosen by {decision['decided_by']} on {decision['decided_at']:%Y-%m-%d}, "
                f"asked: {decision['question']!r}"
            )
        elif row["rule"]:
            how = f"selected by the survivorship rule {row['rule']!r} (order: {', '.join(surv)})"
        else:
            how = "not settled: the sources disagree and no rule or decision chose a value"
        text = (
            f"{attribute} of {e.et.name} {eid} in view {view} is {row['value']!r}: {how}. It "
            f"comes from {len(lin)} record(s): "
            + "; ".join(f"{r['record_id']} ({r['source']}) says {r.get(attribute)!r}" for r in recs)
        )
        return {
            "text": text,
            "value": row,
            "survivorship": list(surv),
            "decision": decision,
            "lineage": recs,
            "lineage_count": len(lin),
        }

    def explain_item(self, e: Engine, item_id: str) -> dict[str, Any]:
        from .steward import _open_item, proposals_for

        item = _open_item(e, item_id)
        decided = [d for d in e.decisions() if d["item_id"] == item_id]
        if item is None:
            if not decided:
                raise KeyError(f"no queue item {item_id!r} (see queue)")
            text = f"{item_id} is no longer open. Decisions and proposals on it:\n" + "\n".join(
                f"  - {d['kind']} {d['decided_by']}: {d['value']!r}"
                + (f" (asked: {d['question']!r})" if d["question"] else f" ({d['reason']})")
                for d in decided
            )
            return {"text": text, "open": False, "decisions": decided}
        proposals = proposals_for(e, item_id)
        if item["kind"] == "conflict":
            claims = item["claims"]
            recs = {r["record_id"]: r for r in self.records(e, [c["record_id"] for c in claims])}
            surv = next(a.survivorship for a in e.et.attributes if a.name == item["attribute"])
            for c in claims:
                r = recs.get(c["record_id"], {})
                c["observed_at"], c["confirmed"] = r.get("observed_at"), r.get("confirmed")
            text = (
                f"A conflict on {item['attribute']} of {e.et.name} {item['entity_id']} (view "
                f"{item['view']}): the sources disagree and the survivorship rules "
                f"({', '.join(surv)}) do not settle it, so a person chooses.\n"
                + "\n".join(
                    f"  - {c['source']} {c['record_id']} says {c['value']!r}"
                    f" (observed {c['observed_at'] or 'at no recorded time'}"
                    f"{', confirmed' if c['confirmed'] else ''})"
                    for c in claims
                )
            )
            if item["earlier_decisions"]:
                text += "\nEarlier decisions on it, which no longer hold: " + "; ".join(
                    f"{d['decided_by']} chose {d['value']!r}" for d in item["earlier_decisions"]
                )
            data = {"claims": claims, "survivorship": list(surv)}
        else:
            match = e.match_evidence(item["a"], item["b"])
            text = item["question"]
            if match:
                text += (
                    f"\nThe matcher ({match['matcher']} {match['matcher_version']}) gives "
                    f"{match['probability']:.3f}: it merges at {match['merge_at']} and asks at "
                    f"{match['ask_at']}."
                )
            data = {
                "rule": item["rule"],
                "records": self.records(e, [item["a"], item["b"]]),
                "evidence": item.get("evidence"),
                "match": match,
            }
        if proposals:
            text += "\nProposals (suggestions, not decisions): " + "; ".join(
                f"{p['decided_by']}: {p['value']!r} because {p['reason']}" for p in proposals
            )
        text += "\nOnly a person decides it: call resolve, and the person answers the prompt."
        return {
            "text": text,
            "open": True,
            "kind": item["kind"],
            "item": item,
            **data,
            "proposals": proposals,
            "decisions": decided,
        }


def build_server(settings: Settings) -> MCPServer:
    """The MCP server for one entity type and one database (see the module text)."""
    state = Concilium(settings)
    name = state.et.name
    server = MCPServer(
        name="concilium",
        version=__version__,
        instructions=(
            f"Concilium master data for the entity type {name!r} in one fixed database. Read "
            "with stats, queue, explain_item, entity, why_value and decisions; profile a raw "
            "file before modelling it, or several with model_suggest for a draft Data Vault "
            "model (its suggestions are for the person to check, one at a time). You may "
            "suggest "
            "an answer with propose (a reason is required; it changes nothing). You never "
            "decide and never record a decision: "
            + (
                "this server is in strict mode, so resolve and revise record nothing and return "
                "the question, the options and a concilium decide command; give the person the "
                "command to type themselves and never run it."
                if settings.strict
                else "resolve and revise ask the person in a prompt of the client, and only "
                "their answer is recorded."
            )
            + " Never pass a person's name to a tool."
            + (
                " Metrics: list_metrics shows each metric as a table (its columns, whether it "
                "adds up); metric answers one through MetricFlow on the build, read-only, and "
                "names the build. Never add up the rows of a metric that does not add up "
                "(an average): ask metric for the grouping you need."
                if settings.dbt
                else ""
            )
        ),
        log_level="WARNING",
    )
    _install_middleware(server, _refuse_undeclared_arguments(server))
    server._concilium = state  # for tests and the resources  # type: ignore[attr-defined]
    metrics = _open_metrics(settings)
    server._metrics = metrics  # type: ignore[attr-defined]
    ro = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True)

    def run(fn, *args, **kwargs):
        """``fn(engine, ...)`` on the database, in one call: warnings returned, and errors as
        short messages."""
        try:
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                with state.open() as engine:
                    out = fn(engine, *args, **kwargs)
        except ToolError:
            raise
        except _KNOWN_ERRORS as e:
            raise _error(e) from None
        except Exception as e:  # never a stack trace to the client
            raise ToolError(f"internal error ({type(e).__name__}); nothing was changed") from None
        notes = sorted({str(w.message) for w in caught})
        return out, notes

    # ------------------------------------------------------------------ reading

    @server.tool(annotations=ro)
    async def stats() -> dict[str, Any]:
        """Counts for the entity type this server is fixed to: records, entities, open
        conflicts, open possible duplicates, oversized blocks and queue items; the database,
        whether it is read-only, and the person who answers decision prompts."""
        out, _ = run(state.summary)
        return _clean(out)

    @server.tool(annotations=ro)
    async def queue(
        limit: Annotated[int, Field(ge=1, le=MAX_PAGE)] = 20,
        offset: Annotated[int, Field(ge=0)] = 0,
        pairs_per_item: Annotated[int, Field(ge=1, le=50)] = 10,
    ) -> dict[str, Any]:
        """The steward queue, one page: what needs a person. Open conflicts first (the
        sources disagree on a value and no rule settles it), then possible duplicates, grouped
        when they link several entities (a `candidate_group` lists its pairs, each with its
        own item_id). Each item has an item_id to pass to explain_item, propose or resolve."""

        def page(e):
            return e.queue_size(), e.steward_queue(limit, offset, pairs_per_item=pairs_per_item)

        (total, items), _ = run(page)
        return _clean({"total": total, "offset": offset, "items": items})

    @server.tool(annotations=ro)
    async def explain_item(item_id: Id) -> dict[str, Any]:
        """Explain one queue item in plain words and as data: for a conflict, each source's
        claim with its record, time and status, and the survivorship rules that did not settle
        it; for a possible duplicate, the two records, the rule or guard that raised it with
        its evidence, and the matcher's probability and comparison levels; earlier decisions
        and models' proposals."""
        out, _ = run(state.explain_item, item_id)
        return _clean(out)

    @server.tool(annotations=ro)
    async def entity(entity_or_record_id: Id) -> dict[str, Any]:
        """One entity (by its id, an old id it absorbed, or one of its record ids): its
        records, and every view's values with the rule or decision behind each and the
        records each value comes from (lineage)."""
        out, _ = run(state.entity, entity_or_record_id)
        return _clean(out)

    @server.tool(annotations=ro)
    async def why_value(
        entity_or_record_id: Id, attribute: Id, view: Id = "current"
    ) -> dict[str, Any]:
        """Why an entity's attribute has its value in a view: the survivorship rule or the
        person's decision (with the question they were asked) that chose it, and the source
        records it comes from, with what each says."""
        out, _ = run(state.why_value, entity_or_record_id, attribute, view)
        return _clean(out)

    @server.tool(annotations=ro)
    async def decisions(
        item_id: Annotated[str | None, Field(max_length=MAX_ID)] = None,
        limit: Annotated[int, Field(ge=1, le=MAX_PAGE)] = 50,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict[str, Any]:
        """The history of decisions (people's, kind 'person') and proposals (models', kind
        'model'), oldest first, optionally for one item: who, what, when, the question the
        person was shown or the model's reason, and which decision a revision supersedes."""
        rows, _ = run(Engine.decisions)
        if item_id:
            rows = [r for r in rows if r["item_id"] == item_id]
        return _clean({"total": len(rows), "offset": offset, "decisions": rows[offset:][:limit]})

    @server.resource(
        "concilium://entity/{entity_id}/views",
        mime_type="application/json",
        description="The views of one entity, values with lineage",
    )
    async def entity_views(entity_id: str) -> dict[str, Any]:
        if len(entity_id) > MAX_ID:
            raise ValueError("entity id too long")
        out, _ = run(state.entity, entity_id)
        return _clean({"entity_id": out["entity_id"], "views": out["views"]})

    @server.resource("concilium://stats", mime_type="application/json")
    async def stats_resource() -> dict[str, Any]:
        out, _ = run(state.summary)
        return _clean(out)

    if metrics is not None:
        _metric_tools(server, metrics, ro)

    if settings.read_only:
        return server

    # ------------------------------------------------------------------ writing

    @server.tool()
    async def load(
        path: Annotated[str, Field(min_length=1, max_length=4096)],
        pairs_path: Annotated[str | None, Field(max_length=4096)] = None,
    ) -> dict[str, Any]:
        """Load a file of source records (CSV, Parquet or JSON) in batch mode into this
        server's database, for its entity type: replaces the source records and recomputes
        every entity; people's decisions are kept. Only files in the directories the server
        was started with (--allow-dir) are read. pairs_path: for a matcher whose pairs are
        passed in, its pairs table."""
        src = state.allowed_file(path)
        pairs = str(state.allowed_file(pairs_path)) if pairs_path else None
        state.bounded(src)
        out, notes = run(Engine.load_batch, str(src), pairs=pairs)
        return _clean({**out, "warnings": notes})

    @server.tool(annotations=ro)
    async def profile(
        path: Annotated[str, Field(min_length=1, max_length=4096)],
        sample: Annotated[int, Field(ge=1, le=MAX_SAMPLE)] = DEFAULT_SAMPLE,
        examples: Annotated[int, Field(ge=0, le=MAX_EXAMPLES)] = 0,
    ) -> dict[str, Any]:
        """Profile a raw file (CSV, Parquet or JSON lines) before writing an entity
        definition for it: per column, how often it is filled, distinct values, lengths, the
        share that parses as dates, and format patterns (A a letter, 9 a digit); then suggested
        record id, source, observed_at, business keys, match pairs and status-like columns,
        each with its reason (heuristics for the person to check). Changes nothing. Only files
        in the directories the server was started with (--allow-dir) are read; above `sample`
        rows a repeatable sample is profiled. No record values are returned unless `examples`
        asks for up to 5 per column."""
        src = state.allowed_file(path)
        try:
            out = profile_file(
                src,
                sample=sample,
                examples=examples,
                within=state.settings.allow_dirs,
                max_rows=state.settings.max_file_rows,
            )
        except (ValueError, OSError) as e:
            raise _error(e) from None
        except Exception as e:  # never a stack trace to the client
            raise ToolError(f"internal error ({type(e).__name__}); nothing was read") from None
        out["file"] = path
        return _clean(out)

    @server.tool(annotations=ro)
    async def model_suggest(
        paths: Annotated[
            list[Annotated[str, Field(min_length=1, max_length=4096)]],
            Field(min_length=1, max_length=MAX_MODEL_FILES),
        ],
        questions: Annotated[str | None, Field(max_length=4096)] = None,
        sample: Annotated[int, Field(ge=1, le=MAX_SAMPLE)] = DEFAULT_SAMPLE,
    ) -> dict[str, Any]:
        """Suggest a draft Data Vault model (model.toml) for several raw files (CSV, Parquet or
        JSON lines) profiled together: hubs and their business keys, links (transaction links
        for files of events), satellites, a point-in-time table, draft information marts (a
        dimension per hub, a fact per link), data checks, and, when a
        questions file (questions.md: Q1: ..., Q2: ...) is given, draft metrics for questions
        that ask for a count, sum or average. Every element has a `why` from measured evidence
        (counts and shares, no record values); `asks` lists what the evidence could not settle,
        for the person. Writes nothing and changes nothing: returns the TOML text for the
        person to review element by element. Only files in the directories the server was
        started with (--allow-dir) are read."""
        if len(set(paths)) != len(paths):
            raise ToolError("a file is named twice")
        files = [state.allowed_file(p) for p in paths]
        qfile = None
        if questions:
            # size, kind and suffix are checked again on the file as opened, when it is read
            qfile = state.allowed_file(questions, QUESTION_SUFFIXES)
        try:
            out = suggest_model(
                files,
                questions=qfile,
                relative_to=state.settings.cwd,
                sample=sample,
                within=state.settings.allow_dirs,
                max_rows=state.settings.max_file_rows,
                questions_max_bytes=MAX_QUESTIONS_BYTES,
                questions_suffixes=QUESTION_SUFFIXES,
            )
        except (ValueError, OSError, ConfigError) as e:
            raise _error(e) from None
        except Exception as e:  # never a stack trace to the client
            raise ToolError(f"internal error ({type(e).__name__}); nothing was read") from None
        return _clean(
            {
                "toml": out["toml"],
                "summary": format_suggestion(out),
                "asks": out["asks"],
                "unanswered": out["unanswered"],
                "written": False,
            }
        )

    @server.tool()
    async def add_records(
        records: Annotated[
            list[dict[str, RecordValue]], Field(min_length=1, max_length=MAX_RECORDS)
        ],
        pairs: Annotated[list[dict[str, RecordValue]] | None, Field(max_length=MAX_PAIRS)] = None,
    ) -> dict[str, Any]:
        """Add new source records incrementally (records are immutable: a change is a new
        record, or a correction naming the record it corrects; with [intake] versions = true,
        a record with a stored record id and a later observed_at is its new version). Each record is an object of
        the entity type's fields (see the definition); only the entities they touch are
        recomputed. Returns each record's entity. pairs: for a matcher whose pairs are passed
        in, the new records' pairs."""
        cols = set(state.et.input_columns())
        clean = []
        for r in records:
            unknown = sorted(set(r) - cols)
            if unknown:
                raise ToolError(f"unknown fields {unknown}; the fields are {sorted(cols)}")
            for k, v in r.items():
                if v is not None and len(str(v)) > MAX_VALUE:
                    raise ToolError(f"field {k!r} is longer than {MAX_VALUE} characters")
            clean.append({k: (None if v is None else str(v)) for k, v in r.items()})
        rid = state.et.record_id

        def add(e):
            e.add_records(clean, pairs=pairs)
            return e.stats(), {str(r.get(rid)): e.entity_of(str(r.get(rid))) for r in clean}

        (counts, ents), notes = run(add)
        return _clean({**counts, "entity_of": ents, "warnings": notes})

    @server.tool()
    async def propose(
        item_id: Id,
        reason: Annotated[str, Field(min_length=1, max_length=MAX_TEXT)],
        value: Annotated[str | None, Field(max_length=MAX_VALUE)] = None,
        same: bool | None = None,
    ) -> dict[str, Any]:
        """Record the agent's suggestion for a queue item, with a written reason: value= for
        a conflict (one of the claimed values), same=true or false for a possible duplicate.
        A proposal changes nothing: no view, no entity. The person sees it as a suggestion
        when they are asked (resolve)."""
        did, _ = run(
            Engine.propose,
            item_id,
            proposed_by=Model(settings.agent),
            reason=reason,
            value=value,
            same=same,
        )
        return {
            "proposal_id": did,
            "recorded_as": f"model {settings.agent}",
            "changed": "nothing: a proposal is a suggestion; only a person decides (resolve)",
        }

    if settings.strict:
        _strict_decision_tools(server, settings, run)
        return server

    def no_elicitation(ref: str, revise: bool) -> ToolError:
        cmd, _ = run(decide_command, ref, person=settings.person, revise=revise)
        return ToolError(
            "Refused: this client cannot ask the person (it does not support MCP elicitation), "
            "and the agent may not decide. Nothing was recorded. The person can answer in a "
            f"terminal, as themselves:\n\n  {cmd}\n\n(it shows the question and the options, "
            "and asks before recording)"
        )

    async def prepare_item(item_id: str, ctx: Context) -> Prepared:
        state.person()
        if not _supports_elicitation(ctx):
            raise no_elicitation(item_id, False)
        q, _ = run(question_for, item_id)
        return Prepared(q, _answer_schema(q))

    async def ask_item(prepared: Annotated[Prepared, Resolve(prepare_item)]) -> Elicit[BaseModel]:
        return Elicit(prepared.question.text, prepared.schema)

    async def prepare_revision(decision_id: str, ctx: Context) -> Prepared:
        state.person()
        if not _supports_elicitation(ctx):
            raise no_elicitation(decision_id, True)
        q, _ = run(revision_for, decision_id)
        return Prepared(q, _answer_schema(q))

    async def ask_revision(
        prepared: Annotated[Prepared, Resolve(prepare_revision)],
    ) -> Elicit[BaseModel]:
        return Elicit(prepared.question.text, prepared.schema)

    def answered(prepared: Prepared, answer, accepts: str | None) -> dict[str, Any]:
        q = prepared.question
        if not isinstance(answer, AcceptedElicitation):
            return {
                "recorded": False,
                "answer": answer.action,
                "message": f"The person {answer.action}d: nothing was recorded; it stays open.",
            }
        choice = answer.data.choice
        person = state.person()
        ids, _ = run(record, q, choice, person, accepts=accepts)
        return {
            "recorded": True,
            "decision_ids": ids,
            "choice": choice,
            "decided_by": person.id,
            "question": q.text,
        }

    @server.tool()
    async def resolve(
        item_id: Id,
        proposal_id: Annotated[str | None, Field(max_length=MAX_ID)] = None,
        prepared: Annotated[Prepared, Resolve(prepare_item)] = None,  # type: ignore[assignment]
        answer: Annotated[Outcome, Resolve(ask_item)] = None,  # type: ignore[assignment]
    ) -> dict[str, Any]:
        """Ask the person to decide a queue item. The client shows the person the question
        and the options (the claimed values, or same / different); only their answer is
        recorded, as their decision, with the question as shown. You do not choose and you
        do not name the person. proposal_id: your earlier proposal for the item, recorded as
        accepted if the person chooses what it proposed. If the person declines or cancels,
        nothing is recorded."""
        return _clean(answered(prepared, answer, proposal_id))

    @server.tool()
    async def revise(
        decision_id: Id,
        prepared: Annotated[Prepared, Resolve(prepare_revision)] = None,  # type: ignore[assignment]
        answer: Annotated[Outcome, Resolve(ask_revision)] = None,  # type: ignore[assignment]
    ) -> dict[str, Any]:
        """Ask the person whether to revise an earlier decision of a person: the client shows
        the earlier decision and the other answers; only the person's answer is recorded, as
        a new decision that supersedes the earlier one (both stay in the history)."""
        return _clean(answered(prepared, answer, None))

    return server


def _open_metrics(settings: Settings):
    """The metrics of the built project the server was started with (``--dbt``), or None."""
    if settings.dbt is None:
        return None
    try:
        from .metrics import MetricService

        return MetricService.open(settings.dbt, settings.model)
    except ImportError as e:
        raise ValueError(f"--dbt: reading metrics needs pip install 'concilium[dbt]' ({e})") from e


def _metric_tools(server: MCPServer, svc, ro: ToolAnnotations) -> None:
    """``list_metrics`` and ``metric``: the build's metrics through MetricFlow, read-only, by
    the same rules as the PostgreSQL gateway (concilium.metrics): declared metrics and columns
    only, no personal column, nothing while ``model check --dbt`` fails."""
    from .metrics import GroupBy, MetricQuery, MetricRefused, Order

    def column(c) -> dict[str, Any]:
        out = {"name": c.name, "type": c.type, "kind": c.kind}
        if c.grain:
            out["grain"] = c.grain
        return out

    def fresh() -> None:
        try:
            svc.reload()  # a newer build, once concilium build has swapped it in
        except Exception:  # noqa: BLE001 - the build that answered keeps answering
            pass

    @server.tool(annotations=ro)
    async def list_metrics() -> dict[str, Any]:
        """The governed metrics of the build, each as a table: its value column, then the
        columns it can be grouped by (entities, dimensions, metric_time at each grain, as
        metric_time__month), with types, descriptions and the model's IRIs; `additive` says
        whether its values add up (a sum, a count) or not (an average: never add its rows up).
        Empty, with the reason, while the build does not match its model. No personal
        attribute is ever a column."""
        fresh()
        out = {"build": svc.build, "refused": svc.refusal, "metrics": []}
        for t in svc.tables():
            out["metrics"].append({
                "name": t.name, "description": t.description, "additive": t.additive,
                "iri": t.iri, "type": t.columns[0].type,
                "columns": [column(c) | {"description": c.description, "iri": c.iri}
                            for c in t.columns[1:]],
            })  # fmt: skip
        return out

    Name = Annotated[str, Field(min_length=1, max_length=MAX_ID)]

    @server.tool(annotations=ro)
    async def metric(
        metrics: Annotated[list[Name], Field(min_length=1, max_length=MAX_METRIC_ITEMS)],
        group_by: Annotated[list[Name], Field(max_length=MAX_METRIC_ITEMS)] = [],  # noqa: B006
        where: Annotated[
            list[Annotated[str, Field(min_length=1, max_length=MAX_TEXT)]],
            Field(max_length=MAX_METRIC_ITEMS),
        ] = [],  # noqa: B006
        order_by: Annotated[list[Name], Field(max_length=MAX_METRIC_ITEMS)] = [],  # noqa: B006
        limit: Annotated[int, Field(ge=1, le=MAX_METRIC_ROWS)] = 100,
    ) -> dict[str, Any]:
        """A governed metric (or several with the same columns), as MetricFlow computes it on
        the build, read-only. group_by: columns from list_metrics (member, member__name,
        metric_time__month; a time column takes a grain as __day, __week, __month, __quarter,
        __year). where: filters in MetricFlow's syntax, comparing columns with values:
        "{{ Dimension('member__name') }} = 'x'", "{{ TimeDimension('metric_time', 'day') }} >=
        '2026-06-01'". order_by: a metric or a group-by column, -name for descending. Returns
        the columns, at most `limit` rows (`cut` says when there were more), the build it came
        from and MetricFlow's SQL. An undeclared metric or column, a personal attribute, or a
        build that does not match its model is refused, with the reason, and nothing runs."""
        fresh()
        q = MetricQuery(
            tuple(metrics), tuple(GroupBy(g) for g in group_by), tuple(where),
            tuple(Order(o.lstrip("-"), o.startswith("-")) for o in order_by), limit + 1,
        )  # fmt: skip
        try:
            r = svc.query(q)
        except MetricRefused as e:
            raise ToolError(f"Refused: {e}; nothing was run.") from None
        except Exception as e:  # never a stack trace to the client
            raise ToolError(f"internal error ({type(e).__name__}); nothing was returned") from None
        return _clean({
            "build": r.build, "columns": [column(c) for c in r.columns],
            "rows": [list(x) for x in r.rows[:limit]], "cut": len(r.rows) > limit,
            "sql": r.sql,
        })  # fmt: skip


def _strict_decision_tools(server: MCPServer, settings: Settings, run) -> None:
    """``resolve`` and ``revise`` in strict mode: the same names and arguments, but they never
    ask through the client and never record. They return the question, the options and the
    ``concilium decide`` command, so that only the person, running it, records an answer."""

    def handoff(ref: str, *, revise: bool, accepts: str | None = None) -> dict[str, Any]:
        def build(e):
            q = revision_for(e, ref) if revise else question_for(e, ref)
            cmd = decide_command(e, ref, person=settings.person, revise=revise, accepts=accepts)
            return q, cmd

        (q, cmd), _ = run(build)
        return {
            "recorded": False,
            "strict": True,
            "question": q.text,
            "options": list(q.options),
            "labels": {o: q.labels[o] for o in q.options if o in q.labels},
            "command": cmd,
            "message": (
                "Strict mode: no tool of this server records a decision, so nothing was "
                "recorded. Show the person the question and the options, and give them this "
                "command to type themselves, with <choice> replaced by their answer (in Claude "
                "Code: ! and then the command, adding --yes). Do not run it yourself:\n\n  " + cmd
            ),
        }

    @server.tool()
    async def resolve(
        item_id: Id, proposal_id: Annotated[str | None, Field(max_length=MAX_ID)] = None
    ) -> dict[str, Any]:
        """Strict mode: get the question for a queue item, its options (the claimed values, or
        same / different) and the concilium decide command the person types to answer it.
        Records nothing, and asks nothing through the client: give the person the command;
        never run it yourself. proposal_id: your earlier proposal for the item, which the
        command marks as accepted if the person chooses what it proposed."""
        return _clean(handoff(item_id, revise=False, accepts=proposal_id))

    @server.tool()
    async def revise(decision_id: Id) -> dict[str, Any]:
        """Strict mode: get the question for revising an earlier decision of a person, the
        other answers, and the concilium decide command the person types to revise it.
        Records nothing: give the person the command; never run it yourself."""
        return _clean(handoff(decision_id, revise=True))


def _refuse_undeclared_arguments(server: MCPServer):
    """Middleware that refuses a tool call with an argument the tool does not declare, so that
    nothing an agent adds (a person's name above all) is silently dropped or used. It fails
    closed: a tools/call whose arguments it cannot read is refused, not passed on."""

    async def middleware(ctx, call_next):
        call = _tool_call_of(ctx)
        if call is _UNREADABLE:
            return _refusal(
                "Refused: this server cannot check the call's arguments with the installed mcp "
                "SDK (see docs/mcp.md, maintenance); nothing was done."
            )
        if call is not None:
            name, args = call
            known = (await _declared_arguments(server)).get(name)
            if known is not None:
                extra = sorted(set(args) - known)
                who = sorted(set(extra) & IDENTITY_ARGS)
                if who:
                    return _refusal(
                        f"Refused: {who} would name who decides, and no tool takes that. The "
                        "person is configured when the server starts and answers in the "
                        "client's prompt; an agent cannot name them. Nothing was recorded."
                    )
                if extra:
                    return _refusal(f"Refused: the tool takes no {extra}; nothing was done.")
        return await call_next(ctx)

    return middleware


def _refusal(msg: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=msg)], is_error=True)


# ------------------------------------------------------------- the mcp SDK (maintenance)
#
# Beyond its stable decorators (MCPServer, tool, resource, Resolve, Elicit), the server relies
# on the SDK in the three functions below, and nowhere else. docs/mcp.md ("Maintenance") says
# why; tests/test_mcp_server.py::test_the_sdk_contracts_the_server_relies_on fails loudly when
# one of them no longer holds (CI's mcp-latest job runs it on the newest mcp below 3).

_UNREADABLE = object()  # a tools/call whose name or arguments are not where the SDK put them


async def _declared_arguments(server: MCPServer) -> dict[str, set[str]]:
    """Each tool's declared arguments, from the SDK's **public** ``MCPServer.list_tools()``
    (what ``tools/list`` answers: the input schema's properties)."""
    return {
        t.name: set((t.input_schema or {}).get("properties", {})) for t in await server.list_tools()
    }


def _install_middleware(server: MCPServer, middleware) -> None:
    """Add ``middleware`` to the server's chain. **Provisional SDK API** (mcp 2.x):
    ``MCPServer.middleware`` is the chain, a list, outermost first, and a middleware is
    ``async (ctx, call_next) -> result``; the SDK says both may change in a 2.x minor release."""
    chain = server.middleware
    if not isinstance(chain, list):
        raise RuntimeError(
            "mcp SDK: MCPServer.middleware is no longer a list; the argument guard cannot be "
            "installed (see docs/mcp.md, maintenance)"
        )
    chain.append(middleware)


def _tool_call_of(ctx) -> tuple[str, Mapping[str, Any]] | object | None:
    """A tools/call's tool name and arguments, from a middleware's context. **Provisional SDK
    API**: ``ctx.method`` and ``ctx.params``, the raw inbound params (a mapping, before
    validation). None for any other message; ``_UNREADABLE`` when they are not as expected."""
    if getattr(ctx, "method", None) != "tools/call":
        return None
    params = getattr(ctx, "params", None)
    if not isinstance(params, Mapping):
        return _UNREADABLE
    name, args = params.get("name"), params.get("arguments")
    if args is None:
        args = {}
    if not isinstance(name, str) or not isinstance(args, Mapping):
        return _UNREADABLE
    return name, args


def serve(
    *,
    entity: str,
    db: str,
    person: str | None,
    allow_dirs: list[str],
    read_only: bool = False,
    agent: str = "mcp-agent",
    strict: bool = False,
    dbt: str | None = None,
    model: str | None = None,
) -> int:
    """``concilium mcp``: run the server over stdio until the client closes it."""
    try:
        settings = Settings(
            entity=Path(entity),
            db=Path(db),
            person=(person or "").strip() or None,
            allow_dirs=tuple(Path(d) for d in allow_dirs),
            read_only=read_only,
            agent=agent,
            strict=strict,
            dbt=Path(dbt) if dbt else None,
            model=Path(model) if model else None,
        )
        if model and not dbt:
            raise ValueError("--model: give the built dbt project with --dbt too")
        for d in settings.allow_dirs:
            if not d.is_dir():
                raise ValueError(f"--allow-dir {d}: not a directory")
        if settings.person and len(settings.person) > MAX_ID:
            raise ValueError("--person: at most 200 characters")
        server = build_server(settings)
    except (ConfigError, ModelError, WriterBusy, ValueError, OSError) as e:
        print(f"concilium mcp: {e}", file=sys.stderr)
        return 2
    if not settings.person and not read_only and not strict:
        print(
            "concilium mcp: no --person (or CONCILIUM_PERSON): resolve and revise will refuse",
            file=sys.stderr,
        )
    server.run("stdio")
    return 0
