"""The engine: load, match, cluster, apply survivorship, build views, record lineage, queue.

Batch mode recomputes every entity from a whole table. Incremental mode adds one record and
recomputes only the entities it can touch. Both run the same SQL over a "scope" of records, so
they give the same result on the same data.
"""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import json
import uuid
import warnings
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import cluster, sql
from .backend import Backend, DuckDBBackend, quote_ident, quote_literal
from .config import (
    CANNOT_LINK,
    CORRECTION,
    KEY_GUARD,
    KEYLESS_BRIDGE,
    LOOKALIKE,
    ConfigError,
    EntityType,
    datatype_kind,
)
from .shown import ident as _id
from .shown import value as _val


@dataclass(frozen=True)
class Tables:
    """The persistent tables of one entity type, all prefixed by its name, so that several
    entity types share one database. Working tables are TEMP tables (one connection's own),
    made and dropped by each operation."""

    records: str
    entities: str
    pairs: str  # the match pairs that merged records
    candidates: str  # possible duplicates and held links, for a person
    values: str  # the value of each attribute in each view
    lineage: str
    conflicts: str
    claims: str  # each conflict's claims
    decisions: str  # people's decisions and models' proposals
    decision_claims: str  # the claims a person saw when deciding a conflict
    norm_map: str  # normal forms, once per distinct raw value and normaliser
    entity_ids: str  # every entity id ever issued, with its sequence number and origin
    aliases: str  # an absorbed id -> the id that kept its records
    evidence: str  # the matcher's pairs at or above ask_at (see concilium.matching)
    oversized_blocks: str  # blocks too big to compare pairwise (sql.blocks)
    definition: str  # the fingerprint of the definition the store was built with
    intake_issues: str  # records whose observed_at did not parse, by record id
    references: str  # a view: each reference field resolved to the referenced entity id
    record_versions: str  # every version of every record ([intake] versions = true only)

    @classmethod
    def of(cls, et: EntityType) -> Tables:
        return cls(**{f: et.table(f) for f in cls.__dataclass_fields__})


class OversizedBlockWarning(UserWarning):
    """Some records share values with more than ``max_block_size`` others: a rule does not
    compare them pairwise (see ``Engine.oversized_blocks``); a rule on the business key alone
    still links them, each to the block's first record."""


class IntakeWarning(UserWarning):
    """Some records' ``observed_at`` does not parse as a timestamp: it is kept empty, so they
    never win ``most_recent`` (see ``Engine.intake_issues``)."""


class ReferenceWarning(UserWarning):
    """References by business key that cannot be compared: the referenced type normalises its
    key another way, or its key has several fields. They stay unresolved (``incomparable``)."""


class DanglingCorrectionWarning(UserWarning):
    """A record corrects a record that is not loaded: it links to nothing until that record
    arrives (see ``Engine.dangling_corrections``)."""


class MatcherChanged(ValueError):
    """Records cannot be added next to match evidence another matcher, model or version gave;
    the message gives the command that reloads every record (``Engine.reload``)."""


class DefinitionChanged(ValueError):
    """The database was made with another definition of this entity type (its fields, key,
    attributes, rules, normalisers or views): its stored entities, values and queue follow the
    old one, and records added now would be staged another way. The message says what changed
    and how to rebuild the store with the new definition (``Engine.reload``)."""


class GuardError(PermissionError):
    """A steward action that only a person may take was attempted without one."""


@dataclass(frozen=True)
class Person:
    """A person who decides. The deployer authenticates them; the engine records the id."""

    id: str
    kind: str = "person"


@dataclass(frozen=True)
class Model:
    """A model (or an agent) that may propose, never decide."""

    id: str
    kind: str = "model"


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _writes(fn):
    """A public operation that writes: the database's writer lock, one transaction (a failure
    rolls everything back, so a retry starts from the state before), and working tables that
    are dropped when it ends."""

    @functools.wraps(fn)
    def run(self, *args, **kwargs):
        now = kwargs.get("now")
        if isinstance(now, datetime) and now.tzinfo is not None:  # the engine keeps UTC
            kwargs["now"] = now.astimezone(UTC).replace(tzinfo=None)
        with self.db.writer(), self.db.transaction():
            outer = not self._in_op
            self._in_op = True
            try:
                out = fn(self, *args, **kwargs)
                if outer:
                    for name in sorted(self._work):
                        self.db.drop_table(name)
                    self._work.clear()
                return out
            except BaseException:
                if outer:
                    self._work.clear()  # the rollback removes them
                raise
            finally:
                if outer:
                    self._in_op = False

    return run


class Engine:
    """The engine for one entity type on one database.

    A database remembers the definition it was built with (``<type>__definition``). Opening it
    with a changed definition raises ``DefinitionChanged``, saying what changed, unless
    ``definition_changed="rebuild"``: then the engine opens, refuses every operation but
    ``reload`` and ``load_batch`` (which rebuild every entity with the new definition and keep
    people's decisions), and stores the new definition once one of them has run."""

    def __init__(
        self,
        entity_type: EntityType,
        backend: Backend | None = None,
        *,
        definition_changed: str = "refuse",
    ):
        if definition_changed not in ("refuse", "rebuild"):
            raise ValueError('definition_changed is "refuse" or "rebuild"')
        self.et = entity_type
        self.t = Tables.of(entity_type)
        # the golden satellites, one per view (see sql.golden_layout)
        self.golden_tables = {
            v.name: entity_type.table(f"golden_{v.name}") for v in entity_type.views
        }
        self.db = backend or DuckDBBackend()
        self._work: set[str] = set()  # the working (TEMP) tables of the current operation
        self._in_op = False
        self.last_scope: list[str] = []  # the records the last operation recomputed
        self._stale: str | None = None  # what changed, while the store waits for a rebuild
        self._load_normalisers()
        self._setup(definition_changed)

    @_writes
    def _setup(self, definition_changed: str = "refuse") -> None:
        self._ensure_tables(definition_changed)

    def _table(self, name: str, select_sql: str) -> None:
        """A persistent table, or (``tmp_*``) a working table of this operation only."""
        temp = name.startswith("tmp_")
        if temp:
            self._work.add(name)
        self.db.create_table(name, select_sql, temp=temp)

    def _load_normalisers(self) -> None:
        from .normalise import build, map_key

        vocab = self.et.vocab_paths()
        self._norm_fns = {n: build(steps, vocab) for n, steps in self.et.normalisers}
        self._norm_keys = {n: map_key(n, steps, vocab) for n, steps in self.et.normalisers}

    # ------------------------------------------------------------------ setup

    def _refuse_case_twin(self) -> None:
        """Refuse a type whose name differs only in case from one the store holds: DuckDB's
        names ignore case, so its tables would be the other type's (and be replaced)."""
        name = self.et.name
        rows = self.db.query("SELECT DISTINCT table_name FROM information_schema.tables")
        prefix = f"{name.lower()}__"
        twins = sorted(
            {
                r["table_name"].split("__")[0]
                for r in rows
                if r["table_name"].lower().startswith(prefix)
            }
            - {name}
        )
        if twins:
            raise ConfigError(
                f"entity name {name!r}: the store holds the entity type {twins[0]!r}, whose name "
                "differs only in case (DuckDB's names ignore case, so the two would share their "
                "tables): use the same name, or another one"
            )

    def _ensure_tables(self, definition_changed: str = "refuse") -> None:
        self._refuse_case_twin()
        empty = "WHERE FALSE"
        v = "CAST(NULL AS VARCHAR)"
        ts = "CAST(NULL AS TIMESTAMP)"
        if not self.db.has_table(self.t.norm_map):
            self._table(self.t.norm_map, f"SELECT {v} AS fn, {v} AS raw, {v} AS norm {empty}")
        existed = self.db.has_table(self.t.records)
        if not existed:
            self._stage(self._empty_input(), "tmp_empty")
            self._table(self.t.records, f"SELECT * FROM tmp_empty {empty}")
        specs = {
            self.t.entities: f"SELECT {v} AS record_id, {v} AS entity_id {empty}",
            self.t.pairs: (
                f"SELECT {v} AS a, {v} AS b, {v} AS rule, CAST(NULL AS DOUBLE) AS probability, "
                f"{v} AS model_sha256, CAST(NULL AS DOUBLE) AS merge_at, {v} AS matcher, "
                f"{v} AS matcher_version {empty}"
            ),
            self.t.evidence: (
                f"SELECT {v} AS a, {v} AS b, CAST(NULL AS DOUBLE) AS probability, "
                f"{v} AS explanation, {v} AS matcher, {v} AS matcher_version, "
                f"{v} AS model_sha256 {empty}"
            ),
            self.t.candidates: (
                f"SELECT {v} AS candidate_id, {v} AS a, {v} AS b, {v} AS rule, "
                f"CAST(NULL AS DOUBLE) AS probability, {v} AS explanation {empty}"
            ),
            self.t.values: (
                f"SELECT {v} AS view, {v} AS entity_id, {v} AS attribute, {v} AS value, "
                f"{v} AS rule, {v} AS decision_id, {v} AS status, {v} AS conflict_id, "
                f"{ts} AS changed_at, {v} AS nvalue, "
                + ", ".join(f"CAST(NULL AS {t}) AS {c}" for c, t in sql.TYPED_COLUMNS.values())
                + f" {empty}"
            ),
            self.t.lineage: f"SELECT {v} AS view, {v} AS entity_id, {v} AS attribute, {v} AS record_id {empty}",
            self.t.conflicts: (
                f"SELECT {v} AS conflict_id, {v} AS view, {v} AS entity_id, {v} AS attribute, "
                f"{v} AS decision_id {empty}"
            ),
            self.t.claims: (
                f"SELECT {v} AS conflict_id, {v} AS record_id, {v} AS source, {v} AS value, "
                f"{v} AS nvalue {empty}"
            ),
            self.t.decision_claims: f"SELECT {v} AS decision_id, {v} AS record_id, {v} AS nvalue {empty}",
            self.t.entity_ids: (
                f"SELECT {v} AS entity_id, CAST(NULL AS BIGINT) AS seq, {v} AS first_record, "
                f"{v} AS origin, {v} AS parent, {ts} AS created_at {empty}"
            ),
            self.t.aliases: f"SELECT {v} AS alias_id, {v} AS entity_id, {ts} AS since {empty}",
            self.t.oversized_blocks: (
                f"SELECT {v} AS block_id, {v} AS block, CAST(NULL AS BIGINT) AS size, "
                f"{v} AS rules, {ts} AS first_seen {empty}"
            ),
            self.t.intake_issues: (
                f"SELECT {v} AS record_id, {v} AS field, {v} AS issue, {ts} AS first_seen {empty}"
            ),
            self.t.decisions: (
                f"SELECT {v} AS decision_id, {v} AS kind, {v} AS item_type, {v} AS item_id, "
                f"{v} AS value, {v} AS decided_by, {v} AS question, {v} AS reason, "
                f"{v} AS accepts, {ts} AS decided_at, {v} AS rec_a, {v} AS rec_b, "
                f"{v} AS nvalue, {v} AS entity_id, {v} AS view, {v} AS attribute, "
                f"{v} AS supersedes {empty}"
            ),
        }
        read_only = getattr(self.db, "read_only", False)
        for name, select in specs.items():
            if not self.db.has_table(name):
                if read_only:  # a store made before this table: an empty one to read from
                    self.db.create_table(name, select, temp=True)
                else:
                    self._table(name, select)
        if self.et.versions and not self.db.has_table(self.t.record_versions):
            cols = ", ".join(quote_ident(c) for c in self.db.columns(self.t.records))
            select = f"SELECT {cols}, {ts} AS received_at FROM {self.t.records} {empty}"
            if read_only:
                self.db.create_table(self.t.record_versions, select, temp=True)
            else:
                self._table(self.t.record_versions, select)
        self._ensure_golden(read_only)
        if not read_only:  # a store made before the typed columns
            have = set(self.db.columns(self.t.values))
            for c, t in sql.TYPED_COLUMNS.values():
                if c not in have:
                    self.db.add_column(self.t.values, c, t)
        self._check_definition(existed, definition_changed)

    def _ensure_golden(self, read_only: bool) -> None:
        """Each view's golden satellite. A store that has entities but no satellite yet (made
        before them) gets one row per entity, valid from now; one whose columns differ (a
        changed definition, being rebuilt, or a store made before business time) keeps its
        history in the columns both have (the business times of a row made before them are
        empty until its entity is next recomputed)."""
        layout = sql.golden_layout(self.et)
        empty = "SELECT " + ", ".join(f"CAST(NULL AS {t}) AS {quote_ident(c)}" for c, t in layout)
        for view, table in self.golden_tables.items():
            if not self.db.has_table(table):
                # a store made before the satellites: its current rows, valid from now (for a
                # store opened read-only, in a working table that is not kept)
                if read_only:
                    self.db.create_table(table, empty + " WHERE FALSE", temp=True)
                else:
                    self._table(table, empty + " WHERE FALSE")
                if self.db.query(f"SELECT 1 AS x FROM {self.t.entities} LIMIT 1"):
                    self._open_golden(view, sql.golden_rows(
                        self.et, view, self.t.values, self.t.lineage, self.t.entities
                    ), _now(), business=False)  # fmt: skip
                continue
            have = self.db.columns(table)
            if read_only or have == [c for c, _ in layout]:
                continue
            self._table(table, f"SELECT {self._golden_kept(have)} FROM {table}")

    def _golden_kept(self, have: list[str]) -> str:
        """The stored golden rows in this definition's layout (a rebuilt definition): each
        attribute's text is kept (its ``__text`` column, or its value when it was text), and
        its typed value is cast from that text with the same strict casts as the live rows
        (``sql.typed``), so that history gains no value no source gave and loses no text."""
        old = {c.lower(): c for c in have}
        cols = []
        texts = {}
        for a in self.et.attributes:
            src = old.get(f"{a.name}__text".lower()) or old.get(a.name.lower())
            texts[a.name] = (
                f"CAST({quote_ident(src)} AS VARCHAR)" if src else "CAST(NULL AS VARCHAR)"
            )
        typed_of = {a.name: a.datatype for a in self.et.attributes}
        for c, t in sql.golden_layout(self.et):
            if c in typed_of:
                expr = f"CAST({sql.typed(texts[c], typed_of[c])} AS {t})"
            elif c.endswith("__text") and c[: -len("__text")] in typed_of:
                expr = texts[c[: -len("__text")]]
            elif c.lower() in old:
                expr = f"TRY_CAST({quote_ident(old[c.lower()])} AS {t})"
            else:
                expr = f"CAST(NULL AS {t})"
            cols.append(f"{expr} AS {quote_ident(c)}")
        return ", ".join(cols)

    def _open_golden(self, view: str, rows_sql: str, now: datetime, *, business: bool = True
                     ) -> None:  # fmt: skip
        """Insert the rows, valid (held) from now. ``business``: the rows have their business
        times (``sql.business_history``); otherwise they are left empty (not known)."""
        cols = [c for c, _ in sql.golden_layout(self.et)]
        stamp = f"CAST({quote_literal(now.isoformat(sep=' '))} AS TIMESTAMP)"
        empty = {"valid_to", *(() if business else sql.BUSINESS_TIMES)}
        pick = ", ".join(
            stamp if c == "valid_from" else "CAST(NULL AS TIMESTAMP)" if c in empty
            else f"n.{quote_ident(c)}"
            for c in cols
        )  # fmt: skip
        self.db.insert_select(self.golden_tables[view], f"SELECT {pick} FROM ({rows_sql}) n",
                              columns=cols)  # fmt: skip

    # ------------------------------------------------------------------ the definition

    def _sections(self) -> dict[str, Any]:
        return definition_sections(self.et, self._norm_keys)

    def _stored_layout(self) -> list[str]:
        return [
            r["column_name"]
            for r in self.db.query(
                "SELECT column_name FROM information_schema.columns WHERE lower(table_name) = "
                f"lower({quote_literal(self.t.records)}) ORDER BY ordinal_position"
            )
        ]

    def _check_definition(self, existed: bool, mode: str) -> None:
        """Compare the definition with the one the store was built with (see ``Engine``)."""
        want = self._sections()
        stored: dict[str, Any] | None = None
        if self.db.has_table(self.t.definition):
            rows = self.db.query(f"SELECT section, content FROM {self.t.definition}")
            stored = {r["section"]: json.loads(r["content"]) for r in rows} or None
        if stored is None:  # a new store, or one built before the definition was kept
            stored = dict(want)
            if existed:
                stored[LAYOUT] = self._stored_layout()
        changes = _changes(stored, want)
        if changes:
            msg = self._changed_message(changes)
            if mode == "refuse":
                raise DefinitionChanged(msg)
            self._stale = msg
        elif not getattr(self.db, "read_only", False):
            self._store_definition()

    def _store_definition(self) -> None:
        v = "CAST(NULL AS VARCHAR)"
        self._table(self.t.definition, f"SELECT {v} AS section, {v} AS content WHERE FALSE")
        self.db.insert_rows(
            self.t.definition,
            ["section", "content"],
            [[k, _canon(x)] for k, x in sorted(self._sections().items())],
        )
        self._stale = None
        self._bind_references()

    def _bind_references(self) -> None:
        """(Re)make this type's references view, and that of every type in the store whose
        references name this one: this type's tables may have just been made, or its key's
        normal form changed. A view is resolved when read, so merges and splits need nothing."""
        own = self.et.name
        for name in _definition_types(self.db):
            refs = (_stored_sections(self.db, name) or {}).get("references") or {}
            if name != own and not any(r["type"] == own for r in refs.values()):
                continue
            states = _reference_states(self.db, refs)
            if not refs:
                self.db.drop_view(f"{name}__references")
                continue
            self.db.create_view(f"{name}__references", sql.references(name, states))
            odd = [r["field"] for r in states if r["state"] == "incomparable"]
            if name == own and odd:
                warnings.warn(
                    f"references {', '.join(odd)} of {own!r}: the referenced business key is "
                    "normalised another way than the field (or has several fields), so these "
                    "references stay unresolved ('incomparable'); give the field the key's "
                    "normaliser, or refer by record_id",
                    ReferenceWarning,
                    stacklevel=5,
                )

    def _changed_message(self, changes: list[str]) -> str:
        if getattr(self.db, "path", None):
            how = (
                f"{self.reload_command()} (or, in Python, "
                'Engine(entity_type, backend, definition_changed="rebuild").reload())'
            )
        else:
            how = 'Engine(entity_type, backend, definition_changed="rebuild").reload()'
        return (
            f"the definition of {self.et.name!r} is not the one this database was built with "
            f"({'; '.join(changes)}). Its entities, values and queue follow the old definition, "
            "and records added now would be staged another way, so it is not used with this "
            f"one. Rebuild it from its stored records with the new definition, keeping people's "
            f"decisions: {how}; or load the records into a fresh database."
        )

    def _require_current(self, what: str) -> None:
        if self._stale:
            raise DefinitionChanged(
                f"{what} is refused until the store is rebuilt with the new definition: "
                + self._stale
            )

    def _stage(self, relation: str, table: str = "tmp_new") -> None:
        """Source rows in the record layout, with normal forms. Each distinct raw value of a
        field with a declared normaliser is normalised once, in Python, into the lookup table."""
        self._table("tmp_raw", sql.staged_raw(self.et, relation))
        missing = sql.norm_inputs(self.et, "tmp_raw", self.t.norm_map, self._norm_keys)
        if missing:
            fn_of = {k: self._norm_fns[n] for n, k in self._norm_keys.items()}
            rows = [[r["fn"], r["raw"], fn_of[r["fn"]](r["raw"])] for r in self.db.query(missing)]
            self.db.insert_rows(self.t.norm_map, ["fn", "raw", "norm"], rows)
        self._table(table, sql.staged_records(self.et, "tmp_raw", self.t.norm_map, self._norm_keys))

    def normal_form(self, attribute: str, value: str | None) -> str | None:
        """A value's normal form under the field's normaliser, as the engine compares it."""
        if value is None:
            return None
        name = self.et.normaliser_of(attribute)
        if name is not None:
            return self._norm_fns[name](str(value))
        return self.db.query(f"SELECT {sql.norm(quote_literal(str(value)), self.et)} AS n")[0]["n"]

    def clean_ids(self, values: Iterable[Any]) -> list[str | None]:
        """Record ids (or any values) as the engine stores them: text, trimmed by the backend's
        own TRIM (the same SQL that stages a record), empty as None."""
        vals = [_text(v) for v in values]
        if not vals:
            return []
        rows = ", ".join(
            f"({i}, {'CAST(NULL AS VARCHAR)' if v is None else quote_literal(v)})"
            for i, v in enumerate(vals)
        )
        got = self.db.query(
            f"SELECT i, {sql.clean('v')} AS c FROM (VALUES {rows}) t(i, v) ORDER BY i"
        )
        return [r["c"] for r in got]

    def _empty_input(self) -> str:
        cols = ", ".join(
            f"CAST(NULL AS VARCHAR) AS {quote_ident(c)}" for c in self.et.input_columns()
        )
        return f"(SELECT {cols})"

    # ------------------------------------------------------------------ loading

    @_writes
    def load_batch(
        self, source: str | Path, *, pairs: Any = None, now: datetime | None = None
    ) -> dict[str, int]:
        """Replace all source records with a table or file, and recompute every entity.

        ``pairs``: the match evidence of a matcher whose pairs are passed in (see
        concilium.matching), a pairs table or file, or a list of mappings."""
        now = now or _now()
        relation = self.db.source_relation(source)
        if relation.startswith("tmp_"):
            self._work.add(relation)
        have = {
            r["column_name"].lower()
            for r in self.db.query(
                "SELECT column_name FROM information_schema.columns WHERE lower(table_name) = "
                f"lower({quote_literal(relation)})"
            )
        }
        missing = [c for c in self.et.input_columns() if c.lower() not in have]
        if missing:
            raise ValueError(
                f"the records have no column {', '.join(repr(c) for c in missing)}, which the "
                "definition reads"
            )
        self._stage(relation)
        if self.et.versions:
            self._take_versions(now, batch=True)  # tmp_new: the latest version of each record
        else:
            self._check_new("tmp_new", check_existing=False)
        self._table(self.t.records, "SELECT * FROM tmp_new")
        self.db.delete_where(self.t.intake_issues, "TRUE")
        self._note_intake(relation, now)
        self._evidence(pairs, new=None)
        self.db.delete_where(self.t.oversized_blocks, "TRUE")
        if self.et.versions:  # a block counts every record that ever had its value
            self._note_oversized(self.t.record_versions, now, self.t.record_versions)
        else:
            self._note_oversized(self.t.records, now)
        self._note_dangling("tmp_new")
        self._table("tmp_scope_ids", f"SELECT record_id FROM {self.t.records}")
        self._recompute(now, full=True)
        if self._stale or not self.db.has_table(self.t.definition):
            self._store_definition()  # every entity is rebuilt with this definition now
        return self.stats()

    def _note_oversized(self, new: str, now: datetime, records: str | None = None) -> None:
        """Record the blocks the new records made too big to compare, and warn about them.
        ``records``: what a block's records are counted over (the records; every version)."""
        now_sql = f"CAST({quote_literal(now.isoformat(sep=' '))} AS TIMESTAMP)"
        self._table(
            "tmp_oversized",
            sql.oversized_blocks(
                self.et, records or self.t.records, new, self.t.oversized_blocks, now_sql
            ),
        )
        found = self.db.query("SELECT block_id, block, size, rules FROM tmp_oversized")
        if not found:
            return
        self.db.insert_select(self.t.oversized_blocks, "SELECT * FROM tmp_oversized")
        biggest = max(found, key=lambda r: r["size"])
        # No record value in the text: a warning reaches logs. The block's value is in
        # Engine.oversized_blocks(), which the caller reads under its own access rules.
        warnings.warn(
            f"{len(found)} block(s) have more than {self.et.max_block_size} records and are not "
            f"compared pairwise (the biggest: {biggest['size']} records on "
            f"{biggest['block_id']}, rules {biggest['rules']}); see Engine.oversized_blocks() "
            "for the blocks' values",
            OversizedBlockWarning,
            stacklevel=4,
        )

    def _note_intake(self, relation: str, now: datetime) -> None:
        """Record the new records whose observed_at is given but does not parse as a timestamp
        (it is kept empty), and warn about them, by record id only."""
        self.db.insert_select(
            self.t.intake_issues,
            f"SELECT DISTINCT * FROM ({sql.unparsed_times(self.et, relation, now)}) u WHERE NOT "
            f"EXISTS (SELECT 1 FROM {self.t.intake_issues} i WHERE i.record_id = u.record_id "
            "AND i.field = u.field)",
            columns=["record_id", "field", "issue", "first_seen"],
        )
        n = self.db.query(
            f"SELECT COUNT(*) AS n, MIN(record_id) AS first FROM ({sql.unparsed_times(self.et, relation, now)})"
        )[0]
        if n["n"]:
            warnings.warn(
                f"{n['n']} record(s) have a {self.et.observed_at} that does not parse as a "
                f"timestamp (the first: {n['first']}); it is kept empty, so they never win "
                "most_recent: see Engine.intake_issues()",
                IntakeWarning,
                stacklevel=4,
            )

    def intake_issues(self) -> list[dict[str, Any]]:
        """Records whose observed_at was given but did not parse as a timestamp (kept empty,
        so they never win ``most_recent``): record id, field, issue and when it was seen. No
        values: the text is in the source."""
        return self.db.query(
            f"SELECT record_id, field, issue, first_seen FROM {self.t.intake_issues} "
            "ORDER BY record_id"
        )

    def _dangling_sql(self, new: str | None = None) -> str:
        where = f" AND n.record_id IN (SELECT record_id FROM {new})" if new else ""
        return (
            f"SELECT n.record_id, n.source, n.corrects FROM {self.t.records} n WHERE n.corrects IS "
            f"NOT NULL AND n.corrects NOT IN (SELECT record_id FROM {self.t.records}){where}"
        )

    def _note_dangling(self, new: str) -> None:
        """Warn about new records that correct a record that is not loaded."""
        if not self.et.corrects:
            return
        found = self.db.query(self._dangling_sql(new) + " ORDER BY n.record_id")
        if found:
            first = found[0]
            warnings.warn(
                f"{len(found)} record(s) correct a record that is not loaded (the first: "
                f"{first['record_id']} corrects {first['corrects']!r}); each links to nothing "
                "until that record arrives: see Engine.dangling_corrections()",
                DanglingCorrectionWarning,
                stacklevel=4,
            )

    def dangling_corrections(self) -> list[dict[str, Any]]:
        """Records whose ``corrects`` names a record that is not loaded (yet): they link to
        nothing until it arrives."""
        if not self.et.corrects:
            return []
        return self.db.query(self._dangling_sql() + " ORDER BY n.record_id")

    @_writes
    def add_record(
        self, record: Mapping[str, Any], *, pairs: Any = None, now: datetime | None = None
    ) -> str:
        """Incremental mode: add one source record and recompute only the entities it touches.

        Returns the entity id the record resolved to.
        """
        self.add_records([record], pairs=pairs, now=now)
        rid = str(record[self.et.record_id])
        return self.db.query(
            f"SELECT entity_id FROM {self.t.entities} WHERE record_id = {quote_literal(rid)}"
        )[0]["entity_id"]

    @_writes
    def add_records(
        self,
        records: Iterable[Mapping[str, Any]],
        *,
        pairs: Any = None,
        now: datetime | None = None,
    ):
        """Add a few source records at once, recomputing only the entities they touch.

        ``pairs``: for a matcher whose pairs are passed in, the pairs of the new records with
        each other and with records loaded before (each pair names at least one new record)."""
        self._require_current("adding records")
        now = now or _now()
        cols = self.et.input_columns()
        rows = [[_text(r.get(c)) for c in cols] for r in records]
        self._table("tmp_input", f"SELECT * FROM {self._empty_input()} t WHERE FALSE")
        self.db.insert_rows("tmp_input", cols, rows)
        self._stage("tmp_input")
        if self.et.versions:  # tmp_new: the new versions that are now their record's latest
            self._take_versions(now, batch=False)
        else:
            self._check_new("tmp_new", check_existing=True)
        self._note_intake("tmp_input", now)
        self._evidence(pairs, new="tmp_new")
        self._table(
            "tmp_touch", sql.touching_records(self.et, "tmp_new", self.t.records)
        )  # before inserting, so the new records only touch existing ones and themselves
        layout = sql.record_columns(self.et)
        if self.et.versions:  # a record's earlier version gives way to its latest
            self.db.delete_where(self.t.records, "record_id IN (SELECT record_id FROM tmp_new)")
        self.db.insert_select(
            self.t.records,
            f"SELECT {', '.join(quote_ident(c) for c in layout)} FROM tmp_new",
            columns=layout,
        )  # by name: a store whose columns are in another order still gets each value right
        # a block that grows too big now: its old records (at most max_block_size, all touched
        # above) are recomputed without its pairs, as a batch run would have it
        if self.et.versions:
            self._note_oversized("tmp_versions_new", now, self.t.record_versions)
        else:
            self._note_oversized("tmp_new", now)
        if self.et.versions and self.db.query("SELECT 1 AS x FROM tmp_oversized LIMIT 1"):
            # an earlier version arriving late may make a block too big: its records now
            # come into scope, as the new records' would
            self.db.insert_select(
                "tmp_touch",
                f"SELECT record_id FROM ({sql.in_blocks(self.et, self.t.records, 'tmp_oversized')}) "
                "x WHERE record_id NOT IN (SELECT record_id FROM tmp_touch)",
            )
        if self.db.query("SELECT 1 AS x FROM tmp_oversized LIMIT 1"):
            # the records that lost a block's pairs are linked anew, as new records are: the
            # records their other rules link them to come into scope (a keyless record kept
            # apart as a bridge may now merge with one of them, as in a batch run)
            self._table(
                "tmp_relinked",
                f"SELECT * FROM {self.t.records} WHERE record_id IN (SELECT record_id FROM "
                "tmp_touch)",
            )
            self.db.insert_select(
                "tmp_touch",
                f"SELECT record_id FROM ({sql.touching_records(self.et, 'tmp_relinked', self.t.records)}) "
                "x WHERE record_id NOT IN (SELECT record_id FROM tmp_touch)",
            )
        self._note_dangling("tmp_new")
        # a version that arrives late changes no current value, but its entity's business
        # history: the entity is recomputed (the rest comes out as it was)
        late = (
            " UNION SELECT record_id FROM tmp_versions_new WHERE record_id IN (SELECT record_id "
            f"FROM {self.t.entities})"
            if self.et.versions
            else ""
        )
        self._table(
            "tmp_scope_ids",
            f"SELECT record_id FROM tmp_touch UNION SELECT e.record_id FROM {self.t.entities} e "
            f"WHERE e.entity_id IN (SELECT entity_id FROM {self.t.entities} WHERE record_id IN "
            f"(SELECT record_id FROM tmp_touch{late}))",
        )
        self._close_scope()
        self._recompute(now, full=False)

    # ------------------------------------------------------------------ match evidence

    def _matcher(self):
        """The Splink adapter for a Splink model (imports Splink), kept for this engine."""
        if getattr(self, "_splink", None) is None:
            from .splink_adapter import SplinkMatcher

            self._splink = SplinkMatcher(self.et)
        return self._splink

    def _evidence(self, pairs: Any, *, new: str | None) -> None:
        """Store the matcher's pairs of a batch (``new`` None: replace them all) or of the
        records in ``new`` (not inserted yet)."""
        pr = self.et.probabilistic
        if pr is None:
            if pairs is not None:
                raise ValueError("this entity type has no [probabilistic] matcher: no pairs")
            return
        if not pr.external:
            if pairs is not None:
                raise ValueError(
                    f"probabilistic {pr.name}: the engine runs the Splink model itself; pairs "
                    "are for a matcher whose pairs are passed in (probabilistic.matcher)"
                )
            m = self._matcher()
            version, digest = m.version, pr.model.sha256
            if new is None:
                rows = m.batch(self)
            else:
                self._check_matcher(m.name, version, digest)
                rows = m.add(self, new)
        else:
            if pairs is None:
                raise ValueError(
                    f"probabilistic {pr.name}: the matcher {pr.matcher} gives its pairs: pass "
                    "them with pairs= (see concilium.matching)"
                )
            version, digest = pr.matcher_version, pr.model_sha256
            if new is not None:
                self._check_matcher(pr.matcher, version, digest)
            rows = self._read_pairs(pairs, new)
        if new is None:
            self.db.delete_where(self.t.evidence, "TRUE")
        self.db.insert_rows(
            self.t.evidence,
            ["a", "b", "probability", "explanation", "matcher", "matcher_version", "model_sha256"],
            [[a, b, p, e, pr.matcher, version, digest] for a, b, p, e in rows],
        )

    def _check_matcher(self, matcher: str, version: str | None, digest: str | None) -> None:
        """Refuse to add records next to pairs another matcher (or model, or version) gave:
        the evidence would mix two ways of scoring, and batch would not equal incremental."""
        for r in self.db.query(
            f"SELECT DISTINCT matcher, matcher_version, model_sha256 FROM {self.t.evidence}"
        ):
            got = (r["matcher"], r["matcher_version"], r["model_sha256"])
            if got == (matcher, version, digest):
                continue
            from .matching import SPLINK

            if got[0] == matcher == SPLINK and got[2] == digest:
                raise MatcherChanged(
                    f"Splink's version changed: the stored match evidence was scored by Splink "
                    f"{got[1]}, and the installed Splink is {version}. Adding records is refused, "
                    "because their pairs would be scored by another version than the pairs "
                    "stored (and a batch run would score them all the same way). Run a full "
                    "reload, which scores every stored record again with the installed Splink "
                    f"and keeps people's decisions: {self.reload_command()}"
                )
            raise MatcherChanged(
                f"the stored pairs come from {got[0]} {got[1]} (model {got[2]}), the "
                f"definition's matcher is {matcher} {version} (model {digest}): adding records "
                "is refused until every record is scored the new way: "
                + (
                    self.reload_command()
                    if matcher == SPLINK
                    else "run load_batch again with the new matcher's pairs for every record "
                    f"({self.reload_command(pairs=True)})"
                )
            )

    def reload_command(self, *, pairs: bool = False) -> str:
        """The command that reloads this store from its own records (see ``reload``)."""
        toml = self.et.definition_path or "<entity.toml>"
        db = self.db.path if getattr(self.db, "path", None) else None
        if db is None:
            return "Engine.reload(), in Python (the database is in memory)"
        cmd = f"concilium reload {_shell(toml)} --db {_shell(db)}"
        return cmd + (" --pairs <pairs of every record>" if pairs else "")

    @_writes
    def reload(self, *, pairs: Any = None, now: datetime | None = None) -> dict[str, int]:
        """A full reload: ``load_batch`` of the records the store holds, so every pair is scored
        again by the definition's matcher (after a Splink upgrade, say). People's decisions are
        kept, as by every ``load_batch``. A matcher whose pairs are passed in needs ``pairs``
        for every record."""
        et = self.et
        stored = set(self._stored_layout())
        missing = [
            f for f in et.compared_fields() if f not in stored
        ]  # the records keep only the fields the old definition read
        if missing:
            raise DefinitionChanged(
                f"the stored records have no {', '.join(missing)}: the definition the store was "
                "built with did not read them, so a reload cannot rebuild it with this one; "
                "load the source records again (load_batch, or concilium run DEFINITION FILE "
                "--db DB), or into a fresh database"
            )
        qi = quote_ident
        cols = [
            f"record_id AS {qi(et.record_id)}",
            f"source AS {qi(et.source)}",
            f"CAST(observed_at AS VARCHAR) AS {qi(et.observed_at)}",
        ]
        if et.status:  # the engine keeps whether a record is confirmed, not its raw status
            first = quote_literal(et.confirmed_values[0])
            cols.append(f"CASE WHEN confirmed THEN {first} END AS {qi(et.status)}")
        if et.corrects:
            cols.append(f"corrects AS {qi(et.corrects)}")
        cols += [qi(c) for c in et.compared_fields()]
        src = self.t.records
        if et.versions and self.db.query(f"SELECT 1 AS x FROM {self.t.record_versions} LIMIT 1"):
            src = self.t.record_versions  # every version, so that none is lost
        self._table("tmp_reload", f"SELECT {', '.join(cols)} FROM {src}")
        return self.load_batch("tmp_reload", pairs=pairs, now=now)

    def _read_pairs(self, pairs: Any, new: str | None) -> list[tuple[str, str, float, str | None]]:
        """Check a pairs table (see concilium.matching) against the records, and return its pairs
        at or above ask_at (every pair, with ``keep_below_ask``) as (a, b, probability,
        explanation), ``a < b``."""
        from .matching import ModelError, bf_text, pair_columns

        if isinstance(pairs, (str, Path)):
            rel = self.db.source_relation(pairs, "tmp_pairs_in")
            if rel.startswith("tmp_"):
                self._work.add(rel)
            cols = [r["column_name"] for r in self.db.query(
                "SELECT column_name FROM information_schema.columns WHERE lower(table_name) = "
                f"lower({quote_literal(rel)}) ORDER BY ordinal_position"
            )]  # fmt: skip
        else:
            rows = [dict(r) for r in pairs]
            cols = list(dict.fromkeys(k for r in rows for k in r)) or [
                "record_id_l",
                "record_id_r",
                "match_probability",
            ]
            for c in cols:
                if not isinstance(c, str) or not c.isidentifier():
                    raise ValueError(f"pairs: {c!r} is not a column name")
            rel = "tmp_pairs_in"
            self._table(
                rel,
                "SELECT "
                + ", ".join(f"CAST(NULL AS VARCHAR) AS {quote_ident(c)}" for c in cols)
                + " WHERE FALSE",
            )
            self.db.insert_rows(rel, cols, [[_text(r.get(c)) for c in cols] for r in rows])
        try:
            bfs, expl = pair_columns(cols)
        except ModelError as e:
            raise ValueError(f"pairs: {e}") from None
        p = "TRY_CAST(match_probability AS DOUBLE)"
        bad = self.db.query(
            f"SELECT record_id_l, record_id_r, match_probability FROM {rel} WHERE record_id_l IS "
            f"NULL OR record_id_r IS NULL OR record_id_l = record_id_r OR {p} IS NULL OR "
            f"isnan({p}) OR {p} < 0 OR {p} > 1 LIMIT 1"
        )
        if bad:
            b = bad[0]
            raise ValueError(
                f"pairs: a row with {b['record_id_l']!r}, {b['record_id_r']!r}, probability "
                f"{b['match_probability']!r}: each row needs two different record ids and a "
                "probability in [0, 1]"
            )
        known = f"(SELECT record_id FROM {self.t.records}" + (
            f" UNION ALL SELECT record_id FROM {new})" if new else ")"
        )
        unknown = self.db.query(
            f"SELECT x FROM (SELECT record_id_l AS x FROM {rel} UNION SELECT record_id_r FROM "
            f"{rel}) u WHERE x NOT IN {known} ORDER BY x LIMIT 3"
        )
        if unknown:
            raise ValueError(
                f"pairs: record ids {[u['x'] for u in unknown]} are not loaded (nor among the "
                "new records)"
            )
        dup = self.db.query(
            f"SELECT LEAST(record_id_l, record_id_r) AS a, GREATEST(record_id_l, record_id_r) "
            f"AS b FROM {rel} GROUP BY a, b HAVING COUNT(*) > 1 LIMIT 1"
        )
        if dup:
            raise ValueError(f"pairs: the pair {dup[0]['a']!r}, {dup[0]['b']!r} is given twice")
        if new:
            old = self.db.query(
                f"SELECT record_id_l, record_id_r FROM {rel} WHERE record_id_l NOT IN (SELECT "
                f"record_id FROM {new}) AND record_id_r NOT IN (SELECT record_id FROM {new}) "
                "LIMIT 1"
            )
            if old:
                raise ValueError(
                    f"pairs: {old[0]['record_id_l']!r}, {old[0]['record_id_r']!r} names no new "
                    "record: a pair is given when the later of its records arrives"
                )
        extra = ", ".join([*([expl] if expl else []), *bfs])
        pr = self.et.probabilistic
        keep_at = 0.0 if pr.keep_below_ask else pr.ask_at
        found = self.db.query(
            f"SELECT LEAST(record_id_l, record_id_r) AS a, GREATEST(record_id_l, record_id_r) AS "
            f"b, {p} AS p{', ' + extra if extra else ''} FROM {rel} WHERE {p} >= "
            f"{sql._num(keep_at)} ORDER BY a, b"
        )
        out = []
        for r in found:
            e = r.get(expl) if expl else None
            if e is None and bfs:
                e = "; ".join(bf_text(c[3:], r[c]) for c in bfs)
            out.append((r["a"], r["b"], float(r["p"]), e))
        return out

    def _take_versions(self, now: datetime, *, batch: bool) -> None:
        """``[intake] versions``: keep the staged rows in tmp_new as versions of their records,
        and leave in tmp_new the versions that are now their record's latest (by observed_at).

        A row equal to a stored version (or to another row) is a replay, taken once. Two
        versions of one record with the same observed_at, or a record with several versions one
        of which has no observed_at, cannot be ordered: refused. A version older than the
        record's latest is kept as a version and changes nothing else (batch and incremental
        runs agree whatever the order of arrival)."""
        db, v = self.db, self.t.record_versions
        cols = sql.record_columns(self.et)
        qcols = ", ".join(quote_ident(c) for c in cols)
        same = " AND ".join(
            f"a.{quote_ident(c)} IS NOT DISTINCT FROM b.{quote_ident(c)}" for c in cols
        )
        bad = db.query(
            "SELECT COUNT(*) AS n FROM tmp_new WHERE record_id IS NULL OR source IS NULL"
        )
        if bad[0]["n"]:
            raise ValueError(f"{bad[0]['n']} record(s) have no record id or no source")
        self._table("tmp_vin", f"SELECT DISTINCT {qcols} FROM tmp_new")
        if not batch:  # replays of stored versions are taken once
            self._table(
                "tmp_vin",
                f"SELECT * FROM tmp_vin a WHERE NOT EXISTS (SELECT 1 FROM {v} b WHERE {same})",
            )
        others = (
            ""
            if batch
            else f" UNION ALL SELECT record_id, observed_at FROM {v} WHERE record_id IN (SELECT record_id FROM tmp_vin)"
        )
        every = f"(SELECT record_id, observed_at FROM tmp_vin{others}) x"
        dup = db.query(
            f"SELECT record_id FROM {every} GROUP BY record_id, observed_at HAVING COUNT(*) > 1 "
            "ORDER BY record_id LIMIT 1"
        )
        if dup:
            raise ValueError(
                f"record {dup[0]['record_id']!r}: two versions with the same observed_at differ; "
                "a version needs a later observed_at"
            )
        untimed = db.query(
            f"SELECT record_id FROM {every} GROUP BY record_id HAVING COUNT(*) > 1 AND "
            "COUNT(observed_at) < COUNT(*) ORDER BY record_id LIMIT 1"
        )
        if untimed:
            raise ValueError(
                f"record {untimed[0]['record_id']!r} has several versions and one has no "
                "observed_at (or one that does not parse): its versions cannot be ordered"
            )
        if batch:
            db.delete_where(v, "TRUE")
        stamp = f"CAST({quote_literal(now.isoformat(sep=' '))} AS TIMESTAMP)"
        db.insert_select(v, f"SELECT {qcols}, {stamp} FROM tmp_vin", columns=[*cols, "received_at"])
        self._table("tmp_versions_new", "SELECT * FROM tmp_vin")
        latest = (
            f"SELECT {qcols} FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY record_id ORDER BY "
            f"observed_at DESC NULLS LAST) AS rn FROM {v} WHERE record_id IN (SELECT record_id "
            "FROM tmp_vin)) x WHERE rn = 1"
        )
        self._table(
            "tmp_new",
            f"SELECT * FROM ({latest}) a WHERE EXISTS (SELECT 1 FROM tmp_vin b WHERE "
            "b.record_id = a.record_id AND b.observed_at IS NOT DISTINCT FROM a.observed_at)",
        )

    UNORDERED_SAME_TIME = "two versions with the same observed_at differ"
    UNORDERED_NO_TIME = "several versions, and one has no observed_at (or one that does not parse)"

    @_writes
    def check_versions(self, records: Iterable[Mapping[str, Any]]) -> list[tuple[str, str | None]]:
        """``[intake] versions``: what each record would be if they were added in this order,
        each after the ones before it that are not refused, changing nothing: ``("new", None)``
        (a record id not stored), ``("version", None)`` (later than the record's latest: it
        replaces it), ``("late", None)`` (earlier: kept, changing nothing else), ``("replay",
        None)`` (equal to a stored or earlier version: taken once) or ``("refused", reason)``
        (it cannot be ordered). Records are compared as the engine stages them (trimmed, times
        in UTC), so this says what ``add_records`` would do with each (``concilium ingest``
        uses it to refuse one line, not the batch)."""
        if not self.et.versions:
            raise ValueError("check_versions is for an entity type with [intake] versions = true")
        cols = self.et.input_columns()
        rows = [[_text(r.get(c)) for c in cols] + [i] for i, r in enumerate(records)]
        if not rows:
            return []
        self._table(
            "tmp_vc_in",
            f"SELECT *, CAST(NULL AS BIGINT) AS _ord FROM {self._empty_input()} t WHERE FALSE",
        )
        self.db.insert_rows("tmp_vc_in", [*cols, "_ord"], rows)
        raw = sql.record_columns(self.et)[: 6 + len(self.et.compared_fields())]
        staged = self.db.query(
            f"SELECT * FROM ({sql.staged_raw(self.et, 'tmp_vc_in', ('_ord',))}) x ORDER BY _ord"
        )
        ids = sorted({r["record_id"] for r in staged if r["record_id"] is not None})
        known: dict[str, list[tuple[Any, tuple]]] = {}
        if ids:
            lits = ", ".join(quote_literal(i) for i in ids)
            for r in self.db.query(
                f"SELECT {', '.join(quote_ident(c) for c in raw)} FROM {self.t.record_versions} "
                f"WHERE record_id IN ({lits})"
            ):
                known.setdefault(r["record_id"], []).append(
                    (r["observed_at"], tuple(r[c] for c in raw))
                )
        out: list[tuple[str, str | None]] = []
        for r in staged:
            rid, t, row = r["record_id"], r["observed_at"], tuple(r[c] for c in raw)
            if rid is None or r["source"] is None:
                out.append(("refused", "no record id or no source"))
                continue
            seen = known.setdefault(rid, [])
            if any(row == v for _, v in seen):
                out.append(("replay", None))
            elif not seen:
                seen.append((t, row))
                out.append(("new", None))
            elif t is None or any(w is None for w, _ in seen):
                out.append(("refused", self.UNORDERED_NO_TIME))
            elif any(w == t for w, _ in seen):
                out.append(("refused", self.UNORDERED_SAME_TIME))
            else:
                late = t < max(w for w, _ in seen)
                seen.append((t, row))
                out.append(("late" if late else "version", None))
        return out

    def record_versions(self, record_id: str | None = None) -> list[dict[str, Any]]:
        """``[intake] versions``: every version kept (of one record), oldest first, with when
        it was received; the latest by observed_at is the record."""
        if not self.et.versions:
            return []
        where = f"WHERE record_id = {quote_literal(record_id)}" if record_id is not None else ""
        return self.db.query(
            f"SELECT * FROM {self.t.record_versions} {where} ORDER BY record_id, observed_at "
            "NULLS FIRST"
        )

    def _check_new(self, table: str, *, check_existing: bool) -> None:
        bad = self.db.query(
            f"SELECT COUNT(*) AS n FROM {table} WHERE record_id IS NULL OR source IS NULL"
        )[0]["n"]
        if bad:
            raise ValueError(f"{bad} record(s) have no record id or no source")
        dup = self.db.query(
            f"SELECT record_id FROM {table} GROUP BY record_id HAVING COUNT(*) > 1 LIMIT 1"
        )
        if dup:
            raise ValueError(f"duplicate record id {dup[0]['record_id']!r}")
        if check_existing:
            clash = self.db.query(
                f"SELECT n.record_id FROM {table} n JOIN {self.t.records} r ON r.record_id = n.record_id LIMIT 1"
            )
            if clash:
                raise ValueError(
                    f"record {clash[0]['record_id']!r} exists; records are immutable, "
                    "send a correction record instead"
                )

    # ------------------------------------------------------------------ pipeline

    def _recompute(self, now: datetime, *, full: bool) -> None:
        """Recompute every entity whose records are in tmp_scope_ids."""
        et, db = self.et, self.db
        ids = "tmp_scope_ids"
        self.last_scope = sorted(r["record_id"] for r in db.query(f"SELECT record_id FROM {ids}"))
        self._table(
            "tmp_scope",
            f"SELECT * FROM {self.t.records} WHERE record_id IN (SELECT record_id FROM {ids})",
        )
        self._table(
            "tmp_old_entities",
            f"SELECT DISTINCT entity_id FROM {self.t.entities} WHERE record_id IN (SELECT record_id FROM {ids})",
        )

        # match and cluster
        bridge = None
        if et.keyless_bridges == "ask":
            bridge = "tmp_bridges"
            self._table(bridge, sql.bridges(et, "tmp_scope", self.t.records))
        amb = None
        if et.corrects:
            amb = "tmp_ambiguous"
            self._table(amb, sql.ambiguous_corrections(et, self.t.records))
        self._table("tmp_pairs", sql.match_pairs(et, "tmp_scope", bridge, amb))
        self._cluster(now, full=full)

        # survivorship, people's decisions, views, lineage, conflicts
        self._table("tmp_surv", sql.survivors(et, "tmp_scope", "tmp_entities"))
        self._table(
            "tmp_latest", sql.latest_decisions(self.t.decisions, self.t.aliases, "tmp_entities")
        )
        if self.db.query("SELECT 1 AS x FROM tmp_latest LIMIT 1"):
            # a decision whose claims changed under it is asked again, not overturned by a rule
            self._table("tmp_all_claims", sql.all_claims(et, "tmp_scope", "tmp_entities"))
            self.db.insert_select(
                "tmp_surv",
                sql.reopened_claims(
                    "tmp_surv", "tmp_all_claims", "tmp_latest", self.t.decision_claims
                ),
            )
        self._table("tmp_groups", sql.groups("tmp_surv"))
        now_sql = f"CAST({quote_literal(now.isoformat(sep=' '))} AS TIMESTAMP)"
        self._table(
            "tmp_applied",
            sql.applied_decisions("tmp_groups", "tmp_surv", "tmp_latest", self.t.decision_claims),
        )
        self._table(
            "tmp_values",
            sql.view_values(et, "tmp_surv", "tmp_groups", "tmp_applied", self.t.values, now_sql),
        )
        self._table("tmp_lineage", sql.lineage(et, "tmp_surv", "tmp_values"))
        self._table("tmp_conflicts", sql.conflicts("tmp_values"))
        self._table("tmp_claims", sql.conflict_claims("tmp_surv", "tmp_groups"))

        # replace the affected entities
        old = "entity_id IN (SELECT entity_id FROM tmp_old_entities)"
        if full:
            for t in (
                self.t.entities,
                self.t.pairs,
                self.t.values,
                self.t.lineage,
                self.t.conflicts,
                self.t.claims,
                self.t.candidates,
            ):
                db.delete_where(t, "TRUE")
        else:
            db.delete_where(self.t.entities, f"record_id IN (SELECT record_id FROM {ids})")
            db.delete_where(self.t.pairs, f"a IN (SELECT record_id FROM {ids})")
            db.delete_where(
                self.t.claims,
                f"conflict_id IN (SELECT conflict_id FROM {self.t.conflicts} WHERE {old})",
            )
            for t in (self.t.values, self.t.lineage, self.t.conflicts):
                db.delete_where(t, old)
            db.delete_where(
                self.t.candidates,
                f"a IN (SELECT record_id FROM {ids}) OR b IN (SELECT record_id FROM {ids})",
            )
        db.insert_select(self.t.entities, "SELECT record_id, entity_id FROM tmp_entities")
        db.insert_select(  # a link held by a person's "different" merged nothing
            self.t.pairs,
            "SELECT p.a, p.b, p.rule, p.probability, p.model_sha256, p.merge_at, e.matcher, "
            f"e.matcher_version FROM tmp_pairs p LEFT JOIN {self.t.evidence} e ON "
            "p.probability IS NOT NULL AND e.a = p.a AND e.b = p.b WHERE NOT "
            "EXISTS (SELECT 1 FROM tmp_refused x WHERE x.a = p.a AND x.b = p.b)",
        )
        db.insert_select(self.t.values, f"SELECT {', '.join(VALUE_COLUMNS)} FROM tmp_values",
                         columns=VALUE_COLUMNS)  # fmt: skip
        db.insert_select(self.t.lineage, "SELECT * FROM tmp_lineage")
        db.insert_select(self.t.conflicts, "SELECT * FROM tmp_conflicts")
        db.insert_select(self.t.claims, "SELECT * FROM tmp_claims")
        db.insert_select(
            self.t.candidates,
            sql.candidates(et, self.t.records, self.t.entities, ids, bridge, "tmp_held", amb),
        )
        self._golden(now, full=full)

    def _golden(self, now: datetime, *, full: bool) -> None:
        """Move each view's golden satellite on: the rows Concilium holds of an entity in scope
        (its business history as known until now) end now if the entity is gone (merged away,
        or not reloaded) or the row is no longer in its business history, and the rows of its
        business history that it did not hold start now (``sql.golden_layout``). A row of the
        past that did not change is kept as it is, so a late record changes the business
        history without touching what was held before.

        The satellites' time never goes backwards: a ``now`` that is not later than their
        latest change (a caller's ``now`` in the past, a clock stepped back, or two operations
        at one instant) is taken as 1 microsecond after it, so that no row ends before it
        starts and none is empty."""
        db = self.db
        latest = max(
            (
                r["t"]
                for t in self.golden_tables.values()
                for r in db.query(f"SELECT GREATEST(MAX(valid_from), MAX(valid_to)) AS t FROM {t}")
                if r["t"] is not None
            ),
            default=None,
        )
        if latest is not None and now <= latest:
            now = latest + timedelta(microseconds=1)
        cols = [c for c, _ in sql.golden_layout(self.et)]
        data = [c for c in cols if c not in sql.GOLDEN_TIMES]
        same = " AND ".join(
            f"c.{quote_ident(x)} IS NOT DISTINCT FROM n.{quote_ident(x)}" for x in data
        )
        stamp = f"CAST({quote_literal(now.isoformat(sep=' '))} AS TIMESTAMP)"
        scope = (
            "TRUE"
            if full
            else "entity_id IN (SELECT entity_id FROM tmp_old_entities UNION SELECT entity_id "
            "FROM tmp_entities)"
        )
        history = self._business_history()
        for view, table in self.golden_tables.items():
            self._table("tmp_gold_new", history[view])
            self._table("tmp_gold_cur", f"SELECT * FROM {table} WHERE valid_to IS NULL AND {scope}")
            self._table(
                "tmp_gold_end",
                f"SELECT *, NOT EXISTS (SELECT 1 FROM tmp_gold_new n WHERE {same}) AS _ends FROM "
                "tmp_gold_cur c WHERE entity_id IN (SELECT entity_id FROM tmp_gold_cur c WHERE "
                f"NOT EXISTS (SELECT 1 FROM tmp_gold_new n WHERE {same}))",
            )
            # the rows held of an entity with a row that ends: written again, the ones that end
            # with valid_to now, the others as they were
            db.delete_where(
                table,
                "valid_to IS NULL AND entity_id IN (SELECT entity_id FROM tmp_gold_end)",
            )
            ended = ", ".join(
                f"CASE WHEN _ends THEN {stamp} END" if c == "valid_to" else quote_ident(c)
                for c in cols
            )
            db.insert_select(table, f"SELECT {ended} FROM tmp_gold_end", columns=cols)
            self._open_golden(
                view,
                f"SELECT * FROM tmp_gold_new n WHERE NOT EXISTS (SELECT 1 FROM tmp_gold_cur c "
                f"WHERE {same})",
                now,
            )

    def _business_history(self) -> dict[str, str]:
        """The business history of every entity in tmp_entities, per view (a SELECT each, over
        working tables): survivorship, the decisions in force and the lineage at each business
        instant of the entity (``sql.business_points``), as ``_recompute`` runs them now."""
        et, db = self.et, self.db
        cols = sql.record_columns(et)
        qcols = ", ".join(quote_ident(c) for c in cols)
        versions = "tmp_scope"
        if et.versions:  # every version of the records in scope (a record kept before: itself)
            v = self.t.record_versions
            self._table(
                "tmp_b_versions",
                f"SELECT {qcols} FROM {v} WHERE record_id IN (SELECT record_id FROM tmp_scope) "
                f"UNION ALL SELECT {qcols} FROM tmp_scope s WHERE NOT EXISTS (SELECT 1 FROM {v} "
                "x WHERE x.record_id = s.record_id)",
            )
            versions = "tmp_b_versions"
        self._table("tmp_b_points", sql.business_points(versions, "tmp_entities"))
        self._table(
            "tmp_b_keyed", sql.business_scope(versions, "tmp_entities", "tmp_b_points", cols)
        )
        self._table("tmp_b_scope", "SELECT * EXCLUDE (_entity) FROM tmp_b_keyed")
        self._table("tmp_b_entities", "SELECT record_id, _entity AS entity_id FROM tmp_b_keyed")
        self._table("tmp_b_surv", sql.survivors(et, "tmp_b_scope", "tmp_b_entities"))
        self._table("tmp_b_latest", sql.business_decisions("tmp_latest", "tmp_b_points"))
        self._table(
            "tmp_b_dclaims",
            sql.business_decision_claims(self.t.decision_claims, "tmp_latest", "tmp_b_points"),
        )
        if db.query("SELECT 1 AS x FROM tmp_b_latest LIMIT 1"):
            self._table("tmp_b_claims", sql.all_claims(et, "tmp_b_scope", "tmp_b_entities"))
            db.insert_select(
                "tmp_b_surv",
                sql.reopened_claims("tmp_b_surv", "tmp_b_claims", "tmp_b_latest", "tmp_b_dclaims"),
            )
        self._table("tmp_b_groups", sql.groups("tmp_b_surv"))
        self._table(
            "tmp_b_applied",
            sql.applied_decisions("tmp_b_groups", "tmp_b_surv", "tmp_b_latest", "tmp_b_dclaims"),
        )
        none = f"(SELECT * FROM {self.t.values} WHERE FALSE)"  # changed_at is not golden
        self._table(
            "tmp_b_values",
            sql.view_values(et, "tmp_b_surv", "tmp_b_groups", "tmp_b_applied", none, "NULL"),
        )
        self._table(
            "tmp_b_lineage", sql.business_lineage(sql.lineage(et, "tmp_b_surv", "tmp_b_values"))
        )
        return {
            view: sql.business_history(
                et,
                sql.golden_rows(et, view, "tmp_b_values", "tmp_b_lineage", "tmp_b_entities"),
                "tmp_b_points",
            )
            for view in self.golden_tables
        }

    def _cluster(self, now: datetime, *, full: bool) -> None:
        """Cluster the scope (union-find over the edges) and give each cluster its stable id
        (see concilium.cluster); writes tmp_entities and updates the id registry and aliases."""
        db = self.db
        nodes = [r["record_id"] for r in db.query("SELECT record_id FROM tmp_scope")]
        order = {r.name: i for i, r in enumerate(self.et.match_rules, start=1)}
        keyed = []
        for p in db.query("SELECT a, b, rule, probability FROM tmp_pairs"):
            prio = order.get(p["rule"], len(order) + 1)  # the model after every rule
            keyed.append(((prio, -(p["probability"] or 0.0), p["a"], p["b"]), p["rule"]))
        cannot = []
        for d in db.query(sql.person_links("tmp_scope", self.t.decisions)):
            if d["value"] == "same":
                keyed.append(((0, 0.0, d["a"], d["b"]), "person"))
            else:
                cannot.append((d["a"], d["b"]))
        keyed.sort(key=lambda k: k[0])
        edges = [(k[2], k[3], rule) for k, rule in keyed]
        clusters, held, refused = cluster.constrained_components(nodes, edges, cannot)
        sep = "\x1f"
        self._table(
            "tmp_held",
            "SELECT CAST(NULL AS VARCHAR) AS a, CAST(NULL AS VARCHAR) AS b, "
            "CAST(NULL AS VARCHAR) AS explanation WHERE FALSE",
        )
        db.insert_rows(
            "tmp_held",
            ["a", "b", "explanation"],
            [[a, b, sep.join((rule, c1, c2))] for a, b, rule, c1, c2 in held],
        )
        self._table(
            "tmp_refused",
            "SELECT CAST(NULL AS VARCHAR) AS a, CAST(NULL AS VARCHAR) AS b WHERE FALSE",
        )
        db.insert_rows("tmp_refused", ["a", "b"], [list(x) for x in refused])
        where = "TRUE" if full else "record_id IN (SELECT record_id FROM tmp_scope_ids)"
        old_of = {
            r["record_id"]: r["entity_id"]
            for r in db.query(f"SELECT record_id, entity_id FROM {self.t.entities} WHERE {where}")
        }
        olds = sorted(set(old_of.values()))
        seq_of = {}
        if olds:
            lits = ", ".join(quote_literal(o) for o in olds)
            seq_of = {
                r["entity_id"]: int(r["seq"])
                for r in db.query(
                    f"SELECT entity_id, seq FROM {self.t.entity_ids} WHERE entity_id IN ({lits})"
                )
            }
        plan = cluster.assign_ids(clusters, old_of, seq_of)
        ids = plan["ids"]
        fresh = [i for i, x in enumerate(ids) if x is None]
        if fresh:
            self._issue_ids(clusters, fresh, ids, plan["parents"], now)
        rows = [[r, ids[i]] for i, c in enumerate(clusters) for r in c]
        self._table(
            "tmp_entities",
            "SELECT CAST(NULL AS VARCHAR) AS record_id, CAST(NULL AS VARCHAR) AS entity_id "
            "WHERE FALSE",
        )
        db.insert_rows("tmp_entities", ["record_id", "entity_id"], rows)
        aliases = plan["aliases"]
        if aliases:
            # the absorbed ids, and every alias that pointed at one, now point at the kept id
            lits = ", ".join(quote_literal(a) for a in sorted(aliases))
            moved = db.query(
                f"SELECT alias_id, entity_id FROM {self.t.aliases} WHERE entity_id IN ({lits}) "
                f"OR alias_id IN ({lits})"
            )
            db.delete_where(self.t.aliases, f"entity_id IN ({lits}) OR alias_id IN ({lits})")
            new = {
                m["alias_id"]: aliases[m["entity_id"]] for m in moved if m["entity_id"] in aliases
            }
            new.update(aliases)
            db.insert_rows(
                self.t.aliases,
                ["alias_id", "entity_id", "since"],
                [[a, k, now] for a, k in sorted(new.items())],
            )

    def _issue_ids(self, clusters, fresh, ids, parents, now) -> None:
        """New ids for the clusters in ``fresh`` (rule 1 of concilium.cluster), never reused."""
        db = self.db
        want = {i: cluster.new_id(clusters[i][0]) for i in fresh}
        self._table("tmp_new_ids", "SELECT CAST(NULL AS VARCHAR) AS x WHERE FALSE")
        db.insert_rows("tmp_new_ids", ["x"], [[x] for x in want.values()])
        taken = {
            r["entity_id"]
            for r in db.query(
                f"SELECT entity_id FROM {self.t.entity_ids} WHERE entity_id IN (SELECT x FROM tmp_new_ids)"
            )
        }
        seq = int(db.query(f"SELECT COALESCE(MAX(seq), 0) AS n FROM {self.t.entity_ids}")[0]["n"])
        out = []
        for i in fresh:  # clusters are ordered by their smallest record id: a stable order
            x, attempt = want[i], 0
            while x in taken:
                attempt += 1
                x = cluster.new_id(clusters[i][0], attempt)
                if db.query(
                    f"SELECT 1 AS y FROM {self.t.entity_ids} WHERE entity_id = {quote_literal(x)}"
                ):
                    taken.add(x)
            taken.add(x)
            ids[i] = x
            seq += 1
            origin = "split" if parents[i] else "new"
            out.append([x, seq, clusters[i][0], origin, parents[i], now])
        db.insert_rows(
            self.t.entity_ids,
            ["entity_id", "seq", "first_record", "origin", "parent", "created_at"],
            out,
        )

    def _refresh_records(self, record_ids: Iterable[str], now: datetime | None = None) -> None:
        """Recompute the entities that hold these records (after a decision)."""
        lits = ", ".join(quote_literal(r) for r in record_ids)
        self._table(
            "tmp_scope_ids",
            f"SELECT record_id FROM {self.t.entities} WHERE entity_id IN "
            f"(SELECT entity_id FROM {self.t.entities} WHERE record_id IN ({lits}))",
        )
        self._close_scope()
        self._recompute(now or _now(), full=False)

    def _close_scope(self) -> None:
        """Add to the scope every entity a held link or a person's "different" ties to it, so
        an incremental recompute sees the whole set of records a batch run would cluster
        together, and both give the same result under cannot-link constraints."""
        links = (
            f"SELECT a, b FROM {self.t.candidates} WHERE rule = {quote_literal(CANNOT_LINK)} UNION ALL "
            f"SELECT rec_a, rec_b FROM {self.t.decisions} d WHERE kind = 'person' AND item_type = "
            f"'candidate' AND value = 'different' AND {sql.in_force('d', self.t.decisions)}"
        )
        while True:  # each round adds at least one entity, so it ends
            more = self.db.query(
                f"SELECT DISTINCT e2.record_id FROM ({links}) l JOIN {self.t.entities} e1 ON e1.record_id IN "
                f"(l.a, l.b) JOIN {self.t.entities} o ON o.record_id IN (l.a, l.b) AND o.record_id <> "
                f"e1.record_id JOIN {self.t.entities} e2 ON e2.entity_id = o.entity_id WHERE e1.record_id IN "
                "(SELECT record_id FROM tmp_scope_ids) AND e2.record_id NOT IN "
                "(SELECT record_id FROM tmp_scope_ids)"
            )
            if not more:
                return
            self.db.insert_rows("tmp_scope_ids", ["record_id"], [[r["record_id"]] for r in more])

    # ------------------------------------------------------------------ reading

    def stats(self) -> dict[str, int]:
        def n(sql_text: str) -> int:
            return int(self.db.query(sql_text)[0]["n"])

        out = {
            "records": n(f"SELECT COUNT(*) AS n FROM {self.t.records}"),
            "entities": n(f"SELECT COUNT(DISTINCT entity_id) AS n FROM {self.t.entities}"),
            "open_conflicts": n(f"SELECT COUNT(*) AS n FROM ({self._open_conflicts_sql()})"),
            "open_candidates": n(f"SELECT COUNT(*) AS n FROM ({self._open_candidates_sql()})"),
            "oversized_blocks": n(f"SELECT COUNT(*) AS n FROM {self.t.oversized_blocks}"),
            "unparsed_observed_at": n(f"SELECT COUNT(*) AS n FROM {self.t.intake_issues}"),
        }
        if self.et.references:
            out["unresolved_references"] = n(
                f"SELECT COUNT(*) AS n FROM ({self._references_sql()}) x WHERE status <> 'resolved'"
            )
        if self.et.typed_attributes:  # view values whose text does not cast to the datatype
            out["uncast_values"] = sum(sum(f["values"].values()) for f in self.cast_failures())
        return out

    def _references_sql(self) -> str:
        section = definition_sections(self.et, self._norm_keys).get("references") or {}
        return sql.references(self.et.name, _reference_states(self.db, section))

    def references(self) -> list[dict[str, Any]]:
        """Each reference of this type's records, resolved to the referenced type's stable
        entity id as of now (``<type>__references``): record_id, field, referenced_type,
        entity_id, resolved_by (``record_id``, ``key``, ``entity_id`` or ``alias``) and status
        (``resolved``, or why not: ``not_found``, ``ambiguous`` (a key in several entities),
        ``type_missing``, ``incomparable``). A record with no value in a field has no
        reference there."""
        if not self.et.references:
            return []
        return self.db.query(
            f"SELECT * FROM ({self._references_sql()}) x ORDER BY record_id, field"
        )

    def unresolved_references(self) -> list[dict[str, Any]]:
        """The references that do not resolve, by record id and field (never by value), with
        the reason."""
        return [
            {k: r[k] for k in ("record_id", "field", "referenced_type", "status")}
            for r in self.references()
            if r["status"] != "resolved"
        ]

    def oversized_blocks(self) -> list[dict[str, Any]]:
        """Blocks with more than ``max_block_size`` records, which no rule compares pairwise:
        the columns, the shared value, the number of records and the rules that skip it (a rule
        on the business key alone is named too: it links each record to the block's first). A
        person decides whether the rule is too loose or the value is noise (a switchboard
        phone, a placeholder name)."""
        return self.db.query(
            f"SELECT block_id, block, size, rules, first_seen FROM {self.t.oversized_blocks} "
            "ORDER BY size DESC, block_id, block"
        )

    def cast_failures(self) -> list[dict[str, Any]]:
        """For each attribute with a datatype: how many records give a text that does not cast
        to it (``records``), and how many view values do not, per view (``values``). Counts
        only: the values are in the records, for the caller to read under its own rules
        (``uncast_records`` gives the record ids)."""
        out = []
        for a in self.et.typed_attributes:
            col = sql.TYPED_COLUMNS[datatype_kind(a.datatype)][0]
            per_view = {
                r["view"]: int(r["n"])
                for r in self.db.query(
                    f"SELECT view, COUNT(*) AS n FROM {self.t.values} WHERE attribute = "
                    f"{quote_literal(a.name)} AND value IS NOT NULL AND {col} IS NULL GROUP BY view"
                )
            }
            out.append(
                {
                    "attribute": a.name,
                    "datatype": a.datatype,
                    "records": len(self.uncast_records(a.name)),
                    "values": {v.name: per_view.get(v.name, 0) for v in self.et.views},
                }
            )
        return out

    def uncast_records(self, attribute: str) -> list[str]:
        """The records whose text for ``attribute`` does not cast to its datatype."""
        dt = self.et.datatype_of(attribute)
        if dt == "text":
            return []
        c = f"r.{quote_ident(attribute)}"
        return [
            r["record_id"]
            for r in self.db.query(
                f"SELECT r.record_id FROM {self.t.records} r WHERE {c} IS NOT NULL AND "
                f"{sql.typed(c, dt)} IS NULL ORDER BY r.record_id"
            )
        ]

    def match_evidence(self, a: str, b: str) -> dict[str, Any] | None:
        """What the matcher said about two records, if it said anything: the probability, its
        explanation, the matcher, its version and model hash, and what the engine did with it
        (``merge`` at or above merge_at, ``ask`` at or above ask_at, ``nothing`` below; pairs
        below ask_at are stored only with ``keep_below_ask = true``)."""
        pr = self.et.probabilistic
        if pr is None:
            return None
        lo, hi = sorted((str(a), str(b)))
        rows = self.db.query(
            f"SELECT a, b, probability, explanation, matcher, matcher_version, model_sha256 FROM "
            f"{self.t.evidence} WHERE a = {quote_literal(lo)} AND b = {quote_literal(hi)}"
        )
        if not rows:
            return None
        r = rows[0]
        p = r["probability"]
        r["outcome"] = "merge" if p >= pr.merge_at else "ask" if p >= pr.ask_at else "nothing"
        r["merge_at"], r["ask_at"] = pr.merge_at, pr.ask_at
        return r

    def entity_of(self, record_id: str) -> str | None:
        rows = self.db.query(
            f"SELECT entity_id FROM {self.t.entities} WHERE record_id = {quote_literal(record_id)}"
        )
        return rows[0]["entity_id"] if rows else None

    def current_id(self, entity_id: str) -> str | None:
        """The id an entity has now: itself while it holds records, the id that absorbed it
        after a merge (an alias), or None for an id that is retired or was never issued."""
        lit = quote_literal(entity_id)
        if self.db.query(f"SELECT 1 AS x FROM {self.t.entities} WHERE entity_id = {lit} LIMIT 1"):
            return entity_id
        rows = self.db.query(
            f"SELECT a.entity_id FROM {self.t.aliases} a WHERE a.alias_id = {lit} AND EXISTS "
            f"(SELECT 1 FROM {self.t.entities} e WHERE e.entity_id = a.entity_id)"
        )
        return rows[0]["entity_id"] if rows else None

    def entity_history(self, entity_id: str) -> dict[str, Any] | None:
        """An id's registry entry (sequence, first record, origin, the id it split from), the
        id it resolves to now, and the ids it absorbed."""
        lit = quote_literal(entity_id)
        rows = self.db.query(
            f"SELECT entity_id, seq, first_record, origin, parent, created_at FROM {self.t.entity_ids} "
            f"WHERE entity_id = {lit}"
        )
        if not rows:
            return None
        absorbed = self.db.query(
            f"SELECT alias_id FROM {self.t.aliases} WHERE entity_id = {lit} ORDER BY alias_id"
        )
        return {
            **rows[0],
            "current_id": self.current_id(entity_id),
            "aliases": [r["alias_id"] for r in absorbed],
        }

    def records_of(self, entity_id: str) -> list[str]:
        cur = self.current_id(entity_id) or entity_id
        rows = self.db.query(
            f"SELECT record_id FROM {self.t.entities} WHERE entity_id = {quote_literal(cur)} ORDER BY record_id"
        )
        return [r["record_id"] for r in rows]

    def view(self, name: str, entity_id: str | None = None) -> list[dict[str, Any]]:
        """Rows of one view: entity, attribute, value, the rule or decision behind it, status.
        An old id (an alias after a merge) finds the entity that absorbed it."""
        where = f"view = {quote_literal(name)}"
        if entity_id:
            where += f" AND entity_id = {quote_literal(self.current_id(entity_id) or entity_id)}"
        return self.db.query(
            "SELECT entity_id, attribute, value, rule, decision_id, status, conflict_id, "
            f"changed_at FROM {self.t.values} WHERE {where} ORDER BY entity_id, attribute"
        )

    def export(
        self,
        out: str | Path,
        *,
        types: Sequence[str] | None = None,
        format: str | None = None,
    ) -> dict[str, int]:
        """Write the store's outputs (every type's golden satellites, references and id
        registry) to a separate DuckDB file or Parquet directory for a warehouse to read
        (see ``concilium.export``), through this engine's connection: the way to export while
        this process keeps the store open, which no other process can open then."""
        from .export import export

        return export(self.db, out, types=types, format=format)

    def golden(
        self,
        view: str,
        entity_id: str | None = None,
        *,
        as_of: datetime | None = None,
        business_at: datetime | None = None,
        history: bool = False,
    ) -> list[dict[str, Any]]:
        """Rows of the view's golden satellite (``<type>__golden_<view>``), which keeps two
        times (``sql.golden_layout``): by default each entity's current row.

        ``business_at``: the row true at that business instant (at the sources), as Concilium
        holds it now; ``as_of``: as Concilium held it at that processing instant (the engine's
        time), the current row then, or with ``business_at`` the row it held true at that
        business instant; ``history``: every row, of both times. With ``entity_id``, that
        entity only: for the current row an old id (an alias) finds the entity that absorbed
        it; for history, its own rows."""
        if view not in self.golden_tables:
            raise ValueError(
                f"{self.et.name} has no view {view!r}; its views are {', '.join(self.golden_tables)}"
            )
        table = self.golden_tables[view]

        def at(t: datetime) -> str:
            return f"CAST({quote_literal(t.isoformat(sep=' '))} AS TIMESTAMP)"

        where = []
        if not history:
            if as_of is not None:
                t = at(as_of)
                where.append(f"valid_from <= {t} AND (valid_to IS NULL OR valid_to > {t})")
            else:
                where.append("valid_to IS NULL")
            if business_at is not None:
                b = at(business_at)
                where.append(f"business_from <= {b} AND (business_to IS NULL OR business_to > {b})")
            else:
                where.append("business_to IS NULL")
        if entity_id is not None:
            if as_of is None and business_at is None and not history:
                entity_id = self.current_id(entity_id) or entity_id
            where.append(f"entity_id = {quote_literal(entity_id)}")
        return self.db.query(
            f"SELECT * FROM {table} WHERE {' AND '.join(where) or 'TRUE'} "
            "ORDER BY entity_id, valid_from, business_from NULLS FIRST"
        )

    def lineage(self, view: str, entity_id: str, attribute: str) -> list[str]:
        entity_id = self.current_id(entity_id) or entity_id
        rows = self.db.query(
            f"SELECT record_id FROM {self.t.lineage} WHERE view = {quote_literal(view)} AND entity_id = "
            f"{quote_literal(entity_id)} AND attribute = {quote_literal(attribute)} "
            "ORDER BY record_id"
        )
        return [r["record_id"] for r in rows]

    def _open_conflicts_sql(self) -> str:
        return (
            f"SELECT c.conflict_id, c.view, c.entity_id, c.attribute FROM {self.t.conflicts} c "
            "WHERE c.decision_id IS NULL"
        )

    def open_conflicts(self) -> list[dict[str, Any]]:
        """Conflicts no person's decision holds for (see sql.applied_decisions)."""
        return self.db.query(f"{self._open_conflicts_sql()} ORDER BY entity_id, attribute, view")

    def earlier_decisions(self, conflict_id: str) -> list[dict[str, Any]]:
        """A person's earlier decisions on the same view, entity and attribute that no longer
        hold (a new record brought another value, or a record's value changed): the context
        for the reopened question. ``new_claims``: the claims the person did not see (a new
        record, or a record whose value is not the one they saw)."""
        lit = quote_literal(conflict_id)
        return self.db.query(
            "SELECT d.decision_id, d.value, d.decided_by, d.decided_at, d.question, "
            f"(SELECT MIN(s.decision_id) FROM {self.t.decisions} s WHERE s.supersedes = "
            "d.decision_id) AS superseded_by, "
            "(SELECT LIST(dc.record_id ORDER BY dc.record_id) FROM "
            f"{self.t.decision_claims} dc WHERE dc.decision_id = d.decision_id) AS claims_seen, "
            f"(SELECT LIST(cc.record_id ORDER BY cc.record_id) FROM {self.t.claims} cc WHERE "
            f"cc.conflict_id = c.conflict_id AND NOT EXISTS (SELECT 1 FROM "
            f"{self.t.decision_claims} x WHERE x.decision_id = d.decision_id AND x.record_id = "
            "cc.record_id AND x.nvalue = cc.nvalue)) AS new_claims "
            f"FROM {self.t.conflicts} c JOIN {self.t.decisions} d ON d.kind = 'person' AND d.item_type = 'conflict' "
            f"AND d.view = c.view AND d.attribute = c.attribute AND COALESCE((SELECT "
            f"a.entity_id FROM {self.t.aliases} a WHERE a.alias_id = d.entity_id), d.entity_id) = "
            f"c.entity_id WHERE c.conflict_id = {lit} AND d.decision_id IS DISTINCT FROM "
            "c.decision_id ORDER BY d.decided_at, d.decision_id"
        )

    def _open_candidates_sql(self) -> str:
        return (
            f"SELECT c.candidate_id, c.a, c.b, c.rule, c.probability, c.explanation FROM {self.t.candidates} c "
            f"WHERE c.candidate_id NOT IN (SELECT item_id FROM {self.t.decisions} WHERE kind = 'person') AND "
            f"(c.rule = {quote_literal(CANNOT_LINK)} OR NOT EXISTS (SELECT 1 FROM {self.t.decisions} d WHERE "
            "d.kind = 'person' AND d.item_type = 'candidate' AND LEAST(d.rec_a, d.rec_b) = c.a "
            "AND GREATEST(d.rec_a, d.rec_b) = c.b))"
        )

    def open_candidates(self) -> list[dict[str, Any]]:
        """Possible duplicates no person has answered: neither the item itself nor, unless it
        is a held link (``cannot-link``), any other question about the same two records."""
        return self.db.query(f"{self._open_candidates_sql()} ORDER BY a, b")

    def claims(self, conflict_id: str) -> list[dict[str, Any]]:
        return self.db.query(
            f"SELECT record_id, source, value FROM {self.t.claims} WHERE conflict_id = "
            f"{quote_literal(conflict_id)} ORDER BY source, record_id"
        )

    def steward_queue(
        self, limit: int | None = None, offset: int = 0, *, pairs_per_item: int = 50
    ) -> list[dict[str, Any]]:
        """Everything that needs a person: open conflicts, then possible duplicates, one page.

        Possible duplicates come grouped: the entities that open candidates link, directly or
        through each other, make one item. A group of one pair is a ``candidate`` item; a
        bigger one (a block of look-alikes, a record bridging several keys) is one
        ``candidate_group`` item listing its first ``pairs_per_item`` pairs, each answered by
        its own ``item_id``, and ``pair_count``. Items are ordered (conflicts by entity, groups
        by their first record) and ``limit`` / ``offset`` page through them; ``queue_size``
        gives the number of items. Each item carries what an agent needs to explain it.
        """
        if offset < 0 or (limit is not None and limit < 0) or pairs_per_item < 1:
            raise ValueError("limit and offset must be >= 0, pairs_per_item >= 1")
        end = None if limit is None else offset + limit
        items: list[dict[str, Any]] = []
        conflicts = self.db.query(
            f"{self._open_conflicts_sql()} ORDER BY entity_id, attribute, view"
            + (f" LIMIT {int(end)}" if end is not None else "")
        )
        for c in conflicts[offset:end]:
            items.append(
                {
                    "kind": "conflict",
                    "item_id": c["conflict_id"],
                    **c,
                    "claims": self.claims(c["conflict_id"]),
                    "earlier_decisions": self.earlier_decisions(c["conflict_id"]),
                }
            )
        if end is not None and len(items) >= end - offset:
            return items
        n_conf = len(conflicts) if end is None else self.stats_open_conflicts()
        groups = self._candidate_groups()
        first = max(0, offset - n_conf)
        last = None if end is None else max(0, end - n_conf)
        for g in groups[first:last]:
            cands = self.db.query(
                f"SELECT * FROM ({self._open_candidates_sql()}) WHERE candidate_id IN "
                f"({', '.join(quote_literal(x) for x in g['ids'][:pairs_per_item])}) ORDER BY a, b"
            )
            pairs = [
                {"kind": "candidate", "item_id": c["candidate_id"], **c, **self._explain(c)}
                for c in cands
            ]
            if len(g["ids"]) == 1:
                items.append(pairs[0])
                continue
            rules = sorted({p["rule"] for p in pairs})
            items.append(
                {
                    "kind": "candidate_group",
                    "item_id": g["ids"][0],
                    "entities": g["entities"],
                    "records": g["records"],
                    "pair_count": len(g["ids"]),
                    "rules": rules,
                    "question": self._group_question(g, pairs, rules),
                    "pairs": pairs,
                }
            )
        return items

    def _group_question(self, g, pairs, rules) -> str:
        name = self.et.name
        if rules == [CANNOT_LINK]:  # a record linked to both sides of a "different"
            sides: dict[str, set[str]] = {}
            for p in pairs:
                _, c1, c2 = (p["explanation"] or "").split("\x1f")
                for x, y in ((p["a"], p["b"]), (p["b"], p["a"])):
                    sides.setdefault(x, set()).add(y)
            contested = sorted(r for r, others in sides.items() if len(others) >= 2)
            if contested:
                who = ", ".join(contested)
                return (
                    f"{who} {'is' if len(contested) == 1 else 'are'} linked to records that "
                    f"a person decided are different {name}s, so "
                    f"{'it joins' if len(contested) == 1 else 'they join'} neither for now. "
                    f"Which one {'is it' if len(contested) == 1 else 'are they'} the same "
                    f"{name} as, or none? Answer its pairs together (resolve_many): 'same' "
                    "for the side it belongs to and 'different' for the others, or 'different' "
                    "for all to keep it on its own."
                )
        return (
            f"{len(g['records'])} records in {len(g['entities'])} {name}(s) may be the same: "
            f"{len(g['ids'])} possible duplicate pair(s) link them (rules: {', '.join(rules)}). "
            "Answer the pairs one by one; each answer settles that pair only."
        )

    def stats_open_conflicts(self) -> int:
        return int(
            self.db.query(f"SELECT COUNT(*) AS n FROM ({self._open_conflicts_sql()})")[0]["n"]
        )

    def queue_size(self) -> int:
        """The number of items ``steward_queue`` gives with no limit."""
        return self.stats_open_conflicts() + len(self._candidate_groups())

    def _candidate_groups(self) -> list[dict[str, Any]]:
        """Open candidates grouped by the entities they link (connected components), ordered
        by their first record; within a group, the pairs ordered by record ids."""
        rows = self.db.query(
            f"SELECT c.candidate_id, c.a, c.b, ea.entity_id AS ea, eb.entity_id AS eb FROM "
            f"({self._open_candidates_sql()}) c JOIN {self.t.entities} ea ON ea.record_id = c.a "
            f"JOIN {self.t.entities} eb ON eb.record_id = c.b ORDER BY c.a, c.b"
        )
        uf = cluster.UnionFind({x for r in rows for x in (r["ea"], r["eb"])})
        for r in rows:
            uf.union(r["ea"], r["eb"])
        groups: dict[str, dict[str, Any]] = {}
        for r in rows:
            g = groups.setdefault(
                uf.find(r["ea"]), {"ids": [], "entities": set(), "records": set()}
            )
            g["ids"].append(r["candidate_id"])
            g["entities"].update((r["ea"], r["eb"]))
            g["records"].update((r["a"], r["b"]))
        out = [
            {"ids": g["ids"], "entities": sorted(g["entities"]), "records": sorted(g["records"])}
            for g in groups.values()
        ]
        return sorted(out, key=lambda g: g["records"][0])

    def _explain(self, cand: Mapping[str, Any]) -> dict[str, Any]:
        """The question to show a person for a possible duplicate, and the evidence behind it."""
        et = self.et
        recs = {
            r["record_id"]: r
            for r in self.db.query(
                f"SELECT record_id, source, key_raw FROM {self.t.records} WHERE record_id IN "
                f"({quote_literal(cand['a'])}, {quote_literal(cand['b'])})"
            )
        }
        a, b = recs[cand["a"]], recs[cand["b"]]
        who = f"Records {_id(a['record_id'])} ({_id(a['source'])}) and {_id(b['record_id'])} ({_id(b['source'])})"
        if cand["rule"] == KEYLESS_BRIDGE:
            keyless, keyed = (a, b) if a["key_raw"] is None else (b, a)
            return {
                "question": (
                    f"Record {_id(keyless['record_id'])} ({_id(keyless['source'])}) has no "
                    f"{' + '.join(et.key_fields)} and matches records of more than one: here "
                    f"{_id(keyed['record_id'])} ({_id(keyed['source'])}, "
                    f"{_val(keyed['key_raw'])}). Is it the same {et.name} as "
                    f"{_id(keyed['record_id'])}, as another, or none?"
                ),
                "evidence": [],
            }
        if cand["rule"] == CANNOT_LINK:
            return self._explain_held(cand, who)
        if cand["rule"] == CORRECTION:
            return self._explain_correction(cand)
        pr = et.probabilistic
        if pr and cand["rule"] == pr.name:
            return {
                "question": (
                    f"{who}: the matching model gives a probability of {cand['probability']:.2f} "
                    f"that they describe the same {et.name} (it merges at {pr.merge_at:.2f}). "
                    "Do they? The comparison, quoted as the matcher gave it: "
                    f"{_val(cand['explanation'], 500)}."
                ),
                "evidence": [
                    {
                        "probability": cand["probability"],
                        "matcher": pr.matcher,
                        "model_sha256": pr.model_sha256,
                    },
                    *(
                        {"comparison": c.partition(": ")[0], "level": c.partition(": ")[2]}
                        for c in (cand["explanation"] or "").split("; ")
                    ),
                ],
            }
        if cand["rule"] == LOOKALIKE:
            ev = self.db.query(sql.lookalike_evidence(et, self.t.records, cand["a"], cand["b"]))
            names = "; ".join(
                f"{e['field']} {_val(e['value_a'])} / {_val(e['value_b'])}"
                for e in ev
                if e["kind"] == "name" and e["value_a"] is not None and e["value_b"] is not None
            )
            shared = ", ".join(
                f"{e['field']} {_val(e['value_a'])}" for e in ev if e["kind"] == "contact"
            )
            return {
                "question": (
                    f"{who} share their contact details ({shared}), but their names disagree "
                    f"({names}). Are they the same {et.name}, renamed or known by another name, "
                    f"or two different {et.name}s at the same address and number (for example "
                    "neighbours in one building, a parent and its subsidiary, or a successor)?"
                ),
                "evidence": ev,
            }
        if cand["rule"] != KEY_GUARD:
            return {"question": f"{who}: do they describe the same {et.name}?", "evidence": []}
        ev = self.db.query(sql.guard_evidence(et, self.t.records, cand["a"], cand["b"]))
        differ = "; ".join(
            f"{e['field']} {_val(e['value_a'])} / {_val(e['value_b'])}"
            for e in ev
            if e["value_a"] is not None and e["value_b"] is not None and not e["agrees"]
        )
        key = " + ".join(et.key_fields)
        return {
            "question": (
                f"{who} share the {key} {_val(a['key_raw'])}, but their other details disagree "
                f"({differ}). Is this the same {et.name}, renamed or moved, or was the {key} "
                f"reused for a different {et.name}?"
            ),
            "evidence": ev,
        }

    def _explain_correction(self, cand: Mapping[str, Any]) -> dict[str, Any]:
        """A correction whose key differs from its target's: the correction link itself, or
        one of its links to another keyed record, held until a person answers."""
        et, key = self.et, " + ".join(self.et.key_fields)
        lits = f"({quote_literal(cand['a'])}, {quote_literal(cand['b'])})"
        rows = self.db.query(
            f"SELECT c.record_id, c.source, c.key_raw, c.corrects, t.source AS t_source, "
            f"t.key_raw AS t_key FROM {self.t.records} c JOIN {self.t.records} t ON "
            f"t.record_id = c.corrects WHERE c.record_id IN {lits} ORDER BY c.record_id"
        )
        c = next(r for r in rows if r["t_key"] is not None and r["t_key"] != r["key_raw"])
        says = (
            f"Record {_id(c['record_id'])} ({_id(c['source'])}) says it corrects record "
            f"{_id(c['corrects'])} ({_id(c['t_source'])}), but its {key} is {_val(c['key_raw'])}, "
            f"not {_val(c['t_key'])}."
        )
        other = cand["b"] if cand["a"] == c["record_id"] else cand["a"]
        evidence = [
            {"correction": c["record_id"], "corrects": c["corrects"]},
            {"field": key, "value_a": c["key_raw"], "value_b": c["t_key"]},
        ]
        if other == c["corrects"]:
            q = (
                f"{says} Is it a correction of {_id(c['corrects'])} (the same {et.name}), or a "
                f"record of another {et.name} that names {_id(c['corrects'])} by mistake?"
            )
            return {"question": q, "evidence": evidence}
        o = self.db.query(
            f"SELECT source, key_raw FROM {self.t.records} WHERE record_id = {quote_literal(other)}"
        )[0]
        q = (
            f"{says} Record {_id(other)} ({_id(o['source'])}, {key} {_val(o['key_raw'])}) matches "
            f"it. Is {_id(c['record_id'])} the same {et.name} as {_id(other)}? (Its link to "
            f"{_id(c['corrects'])} is asked about separately.)"
        )
        return {"question": q, "evidence": evidence}

    def _explain_held(self, cand: Mapping[str, Any], who: str) -> dict[str, Any]:
        via, c1, c2 = (cand["explanation"] or "").split("\x1f")
        kept = self.db.query(
            f"SELECT decided_by, question, decided_at FROM {self.t.decisions} d WHERE "
            f"{sql.in_force('d', self.t.decisions)} AND kind = 'person' AND "
            "item_type = 'candidate' AND value = 'different' AND LEAST(rec_a, rec_b) = "
            f"{quote_literal(c1)} AND GREATEST(rec_a, rec_b) = {quote_literal(c2)} "
            "ORDER BY decided_at DESC LIMIT 1"
        )
        by = _id(kept[0]["decided_by"]) if kept else "a person"
        name = self.et.name
        evidence = [{"held_apart": [c1, c2], "decided_by": by, "link": via}]
        if via == "person":
            return {
                "question": (
                    f"{who} were decided to be the same {name}, but that would put records "
                    f"{_id(c1)} and {_id(c2)} in one {name}, and {by} decided those are "
                    f"different. Are {_id(cand['a'])} and {_id(cand['b'])} different after all? "
                    f"(To join {_id(c1)} and {_id(c2)}, that earlier decision has to be revised "
                    "first.)"
                ),
                "evidence": evidence,
            }
        return {
            "question": (
                f"{who} are linked by the rule {via!r}, but joining them would put records "
                f"{_id(c1)} and {_id(c2)} in one {name}, and {by} decided those are different, "
                f"so they are kept apart for now. Are they the same {name}? If yes they are "
                f"joined, and any other link that would join {_id(c1)} and {_id(c2)} stays a "
                "question."
            ),
            "evidence": evidence,
        }

    def decisions(self) -> list[dict[str, Any]]:
        return self.db.query(f"SELECT * FROM {self.t.decisions} ORDER BY decided_at, decision_id")

    # ------------------------------------------------------------------ deciding

    @_writes
    def resolve(
        self,
        item_id: str,
        *,
        decided_by: Person,
        question: str,
        value: str | None = None,
        same: bool | None = None,
        accepts: str | None = None,
        now: datetime | None = None,
    ) -> str:
        """A person resolves a conflict (by choosing a value) or a candidate (same or not).

        The guard: only a person may resolve, and the question they were shown is recorded.
        """
        _check_person(decided_by, question, "resolving")
        self._require_current("resolving")
        decision_id, refresh = self._decide(
            item_id, decided_by, question, value, same, accepts, now
        )
        self._refresh_records(refresh, now)
        return decision_id

    @_writes
    def resolve_many(
        self,
        answers: Mapping[str, bool],
        *,
        decided_by: Person,
        question: str,
        now: datetime | None = None,
    ) -> list[str]:
        """A person answers several possible duplicates at once (``item_id -> same``), in one
        operation: for a record linked to both sides of a "different", ``same`` for its side and
        ``different`` for the others, or ``different`` for all to keep it on its own. Answered
        one at a time, the first "different" would leave its other link free to merge."""
        _check_person(decided_by, question, "resolving")
        self._require_current("resolving")
        if not answers:
            raise ValueError("no answers")
        for item_id in sorted(answers):
            if not isinstance(answers[item_id], bool):
                raise ValueError("each answer is same=True or same=False")
            self._check_answer(item_id, None, answers[item_id])  # all checked before any is stored
        out, refresh = [], []
        for item_id in sorted(answers):
            d, recs = self._decide(item_id, decided_by, question, None, answers[item_id], None, now)
            out.append(d)
            refresh += recs
        self._refresh_records(sorted(set(refresh)), now)
        return out

    def _decide(self, item_id, decided_by, question, value, same, accepts, now):
        """Record a person's answer to an open item; returns the decision id and the records
        whose entities need recomputing."""
        item_type, rec_a, rec_b, stored, nvalue = self._check_answer(item_id, value, same)
        lit = quote_literal(item_id)
        if item_type == "conflict":
            done = self.db.query(
                f"SELECT 1 AS x FROM {self.t.conflicts} WHERE conflict_id = {lit} AND decision_id IS NOT NULL"
            )
        else:
            done = self.db.query(
                f"SELECT 1 AS x FROM {self.t.decisions} WHERE kind = 'person' AND item_id = {lit}"
            )
        if done:
            raise ValueError(f"{item_id} is already resolved")
        if accepts and not self.db.query(
            f"SELECT 1 AS x FROM {self.t.decisions} WHERE kind = 'model' AND decision_id = "
            f"{quote_literal(accepts)} AND item_id = {quote_literal(item_id)}"
        ):
            raise ValueError(f"{accepts} is not a proposal for {item_id}")
        decision_id = self._record_decision(
            "person",
            item_type,
            item_id,
            stored,
            decided_by.id,
            question,
            None,
            accepts,
            rec_a,
            rec_b,
            now,
            nvalue,
        )
        if item_type == "conflict":
            ent = self.db.query(
                f"SELECT entity_id FROM {self.t.conflicts} WHERE conflict_id = {lit}"
            )[0]["entity_id"]
            return decision_id, self.records_of(ent)
        # "same" joins the two entities; "different" splits them if links had joined them
        return decision_id, [rec_a, rec_b]

    @_writes
    def revise(
        self,
        decision_id: str,
        *,
        decided_by: Person,
        question: str,
        value: str | None = None,
        same: bool | None = None,
        now: datetime | None = None,
    ) -> str:
        """A person revises an earlier person's decision: a new answer to the same question
        (``same=`` for a candidate, ``value=`` for a conflict) that **supersedes** it.

        Both decisions stay in the history; the new one names the one it supersedes (the
        lineage and the RDF export show it, ``mdm:supersedes``), and only the new one is in
        force. Revising a "different" lets the two records join; revising a "same" keeps them
        apart. Only a person may revise, and only a decision no later one superseded; a model's
        proposal is not a decision and cannot be revised."""
        _check_person(decided_by, question, "revising")
        self._require_current("revising")
        rows = self.db.query(
            f"SELECT * FROM {self.t.decisions} WHERE decision_id = {quote_literal(decision_id)}"
        )
        if not rows:
            raise KeyError(f"no decision {decision_id!r}")
        old = rows[0]
        if old["kind"] != "person":
            raise ValueError(
                f"{decision_id} is a model's proposal, not a decision: nothing to revise"
            )
        later = self.db.query(
            f"SELECT decision_id FROM {self.t.decisions} WHERE supersedes = "
            f"{quote_literal(decision_id)}"
        )
        if later:
            raise ValueError(
                f"{decision_id} was already superseded by {later[0]['decision_id']}: revise that one"
            )
        if old["item_type"] == "candidate":
            if not isinstance(same, bool) or value is not None:
                raise ValueError(
                    "a decision on a candidate is revised with same=True or same=False"
                )
            stored = "same" if same else "different"
            if stored == old["value"]:
                raise ValueError(f"{decision_id} already says {stored!r}")
            new = self._record_decision(
                "person", "candidate", old["item_id"], stored, decided_by.id, question, None,
                None, old["rec_a"], old["rec_b"], now, None, decision_id,
            )  # fmt: skip
            self._refresh_records([old["rec_a"], old["rec_b"]], now)
            return new
        if value is None or same is not None:
            raise ValueError("a decision on a conflict is revised with value=")
        cur = self.current_id(old["entity_id"]) or old["entity_id"]
        conflict = self.db.query(
            f"SELECT conflict_id FROM {self.t.conflicts} WHERE view = {quote_literal(old['view'])} "
            f"AND attribute = {quote_literal(old['attribute'])} AND entity_id = {quote_literal(cur)}"
        )
        if not conflict:
            raise ValueError(
                f"{old['attribute']} of {cur} in {old['view']} is no longer in conflict: the "
                "sources agree now, so there is nothing to choose"
            )
        cid = conflict[0]["conflict_id"]
        _, _, _, stored, nvalue = self._check_answer(cid, value, None)
        if nvalue == old["nvalue"]:
            raise ValueError(f"{decision_id} already chose {old['value']!r}")
        new = self._record_decision(
            "person", "conflict", cid, stored, decided_by.id, question, None, None, None, None,
            now, nvalue, decision_id,
        )  # fmt: skip
        self._refresh_records(self.records_of(cur), now)
        return new

    @_writes
    def propose(
        self,
        item_id: str,
        *,
        proposed_by: Model,
        reason: str,
        value: str | None = None,
        same: bool | None = None,
        now: datetime | None = None,
    ) -> str:
        """A model proposes an answer, with a written reason. It changes no view."""
        if not isinstance(proposed_by, Model) or not proposed_by.id:
            raise GuardError("propose() records a model's proposal; a person uses resolve()")
        if not reason or not reason.strip():
            raise ValueError("a proposal needs a written reason")
        self._require_current("proposing")
        item_type, rec_a, rec_b, stored, nvalue = self._check_answer(item_id, value, same)
        return self._record_decision(
            "model",
            item_type,
            item_id,
            stored,
            proposed_by.id,
            None,
            reason,
            None,
            rec_a,
            rec_b,
            now,
            nvalue,
        )

    def _check_answer(self, item_id, value, same):
        lit = quote_literal(item_id)
        if self.db.query(f"SELECT 1 AS x FROM {self.t.conflicts} WHERE conflict_id = {lit}"):
            if value is None or same is not None:
                raise ValueError("a conflict is answered with value=")
            attr = self.db.query(
                f"SELECT attribute FROM {self.t.conflicts} WHERE conflict_id = {lit}"
            )[0]["attribute"]
            nv = self.normal_form(attr, value)
            ok = nv is not None and self.db.query(
                f"SELECT 1 AS x FROM {self.t.claims} c JOIN {self.t.records} r ON r.record_id = c.record_id "
                f"WHERE c.conflict_id = {lit} AND r.{self.et.norm_column(attr)} = "
                f"{quote_literal(nv)}"
            )
            if not ok:
                raise ValueError("the chosen value must be one of the conflicting values")
            return "conflict", None, None, str(value), nv
        cand = self.db.query(
            f"SELECT a, b, rule, explanation FROM {self.t.candidates} WHERE candidate_id = {lit}"
        )
        if cand:
            if same is None or value is not None:
                raise ValueError("a candidate is answered with same=True or same=False")
            c = cand[0]
            if same and c["rule"] == CANNOT_LINK and c["explanation"].startswith("person\x1f"):
                raise ValueError(
                    "these records were already decided to be the same; that decision would "
                    "join two records a person decided are different, so only same=False "
                    "settles this item; to join them, revise the earlier 'different' with "
                    "Engine.revise"
                )
            return "candidate", cand[0]["a"], cand[0]["b"], "same" if same else "different", None
        raise KeyError(f"no open conflict or candidate {item_id!r}")

    def _record_decision(
        self,
        kind,
        item_type,
        item_id,
        value,
        by,
        question,
        reason,
        accepts,
        rec_a,
        rec_b,
        now,
        nvalue=None,
        supersedes=None,
    ) -> str:
        decision_id = "dec-" + uuid.uuid4().hex[:16]
        entity_id = view = attribute = None
        if item_type == "conflict":  # kept with the entity's stable id and the claims seen
            lit = quote_literal(item_id)
            c = self.db.query(
                f"SELECT entity_id, view, attribute FROM {self.t.conflicts} WHERE conflict_id = {lit}"
            )[0]
            entity_id, view, attribute = c["entity_id"], c["view"], c["attribute"]
            self.db.insert_select(
                self.t.decision_claims,
                f"SELECT DISTINCT {quote_literal(decision_id)} AS decision_id, record_id, nvalue "
                f"FROM {self.t.claims} WHERE conflict_id = {lit}",
            )
        self.db.insert_rows(
            self.t.decisions,
            [
                "decision_id",
                "kind",
                "item_type",
                "item_id",
                "value",
                "decided_by",
                "question",
                "reason",
                "accepts",
                "decided_at",
                "rec_a",
                "rec_b",
                "nvalue",
                "entity_id",
                "view",
                "attribute",
                "supersedes",
            ],
            [
                [
                    decision_id,
                    kind,
                    item_type,
                    item_id,
                    value,
                    by,
                    question,
                    reason,
                    accepts,
                    now or _now(),
                    rec_a,
                    rec_b,
                    nvalue,
                    entity_id,
                    view,
                    attribute,
                    supersedes,
                ]
            ],
        )
        return decision_id

    # ------------------------------------------------------------------ export

    def snapshot(self, canonical: bool = False) -> dict[str, list[tuple]]:
        """The full engine state as sorted tuples (no timestamps): for comparing runs.

        ``canonical=True`` renames every entity after its smallest record id (and every
        conflict after its view, entity and attribute): two runs that differ only in the ids
        their entities were given compare equal. Batch and incremental runs on the same
        records agree this way (see concilium.cluster)."""
        out = {}
        for table, cols in {
            self.t.entities: "record_id, entity_id",
            self.t.pairs: "a, b, rule, probability, model_sha256, merge_at",
            self.t.candidates: "candidate_id, a, b, rule, probability, explanation",
            self.t.values: "view, entity_id, attribute, value, rule, decision_id, status, conflict_id",
            self.t.lineage: "view, entity_id, attribute, record_id",
            self.t.conflicts: "conflict_id, view, entity_id, attribute, decision_id",
            self.t.claims: "conflict_id, record_id, source, value",
        }.items():
            rows = self.db.query(f"SELECT {cols} FROM {table}")
            out[table] = [tuple(r.values()) for r in rows]
        if self.et.references:
            out[self.t.references] = [tuple(r.values()) for r in self.references()]
        if self.et.versions:
            out[self.t.record_versions] = [
                tuple(r.values())
                for r in self.db.query(
                    f"SELECT record_id, observed_at FROM {self.t.record_versions}"
                )
            ]
        for table in self.golden_tables.values():  # the rows held now, with business time only
            out[table] = [
                tuple(tuple(x) if isinstance(x, list) else x for x in r.values())
                for r in self.db.query(
                    f"SELECT * EXCLUDE (valid_from, valid_to) FROM {table} WHERE valid_to IS NULL"
                )
            ]
        if canonical:
            out = self._canonical(out)
        return {t: sorted(rows, key=_sort_key) for t, rows in out.items()}

    def _canonical(self, snap: dict[str, list[tuple]]) -> dict[str, list[tuple]]:
        first: dict[str, str] = {}
        for rid, eid in snap[self.t.entities]:
            if eid not in first or rid < first[eid]:
                first[eid] = rid
        ent = {e: f"entity of {r}" for e, r in first.items()}
        conf = {c: f"{v}|{ent.get(e, e)}|{a}" for c, v, e, a, _ in snap[self.t.conflicts]}

        def m(x, table):
            return table.get(x, x) if x is not None else None

        out = dict(snap)
        out[self.t.entities] = [(r, ent[e]) for r, e in snap[self.t.entities]]
        out[self.t.values] = [
            (v, m(e, ent), a, val, rule, d, st, m(c, conf))
            for v, e, a, val, rule, d, st, c in snap[self.t.values]
        ]
        out[self.t.lineage] = [(v, m(e, ent), a, r) for v, e, a, r in snap[self.t.lineage]]
        out[self.t.conflicts] = [
            (conf[c], v, m(e, ent), a, d) for c, v, e, a, d in snap[self.t.conflicts]
        ]
        out[self.t.claims] = [(m(c, conf), *rest) for c, *rest in snap[self.t.claims]]
        for table in self.golden_tables.values():
            out[table] = [(m(e, ent), *rest) for e, *rest in snap[table]]
        if self.t.references in snap:  # a reference to this type's own entities is renamed too
            out[self.t.references] = [
                (r, f, t, m(e, ent) if t == self.et.name else e, *rest)
                for r, f, t, e, *rest in snap[self.t.references]
            ]
        return out

    def to_rdf(self, base: str = "urn:concilium:"):
        from .rdf import export

        return export(self, base)


LAYOUT = "record layout"
# the columns of <type>__values, inserted by name (a store made before the typed columns has
# them at the end)
VALUE_COLUMNS = [
    "view", "entity_id", "attribute", "value", "rule", "decision_id", "status", "conflict_id",
    "changed_at", "nvalue", *(c for c, _ in sql.TYPED_COLUMNS.values()),
]  # fmt: skip


def definition_sections(et: EntityType, norm_keys: Mapping[str, str]) -> dict[str, Any]:
    """The parts of a definition that shape a store, by name (each JSON-able): what the engine
    keeps in ``<type>__definition`` and compares when the store is opened again. A matcher's
    model and version are not here: the evidence records them (``MatcherChanged``)."""

    def plain(x):
        return json.loads(_canon(dataclasses.asdict(x))) if x is not None else None

    def norm_id(field: str, name: str | None) -> str:
        return "builtin:text" if name is None else norm_keys[name]

    pr = et.probabilistic
    out = {
        "fields": {
            "record_id": et.record_id,
            "source": et.source,
            "observed_at": et.observed_at,
            "status": et.status,
            "confirmed_values": list(et.confirmed_values),
            "corrects": et.corrects,
        },
        "key": {"fields": list(et.key_fields)},
        "attributes": {a.name: list(a.survivorship) for a in et.attributes},
        "sources": {
            "precedence": list(et.source_precedence),
            "trust": [list(x) for x in et.source_trust],
            "trust_from_ranking": et.trust_from_ranking,
            "ranking": [list(x) for x in et.source_ranking],
        },
        "match rules": {r.name: plain(r) for r in et.match_rules},
        "candidate rules": {r.name: plain(r) for r in et.candidate_rules},
        "guards": {
            "key_guard": plain(et.key_guard),
            "lookalike_guard": plain(et.lookalike_guard),
            "keyless_bridges": et.keyless_bridges,
            "max_block_size": et.max_block_size,
        },
        "probabilistic": None
        if pr is None
        else {
            "name": pr.name,
            "merge_at": pr.merge_at,
            "ask_at": pr.ask_at,
            "when_key_missing": pr.when_key_missing,
            "keep_below_ask": pr.keep_below_ask,
        },
        "normalisers": {
            **{
                f if col == et.norm_column(f) else f"{f} under {n}": norm_id(f, n)
                for col, f, n in et.norm_columns()
            },
            "word replacements": [list(x) for x in et.replacements],
        },
        "views": {v.name: {"only_confirmed": v.only_confirmed} for v in et.views},
        LAYOUT: sql.record_columns(et),
    }
    # sections that only a definition using them has, so that a store made before them opens
    if et.typed_attributes:
        out["datatypes"] = {a.name: a.datatype for a in et.typed_attributes}
    if et.versions:
        out["intake"] = {"versions": True}
    if et.references:  # what <type>__references is made from (also by the referenced type)
        out["references"] = {
            r.field: {
                "type": r.type,
                "by": r.by,
                **({"normalise": r.normalise} if r.normalise else {}),
                **(
                    {
                        "normal form": {
                            "normaliser": norm_id(r.field, et.normaliser_of(r.field)),
                            "word replacements": [list(x) for x in et.replacements],
                        }
                    }
                    if r.by == "key"
                    else {}
                ),
            }
            for r in et.references
        }
    return out


def _definition_types(db: Backend) -> list[str]:
    """The entity types whose definition the store keeps."""
    rows = db.query(
        "SELECT DISTINCT table_name FROM information_schema.tables WHERE table_name LIKE "
        "'%\\_\\_definition' ESCAPE '\\' ORDER BY table_name"
    )
    return [r["table_name"][: -len("__definition")] for r in rows]


def _stored_sections(db: Backend, type_name: str) -> dict[str, Any] | None:
    table = f"{type_name}__definition"
    if not db.has_table(table):
        return None
    rows = db.query(f"SELECT section, content FROM {table}")
    return {r["section"]: json.loads(r["content"]) for r in rows}


def _reference_states(db: Backend, section: Mapping[str, Any]) -> list[dict[str, str]]:
    """Each reference of a stored ``references`` section, with whether it can be resolved:
    ``ok``, ``type_missing`` (the referenced type has no tables in this store yet) or
    ``incomparable`` (by key: the referenced type normalises its key another way, as its stored
    definition says, or its key has several fields)."""
    out = []
    for field, r in sorted(section.items()):
        t, by, state = r["type"], r["by"], "ok"
        if not (db.has_table(f"{t}__records") and db.has_table(f"{t}__entities")):
            state = "type_missing"
        elif by == "entity_id" and not db.has_table(f"{t}__aliases"):
            state = "type_missing"
        elif by == "key":
            theirs = _stored_sections(db, t) or {}
            keys = (theirs.get("key") or {}).get("fields") or []
            norms = theirs.get("normalisers") or {}
            form = r["normal form"]
            same = len(keys) == 1 and norms.get(keys[0]) == form["normaliser"]
            if same and form["normaliser"] == "builtin:text":
                same = (norms.get("word replacements") or []) == form["word replacements"]
            state = "ok" if same else "incomparable"
        out.append(
            {"field": field, "type": t, "by": by, "state": state, "normalise": r.get("normalise")}
        )
    return out


def _canon(x: Any) -> str:
    return json.dumps(x, sort_keys=True, default=str)


def _changes(old: Mapping[str, Any], new: Mapping[str, Any]) -> list[str]:
    """What differs between two definitions' sections, in words."""
    out = []
    for section in sorted(set(old) | set(new)):
        a, b = old.get(section), new.get(section)
        if section == LAYOUT and isinstance(a, list) and isinstance(b, list):
            a, b = sorted(a), sorted(b)  # records are inserted by name: the order is free
        if _canon(a) == _canon(b):
            continue
        if isinstance(a, dict) and isinstance(b, dict):
            parts = []
            added = sorted(set(b) - set(a))
            removed = sorted(set(a) - set(b))
            changed = sorted(k for k in set(a) & set(b) if _canon(a[k]) != _canon(b[k]))
            if changed:
                parts.append("changed " + ", ".join(changed))
            if added:
                parts.append("added " + ", ".join(added))
            if removed:
                parts.append("removed " + ", ".join(removed))
            out.append(f"{section}: {'; '.join(parts)}")
        elif section == LAYOUT and isinstance(a, list) and isinstance(b, list):
            gone, extra = sorted(set(a) - set(b)), sorted(set(b) - set(a))
            bits = ([f"new columns {', '.join(extra)}"] if extra else []) + (
                [f"no longer {', '.join(gone)}"] if gone else []
            )
            out.append(f"{section}: {'; '.join(bits)}")
        else:
            out.append(f"{section} changed")
    return out


def _check_person(decided_by, question: str, what: str) -> None:
    if not isinstance(decided_by, Person) or decided_by.kind != "person" or not decided_by.id:
        raise GuardError(
            f"{what} needs decided_by a person; a model's answer is recorded with propose()"
        )
    if not question or not question.strip():
        raise GuardError(f"{what} needs the question the person was shown")


def _shell(x: str) -> str:
    """A path in a command a person types: forward slashes on Windows, then quoted if need be."""
    import shlex

    from .backend import typed_path

    return shlex.quote(typed_path(x) or str(x))


def _text(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.isoformat(sep=" ")
    return str(v)


def _sort_key(row: tuple) -> tuple:
    return tuple((x is None, "" if x is None else str(x)) for x in row)


def stable_id(*parts: str) -> str:
    return hashlib.md5("|".join(parts).encode()).hexdigest()
