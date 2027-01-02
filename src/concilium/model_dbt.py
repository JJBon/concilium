"""Generate a dbt project from an accepted model (phase 3): ``concilium model generate``.

    concilium model generate model.toml --out DIR [--allow-drafts]

The project runs on dbt Core with ``dbt-duckdb`` and datavault4dbt (pinned, ``DATAVAULT4DBT``),
through the DuckDB shim shipped with Concilium (copied into the project, so it is whole). What
it holds, per element of the model (docs/modelling.md, "Generating the dbt project"):

- ``models/sources.yml``: each ``[[sources]]`` file, read as text (``read_csv``, every column
  ``VARCHAR``) from ``var('concilium_data')``; or, with ``seed=True`` (``--seed``), the file
  copied into ``seeds/`` and loaded by ``dbt seed`` (every column ``VARCHAR`` too), the source
  then pointing at the seeded table: for sample data, so the project holds what it builds from;
- ``models/staging``: per source a ``prep_<source>`` view that casts every typed column with
  the one strict cast (``datatypes.strict_sql``), puts each hub's business key in the engine's
  normal form (or, with ``normalise = "id"``, the identifier normal form: ``sql.ident_sql`` as
  the macro ``concilium_ident``), resolves a missing key by the hub's ``when_key_missing`` columns (the one key
  that the same columns carry in the hub's sources, never a guess between two) and each link
  column through ``refers_to`` (``ref_<link>__<column>``), or, naming a hub by key from a source
  that does not feed the hub, through the hub's keys (``keys_<hub>``), all **before** staging, since rows
  without a key would all hash to datavault4dbt's unknown key; then datavault4dbt's stage
  (``stg_<source>``: hash keys, hash diffs, load time, record source). The load date
  (``ldts``) is the load time (``concilium_load_time``: ``var('load_time')``, else the run's
  start), one microsecond apart per row in the order of the source's ``observed_at``, which
  stays a column of its own (``observed_at``, in every satellite's payload and hash diff). A
  row of a hub's own
  source whose key stays missing is held back (``held_<source>``) and counted, never staged;
  a link row whose reference finds no key keeps the unknown key and is counted;
- ``models/raw_vault``: ``hub_<hub>``, ``link_<link>`` (or ``nhl_<link>`` for a transaction
  link, with its payload), ``sat_<sat>_v0`` (insert-only) and ``sat_<sat>`` (its end dates), all
  with enforced **contracts** in the model's datatypes (``datatypes.sql_type``) and data tests
  (hash keys unique and not null, ``relationships`` from each link and satellite to its hubs,
  ``[[checks]]`` as ``not_null``, ``unique``, ``accepted_values`` and a cast count);
- ``models/business_vault``: for each point-in-time table, ``pit_<hub>`` (datavault4dbt's,
  on load time: what the warehouse had loaded at each daily snapshot, from the control
  snapshot ending at the load date) and ``pit_<hub>_business`` (Concilium's, on business
  time: each satellite's version true from one ``observed_at`` to the next, as ranges
  ``valid_from``, ``valid_to``); with an export, ``sat_<hub>_golden``, the golden
  satellite: Concilium's reconciled values by **stable entity id**, in two times (``valid_from``
  and ``valid_to``: processing time, when Concilium held them; ``business_from`` and
  ``business_to``: business time, when they were true at the sources) and the records behind
  each value;
- ``models/reconciled``: with ``--vars '{concilium_export: FILE}'`` (a ``concilium export``
  file, attached read-only), each link's rows with the stable entity id of every hub it points
  to, from the export's ``<link>__references`` (``<link>_entities``, with a transaction link's
  payload), and each hub's stable ids (``<hub>_ids``, with ``current_id``); the only layer that
  joins stable ids; and, for a hub with a dimension whose key is not a golden value (a hub with
  satellites), ``<hub>_business_key``: the key each stable entity shows, chosen by the same
  survivorship as the hub's golden values (``source_precedence``, then ``most_recent``);
- ``models/semantic``: MetricFlow's time spine, and, with an export, ``_semantic_models.yml``:
  MetricFlow's semantic models on the information marts (never on a vault table or a view of
  its own): one per dimension (its entity the hub, keyed by stable entity id, its columns as
  dimensions; a type 2 dimension's validity window) and per fact (a foreign entity per role,
  its text and dates as dimensions, the measures the metrics use), and a simple metric per
  accepted ``[[metrics]]`` element, computed from the fact that projects its column.
  Everything built from the export is off without one (``var('concilium_export')``), so the
  vault builds without Concilium;
- ``models/marts``: with an export, the information marts: a dbt model per ``[[dimensions]]``
  (``dim_<name>``: one row per stable entity id, type 1, or per period of its business history
  as Concilium holds it, type 2, with the hub's business key and the projected columns) and
  per ``[[facts]]`` (``fct_<name>``: one row per row of its link, the stable entity id of each
  hub it joins named by role, ``<role>_entity_id``, and the projected columns), views by
  default (``materialized = "table"`` rebuilds a table at each build), each a versioned model
  with an enforced contract and its tests (the key unique and not null, ``relationships``
  from each role to its dimension, the link's ``one_row_per`` as uniqueness); a change to a mart's columns or types
  adds a version beside the old one, which stays until its deprecation date
  (``mart_versions``);
- ``profiles.yml`` (``TimeZone: UTC``), ``packages.yml``, and ``concilium-generated.json``,
  which lists the files written, the elements left out and each mart's versions.

Every model, column, source and test carries ``meta.concilium``: the IRI of the model element
it implements (``model.model_graph``), which ``concilium model check --dbt`` follows back.

Only accepted elements (``accepted_by``) are generated, and only when nothing they depend on is
left out; while an element to be generated has an ``ask`` or is a ``draft``, nothing is written
and the blocking elements are named, unless ``allow_drafts`` (which also takes elements nobody
accepted yet, for a first look). Data Vault bridge tables and metrics on a link's satellite are
not generated yet, and are listed as left out, as is a metric with no time (MetricFlow puts
every measure in time by a column of its semantic model, and a mart has no load time).
MetricFlow needs no bridge to slice a metric by a hub: a fact's semantic model is its bridge
(junction) model, with a foreign entity per role, and MetricFlow joins foreign to primary. A metric at one hub's grain sliced by another hub's
dimension through a link (members by borrowed item category) would be a fan-out MetricFlow
refuses; it needs a declared pre-aggregation (issue #33, ``[[rollups]]``).
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import shutil
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .config import ConfigError
from .datatypes import parse_datatype, sql_type, strict_sql
from .model import (
    Dimension,
    Fact,
    Hub,
    Link,
    Model,
    Satellite,
    _Iris,
    check_model,
    fact_roles,
    row_grain,
)
from .sql import BUSINESS_TIMES, CURRENT_ROW, ident_sql, text_normal_form

DATAVAULT4DBT = "2.4.0"  # the version the shim was ported to and tested on (phase 0 rerun)
SHIM = "datavault4dbt_duckdb_shim"
MARKER = "concilium-generated.json"
HEADER = "Generated by `concilium model generate` from {model}: edit the model and generate again."
# datavault4dbt's ghost records (MD5 hash keys): the unknown and the error key
UNKNOWN_KEY = "0" * 32
ERROR_KEY = "f" * 32
NOT_GHOST = "{col} NOT IN ('" + UNKNOWN_KEY + "', '" + ERROR_KEY + "')"
# the models built from a `concilium export` (golden satellites, reconciled, semantic) are on
# only when the run names one
EXPORT_ON = "var('concilium_export', '') != ''"
_MF_NAME = re.compile(r"^[a-z][a-z0-9_]*[a-z0-9]$")
NOT_ACCEPTED = "not accepted by a person (accepted_by)"
MARTS = "models/marts"  # the information marts
DEPRECATION_DAYS = 90  # how long a mart's version stays once a newer one replaced it, by default
UNIQUE_ROWS = "concilium_unique_rows"


class GenerateRefused(Exception):
    """The model cannot be generated: ``reasons`` name what blocks (nothing was written)."""

    def __init__(self, reasons: list[str]):
        super().__init__("; ".join(reasons))
        self.reasons = reasons

    def explain(self, limit: int | None = None) -> list[str]:
        """What blocks, for a person (``model generate`` and ``build`` say it the same way,
        issue #36): the reasons (the first ``limit``), and when elements are not accepted, how
        many and that a person reviews and accepts them. Nothing accepts an element for them."""
        shown = self.reasons if limit is None else self.reasons[:limit]
        out = [f"  - {r}" for r in shown]
        if len(shown) < len(self.reasons):
            out.append(f"  ... and {len(self.reasons) - len(shown)} more (concilium model "
                       "generate lists each one)")  # fmt: skip
        n = sum(1 for r in self.reasons if r.endswith(NOT_ACCEPTED))
        if n:
            out.append(
                f"{n} element{'' if n == 1 else 's'} {'is' if n == 1 else 'are'} not accepted "
                'by a person: a person reviews each one and sets accepted_by = "<their name>" '
                "on the ones they accept (concilium model check counts them)"
            )
        return out


# ---------------------------------------------------------------------------- what is generated


@dataclasses.dataclass
class Plan:
    model: Model  # the elements that are generated, and only those
    left_out: list[str]  # "<kind> 'name': why"
    drafts: bool  # generated with allow_drafts


def plan(model: Model, *, allow_drafts: bool = False) -> Plan:
    """The part of the model that is generated: accepted elements (all, with ``allow_drafts``)
    whose dependencies are generated too. ``GenerateRefused`` when the model is not well formed,
    when an element to be generated has an ask or is a draft (unless ``allow_drafts``), or when
    nothing is left to generate."""
    result = check_model(model)
    if result.violations:
        raise GenerateRefused([f"the model is not well formed: {v}" for v in result.violations])
    left: list[str] = []

    def ok(kind: str, e, needs: Iterable[tuple[str, str, set[str]]] = ()) -> bool:
        if not allow_drafts and not e.accepted_by:
            left.append(f"{kind} {e.name!r}: {NOT_ACCEPTED}")
            return False
        for what, name, have in needs:
            if name not in have:
                left.append(f"{kind} {e.name!r}: its {what} {name!r} is not generated")
                return False
        return True

    sources = [s for s in model.sources if ok("source", s)]
    have_s = {s.name for s in sources}
    hubs = [h for h in model.hubs if ok("hub", h, [("source", s, have_s) for s in h.sources])]
    have_h = {h.name for h in hubs}
    links = [
        lk
        for lk in model.links
        if ok("link", lk, [("source", lk.source, have_s)] + [("hub", h, have_h) for h in lk.hubs])
    ]
    have_l = {lk.name for lk in links}
    sats = [
        s
        for s in model.satellites
        if ok(
            "satellite",
            s,
            [("source", s.source, have_s), ("parent", s.parent, have_h | have_l)],
        )
    ]
    have_sat = {s.name for s in sats}
    pits = [p for p in model.pits if ok("point-in-time", p, [("hub", p.hub, have_h)])]
    checks = [
        c
        for c in model.checks
        if ok("check", c, [("element", c.target.split(".")[0], have_sat | have_l)])
    ]
    for b in model.bridges:
        left.append(
            f"bridge {b.name!r}: Data Vault bridge tables are not generated yet (metrics already "
            "slice by each hub through the link's semantic model; a metric across a link at "
            "another hub's grain needs a rollup, issue #33)"
        )
    reconciled = {lk.name for lk in links if _reconciled_link(model, lk)}
    dims = []
    for dm in model.dimensions:  # a dimension reads its hub's golden satellite
        if not ok("dimension", dm, [("hub", dm.hub, have_h)]):
            continue
        gone = [c for c in dm.columns
                if not any(s.parent == dm.hub and c in s.attributes for s in sats)]  # fmt: skip
        if gone:
            left.append(f"dimension {dm.name!r}: its column {gone[0]!r} is in no satellite of "
                        f"the hub {dm.hub!r} that is generated")  # fmt: skip
            continue
        dims.append(dm)
    have_d = {d.name for d in dims}
    facts = []
    for f in model.facts:  # a fact reads its link's reconciled rows and its dimensions
        roles = fact_roles(model, f)
        needs = [("link", f.link, have_l)]
        needs += [("dimension", r.dimensions[0], have_d) for r in roles if r.dimensions]
        needs += [("satellite", c.split(".")[0], have_sat) for c in f.columns if "." in c]
        if not ok("fact", f, needs):
            continue
        if f.link not in reconciled:
            left.append(f"fact {f.name!r}: its link {f.link!r} has no reconciled rows (its "
                        "source's record id has several columns)")  # fmt: skip
            continue
        lk = next(x for x in links if x.name == f.link)
        gone = [c for c in f.columns if "." not in c and c not in lk.payload
                and not any(s.parent == f.link and c in s.attributes for s in sats)]  # fmt: skip
        if gone:
            left.append(f"fact {f.name!r}: its column {gone[0]!r} is in no satellite of the "
                        f"link {f.link!r} that is generated")  # fmt: skip
            continue
        facts.append(f)
    metrics = []
    for mt in model.metrics:
        fact = None
        if mt.of_kind == "satellite":
            sat = next((s for s in sats if s.name == mt.of), None)
            if sat is not None and sat.parent not in have_h:
                left.append(f"metric {mt.name!r}: it measures a satellite of the link "
                            f"{sat.parent!r}; metrics on a link's satellite are not generated yet")  # fmt: skip
                continue
            needs = [("satellite", mt.of, have_sat)]
        else:
            # the metric is computed from the information marts: its measure is in the
            # semantic model of the fact that projects its column (the model shapes refuse a
            # metric no fact of its link projects)
            fact = metric_fact(model, mt)
            needs = [("link", mt.of, have_l)]
            if fact is not None:
                needs.append(("fact", fact.name, {f.name for f in facts}))
        if not ok("metric", mt, [*needs, *(("hub", h, have_h) for h in mt.by)]):
            continue
        if mt.of_kind == "link" and fact is not None and not mt.time:
            left.append(f"metric {mt.name!r}: it has no time, and MetricFlow puts every measure "
                        f"in time by a date of its semantic model: the fact {fact.name!r} has no "
                        "load time (a mart holds only the model's columns); name one of its date "
                        'or timestamp columns (time = "<column>")')  # fmt: skip
            continue
        bad = [n for n in (mt.name, mt.column, *mt.by) if not _mf_name(n)]
        if bad:
            left.append(f"metric {mt.name!r}: {bad[0]!r} is not a MetricFlow name (lower case "
                        "letters, digits and single underscores)")  # fmt: skip
            continue
        metrics.append(mt)
    blocking = []
    for kind, items in (
        ("source", sources),
        ("hub", hubs),
        ("link", links),
        ("satellite", sats),
        ("point-in-time", pits),
        ("check", checks),
        ("dimension", dims),
        ("fact", facts),
        ("metric", metrics),
    ):
        for e in items:
            if e.ask:
                blocking.append(f"{kind} {e.name!r} has an open question: {e.ask}")
            if e.draft:
                blocking.append(f"{kind} {e.name!r} is a draft (draft = true)")
    if blocking and not allow_drafts:
        raise GenerateRefused(
            blocking + ["answer each one in the model (or generate a first look --allow-drafts)"]
        )
    if not hubs:
        raise GenerateRefused(["no hub can be generated" + ("" if left else ": the model has none")]
                              + [x for x in left if not x.startswith("metric ")])  # fmt: skip
    sub = dataclasses.replace(
        model,
        sources=tuple(sources),
        hubs=tuple(hubs),
        links=tuple(links),
        satellites=tuple(sats),
        pits=tuple(pits),
        bridges=(),
        dimensions=tuple(dims),
        facts=tuple(facts),
        metrics=tuple(metrics),
        checks=tuple(checks),
    )
    # the part generated gives its own measure names (a measure's _by_<time> follows the
    # metrics generated): checked again, as check_model checks the whole model
    clash = name_collisions(sub)
    if clash:
        raise GenerateRefused([f"the model is not well formed: {c}" for c in clash])
    return Plan(sub, left, allow_drafts)


# ---------------------------------------------------------------------------- names


def _mf_name(name: str) -> bool:
    """A name MetricFlow takes for an entity, dimension, measure or metric: lower case letters,
    digits and single underscores, starting with a letter and not ending with an underscore."""
    return bool(_MF_NAME.match(name)) and "__" not in name


def _reconciled_link(model: Model, lk: Link) -> bool:
    """Whether the link has reconciled rows (``<link>_entities``): its source has a one-column
    record id, which the export's references name."""
    s = next(x for x in model.sources if x.name == lk.source)
    return len(s.record_id) == 1


def generated_names(model: Model) -> list[tuple[str, str, str, str, Any]]:
    """Every name the generated project would give, as (namespace, name, what, element, key):
    dbt's models and seeds (one namespace for the whole project), MetricFlow's semantic models,
    and MetricFlow's entities, dimensions and measures (one namespace: MetricFlow refuses a
    name used for two kinds of element, and a measure name in two semantic models). ``element``
    says which element of the model gives the name; ``key`` is what makes two entries one
    node (the element for dbt and semantic models, the kind for entities and dimensions, the
    measured attribute, aggregation and time for a measure). Names an element gives only in
    some projects (a seed with ``--seed``, a model for rows held back) are listed too."""
    out: list[tuple[str, str, str, str, Any]] = []
    sources = {s.name: s for s in model.sources}
    hubs = {h.name: h for h in model.hubs}

    def dbt(name: str, who: str, what: str = "dbt model") -> None:
        out.append(("dbt", name, what, who, who))

    def element(name: str, what: str, who: str, key: Any = None) -> None:
        out.append(("metricflow", name, f"MetricFlow {what}", who, key or what))

    for name in ("metricflow_time_spine", *(("control_snap_v0", "control_snap_v1")
                                            if model.pits else ())):  # fmt: skip
        dbt(name, "the generated project")
    for s in model.sources:
        who = f"source {s.name!r}"
        dbt(s.name, who, "dbt seed (with --seed)")
        dbt(f"prep_{s.name}", who)
        dbt(f"stg_{s.name}", who)
        if any(s.name in h.sources for h in model.hubs):
            dbt(f"held_{s.name}", who)
            dbt(f"keyed_{s.name}", who)
    looked_up = {hub for lk in model.links for col, hub in zip(lk.columns, lk.hubs, strict=False)
                 if hub in hubs and _looked_up(model, lk, hubs[hub], col)}  # fmt: skip
    for h in model.hubs:
        who = f"hub {h.name!r}"
        for name in (hub_model(h.name), golden_model(h.name), f"{h.name}_ids"):
            dbt(name, who)
        if h.when_key_missing:
            dbt(f"key_{h.name}", who)
        if h.name in looked_up:
            dbt(f"keys_{h.name}", who)
    for lk in model.links:
        who = f"link {lk.name!r}"
        dbt(link_model(lk), who)
        for col in lk.columns:
            if lk.refers_to.get(col):
                dbt(f"ref_{lk.name}__{col}", who)
        if lk.source not in sources or not _reconciled_link(model, lk):
            continue
        dbt(f"{lk.name}_entities", who)
    for s in model.satellites:
        who = f"satellite {s.name!r}"
        dbt(sat_model(s.name), who)
        dbt(f"sat_{s.name}", who)
    for p in model.pits:
        dbt(f"pit_{p.hub}", f"point-in-time {p.name!r}")
    for h in model.hubs:
        if _crosswalk_possible(model, h):
            dbt(key_crosswalk_model(h.name), f"hub {h.name!r}")
        if _key_model_needed(model, h):
            dbt(business_key_model(h.name), f"hub {h.name!r}")
    for e in (*model.dimensions, *model.facts):
        dbt(mart_model(e), f"{'dimension' if isinstance(e, Dimension) else 'fact'} {e.name!r}")
    # the semantic layer, on the marts: a semantic model per dimension and fact, its entities
    # (an entity name is one hub's, or one fact's own) and dimensions
    links = {lk.name: lk for lk in model.links}
    for d in model.dimensions:
        if d.hub not in hubs:  # not of a hub: the shapes refuse it, no name to compare
            continue
        who = f"dimension {d.name!r}"
        out.append(("semantic model", d.name, "MetricFlow semantic model", who, who))
        element(d.hub, "entity", who, ("entity", d.hub))
        if d.history == "type2":
            element(f"{d.name}_version", "entity", who, ("entity", who))
        for r in dimension_roles(model, d) if d.history != "type2" else ():
            element(r, "entity", who, ("entity", d.hub))
        h = hubs[d.hub]
        roles = {d.hub, *dimension_roles(model, d)}
        keys = [k for k in h.business_key if k not in h.personal and k not in roles]
        for c in [*(TYPE2_TIMES if d.history == "type2" else ()), *keys, *d.columns]:
            element(c, "dimension", f"column {c!r} of dimension {d.name!r}")
    for f in model.facts:
        who = f"fact {f.name!r}"
        out.append(("semantic model", f.name, "MetricFlow semantic model", who, who))
        element(f.name, "entity", who, ("entity", who))
        for r in fact_roles(model, f):
            element(r.role, "entity", who, ("entity", r.hub))
        lk = links.get(f.link)
        for c in f.columns:
            owner, _, col = c.rpartition(".")
            dt = (lk.payload.get(col) if lk and not owner else None) or next(
                (s.attributes[col] for s in model.satellites
                 if s.parent == f.link and (not owner or s.name == owner) and col in s.attributes),
                None)  # fmt: skip
            if dt and _known_type(dt) in ("text", "date", "timestamp"):
                element(col, "dimension", f"column {col!r} of fact {f.name!r}")
    names = measure_names(model)
    for mt in model.metrics:
        key = (_measure_owner(model, mt), mt.of_kind, mt.of, mt.column, mt.agg, _measure_time(mt))
        element(names[mt.name], "measure", f"metric {mt.name!r}", key)
    return out


def _known_type(datatype: str) -> str | None:
    try:
        return parse_datatype(datatype)
    except Exception:  # the model shapes report a datatype they do not know
        return None


def name_collisions(model: Model) -> list[str]:
    """Two elements whose generated dbt or MetricFlow names would be the same (issue #35), each
    pair named: ``generated_names`` entries of one namespace and name with different keys.
    dbt refuses two nodes of one name; MetricFlow refuses a measure name in two semantic models
    and a name used for two kinds of element (an entity, a dimension, a measure)."""
    by: dict[tuple[str, str], list[tuple[str, str, Any]]] = {}
    for space, name, what, who, key in generated_names(model):
        have = by.setdefault((space, name), [])
        if not any(k == key and w == who for _, w, k in have):
            have.append((what, who, key))
    out = []
    for (_space, name), have in by.items():
        if len({repr(k) for _, _, k in have}) < 2:
            continue
        (what, who, key), *rest = have
        others = [f"the {w} of {o}" for w, o, k in rest if k != key]
        out.append(f"{who}: its {what} {name} has the same name as {' and '.join(others)}: "
                   "rename one of them")  # fmt: skip
    return sorted(out)


def hub_model(h: str) -> str:
    return f"hub_{h}"


def link_model(lk: Link) -> str:
    return f"nhl_{lk.name}" if lk.kind == "transaction" else f"link_{lk.name}"


def sat_model(s: str) -> str:
    return f"sat_{s}_v0"


def hub_hk(h: str) -> str:
    return f"hk_{h}_h"


def link_hk(lk: str) -> str:
    return f"hk_{lk}_l"


def hashdiff(s: str) -> str:
    return f"hd_{s}_s"


def _ref_cols(lk: Link, col: str, hub: Hub) -> list[str]:
    """The prep columns that hold the key of the hub one link column points to."""
    return [f"{lk.name}__{col}__{k}" for k in hub.business_key]


def _ref_hk(lk: Link, col: str, hub: str, model: Model) -> str:
    """The hash key column of a link's reference: the hub's own name, unless the hub is named
    twice in the link or the link's source is also one of the hub's sources."""
    h = {x.name: x for x in model.hubs}[hub]
    own = lk.source in h.sources  # the source's rows also carry the hub's own hash key
    same = own and not lk.refers_to.get(col) and h.columns_in(lk.source) == (col,)
    twice = list(lk.hubs).count(hub) > 1 or (own and not same)
    return f"hk_{lk.name}_{col}_h" if twice else hub_hk(hub)


# ---------------------------------------------------------------------------- SQL pieces


def _q(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _qi(s: str) -> str:
    return '"' + s.replace('"', '""') + '"'


def _jinja_str(expr: str) -> str:
    return "'" + expr.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _clean(expr: str) -> str:
    """A source value as the engine keeps it: text, trimmed, empty as NULL."""
    return "{{ concilium_text(" + _jinja_str(expr) + ") }}"


def _norm(expr: str) -> str:
    """The engine's normal form of a source value (``concilium.sql.norm`` without word
    replacements: the definitions derived from a model have none)."""
    return "{{ concilium_normal_form(" + _jinja_str(expr) + ") }}"


def _ident(expr: str) -> str:
    """The identifier normal form of a source value (``normalise = "id"``; ``sql.ident_sql``)."""
    return "{{ concilium_ident(" + _jinja_str(expr) + ") }}"


def _key_norm(expr: str, h: Hub, part: str) -> str:
    """A value of a hub's key part in the normal form the hub compares it in."""
    return _ident(expr) if h.normalise.get(part) == "id" else _norm(expr)


def _cast(expr: str, datatype: str) -> str:
    """The one strict cast of a source value (``datatypes.strict_sql``), as a macro call."""
    return (
        "{{ concilium_cast("
        + _jinja_str(expr)
        + ", "
        + _jinja_str(parse_datatype(datatype))
        + ") }}"
    )


def ident_macro() -> str:
    """The dbt macro of the identifier normal form (``normalise = "id"``), written from the
    engine's own SQL (``sql.ident_sql``)."""
    return "{%- macro concilium_ident(x) -%}\n    " + ident_sql("{{ x }}") + "\n{%- endmacro -%}\n"


def _uses_ident(m: Model) -> bool:
    return any("id" in e.normalise.values() for e in (*m.hubs, *m.links, *m.sources))


def _macros(m: Model) -> str:
    """The SQL of the engine's rules as dbt macros, written from the engine's own functions:
    the text and normal forms (``concilium.sql``) and the strict cast of every datatype the
    model uses (``datatypes.strict_sql``)."""
    x = "{{ x }}"
    dts = {"timestamp"}
    for sat in m.satellites:
        dts |= set(sat.attributes.values())
    for lk in m.links:
        dts |= set(lk.payload.values())
    branches = []
    for i, dt in enumerate(sorted(dts)):
        kw = "if" if i == 0 else "elif"
        branches.append(f"    {{%- {kw} datatype == {_jinja_str(dt)} -%}}\n    {strict_sql(x, dt)}")
    text = f"NULLIF(TRIM(CAST({x} AS VARCHAR)), '')"
    return (
        "{#- The engine's rules, written from its own SQL (concilium.sql, concilium.datatypes):\n"
        "    one implementation, so the vault keys and types what Concilium keys and types. -#}\n"
        "{%- macro concilium_text(x) -%}\n    " + text + "\n{%- endmacro -%}\n\n"
        "{%- macro concilium_normal_form(x) -%}\n    NULLIF(TRIM("
        + text_normal_form(text)
        + "), '')\n{%- endmacro -%}\n\n"
        + (ident_macro() + "\n" if _uses_ident(m) else "")
        + "{%- macro concilium_cast(x, datatype) -%}\n"
        + "\n".join(branches)
        + "\n    {%- else -%}\n    {{ exceptions.raise_compiler_error('concilium_cast: no cast for ' ~ "
        "datatype ~ '; generate the project again') }}\n    {%- endif -%}\n{%- endmacro -%}\n"
    )


# ---------------------------------------------------------------------------- the project


class _Writer:
    def __init__(self, model: Model, out: Path):
        self.model = model
        self.out = out
        self.files: dict[str, str] = {}
        self.data: dict[str, Any] = {}  # each YAML file's data
        name = model.path.name if model.path else "the model"
        self.header = HEADER.format(model=name)

    def add(self, rel: str, text: str, comment: str = "#") -> None:
        if comment == "--":
            head = f"-- {self.header}\n"
        elif comment == "{#":
            head = "{#- " + self.header + " -#}\n"
        else:
            head = f"# {self.header}\n"
        self.files[rel] = head + text.rstrip() + "\n"

    def yml(self, rel: str, data: Any, note: str = "") -> None:
        """A YAML file, from its data (kept in ``data`` for whoever checks it)."""
        self.data[rel] = data
        self.add(rel, (f"# {note}\n" if note else "") + _yaml(data))


def _yaml(v: Any, indent: int = 0) -> str:
    """A small YAML writer: mappings, lists and scalars (strings JSON-quoted, which YAML reads)."""
    pad = "  " * indent
    if isinstance(v, dict):
        if not v:
            return "{}"
        lines = []
        for k, x in v.items():
            key = k if _plain_key(k) else json.dumps(k)
            if isinstance(x, dict) and x:
                lines.append(f"{pad}{key}:\n{_yaml(x, indent + 1)}")
            elif isinstance(x, list) and x:
                lines.append(f"{pad}{key}:\n{_yaml(x, indent + 1)}")
            else:
                lines.append(f"{pad}{key}: {_scalar(x)}")
        return "\n".join(lines)
    if isinstance(v, list):
        if not v:
            return "[]"
        lines = []
        for x in v:
            if isinstance(x, dict) and x:
                body = _yaml(x, indent + 1)
                lines.append(f"{pad}- {body.lstrip()}")
            elif isinstance(x, list) and x:
                lines.append(f"{pad}-\n{_yaml(x, indent + 1)}")
            else:
                lines.append(f"{pad}- {_scalar(x)}")
        return "\n".join(lines)
    return pad + _scalar(v)


def _plain_key(k: str) -> bool:
    return k.replace("_", "a").replace("-", "a").replace("+", "a").isalnum()


def _scalar(x: Any) -> str:
    if isinstance(x, bool):
        return "true" if x else "false"
    if x is None:
        return "null"
    if isinstance(x, int | float):
        return repr(x)
    if isinstance(x, dict):
        return "{}"
    if isinstance(x, list):
        return "[]"
    return json.dumps(str(x), ensure_ascii=False)


def _meta(iri: str, role: str, **more: Any) -> dict[str, Any]:
    return {"meta": {"concilium": str(iri), "concilium_role": role, **more}}


def _col(name: str, iri: str, role: str, data_type: str | None = None, tests=None) -> dict:
    c: dict[str, Any] = {"name": name}
    if data_type:
        c["data_type"] = data_type
    c["config"] = _meta(iri, role)
    if tests:
        c["data_tests"] = tests
    return c


def _test(name: str, iri: str, args: dict | None = None, where: str | None = None) -> dict:
    cfg: dict[str, Any] = _meta(iri, "test")
    if where:
        cfg["where"] = where
    body: dict[str, Any] = {}
    if args:
        body["arguments"] = args
    body["config"] = cfg
    return {name: body}


def generate(
    model: Model,
    out: str | Path,
    *,
    allow_drafts: bool = False,
    data_dir: str | Path | None = None,
    seed: bool = False,
    deprecation_days: int = DEPRECATION_DAYS,
    retire: Iterable[str] = (),
    now: Any = None,
) -> dict[str, Any]:
    """Write the dbt project for ``model`` into ``out`` (see the module text). ``out`` must be
    empty, missing, or a project this function wrote before (its files are then replaced, and
    the ones no longer generated are removed). ``data_dir`` is where the source files are, as
    the project reads them (default: the model's directory, relative to ``out`` when it can
    be). With ``seed``, the source files are copied into ``seeds/`` for ``dbt seed`` instead.
    An information mart whose columns changed since the project was generated gets a new
    version beside the old one, which stays ``deprecation_days`` (``mart_versions``; ``retire``
    removes old versions now). Returns what was written and left out. ``GenerateRefused`` names
    what blocks."""
    out = Path(out)
    previous = _previous_files(out)
    if deprecation_days < 0:
        raise GenerateRefused([f"the deprecation window is {deprecation_days} days: 0 or more"])
    p = plan(model, allow_drafts=allow_drafts)
    versions, changed = mart_versions(p.model, _previous_marts(out), now=now,
                                      deprecation_days=deprecation_days, retire=retire)  # fmt: skip
    p, w = render(model, out, allow_drafts=allow_drafts, data_dir=data_dir, seed=seed,
                  versions=versions)  # fmt: skip
    m = p.model
    marker = {
        "generated_by": "concilium model generate",
        "model": m.name,
        "base": m.base,
        "drafts": p.drafts,
        "seed": seed,
        "datavault4dbt": DATAVAULT4DBT,
        "left_out": p.left_out,
        # each information mart's versions: the columns and types of each (its contract), the
        # latest, and the deprecation date of the older ones; a change adds a version
        "marts": versions,
        # how it was generated, so that the check can generate it again and compare
        "data_dir": None if data_dir is None else Path(data_dir).as_posix(),
        "files": sorted(w.files) + _shim_files(),
        # each file's content (sha256 of its text with LF line ends): a hand edit is named
        # (profiles.yml is the person's to adapt: a path, a thread count)
        "sha256": {
            rel: text_sha256(text) for rel, text in sorted(w.files.items()) if rel != "profiles.yml"
        }
        | _shim_hashes(),  # fmt: skip
    }
    out.mkdir(parents=True, exist_ok=True)
    for rel in previous - set(marker["files"]) - {MARKER}:
        f = out / rel
        if f.is_file():
            f.unlink()
    for rel, text in w.files.items():
        f = out / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8", newline="\n")
    shim_out = out / "shim" / SHIM
    if shim_out.exists():
        shutil.rmtree(shim_out)
    shutil.copytree(
        shim_dir(), shim_out, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "tools")
    )
    (out / MARKER).write_text(json.dumps(marker, indent=2) + "\n", encoding="utf-8", newline="\n")
    return {
        "out": str(out),
        "files": len(marker["files"]) + 1,
        "models": sum(1 for f in w.files if f.endswith(".sql") and f.startswith("models/")),
        "left_out": p.left_out,
        "drafts": p.drafts,
        "seeds": sum(1 for f in w.files if f.startswith("seeds/") and f.endswith(".csv")),
        "marts": {k: v["latest"] for k, v in versions.items()},
        "versions": changed,
    }


def text_sha256(text: str) -> str:
    """The sha256 of a text with LF line ends (git may write CRLF on Windows)."""
    import hashlib

    return hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()


def render(
    model: Model,
    out: str | Path,
    *,
    allow_drafts: bool = False,
    data_dir: str | Path | None = None,
    seed: bool = False,
    versions: dict[str, dict] | None = None,
) -> tuple[Plan, _Writer]:
    """The project's files (``.files``, text) and its YAML files' data (``.data``), written
    nowhere; ``generate`` writes them. ``versions``: the versions of each information mart
    (``mart_versions``; default: each at version 1, as the model gives it now)."""
    p = plan(model, allow_drafts=allow_drafts)
    w = _Writer(p.model, Path(out))
    m = p.model
    iri = _Iris(m)
    _project(w, m, data_dir, seed)
    if seed:
        _seeds(w, m, iri, data_dir)
    else:
        _sources(w, m, iri)
    _staging(w, m, iri)
    if seed:  # dbt builds a seed before the models that read its table through the source
        for rel, text in list(w.files.items()):
            if rel.startswith("models/staging/") and rel.endswith(".sql"):
                used = [x.name for x in m.sources if f"source({_q(m.name)}, {_q(x.name)})" in text]
                if used:
                    head, _, body = text.partition("\n")
                    deps = "".join(f"-- depends_on: {{{{ ref({_q(n)}) }}}}\n" for n in used)
                    w.files[rel] = f"{head}\n{deps}{body}"
    _raw_vault(w, m, iri)
    _business_vault(w, m, iri)
    _semantic(w, m)
    _reconciled(w, m, iri)
    _marts(w, m, iri, versions)
    _semantic_models(w, m, iri, versions)
    return p, w


def shim_dir() -> Path:
    """The DuckDB shim for datavault4dbt: inside the installed package, or at the repository's
    root (``dbt/``)."""
    packaged = Path(__file__).parent / "dbt" / SHIM
    if packaged.is_dir():
        return packaged
    return Path(__file__).resolve().parents[2] / "dbt" / SHIM


def _shim_files() -> list[str]:
    root = shim_dir()
    return sorted(
        f"shim/{SHIM}/{p.relative_to(root).as_posix()}"
        for p in root.rglob("*")
        if p.is_file()
        and "tools" not in p.relative_to(root).parts
        and p.suffix != ".pyc"
        and "__pycache__" not in p.parts
    )


def _shim_hashes() -> dict[str, str]:
    root = shim_dir()
    return {
        rel: text_sha256((root / Path(rel).relative_to(f"shim/{SHIM}")).read_text(encoding="utf-8"))
        for rel in _shim_files()
    }


def _previous_marts(out: Path) -> dict | None:
    """The marts' versions the project in ``out`` was generated with (its marker), if any."""
    try:
        data = json.loads((out / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    marts = data.get("marts") if isinstance(data, dict) else None
    return marts if isinstance(marts, dict) else None


def _previous_files(out: Path) -> set[str]:
    if not out.exists():
        return set()
    if not out.is_dir():
        raise GenerateRefused([f"{out} is not a directory"])
    marker = out / MARKER
    if marker.is_file():
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
            files = set(data["files"])
        except (ValueError, KeyError, TypeError):
            raise GenerateRefused([f"{marker} is not a marker this command wrote"]) from None
        if not all(isinstance(f, str) and ".." not in Path(f).parts for f in files):
            raise GenerateRefused([f"{marker} lists a file outside the project"])
        return files
    if any(out.iterdir()):
        raise GenerateRefused(
            [
                f"{out} is not empty and holds no project generated before ({MARKER}); give an "
                "empty or new directory"
            ]  # fmt: skip
        )
    return set()


def _project(w: _Writer, m: Model, data_dir: str | Path | None, seed: bool = False) -> None:
    import os

    if seed:
        data = ""  # the seeds are in the project
    elif data_dir is None:
        base = (m.base_dir or Path.cwd()).resolve()
        try:
            data = os.path.relpath(base, w.out.resolve())
        except ValueError:  # another drive
            data = str(base)
        if Path(data).parts[:3] == ("..", "..", ".."):  # far away: the absolute path
            data = str(base)
        data = Path(data).as_posix()  # forward slashes, which DuckDB reads on every system
    else:
        data = Path(data_dir).as_posix()
    project = {
        "name": m.name,
        "version": "0.1.0",
        "config-version": 2,
        "profile": m.name,
        "model-paths": ["models"],
        "seed-paths": ["seeds"],
        "macro-paths": ["macros"],
        "test-paths": ["tests"],
        "flags": {"send_anonymous_usage_stats": False, "version_check": False},
        "dispatch": [{"macro_namespace": "datavault4dbt", "search_order": [SHIM, "datavault4dbt"]}],
        "on-run-start": ["{{ concilium_attach_export() }}"],
        "vars": {
            # where the source files are, as dbt reads them (relative to where dbt runs;
            # empty when the files are seeds, in seeds/)
            "concilium_data": data,
            # a `concilium export` file; when given, models/reconciled is built from it
            "concilium_export": "",
            # when this load happened, in UTC ('YYYY-MM-DD HH:MM:SS' or a day): the raw
            # vault's load date, ldts (default: the time the run started)
            "load_time": "",
            # the day of this load: the control snapshot ends there (default: the load time's)
            "load_date": "",
            "datavault4dbt.first_day_of_week": 1,
        },
        "models": {
            m.name: {
                "staging": {"+materialized": "view", "+tags": ["vault"]},
                # insert-only: an attribute added to the model is a new column, no reload
                "raw_vault": {"+tags": ["vault"], "+on_schema_change": "append_new_columns"},
                "business_vault": {
                    "+tags": ["business_vault"],
                    "+on_schema_change": "append_new_columns",
                },
                "semantic": {"+materialized": "view", "+tags": ["semantic"]},
                # tables: a view over the attached export would not open without it
                "reconciled": {
                    "+materialized": "table",
                    "+tags": ["reconciled"],
                    "+enabled": "{{ var('concilium_export', '') != '' }}",
                },
                # information marts: views of the golden satellites and reconciled links (or
                # tables rebuilt in full), so they are on with an export only
                "marts": {
                    "+materialized": "view",
                    "+tags": ["marts"],
                    "+enabled": "{{ var('concilium_export', '') != '' }}",
                },
            }
        },
        # MetricFlow's semantic models and metrics are on the views built from the export
        "semantic-models": {m.name: {"+enabled": "{{ " + EXPORT_ON + " }}"}},
        "metrics": {m.name: {"+enabled": "{{ " + EXPORT_ON + " }}"}},
        "data_tests": {m.name: {"+store_failures": False}},
    }
    w.yml(
        "dbt_project.yml",
        project,
        "Run it from this directory: dbt deps (needs the network once), "
        + (
            "then dbt seed (the sample data in seeds/), then dbt build."
            if seed
            else "then dbt build."
        ),
    )
    profile = {
        m.name: {
            "target": "dev",
            "outputs": {
                "dev": {
                    "type": "duckdb",
                    "path": "{{ env_var('CONCILIUM_WAREHOUSE', 'warehouse.duckdb') }}",
                    "threads": 1,
                    # load times carry a time zone and snapshot times do not (phase 0)
                    "settings": {"TimeZone": "UTC"},
                }
            },
        }
    }
    w.yml("profiles.yml", (profile))
    w.add(
        ".gitignore",
        "# what dbt and concilium build write here: the warehouse, Concilium's export (the golden\n"
        "# values of every entity), dbt's target/ and logs/, and the packages dbt deps fetches\n"
        "*.duckdb\n*.duckdb.wal\ntarget/\nlogs/\ndbt_packages/\n.concilium-build/\n",
    )
    w.yml(
        "packages.yml",
        (
            {
                "packages": [
                    {"package": "ScalefreeCOM/datavault4dbt", "version": DATAVAULT4DBT},
                    {"local": f"shim/{SHIM}"},
                ]
            }
        ),
    )
    w.add("macros/concilium_rules.sql", _macros(m), "{#")
    w.add("macros/concilium_vault.sql", _vault_macros(), "{#")
    w.add(
        "macros/concilium.sql",
        """{#- Attach a `concilium export` file read-only as the database `concilium`, when
    var('concilium_export') names one. dbt reads the export, never the engine's own store. -#}
{%- macro concilium_attach_export() -%}
    {%- set path = var('concilium_export', '') -%}
    {%- if path -%}
        attach if not exists '{{ path | replace("'", "''") }}' as concilium (read_only)
    {%- else -%}
        select 1
    {%- endif -%}
{%- endmacro -%}

{#- The rows whose text does not cast to the model's datatype (the one strict cast). It selects
    no value, only a constant per row, so a failure is a count. -#}
{%- test concilium_casts(model, column_name, text_column) -%}
    select 1 as broken from {{ model }}
    where {{ text_column }} is not null and {{ column_name }} is null
{%- endtest -%}

{#- The entities with more than one current row (held now, with no business end) in a golden
    satellite: a count of entities, never a value. -#}
{%- test concilium_one_current(model, column_name) -%}
    select 1 as broken from {{ model }} where valid_to is null and business_to is null
    group by {{ column_name }} having count(*) > 1
{%- endtest -%}

{#- The rows of a model that a condition finds (a count, never a value). -#}
{%- test concilium_none(model, condition, column_name=none) -%}
    select 1 as broken from {{ model }} where {{ condition }}
{%- endtest -%}

{#- The rows of a model that share the values of `columns` (rows with one of them missing
    aside): an information mart's key, or a fact's grain. A count, never a value. -#}
{%- test concilium_unique_rows(model, columns) -%}
    select 1 as broken from {{ model }}
    where {% for c in columns %}"{{ c }}" is not null{{ ' and ' if not loop.last }}{% endfor %}
    group by {% for c in columns %}"{{ c }}"{{ ', ' if not loop.last }}{% endfor %}
    having count(*) > 1
{%- endtest -%}

{#- What one row of an element is (its one_row_per), tested on its staging: of the current
    rows (each record id's latest version), the element's rows (for a satellite or a
    relationship link, the distinct `rows`; for a transaction link, each record), those with
    every column of `columns` filled and no reference to an unknown key; one row per value of
    `columns` that several rows share. A count, never a value. -#}
{%- test concilium_one_row_per(model, columns, record_id, hash_key, rows=[]) -%}
    {%- set cols = [] -%}{%- for c in columns -%}{%- do cols.append('"' ~ c ~ '"') -%}{%- endfor -%}
    {%- set ids = [] -%}{%- for c in record_id -%}{%- do ids.append('"' ~ c ~ '"') -%}{%- endfor -%}
    {%- set kept = [] -%}{%- for c in rows -%}{%- do kept.append('"' ~ c ~ '"') -%}{%- endfor -%}
    {%- set ghosts = "@GHOST_KEYS@" -%}
    with current_rows as (
        select * from {{ model }}
        qualify row_number() over (partition by {{ ids | join(', ') }}
                                   order by ldts desc, "{{ hash_key }}") = 1
    ), element_rows as (
        select {{ ('distinct ' ~ (kept | join(', '))) if kept else '*' }} from current_rows
    )
    select 1 as broken from element_rows
    where {% for c in cols %}{{ c }} is not null and cast({{ c }} as varchar) not in {{ ghosts }}
          {{- ' and ' if not loop.last }}{% endfor %}
    group by {{ cols | join(', ') }}
    having count(*) > 1
{%- endtest -%}
""".replace("@GHOST_KEYS@", f"('{UNKNOWN_KEY}', '{ERROR_KEY}')"),
        "{#",
    )


def _vault_macros() -> str:
    """``macros/concilium_vault.sql``: the raw vault's load time, a satellite's new versions and
    the point-in-time table on business time (issue #34)."""
    return """{#- The load time of this run, the raw vault's load date (issue #34): var('load_time')
    ('YYYY-MM-DD HH:MM:SS[.ffffff]' or a day, in UTC), else the time the run started (dbt's
    run_started_at, in UTC). concilium build passes one (its --load-time, else its own start). -#}
{%- macro concilium_load_time() -%}
    {%- set t = var('load_time', '') or run_started_at.strftime('%Y-%m-%d %H:%M:%S.%f') -%}
    CAST('{{ t | replace("'", "''") }}' AS TIMESTAMP)
{%- endmacro -%}

{#- The day of this load: var('load_date'), else the load time's day. -#}
{%- macro concilium_load_day() -%}
    {%- do return(var('load_date', '') or (var('load_time', '') | string)[:10]
                  or run_started_at.strftime('%Y-%m-%d')) -%}
{%- endmacro -%}

{#- A satellite's new versions, from datavault4dbt's sat_v0 (its `sql`). A source gives every
    version of its records again at each load; datavault4dbt compares only the earliest
    incoming row of a hash key with the satellite's latest, so its older versions would be
    inserted again. With the source's observed_at in the hash diff, a hash key and hash diff are
    one version: those the satellite already has are left out. -#}
{%- macro concilium_new_versions(sql, hashkey, hashdiff) -%}
    {%- if is_incremental() -%}
SELECT * FROM (
{{ sql }}
) AS concilium_new
WHERE NOT EXISTS (SELECT 1 FROM {{ this }} AS concilium_old
                  WHERE concilium_old.{{ hashkey }} = concilium_new.{{ hashkey }}
                    AND concilium_old.{{ hashdiff }} = concilium_new.{{ hashdiff }})
    {%- else -%}
{{ sql }}
    {%- endif -%}
{%- endmacro -%}

{#- The point-in-time table of a hub on business time: for each hash key, one row per range of
    business time (business_from, up to business_to) in which none of its satellites changed, with the
    hash key and load date of each satellite's row true in it (the unknown key and the
    beginning of all times before a satellite's first version). A satellite row is true from its
    `time` (the source's observed_at; its load date when the source has none) until the next
    row's; of two rows with one time, the one loaded later. `satellites`: the satellites'
    insert-only models (name), the name of their pointer columns (pointer: datavault4dbt's PIT
    names them after the satellite's view) and their time column (time). -#}
{%- macro concilium_pit_business_time(hashkey, dimension_key, satellites) -%}
    {%- set ghosts = "@GHOST_KEYS@" -%}
    {%- set beginning = datavault4dbt.string_to_timestamp(datavault4dbt.timestamp_format(),
                                                          datavault4dbt.beginning_of_all_times()) -%}
    {%- set ending = datavault4dbt.string_to_timestamp(datavault4dbt.timestamp_format(),
                                                       datavault4dbt.end_of_all_times()) -%}
WITH
{%- for s in satellites %}
sat_{{ loop.index }} AS (
    SELECT {{ hashkey }} AS hk, ldts, CAST({{ s.time }} AS TIMESTAMP) AS t,
        LEAD(CAST({{ s.time }} AS TIMESTAMP)) OVER (PARTITION BY {{ hashkey }}
                                                    ORDER BY {{ s.time }}, ldts) AS t_next
    FROM {{ ref(s.name) }}
    WHERE {{ hashkey }} NOT IN {{ ghosts }} AND {{ s.time }} IS NOT NULL
),
{%- endfor %}
changes AS (
{%- for s in satellites %}
    SELECT hk, t FROM sat_{{ loop.index }}{{ ' UNION' if not loop.last }}
{%- endfor %}
),
ranges AS (
    SELECT hk, t AS business_from, LEAD(t) OVER (PARTITION BY hk ORDER BY t) AS business_to
    FROM changes
)
SELECT
    MD5(r.hk || '||' || CAST(r.business_from AS VARCHAR)) AS {{ dimension_key }},
    r.hk AS {{ hashkey }},
    r.business_from,
    COALESCE(r.business_to, CAST({{ ending }} AS TIMESTAMP)) AS business_to
{%- for s in satellites %},
    COALESCE(sat_{{ loop.index }}.hk, '@UNKNOWN_KEY@') AS hk_{{ s.pointer }},
    COALESCE(sat_{{ loop.index }}.ldts, {{ beginning }}) AS ldts_{{ s.pointer }}
{%- endfor %}
FROM ranges AS r
{%- for s in satellites %}
LEFT JOIN sat_{{ loop.index }} ON sat_{{ loop.index }}.hk = r.hk
    AND sat_{{ loop.index }}.t <= r.business_from
    AND (sat_{{ loop.index }}.t_next IS NULL OR sat_{{ loop.index }}.t_next > r.business_from)
{%- endfor %}
{%- endmacro -%}
""".replace("@GHOST_KEYS@", f"('{UNKNOWN_KEY}', '{ERROR_KEY}')").replace(
        "@UNKNOWN_KEY@", UNKNOWN_KEY
    )


def _sources(w: _Writer, m: Model, iri: _Iris) -> None:
    tables = []
    for s in m.sources:
        name = Path(s.file).name
        loc = (
            'read_csv(\'{{ var("concilium_data") }}/' + name.replace("'", "''") + "', "
            "header = true, all_varchar = true)"
        )
        tables.append(
            {
                "name": s.name,
                "description": f"{s.file}, read as text",
                "config": {"external_location": loc, **_meta(iri.source(s.name), "source")},
            }
        )
    w.yml(
        "models/sources.yml",
        ({"version": 2, "sources": [{"name": m.name, "tables": tables}]}),
    )


def _seeds(w: _Writer, m: Model, iri: _Iris, data_dir: str | Path | None) -> None:
    """``--seed``: each source file copied into seeds/ (every column text, as read_csv's
    all_varchar), and the source pointing at the table ``dbt seed`` loads it into."""
    import csv

    base = Path(data_dir) if data_dir is not None else (m.base_dir or Path.cwd())
    seeds, tables = [], []
    for s in m.sources:
        path = base / (Path(s.file).name if data_dir is not None else s.file)
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as e:
            raise GenerateRefused(
                [f"source {s.name!r}: cannot read {path} to seed it ({e})"]
            ) from None
        header = next(csv.reader([text.splitlines()[0]])) if text.strip() else []
        if not header:
            raise GenerateRefused([f"source {s.name!r}: {path} has no header to seed"])
        w.files[f"seeds/{s.name}.csv"] = text if text.endswith("\n") else text + "\n"
        seeds.append(
            {
                "name": s.name,
                "description": f"{s.file}, copied for dbt seed; every column as text",
                "config": {
                    "column_types": {c: "VARCHAR" for c in header},
                    "quote_columns": True,
                    **_meta(iri.source(s.name), "seed"),
                },
            }
        )
        tables.append(
            {
                "name": s.name,
                "description": f"{s.file}, as dbt seed loaded it (seeds/{s.name}.csv)",
                "config": _meta(iri.source(s.name), "source"),
            }
        )
    w.yml("seeds/_seeds.yml", {"version": 2, "seeds": seeds})
    w.yml(
        "models/sources.yml",
        {
            "version": 2,
            "sources": [{"name": m.name, "schema": "{{ target.schema }}", "tables": tables}],
        },
    )


# ---------------------------------------------------------------------------- staging


def _hub_sources(m: Model, source: str) -> list[Hub]:
    return [h for h in m.hubs if source in h.sources]


def _links_from(m: Model, source: str) -> list[Link]:
    return [lk for lk in m.links if lk.source == source]


def _sats_from(m: Model, source: str) -> list[Satellite]:
    return [s for s in m.satellites if s.source == source]


def _real(s, col: str) -> str:
    """A column of the source's file (``s``): through the source's ``columns`` table for a
    name that is not plain."""
    return "s." + _qi(s.columns.get(col, col))


def _key_model(w: _Writer, m: Model, h: Hub, iri: _Iris) -> None:
    """key_<hub>: the one key that the when_key_missing columns carry in the hub's sources."""
    parts = []
    for src in h.sources:
        s = next(x for x in m.sources if x.name == src)
        keys = ", ".join(
            f"{_key_norm(_real(s, c), h, k)} AS {_qi('k_' + k)}"
            for k, c in zip(h.business_key, h.columns_in(src), strict=True)
        )
        miss = ", ".join(f"{_norm(_real(s, c))} AS {_qi('m_' + c)}" for c in h.when_key_missing)
        parts.append(f"SELECT {keys}, {miss} FROM {{{{ source({_q(m.name)}, {_q(src)}) }}}} AS s")
    ks = [_qi("k_" + k) for k in h.business_key]
    ms = [_qi("m_" + c) for c in h.when_key_missing]
    filled = " AND ".join(f"{c} IS NOT NULL" for c in ks + ms)
    sql = (
        f"-- hub {h.name}: a row without its key takes the key of the rows with the same\n"
        f"-- {', '.join(h.when_key_missing)} (the model's when_key_missing), when exactly one key has them\n"
        "WITH rows AS (\n    "
        + "\n    UNION ALL\n    ".join(parts)
        + "\n)\nSELECT "
        + ", ".join(ms)
        + ", "
        + ", ".join(f"MIN({c}) AS {c}" for c in ks)
        + f"\nFROM rows\nWHERE {filled}\nGROUP BY "
        + ", ".join(ms)
        + f"\nHAVING COUNT(DISTINCT [{', '.join(ks)}]) = 1"
    )
    w.add(f"models/staging/key_{h.name}.sql", sql, "--")


def _keys_model(w: _Writer, m: Model, h: Hub) -> None:
    """keys_<hub>: the hub's keys, in its normal form, from its sources: what a link column that
    names the hub by key, from a source that does not feed the hub, is looked up in (a key the
    hub does not have keeps the unknown key, counted, as an unresolved reference does)."""
    k = h.business_key[0]
    parts = []
    for src in h.sources:
        s = next(x for x in m.sources if x.name == src)
        c = h.columns_in(src)[0]
        parts.append(
            f"SELECT {_key_norm(_real(s, c), h, k)} AS k FROM "
            f"{{{{ source({_q(m.name)}, {_q(src)}) }}}} AS s"
        )
    w.add(
        f"models/staging/keys_{h.name}.sql",
        f"-- hub {h.name}: its keys, from its sources, for the links that name it by key\n"
        "SELECT DISTINCT k FROM (\n    " + "\n    UNION ALL\n    ".join(parts) + "\n) AS x\n"
        "WHERE k IS NOT NULL",
        "--",
    )


def _looked_up(m: Model, lk: Link, hub: Hub, col: str) -> bool:
    """A link column that names the hub by key, from a source that does not feed the hub."""
    return not lk.refers_to.get(col) and lk.source not in hub.sources


def _staging(w: _Writer, m: Model, iri: _Iris) -> None:
    hubs = {h.name: h for h in m.hubs}
    docs: list[dict] = []
    for h in m.hubs:
        if h.when_key_missing:
            _key_model(w, m, h, iri)
            cfg = {"materialized": "table", **_meta(iri.hub(h.name), "key_rule")}  # reads files
            docs.append({"name": f"key_{h.name}", "config": cfg})
    looked_up = sorted(
        {hub for lk in m.links for col, hub in zip(lk.columns, lk.hubs, strict=True)
         if _looked_up(m, lk, hubs[hub], col) and len(hubs[hub].business_key) == 1}
    )  # fmt: skip
    for h in looked_up:
        _keys_model(w, m, hubs[h])
        cfg = {"materialized": "table", **_meta(iri.hub(h), "hub_keys")}  # reads files
        docs.append({"name": f"keys_{h}", "config": cfg})
    for lk in m.links:
        for col, hub in zip(lk.columns, lk.hubs, strict=True):
            if lk.refers_to.get(col):
                _ref_model(w, m, lk, col, hubs[hub], iri)
                docs.append(
                    {
                        "name": f"ref_{lk.name}__{col}",
                        "config": _meta(_reference_iri(iri, lk, col), "reference_rule"),
                    }
                )
            elif len(hubs[hub].business_key) != 1:
                raise ConfigError(
                    f"link {lk.name!r}: column {col!r} points to hub {hub!r}, whose key has "
                    f"{len(hubs[hub].business_key)} columns; give refers_to"
                )
    for s in m.sources:
        docs += _prep(w, m, s, iri)
        docs += _stage(w, m, s, iri)
    w.yml("models/staging/_staging.yml", ({"version": 2, "models": docs}))


def _reference_iri(iri: _Iris, lk: Link, col: str) -> str:
    i = list(lk.columns).index(col) + 1
    return str(iri("link", lk.name, "reference", str(i)))


def _ref_model(w: _Writer, m: Model, lk: Link, col: str, hub: Hub, iri: _Iris) -> None:
    """ref_<link>__<column>: each value of the link column, and the key of the hub's row it
    names (refers_to: record id columns of the hub's sources); the latest version of a record
    gives its key, and a value that names rows of two keys gives none."""
    parts = []
    for t in lk.refers_to[col]:
        src, c = t.split(".")  # prep_<src> names it by its plain name
        keys = ", ".join(_qi(k) for k in hub.business_key)
        ref = f"s.{_qi(c)}"
        if lk.normalise.get(col) == "id":  # compared in the identifier normal form
            ref = _ident(ref)
        parts.append(
            f"SELECT {_q(src)} AS source, {ref} AS ref, {keys}, ldts "
            f"FROM {{{{ ref('prep_{src}') }}}} AS s"
        )
    ks = [_qi(k) for k in hub.business_key]
    sql = (
        f"-- link {lk.name}, column {col}: refers_to {', '.join(lk.refers_to[col])}\n"
        "WITH rows AS (\n    "
        + "\n    UNION ALL\n    ".join(parts)
        + "\n),\nlatest AS (\n    SELECT source, ref, "
        + ", ".join(f"ARG_MAX({k}, ldts) AS {k}" for k in ks)
        + "\n    FROM rows WHERE ref IS NOT NULL AND "
        + " AND ".join(f"{k} IS NOT NULL" for k in ks)
        + "\n    GROUP BY source, ref\n)\nSELECT ref, "
        + ", ".join(f"MIN({k}) AS {k}" for k in ks)
        + f"\nFROM latest\nGROUP BY ref\nHAVING COUNT(DISTINCT [{', '.join(ks)}]) = 1"
    )
    w.add(f"models/staging/ref_{lk.name}__{col}.sql", sql, "--")


def _prep(w: _Writer, m: Model, s, iri: _Iris) -> list[dict]:
    """prep_<source>: the source's rows, typed, keyed and resolved before staging."""
    src = f"{{{{ source({_q(m.name)}, {_q(s.name)}) }}}}"
    hubs = {h.name: h for h in m.hubs}
    cols: list[str] = []
    joins: list[str] = []
    doc_cols: list[dict] = []
    names: dict[str, str] = {}  # column: what made it (to refuse two uses of one name)

    def add(name: str, expr: str, what: str, doc: dict | None = None) -> None:
        if name.lower() in names:
            raise ConfigError(
                f"source {s.name!r}: the column {name!r} would be both {names[name.lower()]} "
                f"and {what} in its staging; rename one in the model"
            )
        names[name.lower()] = what
        cols.append(f"{expr} AS {_qi(name)}")
        if doc:
            doc_cols.append(doc)

    for c in s.record_id:
        add(c, _clean(_real(s, c)), "its record id", _col(c, iri.column(s.name, c), "record_id"))
    add("ldts", _load_time(s), "the load time", _col("ldts", iri.source(s.name), "load_time"))
    doc_cols[-1]["description"] = (
        "the load time: when this load ran (var load_time, else the run's start), one "
        "microsecond apart per row in the order of "
        + (f"its observed_at ({s.observed_at})" if s.observed_at else "its record id")
    )
    if s.observed_at:
        o_iri = iri.column(s.name, s.observed_at)
        # a row whose business time is missing or does not cast stops the build here
        add(OBSERVED_AT, _cast(_real(s, s.observed_at), "timestamp"), "its observed_at",
            _col(OBSERVED_AT, o_iri, "observed_at", tests=[_test("not_null", o_iri)]))  # fmt: skip
        doc_cols[-1]["description"] = (
            f"the business time: its observed_at ({s.observed_at}), in UTC"
        )
    held: list[str] = []
    for h in _hub_sources(m, s.name):
        k_cols = h.columns_in(s.name)
        given = [_key_norm(_real(s, c), h, k) for k, c in zip(h.business_key, k_cols, strict=True)]
        if h.when_key_missing:
            alias = f"key_{h.name}"
            missing = " OR ".join(f"{g} IS NULL" for g in given)
            on = f"({missing}) AND " + " AND ".join(
                f"{alias}.{_qi('m_' + c)} = {_norm(_real(s, c))}" for c in h.when_key_missing
            )
            joins.append(f"LEFT JOIN {{{{ ref('{alias}') }}}} AS {alias} ON {on}")
            exprs = [
                f"CASE WHEN {missing} THEN {alias}.{_qi('k_' + k)} ELSE {g} END"
                for k, g in zip(h.business_key, given, strict=True)
            ]
            add(
                f"{h.name}__key_from",
                f"CASE WHEN NOT ({missing}) THEN 'key' WHEN {alias}.{_qi('k_' + h.business_key[0])} "
                "IS NOT NULL THEN 'when_key_missing' END",
                f"how hub {h.name!r} was keyed",
                _col(f"{h.name}__key_from", iri.hub(h.name), "key_from"),
            )
        else:
            exprs = given
        for k, e in zip(h.business_key, exprs, strict=True):
            key_iri = iri("hub", h.name, "key", k)
            add(k, e, f"the key of hub {h.name!r}", _col(k, key_iri, "business_key"))
        held.append(" OR ".join(f"{_qi(k)} IS NULL" for k in h.business_key))
    for lk in _links_from(m, s.name):
        for i, (col, hub) in enumerate(zip(lk.columns, lk.hubs, strict=True), start=1):
            h = hubs[hub]
            targets = _ref_cols(lk, col, h)
            r_iri = iri("link", lk.name, "reference", str(i))
            if lk.refers_to.get(col):
                alias = f"ref_{lk.name}__{col}"
                value = (
                    _ident(_real(s, col))
                    if lk.normalise.get(col) == "id"
                    else _clean(_real(s, col))
                )
                joins.append(
                    f"LEFT JOIN {{{{ ref('{alias}') }}}} AS {alias} ON {alias}.ref = {value}"
                )
                for k, t in zip(h.business_key, targets, strict=True):
                    what = f"link {lk.name!r}'s reference"
                    add(t, f"{alias}.{_qi(k)}", what, _col(t, r_iri, "reference_key"))
            elif _looked_up(m, lk, h, col):  # the hub's key, when the hub has it
                alias = f"keys_{lk.name}__{col}"
                value = _key_norm(_real(s, col), h, h.business_key[0])
                joins.append(
                    f"LEFT JOIN {{{{ ref('keys_{hub}') }}}} AS {alias} ON {alias}.k = {value}"
                )
                add(
                    targets[0],
                    f"{alias}.k",
                    f"link {lk.name!r}'s reference",
                    _col(targets[0], r_iri, "reference_key"),
                )
            else:
                add(
                    targets[0],
                    _key_norm(_real(s, col), h, h.business_key[0]),
                    f"link {lk.name!r}'s reference",
                    _col(targets[0], r_iri, "reference_key"),
                )
    # typed attributes: satellites from this source, and the payload of its links
    typed: list[tuple[str, str, str]] = []  # (column, datatype, attribute IRI)
    for sat in _sats_from(m, s.name):
        for a, dt in sat.attributes.items():
            typed.append((a, dt, str(iri.attribute("satellite", sat.name, a))))
    for lk in _links_from(m, s.name):
        for a, dt in lk.payload.items():
            typed.append((a, dt, str(iri.attribute("link", lk.name, a))))
    seen: dict[str, str] = {}
    for a, dt, a_iri in typed:
        if a in seen:
            if seen[a] != dt:
                raise ConfigError(
                    f"source {s.name!r}: column {a!r} is {seen[a]} in one element and {dt} in "
                    "another"
                )
            continue
        seen[a] = dt
        if a in names and names[a.lower()].startswith("its record id"):
            # a record id that is also an attribute (a transaction's id): typed under its name
            idx = [c.endswith(f" AS {_qi(a)}") for c in cols].index(True)
            cols[idx] = f"{_cast(_real(s, a), dt)} AS {_qi(a)}"
            continue
        add(a, _cast(_real(s, a), dt), f"attribute {a!r}", _col(a, a_iri, "attribute"))
        if parse_datatype(dt) != "text":
            t = f"{a}__text"
            add(t, _clean(_real(s, a)), f"the text of {a!r}", _col(t, a_iri, "attribute_text"))
            # the rows whose text does not cast to the model's datatype, counted
            doc_cols[-2].setdefault("data_tests", []).append(
                _test("concilium_casts", a_iri, {"text_column": _qi(t)})
            )
    add("rsrc", _q(s.name), "the record source", _col("rsrc", iri.source(s.name), "record_source"))
    body = (
        f"-- source {s.name} ({s.file}): typed with the one strict cast, keyed in the engine's "
        "normal form,\n-- missing keys and references resolved before staging\nSELECT\n    "
        + ",\n    ".join(cols)
        + f"\nFROM {src} AS s\n"
        + "\n".join(joins)
    )
    w.add(f"models/staging/prep_{s.name}.sql", body, "--")
    docs = [
        {
            "name": f"prep_{s.name}",
            "description": f"source {s.name}, typed and keyed before staging",
            # a table: a view would read the file again, from a path relative to the project
            "config": {"materialized": "table", **_meta(iri.source(s.name), "prep")},
            "columns": doc_cols,
        }
    ]
    if held:
        cond = " OR ".join(f"({x})" for x in held)
        w.add(
            f"models/staging/held_{s.name}.sql",
            f"-- rows of source {s.name} whose hub key is missing, even after the model's rule for "
            "a missing key:\n-- held back from staging (each would hash to the unknown key), "
            f"and counted\nSELECT * FROM {{{{ ref('prep_{s.name}') }}}} WHERE {cond}",
            "--",
        )
        docs.append(
            {
                "name": f"held_{s.name}",
                "description": "rows without a hub key: not staged",
                "config": _meta(iri.source(s.name), "held"),
                "data_tests": [
                    _test(
                        "concilium_none",
                        str(iri.source(s.name)),
                        {"condition": "true"},
                    )
                ],
            }
        )
        docs[-1]["data_tests"][0]["concilium_none"]["config"]["severity"] = "warn"
    return docs


OBSERVED_AT = "observed_at"  # the source's business time, a column of staging and satellites


def _load_time(s) -> str:
    """The load date of a source's rows (issue #34): the load time (``concilium_load_time``),
    plus one microsecond per row before it in the order of the source's observed_at (then its
    record id and the rest of the row), so that each version of a record has its own load date
    and datavault4dbt orders a load's versions as the source dated them."""
    order = [_cast(_real(s, s.observed_at), "timestamp") + " NULLS FIRST"] if s.observed_at else []
    order += [_real(s, c) for c in s.record_id] + ["CAST(s AS VARCHAR)"]
    return (
        "{{ concilium_load_time() }} + (ROW_NUMBER() OVER (ORDER BY "
        + ", ".join(order)
        + ") - 1) * INTERVAL 1 MICROSECOND"
    )


def _stage(w: _Writer, m: Model, s, iri: _Iris) -> list[dict]:
    """stg_<source>: datavault4dbt's stage over prep_<source> (or over its keyed rows)."""
    hubs = {h.name: h for h in m.hubs}
    hashed: dict[str, Any] = {}
    doc_cols: list[dict] = []
    for h in _hub_sources(m, s.name):
        hashed[hub_hk(h.name)] = list(h.business_key)
        doc_cols.append(_col(hub_hk(h.name), iri.hub(h.name), "hash_key"))
    for lk in _links_from(m, s.name):
        parts: list[str] = []
        for i, (col, hub) in enumerate(zip(lk.columns, lk.hubs, strict=True), start=1):
            cols = _ref_cols(lk, col, hubs[hub])
            hk = _ref_hk(lk, col, hub, m)
            hashed.setdefault(hk, cols)
            doc_cols.append(
                _col(hk, iri("link", lk.name, "reference", str(i)), "reference_hash_key")
            )
            parts += cols
        if lk.kind == "transaction":
            parts = list(s.record_id) + parts
        hashed[link_hk(lk.name)] = parts
        doc_cols.append(_col(link_hk(lk.name), iri.link(lk.name), "hash_key"))
    # a version is its values and, when the source dates them, its observed_at
    dated = [OBSERVED_AT] if s.observed_at else []
    for sat in _sats_from(m, s.name):
        hashed[hashdiff(sat.name)] = {"is_hashdiff": True,
                                      "columns": [*sat.attributes, *dated]}  # fmt: skip
        doc_cols.append(_col(hashdiff(sat.name), iri.satellite(sat.name), "hashdiff"))
    for lk in _links_from(m, s.name):
        if lk.kind != "transaction" and lk.payload:
            hashed[hashdiff(lk.name)] = {"is_hashdiff": True, "columns": [*lk.payload, *dated]}
            doc_cols.append(_col(hashdiff(lk.name), iri.link(lk.name), "hashdiff"))
    if not hashed:
        return []
    source_model = f"prep_{s.name}"
    if _hub_sources(m, s.name):
        source_model = f"keyed_{s.name}"
        cond = " AND ".join(
            f"{_qi(k)} IS NOT NULL" for h in _hub_sources(m, s.name) for k in h.business_key
        )
        w.add(
            f"models/staging/keyed_{s.name}.sql",
            f"-- the rows of source {s.name} that have every hub key (the others: held_{s.name})\n"
            f"SELECT * FROM {{{{ ref('prep_{s.name}') }}}} WHERE {cond}",
            "--",
        )
    meta = {
        "source_model": source_model,
        "ldts": "ldts",
        "rsrc": "rsrc",
        "hashed_columns": hashed,
    }
    w.add(
        f"models/staging/stg_{s.name}.sql",
        "{%- set yaml_metadata -%}\n" + _yaml(meta) + "\n{%- endset -%}\n"
        "{{ datavault4dbt.stage(yaml_metadata=yaml_metadata) }}",
        "{#",
    )
    docs = [
        {
            "name": f"stg_{s.name}",
            "description": f"datavault4dbt's stage of source {s.name}",
            "config": _meta(iri.source(s.name), "stage"),
            "columns": doc_cols,
        }
    ]
    grains = [grain_test(m, e, iri) for e in (*_links_from(m, s.name), *_sats_from(m, s.name))
              if e.one_row_per]  # fmt: skip
    if grains:
        docs[0]["data_tests"] = grains
    if source_model != f"prep_{s.name}":
        docs.append({"name": source_model, "config": _meta(iri.source(s.name), "keyed")})
    return docs


# ---------------------------------------------------------------------------- row grain

GRAIN_TEST = "concilium_one_row_per"


def _kind(e: Link | Satellite) -> str:
    return "link" if isinstance(e, Link) else "satellite"


def _element_key(m: Model, e: Link | Satellite) -> str:
    """The hash key of the element's rows in staging: a link's, or a satellite's parent's."""
    if isinstance(e, Link):
        return link_hk(e.name)
    return hub_hk(e.parent) if e.parent in {h.name for h in m.hubs} else link_hk(e.parent)


def grain_columns(m: Model, e: Link | Satellite) -> list[str]:
    """The staging columns of what one row of ``e`` is (its ``one_row_per``): the hash key of
    each hub reference (of the parent, for a satellite) and each degenerate column."""
    out = []
    for part in row_grain(e):
        if part.kind == "reference":
            lk = e
            out.append(_ref_hk(lk, lk.columns[part.position - 1], lk.hubs[part.position - 1], m))
        elif part.kind == "parent":
            out.append(_element_key(m, e))
        else:
            out.append(part.name)
    return out


def grain_test_name(e: Link | Satellite) -> str:
    return f"{_kind(e)}_{e.name}_one_row_per_" + "_".join(e.one_row_per)


def grain_test(m: Model, e: Link | Satellite, iri: _Iris) -> dict:
    """The data test of what one row of ``e`` is, on its source's staging (``concilium_one_row_
    per``): among the current rows, no two rows of ``e`` share its ``one_row_per``."""
    src = next(x for x in m.sources if x.name == e.source)
    if isinstance(e, Link):
        e_iri = iri.link(e.name)
        refs = [_ref_hk(e, c, h, m) for c, h in zip(e.columns, e.hubs, strict=True)]
        # a relationship link's rows are its distinct references (and its satellite's payload);
        # a transaction link's are its records (its hash key has the record id)
        rows = [] if e.kind == "transaction" else [*dict.fromkeys(refs), *e.payload]
    else:
        e_iri = iri.satellite(e.name)
        rows = [_element_key(m, e), *e.attributes]
    hk = _element_key(m, e)
    cfg: dict[str, Any] = _meta(
        e_iri, "row_grain",
        concilium_element=f"{_kind(e)} {e.name!r}",
        concilium_one_row_per=list(e.one_row_per),
    )  # fmt: skip
    cfg["where"] = NOT_GHOST.format(col=hk)
    args: dict[str, Any] = {"columns": grain_columns(m, e), "record_id": list(src.record_id),
                            "hash_key": hk}  # fmt: skip
    if rows:
        args["rows"] = rows
    return {GRAIN_TEST: {"name": grain_test_name(e), "arguments": args, "config": cfg}}


# ---------------------------------------------------------------------------- raw vault

HASH_TYPE = "VARCHAR"  # datavault4dbt's hash keys on DuckDB (MD5 as text)
LDTS_TYPE = "TIMESTAMP WITH TIME ZONE"  # datavault4dbt's load times carry a time zone
RSRC_TYPE = "VARCHAR"


def _vault_cols(e_iri, src_iri=None) -> list[dict]:
    return [
        _col("ldts", e_iri, "load_time", LDTS_TYPE),
        _col("rsrc", src_iri or e_iri, "record_source", RSRC_TYPE),
    ]


def _raw_vault(w: _Writer, m: Model, iri: _Iris) -> None:
    hubs = {h.name: h for h in m.hubs}
    docs: list[dict] = []
    for h in m.hubs:
        hk = hub_hk(h.name)
        meta = {
            "hashkey": hk,
            "business_keys": list(h.business_key),
            # rsrc_static: datavault4dbt's high-water mark per source (its record source)
            "source_models": [{"name": f"stg_{s}", "rsrc_static": s} for s in h.sources],
        }
        w.add(
            f"models/raw_vault/{hub_model(h.name)}.sql",
            f"-- hub {h.name}, keyed by {', '.join(h.business_key)} in the engine's normal form\n"
            "{{ config(materialized='incremental') }}\n"
            "{%- set yaml_metadata -%}\n" + _yaml(meta) + "\n{%- endset -%}\n"
            "{{ datavault4dbt.hub(yaml_metadata=yaml_metadata) }}",
            "--",
        )
        h_iri = iri.hub(h.name)
        cols = [
            _col(
                hk, h_iri, "hash_key", HASH_TYPE, [_test("unique", h_iri), _test("not_null", h_iri)]
            )
        ]
        cols += [
            _col(k, iri("hub", h.name, "key", k), "business_key", "VARCHAR") for k in h.business_key
        ]
        cols += _vault_cols(h_iri)
        docs.append(_contracted(hub_model(h.name), h_iri, "hub", cols))
    for lk in m.links:
        l_iri = iri.link(lk.name)
        fks = []
        cols = [
            _col(
                link_hk(lk.name),
                l_iri,
                "hash_key",
                HASH_TYPE,
                [_test("unique", l_iri), _test("not_null", l_iri)],
            )
        ]
        depends = []
        for i, (col, hub) in enumerate(zip(lk.columns, lk.hubs, strict=True), start=1):
            hk = _ref_hk(lk, col, hub, m)
            fks.append(hk)
            r_iri = iri("link", lk.name, "reference", str(i))
            depends.append(hub_model(hub))
            cols.append(
                _col(
                    hk,
                    r_iri,
                    "reference_hash_key",
                    HASH_TYPE,
                    [
                        _test("not_null", r_iri),
                        _test(
                            "relationships",
                            r_iri,
                            {"to": f"ref('{hub_model(hub)}')", "field": hub_hk(hub)},
                            where=f"{hk} <> '{UNKNOWN_KEY}'",
                        ),
                        _unresolved_test(r_iri, hk, link_hk(lk.name)),
                    ],
                )
            )
        meta: dict[str, Any] = {
            "link_hashkey": link_hk(lk.name),
            "foreign_hashkeys": fks,
            "source_models": f"stg_{lk.source}",
        }
        if lk.kind == "transaction":
            meta["payload"] = list(lk.payload)
            for a, dt in lk.payload.items():
                cols.append(_col(a, iri.attribute("link", lk.name, a), "attribute", sql_type(dt)))
            macro = "nh_link"
        else:
            macro = "link"
        cols += _vault_cols(l_iri, iri.source(lk.source))
        dep = "\n".join(f"-- depends_on: {{{{ ref('{d}') }}}}" for d in sorted(set(depends)))
        w.add(
            f"models/raw_vault/{link_model(lk)}.sql",
            f"-- {lk.kind} link {lk.name}: {', '.join(lk.hubs)}, from {lk.source}\n{dep}\n"
            "{{ config(materialized='incremental') }}\n"
            "{%- set yaml_metadata -%}\n" + _yaml(meta) + "\n{%- endset -%}\n"
            f"{{{{ datavault4dbt.{macro}(yaml_metadata=yaml_metadata) }}}}",
            "--",
        )
        docs.append(_contracted(link_model(lk), l_iri, "link", cols))
        if lk.kind != "transaction" and lk.payload:
            docs += _satellite(
                w, m, iri, f"{lk.name}", link_hk(lk.name), link_model(lk), lk.source,
                lk.payload, iri.link(lk.name), "link",
            )  # fmt: skip
    for sat in m.satellites:
        if sat.parent in hubs:
            parent_hk, parent_model = hub_hk(sat.parent), hub_model(sat.parent)
        else:
            lk = next(x for x in m.links if x.name == sat.parent)
            parent_hk, parent_model = link_hk(lk.name), link_model(lk)
        docs += _satellite(
            w, m, iri, sat.name, parent_hk, parent_model, sat.source, sat.attributes,
            iri.satellite(sat.name), "satellite",
        )  # fmt: skip
    _check_tests(m, iri, docs)
    w.yml("models/raw_vault/_raw_vault.yml", ({"version": 2, "models": docs}))


def _unresolved_test(r_iri, hk: str, link_key: str) -> dict:
    """A link row whose reference found no key (the unknown key): counted, as a warning (the
    link's own ghost records aside)."""
    cond = f"{hk} = '{UNKNOWN_KEY}' AND {NOT_GHOST.format(col=link_key)}"
    t = _test("concilium_none", r_iri, {"condition": cond})
    t["concilium_none"]["config"]["severity"] = "warn"
    return t


def _contracted(name: str, e_iri, role: str, cols: list[dict]) -> dict:
    return {
        "name": name,
        "config": {"contract": {"enforced": True}, **_meta(e_iri, role)},
        "columns": cols,
    }


def _satellite(
    w: _Writer, m: Model, iri: _Iris, name: str, parent_hk: str, parent_model: str,
    source: str, attributes: dict[str, str], s_iri, kind: str,
) -> list[dict]:  # fmt: skip
    v0 = sat_model(name)
    hd = hashdiff(name)
    src = next(x for x in m.sources if x.name == source)
    dated = [OBSERVED_AT] if src.observed_at else []  # the business time, in the payload
    meta = {
        "parent_hashkey": parent_hk,
        "src_hashdiff": hd,
        "src_payload": [*attributes, *dated],
        "source_model": f"stg_{source}",
    }
    sat_v0 = "datavault4dbt.sat_v0(yaml_metadata=yaml_metadata)"
    if dated:  # each version the source dates, once (concilium_new_versions)
        sat_v0 = f"concilium_new_versions({sat_v0}, {_q(parent_hk)}, {_q(hd)})"
    w.add(
        f"models/raw_vault/{v0}.sql",
        f"-- satellite {name} of {parent_model}, from {source}: insert-only, a new row when its "
        + ("values or observed_at change" if dated else "values change")
        + f"\n-- depends_on: {{{{ ref('{parent_model}') }}}}\n"
        "{{ config(materialized='incremental') }}\n"
        "{%- set yaml_metadata -%}\n" + _yaml(meta) + "\n{%- endset -%}\n"
        "{{ " + sat_v0 + " }}",
        "--",
    )
    cols = [
        _col(
            parent_hk,
            s_iri,
            "parent_hash_key",
            HASH_TYPE,
            [
                _test("not_null", s_iri),
                _test(
                    "relationships",
                    s_iri,
                    {"to": f"ref('{parent_model}')", "field": parent_hk},
                    where=NOT_GHOST.format(col=parent_hk),
                ),
            ],
        ),
        _col(hd, s_iri, "hashdiff", HASH_TYPE),
    ]
    owner = "satellite" if kind == "satellite" else "link"
    cols += [
        _col(a, iri.attribute(owner, name, a), "attribute", sql_type(dt))
        for a, dt in attributes.items()
    ]
    if dated:  # an old vault's rows (before issue #34) have none: counted
        o_iri = iri.column(source, src.observed_at)
        # datavault4dbt's stage gives a timestamp a time zone (UTC), as the load date
        cols.append(_col(OBSERVED_AT, o_iri, "observed_at", LDTS_TYPE, [
            _test("not_null", o_iri, where=NOT_GHOST.format(col=parent_hk))
        ]))  # fmt: skip
    cols += _vault_cols(s_iri, iri.source(source))
    v1 = f"sat_{name}"
    meta1 = {"sat_v0": v0, "hashkey": parent_hk, "hashdiff": hd, "add_is_current_flag": True}
    w.add(
        f"models/raw_vault/{v1}.sql",
        f"-- satellite {name} with load end dates (datavault4dbt's sat v1)\n"
        "{{ config(materialized='view') }}\n"
        "{%- set yaml_metadata -%}\n" + _yaml(meta1) + "\n{%- endset -%}\n"
        "{{ datavault4dbt.sat_v1(yaml_metadata=yaml_metadata) }}",
        "--",
    )
    return [
        _contracted(v0, s_iri, kind if kind == "satellite" else "link_satellite", cols),
        {"name": v1, "config": _meta(s_iri, "satellite_v1")},
    ]


def _check_tests(m: Model, iri: _Iris, docs: list[dict]) -> None:
    """[[checks]] as data tests on the vault column of each target attribute (ghost records
    left out)."""
    by_model = {d["name"]: d for d in docs}
    links = {lk.name: lk for lk in m.links}
    for c in m.checks:
        owner, attr = c.target.split(".")
        if owner in links and attr in links[owner].payload:
            lk = links[owner]
            model = link_model(lk) if lk.kind == "transaction" else sat_model(lk.name)
            hk = link_hk(lk.name)
        else:
            sat = next(s for s in m.satellites if s.name == owner)
            model = sat_model(owner)
            hk = (
                hub_hk(sat.parent)
                if sat.parent in {h.name for h in m.hubs}
                else link_hk(sat.parent)
            )
        col = next(x for x in by_model[model]["columns"] if x["name"] == attr)
        c_iri = str(iri("check", c.target))
        where = NOT_GHOST.format(col=hk)
        tests = col.setdefault("data_tests", [])
        if c.required:
            tests.append(_test("not_null", c_iri, where=where))
        if c.unique and not _unique_on_current(m, owner, attr):
            tests.append(_test("unique", c_iri, where=where))
        if c.values:
            tests.append(_test("accepted_values", c_iri, {"values": list(c.values)}, where=where))


def _unique_on_current(m: Model, owner: str, attr: str) -> bool:
    """A ``unique`` check on a payload column of a transaction link with reconciled rows is a
    test on ``<link>_entities`` (one row per record id, the source as it is now), not on the
    insert-only link, which keeps every version a source gave (a corrected row is a second row
    of the same record id)."""
    lk = next((x for x in m.links if x.name == owner), None)
    return bool(lk and lk.kind == "transaction" and attr in lk.payload and _reconciled_link(m, lk))


# ---------------------------------------------------------------------------- business vault


def _business_vault(w: _Writer, m: Model, iri: _Iris) -> None:
    golden = _golden(w, m, iri)
    if not m.pits:
        w.yml("models/business_vault/_business_vault.yml", ({"version": 2, "models": golden}))
        return
    hubs = {h.name: h for h in m.hubs}
    stages = sorted({f"stg_{s}" for p in m.pits for s in hubs[p.hub].sources})
    # the stages' own ghost records (year 1 and 8888) aside
    union = " ~ ' UNION ALL ' ~ ".join(
        f"'SELECT MIN(ldts) AS t FROM ' ~ ref('{s}') ~ ' WHERE YEAR(ldts) BETWEEN 1900 AND 8000'"
        for s in stages
    )
    deps = "\n".join(f"-- depends_on: {{{{ ref('{s}') }}}}" for s in stages)
    w.add(
        "models/business_vault/control_snap_v0.sql",
        "-- daily snapshots, from the first load time to the day of this load (var load_date, or "
        "the load time's day):\n-- an incremental point-in-time table never recomputes a "
        "snapshot it already has, so none is made\n-- past the load\n" + deps + "\n"
        "{{ config(materialized='incremental') }}\n"
        "{%- set start = '2000-01-01' -%}\n"
        "{%- if execute and not is_incremental() -%}\n"
        '    {%- set first = "SELECT CAST(CAST(MIN(t) AS DATE) AS VARCHAR) FROM (" ~ '
        + union
        + ' ~ ") u" -%}\n'
        "    {%- set found = run_query(first).columns[0].values()[0] -%}\n"
        "    {%- if found -%}{%- set start = found -%}{%- endif -%}\n"
        "{%- endif -%}\n"
        "{%- set end = concilium_load_day() -%}\n"
        "{%- set yaml_metadata -%}\n"
        "start_date: '{{ start }}'\ndaily_snapshot_time: '00:00:00'\nend_date: '{{ end }}'\n"
        "{%- endset -%}\n"
        "{{ datavault4dbt.control_snap_v0(yaml_metadata=yaml_metadata) }}",
        "--",
    )
    w.add(
        "models/business_vault/control_snap_v1.sql",
        "{{ config(materialized='view') }}\n{%- set yaml_metadata -%}\n"
        + _yaml({"control_snap_v0": "control_snap_v0", "log_logic": {"daily": {"forever": True}}})
        + "\n{%- endset -%}\n{{ datavault4dbt.control_snap_v1(yaml_metadata=yaml_metadata) }}",
        "--",
    )
    # one control snapshot serves every point-in-time table; it implements the first one
    first = iri("pit", m.pits[0].hub)
    docs: list[dict] = [
        {"name": "control_snap_v0", "config": _meta(first, "control_snapshot")},
        {"name": "control_snap_v1", "config": _meta(first, "control_snapshot")},
    ]
    sources = {s.name: s for s in m.sources}
    for p in m.pits:
        p_iri = iri("pit", p.hub)
        meta = {
            "tracked_entity": hub_model(p.hub),
            "hashkey": hub_hk(p.hub),
            "sat_names": [f"sat_{s.name}" for s in m.satellites if s.parent == p.hub],
            "snapshot_relation": "control_snap_v1",
            "snapshot_trigger_column": "is_active",
            "dimension_key": f"hk_{p.hub}_d",
            "pit_type": "!regular_pit",
            "custom_rsrc": f"pit_{p.hub}",
        }
        w.add(
            f"models/business_vault/pit_{p.hub}.sql",
            f"-- point-in-time table of hub {p.hub} on load time: at each daily snapshot, the row "
            "of each of its\n-- satellites the warehouse had loaded (what it knew then)\n"
            "{{ config(materialized='incremental',\n"
            "          post_hook=\"{{ datavault4dbt.clean_up_pit('control_snap_v1') }}\") }}\n"
            "{%- set yaml_metadata -%}\n" + _yaml(meta) + "\n{%- endset -%}\n"
            "{{ datavault4dbt.pit(yaml_metadata=yaml_metadata) }}",
            "--",
        )
        dk = f"hk_{p.hub}_d"
        tests = [_test("unique", p_iri), _test("not_null", p_iri)]
        docs.append(
            {
                "name": f"pit_{p.hub}",
                "config": {
                    "materialized": "incremental",
                    **_meta(p_iri, "pit", concilium_time=LOAD_TIME),
                },
                "columns": [_col(dk, p_iri, "dimension_key", tests=tests)],
            }
        )
        docs.append(_pit_business(w, m, p, p_iri, sources))
    w.yml("models/business_vault/_business_vault.yml", ({"version": 2, "models": docs + golden}))


LOAD_TIME = "load_time"  # what the warehouse had loaded (processing time): ldts
BUSINESS_TIME = "business_time"  # what was true, as the sources date it: observed_at


def pit_business_model(hub: str) -> str:
    """The point-in-time table of a hub on business time."""
    return f"pit_{hub}_business"


def _pit_business(w: _Writer, m: Model, p, p_iri, sources: dict) -> dict:
    """``pit_<hub>_business``: the hub's point-in-time table on business time, Concilium's
    own (``concilium_pit_business_time``; datavault4dbt's PIT has no business date), rebuilt at
    each build: a late or back-dated row changes the past."""
    hk = hub_hk(p.hub)
    sats = [
        {"name": sat_model(s.name), "pointer": f"sat_{s.name}",
         "time": OBSERVED_AT if sources[s.source].observed_at else "ldts"}
        for s in m.satellites if s.parent == p.hub
    ]  # fmt: skip
    dk = f"hk_{p.hub}_d"
    name = pit_business_model(p.hub)
    w.add(
        f"models/business_vault/{name}.sql",
        f"-- point-in-time table of hub {p.hub} on business time: each range of business time "
        "(business_from, business_to)\n-- in which none of its satellites changed, with the row of "
        "each true in it (from the sources'\n-- observed_at; a source without one: its load "
        "time)\n"
        + "".join(f"-- depends_on: {{{{ ref('{s['name']}') }}}}\n" for s in sats)
        + "{% set satellites -%}\n"
        + _yaml({"satellites": sats})
        + "\n{%- endset -%}\n"
        f"{{{{ concilium_pit_business_time({_q(hk)}, {_q(dk)}, "
        "fromyaml(satellites)['satellites']) }}",
        "--",
    )
    cols = [
        _col(dk, p_iri, "dimension_key", tests=[_test("unique", p_iri), _test("not_null", p_iri)]),
        _col(hk, p_iri, "hash_key", tests=[_test("not_null", p_iri)]),
        _col("business_from", p_iri, "business_from", tests=[_test("not_null", p_iri)]),
        _col("business_to", p_iri, "business_to", tests=[_test("not_null", p_iri)]),
    ]
    cfg = {"materialized": "table", **_meta(p_iri, "pit", concilium_time=BUSINESS_TIME)}
    return {"name": name, "config": cfg, "columns": cols}


# ---------------------------------------------------------------------------- semantic, reconciled


def _semantic(w: _Writer, m: Model) -> None:
    """MetricFlow's time spine (the semantic models are on the information marts)."""
    w.add(
        "models/semantic/metricflow_time_spine.sql",
        "-- MetricFlow's time spine\n"
        "{{ config(materialized='table') }}\n"
        "SELECT CAST(d AS DATE) AS date_day FROM generate_series(DATE '2000-01-01', "
        "DATE '2040-12-31', INTERVAL 1 DAY) AS t(d)",
        "--",
    )
    doc = {
        "name": "metricflow_time_spine",
        "config": _meta(m.base, "time_spine"),
        "time_spine": {"standard_granularity_column": "date_day"},
        "columns": [
            {"name": "date_day", "granularity": "day", "config": _meta(m.base, "time_spine")}
        ],
    }
    w.yml("models/semantic/_semantic.yml", {"version": 2, "models": [doc]})


# ---------------------------------------------------------------------------- from the export


def golden_model(h: str) -> str:
    """The golden satellite of a hub, in the business vault."""
    return f"sat_{h}_golden"


def golden_layout(m: Model, h: Hub) -> list[tuple[str, str]]:
    """The columns of a hub's golden satellite (the export's ``<hub>__golden_current``) and
    their SQL types: the engine's own layout (``sql.golden_layout``) of the hub's type."""
    from .config import EntityType
    from .model_store import entity_definitions
    from .sql import golden_layout as layout

    return layout(EntityType.from_dict(entity_definitions(m)[h.name]))


def _hub_attributes(m: Model, h: Hub) -> dict[str, str]:
    """A hub's reconciled attributes (its satellites', or its key when it has none) and their
    datatypes, as its golden satellite holds them."""
    out: dict[str, str] = {}
    for s in m.satellites:
        if s.parent == h.name:
            for a, dt in s.attributes.items():
                out.setdefault(a, dt)
    return out or {k: "text" for k in h.business_key}


def _export_tables(m: Model, iri: _Iris) -> list[dict]:
    """The tables of a `concilium export` the project reads (the dbt source ``concilium``)."""
    tables = []
    for h in m.hubs:
        for t, role in (("golden_current", "export"), ("entity_ids", "export"),
                        ("aliases", "export")):  # fmt: skip
            tables.append({"name": f"{h.name}__{t}", "config": _meta(iri.hub(h.name), role)})
        if _crosswalk_possible(m, h):  # each record's entity, for the key crosswalk
            tables.append(
                {"name": f"{h.name}__entities", "config": _meta(iri.hub(h.name), "export")}
            )
    for lk in m.links:
        if _reconciled_link(m, lk):
            tables.append(
                {"name": f"{lk.name}__references", "config": _meta(iri.link(lk.name), "export")}
            )
    return tables


def _golden(w: _Writer, m: Model, iri: _Iris) -> list[dict]:
    """``sat_<hub>_golden``: each hub's golden satellite from the export, keyed by stable entity
    id, with its history in two times (``valid_from``, ``valid_to``: processing time, when
    Concilium held each row; ``business_from``, ``business_to``: business time, when it was true
    at the sources, ``sql.golden_layout``) and the records behind each value; a table, so that
    the semantic layer reads it without the export attached."""
    docs = []
    for h in m.hubs:
        h_iri = iri.hub(h.name)
        layout = golden_layout(m, h)
        attrs = _hub_attributes(m, h)
        cols_sql = ",\n    ".join(_qi(c) for c, _ in layout)
        w.add(
            f"models/business_vault/{golden_model(h.name)}.sql",
            f"-- the golden satellite of hub {h.name}: Concilium's reconciled values, by stable "
            "entity id, with\n-- when Concilium held each (valid_from, valid_to: processing time), "
            "when it was true at the\n-- sources (business_from, business_to: business time) and "
            "the records behind it (from a `concilium export`)\n"
            f"{{{{ config(materialized='table', enabled={EXPORT_ON}) }}}}\n"
            f"SELECT {cols_sql}\nFROM {{{{ source('concilium', '{h.name}__golden_current') }}}}",
            "--",
        )
        cols = []
        for c, t in layout:
            if c == "entity_id":
                one = _test("concilium_one_current", h_iri)
                cols.append(_col(c, h_iri, "entity_id", t, [_test("not_null", h_iri), one]))
            elif c == "valid_from":
                cols.append(_col(c, h_iri, "valid_from", t, [_test("not_null", h_iri)]))
            elif c in ("valid_to", *BUSINESS_TIMES):
                cols.append(_col(c, h_iri, c, t))
            elif c in attrs:
                cols.append(_col(c, h_iri, "golden_value", t))
            elif c.endswith("__records"):
                cols.append(_col(c, h_iri, "golden_records", t))
            else:
                cols.append(_col(c, h_iri, "golden_status", t))
        docs.append(_contracted(golden_model(h.name), h_iri, "golden_satellite", cols))
    return docs


def _reconciled(w: _Writer, m: Model, iri: _Iris) -> None:
    """From the export: each link's rows with the stable entity ids of the hubs they point to
    (``<link>_entities``, from ``<link>__references``: record_id is the link source's record
    id, field its column), and each hub's stable ids (``<hub>_ids``: every id Concilium gave,
    and the one that holds its records now)."""
    docs: list[dict] = []
    for h in m.hubs:
        h_iri = iri.hub(h.name)
        src = f"{{{{ source('concilium', '{h.name}__"
        w.add(
            f"models/reconciled/{h.name}_ids.sql",
            f"-- hub {h.name}: every stable entity id Concilium gave (origin: new or split, with "
            "the id it split from),\n-- and the id that holds its records now (current_id: "
            "itself, or the id that absorbed it in a merge)\n"
            "SELECT r.entity_id, r.origin, r.parent, r.created_at,\n"
            "    COALESCE(a.entity_id, r.entity_id) AS current_id\n"
            f"FROM {src}entity_ids') }}}} AS r\n"
            f"LEFT JOIN {src}aliases') }}}} AS a ON a.alias_id = r.entity_id",
            "--",
        )
        tests = [_test("unique", h_iri), _test("not_null", h_iri)]
        docs.append(
            {
                "name": f"{h.name}_ids",
                "config": _meta(h_iri, "entity_ids"),
                "columns": [
                    _col("entity_id", h_iri, "entity_id", tests=tests),
                    _col("current_id", h_iri, "current_id", tests=[_test("not_null", h_iri)]),
                ],
            }
        )
    for lk in m.links:
        if not _reconciled_link(m, lk):
            continue
        s = next(x for x in m.sources if x.name == lk.source)
        rid = s.record_id[0]
        hk = _qi(link_hk(lk.name))
        cols = [f"l.{hk}", f"s.{_qi(rid)}", "l.ldts AS loaded_at"]
        joins = []
        doc_cols = []
        for i, col in enumerate(lk.columns, start=1):
            a = f"r{i}"
            joins.append(
                f"LEFT JOIN {{{{ source('concilium', '{lk.name}__references') }}}} AS {a} "
                f"ON {a}.record_id = s.{_qi(rid)} AND {a}.field = {_q(col)}"
            )
            cols.append(f"{a}.entity_id AS {_qi(col + '__entity_id')}")
            r_iri = iri("link", lk.name, "reference", str(i))
            doc_cols.append(
                _col(
                    f"{col}__entity_id",
                    r_iri,
                    "entity_id",
                    tests=[_unresolved_entity_test(r_iri, f"{col}__entity_id")],
                )
            )
        if lk.kind == "transaction":
            for a in lk.payload:
                if a != rid:
                    cols.append(f"l.{_qi(a)}")
                tests = [
                    _test("unique", iri("check", c.target))
                    for c in m.checks
                    if c.unique and c.target == f"{lk.name}.{a}"
                ]
                doc_cols.append(_col(a, iri.attribute("link", lk.name, a), "payload", tests=tests))
        w.add(
            f"models/reconciled/{lk.name}_entities.sql",
            f"-- link {lk.name}: one row per record id of {lk.source}, as the source has it now "
            "(its latest version),\n-- with the stable entity id of each hub it points to, as "
            "Concilium resolved it (a merge or a split\n-- moves the row with nothing recomputed "
            "here). The link itself keeps every version it was given.\n"
            f"WITH current_rows AS (\n    SELECT * FROM {{{{ ref('stg_{lk.source}') }}}}\n"
            f"    WHERE {NOT_GHOST.format(col=hk)}\n"
            f"    QUALIFY ROW_NUMBER() OVER (PARTITION BY {_qi(rid)} ORDER BY ldts DESC, {hk}) = 1"
            "\n)\nSELECT "
            + ",\n    ".join(cols)
            + f"\nFROM current_rows AS s\nJOIN {{{{ ref('{link_model(lk)}') }}}} AS l ON l.{hk} = "
            f"s.{hk}\n" + "\n".join(joins),
            "--",
        )
        docs.append(
            {
                "name": f"{lk.name}_entities",
                "config": _meta(iri.link(lk.name), "reconciled_link"),
                "columns": doc_cols,
            }
        )
    for h in m.hubs:
        if _crosswalk_possible(m, h):
            docs.append(_key_crosswalk(w, m, h, iri))
        if _key_model_needed(m, h):
            docs.append(_business_key(w, m, h, iri))
    w.yml(
        "models/reconciled/_reconciled.yml",
        (
            {
                "version": 2,
                "sources": [
                    {
                        "name": "concilium",
                        "database": "concilium",
                        "schema": "main",
                        "description": "a `concilium export` file, attached read-only",
                        "config": {"enabled": "{{ " + EXPORT_ON + " }}", **_meta(m.base, "export")},
                        "tables": _export_tables(m, iri),
                    }
                ],
                "models": docs,
            }
        ),
    )


# ---------------------------------------------------------------------------- semantic layer

# the model's aggregations as MetricFlow's
MF_AGG = {"count": "count", "count_distinct": "count_distinct", "sum": "sum",
          "average": "average", "min": "min", "max": "max", "median": "median",
          "sum_boolean": "sum_boolean"}  # fmt: skip
SEMANTIC = "models/semantic/_semantic_models.yml"  # MetricFlow's semantic models and metrics


def metric_fact(m: Model, mt) -> Fact | None:
    """The fact a metric's measure is in: the first fact of its link (in the model's order)
    that projects its column and its time, by name. None for a metric on a satellite, or when
    no fact of its link projects them (the model shapes refuse that)."""
    if mt.of_kind != "link":
        return None
    for f in m.facts:
        names = {c.rpartition(".")[2] for c in f.columns if "." not in c}
        if f.link == mt.of and mt.column in names and (mt.time is None or mt.time in names):
            return f
    return None


def _measure_owner(m: Model, mt) -> str:
    """What a metric's measure is named after: its link (the fact's semantic model holds it)."""
    if mt.of_kind == "link":
        return mt.of
    return next((s.parent for s in m.satellites if s.name == mt.of), mt.of)


def _measure_time(mt) -> str:
    return mt.time or ""


def measure_names(m: Model) -> dict[str, str]:
    """The MetricFlow measure of each metric, by the metric's name. A measure is one attribute's
    aggregation in time by one dimension, named ``<link>_<column>_<aggregation>``: qualified by
    the link it measures, since MetricFlow needs measure names unique across semantic models
    and two links can share a column name (issue #35; ``credit_note`` and ``accrual`` both have
    ``amount``: ``credit_note_amount_sum``, ``accrual_amount_sum``). The same column and
    aggregation in another time adds ``_by_<time>``. Metrics that measure the same attribute
    the same way in the same time share one measure. The metric names stay as the model
    declares them: they are what people query. A name that two measures would still share is
    refused by the model check (``name_collisions``)."""
    named: dict[tuple, str] = {}
    out = {}
    for mt in m.metrics:
        owner, time = _measure_owner(m, mt), _measure_time(mt)
        key = (owner, mt.of_kind, mt.of, mt.column, mt.agg, time)
        if key not in named:
            name = f"{owner}_{mt.column}_{MF_AGG.get(mt.agg, mt.agg)}"
            if any(k[:5] == key[:5] for k in named):  # this attribute, in another time
                name = f"{name}_by_{time}"
            named[key] = name
        out[mt.name] = named[key]
    return out


def _time_type(sql: str) -> bool:
    t = _norm_type(sql)
    return t == "DATE" or t.startswith("TIMESTAMP")


def dimension_roles(m: Model, d: Dimension) -> list[str]:
    """The roles other than its hub's name under which facts use a dimension (a hub a link
    joins twice: each role is the link's column): each is an entity of the dimension's
    semantic model too, so that MetricFlow joins each role column of the fact to it."""
    out: list[str] = []
    for f in m.facts:
        for r in fact_roles(m, f):
            if r.dimensions and r.dimensions[0] == d.name and r.role != d.hub and r.role not in out:
                out.append(r.role)
    return out


def semantic_dimensions(m: Model, e: Dimension | Fact, iri: _Iris | None = None
                        ) -> list[tuple[MartColumn, str]]:  # fmt: skip
    """The mart's columns that are MetricFlow dimensions of its semantic model, each with its
    type (time or categorical). A dimension's: every column but the entity id (type 2: its
    business_from and business_to are the validity window); a fact's: its text, date and timestamp
    columns (numbers are what measures aggregate), not its role columns (entities). A mart
    has no personal column, so no personal dimension. A business key part named like an entity
    of the semantic model (the hub ``invoice`` keyed by ``invoice``) is no dimension: MetricFlow
    gives a name one kind, and the entity (one per stable entity id) already groups by it."""
    out = []
    entities = {e.hub, *dimension_roles(m, e)} if isinstance(e, Dimension) else set()
    for c in mart_columns(m, e, iri):
        if c.role in ("entity_id", "role_entity_id"):
            continue
        if c.role == "business_key" and c.name in entities:
            continue
        if isinstance(e, Dimension):
            out.append((c, "time" if _time_type(c.data_type) else "categorical"))
        elif _time_type(c.data_type):
            out.append((c, "time"))
        elif _norm_type(c.data_type) == "VARCHAR":
            out.append((c, "categorical"))
    return out


def _semantic_models(w: _Writer, m: Model, iri: _Iris, versions: dict[str, dict] | None
                     ) -> None:  # fmt: skip
    """MetricFlow's semantic models and metrics (``_semantic_models.yml``), on the information
    marts (the latest version of each, pinned: ``ref('dim_member', v=1)``), never on a vault
    table. A semantic model per dimension: its entity the hub (primary; natural for type 2,
    whose ``business_from`` and ``business_to``, business time, are MetricFlow's validity
    window, so that an event joins the version true at its date), keyed by the
    stable entity id, and each role facts use it under as another entity; its columns as
    dimensions. A semantic model per fact: a foreign entity per role (``<role>_entity_id``),
    its text and dates as dimensions, and a measure per (attribute, aggregation, time) the
    metrics use, named by ``measure_names``. A simple metric per ``[[metrics]]`` element, its
    measure in the semantic model of the fact that projects its column (``metric_fact``).
    Each names its element (``meta.concilium``)."""
    versions = versions if versions is not None else fresh_versions(m)
    measures: dict[str, list[dict]] = {}  # by fact
    metrics = []
    names = measure_names(m)
    for mt in m.metrics:
        fact = metric_fact(m, mt)
        if fact is None:  # plan leaves such a metric out
            continue
        a_iri = iri.attribute(mt.of_kind, mt.of, mt.column)
        name = names[mt.name]
        have = measures.setdefault(fact.name, [])
        if not any(x["name"] == name for x in have):
            have.append(
                {
                    "name": name,
                    "agg": MF_AGG[mt.agg],
                    "expr": mt.column,
                    "agg_time_dimension": mt.time,
                    "config": _meta(a_iri, "measure"),
                }
            )
        metric: dict[str, Any] = {
            "name": mt.name,
            "label": mt.name.replace("_", " "),
            "description": f"{mt.question}: {m.questions.get(mt.question, '')}".strip(),
            "type": "simple",
            # a count over no rows is 0, not empty (MetricFlow leaves it null otherwise)
            "type_params": {"measure": {"name": name, "fill_nulls_with": 0}
                            if mt.agg in ("count", "count_distinct") else name},
        }  # fmt: skip
        if mt.grain:
            metric["time_granularity"] = mt.grain
        metric["config"] = _meta(iri("metric", mt.name), "metric")
        metrics.append(metric)

    def ref(e: Dimension | Fact) -> str:
        name = mart_model(e)
        latest = (versions.get(name) or fresh_versions(m)[name])["latest"]
        return f"ref('{name}', v={int(latest)})"

    sms = []
    for d in m.dimensions:
        d_iri = iri("dimension", d.name)
        type2 = d.history == "type2"
        entities = [{"name": d.hub, "type": "natural" if type2 else "primary",
                     "expr": "entity_id", "config": _meta(d_iri, "entity")}]  # fmt: skip
        if not type2:  # MetricFlow takes no other entity beside a validity window
            entities += [{"name": r, "type": "unique", "expr": "entity_id",
                          "config": _meta(d_iri, "role_entity")}
                         for r in dimension_roles(m, d)]  # fmt: skip
        dims = []
        for c, kind in semantic_dimensions(m, d, iri):
            x = _dim(c.name, kind, c.iri, "dimension" if c.role not in TYPE2_TIMES else c.role)
            if type2 and c.role in BUSINESS_TIMES:
                x["type_params"]["validity_params"] = {"is_start": c.role == "business_from",
                                                       "is_end": c.role == "business_to"}  # fmt: skip
            dims.append(x)
        rows = ("each period of each stable entity id's business history, valid from "
                "business_from to business_to (when it was true at the sources: business time; "
                "known_from: since when Concilium holds it)" if type2 else
                "one row per stable entity id (a merge or a split moves what points to it)")  # fmt: skip
        sm: dict[str, Any] = {
            "name": d.name,
            "description": f"dimension {d.name} of hub {d.hub} ({mart_model(d)}): {rows}",
            "model": ref(d),
            # a type 2 dimension's rows are versions of its entities: MetricFlow names its
            # dimensions by the natural entity, and needs a primary one for the model itself
            **({"primary_entity": f"{d.name}_version"} if type2 else {}),
            "entities": entities,
            "dimensions": dims,
            "config": _meta(d_iri, "dimension"),
        }
        sms.append(sm)
    for f in m.facts:
        f_iri = iri("fact", f.name)
        entities = [{"name": r.role, "type": "foreign", "expr": role_column(r.role),
                     "config": _meta(iri("fact", f.name, "reference", str(r.position)), "entity")}
                    for r in fact_roles(m, f)]  # fmt: skip
        dims = [
            _dim(c.name, kind, c.iri, "dimension") for c, kind in semantic_dimensions(m, f, iri)
        ]
        sm = {
            "name": f.name,
            "description": f"fact {f.name} of link {f.link} ({mart_model(f)}): each row, with "
            f"the stable entity ids of {', '.join(r.role for r in fact_roles(m, f))}",
            "model": ref(f),
            # a fact's rows have no key of their own column: MetricFlow names its dimensions by
            # the fact (loan__loaned_on)
            "primary_entity": f.name,
            "entities": entities,
            "dimensions": dims,
        }
        if measures.get(f.name):
            sm["measures"] = measures[f.name]
        sm["config"] = _meta(f_iri, "fact")
        sms.append(sm)
    if not sms:
        return
    data: dict[str, Any] = {"version": 2, "semantic_models": sms}
    if metrics:
        data["metrics"] = metrics
    w.yml(SEMANTIC, data)


def _dim(name: str, kind: str, e_iri, role: str) -> dict[str, Any]:
    d: dict[str, Any] = {"name": name, "type": kind}
    if kind == "time":
        d["type_params"] = {"time_granularity": "day"}
    d["config"] = _meta(e_iri, role)
    return d


def _unresolved_entity_test(r_iri, col: str) -> dict:
    t = _test("concilium_none", r_iri, {"condition": f"{col} IS NULL"})
    t["concilium_none"]["config"]["severity"] = "warn"
    return t


# ---------------------------------------------------------------------------- information marts


def mart_model(e: Dimension | Fact) -> str:
    """A mart's dbt model: ``dim_<name>`` or ``fct_<name>`` (each version is the relation
    ``<model>_v<n>``)."""
    return f"dim_{e.name}" if isinstance(e, Dimension) else f"fct_{e.name}"


def mart_relation(model: str, version: int | str) -> str:
    return f"{model}_v{version}"


def business_key_model(h: str) -> str:
    """The business key each stable entity of a hub shows in its dimension (reconciled layer)."""
    return f"{h}_business_key"


def role_column(role: str) -> str:
    """A fact's column for one hub its link joins: the stable entity id, named by the role."""
    return f"{role}_entity_id"


def _key_in_golden(m: Model, h: Hub) -> bool:
    """A hub whose golden satellite holds its business key as a reconciled value (a hub with no
    satellite keeps its key as its one attribute, ``model_store``)."""
    attrs = _hub_attributes(m, h)
    return all(k in attrs for k in h.business_key)


def _key_model_needed(m: Model, h: Hub) -> bool:
    """A hub with a dimension that shows a key part (one not personal) its golden satellite
    does not hold: the survivor is chosen from the key crosswalk (``<hub>_business_key``)."""
    return (
        any(d.hub == h.name for d in m.dimensions)
        and not _key_in_golden(m, h)
        and any(k not in h.personal for k in h.business_key)
        and _crosswalk_possible(m, h)
    )


# A type 2 dimension's times (issue #34), each with the golden satellite's column it reads: its
# rows are the business history Concilium holds now, true at the sources from business_from to
# business_to (business time: MetricFlow's validity window), held since known_from (processing
# time: when Concilium came to hold the row; every row is held now, so it has no known_to). A
# version before business time keeps valid_from and valid_to (processing time).
TYPE2_TIMES = {"business_from": "business_from", "business_to": "business_to",
               "known_from": "valid_from"}  # fmt: skip


@dataclasses.dataclass(frozen=True)
class MartColumn:
    name: str
    data_type: str  # the contract type (DuckDB's)
    iri: str  # what it implements (meta.concilium)
    role: str  # meta.concilium_role
    expr: str  # its SQL in the mart's FROM


def _norm_type(t: str) -> str:
    return " ".join(t.upper().replace(", ", ",").split()).replace(",", ", ")


def _available(m: Model, e: Dimension | Fact, iri: _Iris) -> dict[str, MartColumn]:
    """Every column a version of the mart can select from the vault as the model is now, by
    name (a personal attribute is none): what the current version projects, and what an older
    version may still project."""
    out: dict[str, MartColumn] = {}

    def add(c: MartColumn) -> None:
        out.setdefault(c.name, c)

    if isinstance(e, Dimension):
        h = next(x for x in m.hubs if x.name == e.hub)
        d_iri = str(iri("dimension", e.name))
        layout = dict(golden_layout(m, h))
        add(MartColumn("entity_id", layout["entity_id"], d_iri, "entity_id", "g.entity_id"))
        for c, expr in TYPE2_TIMES.items():
            add(MartColumn(c, layout[expr], d_iri, c, f"g.{expr}"))
        for c in ("valid_from", "valid_to"):  # a type 2 version before business time (#34)
            add(MartColumn(c, layout[c], d_iri, c, f"g.{c}"))
        in_golden = _key_in_golden(m, h)
        for k in h.business_key:
            if k in h.personal:  # a personal key part stays in the vault and the crosswalk
                continue
            expr = f"g.{_qi(k)}" if in_golden else f"k.{_qi(k)}"
            add(MartColumn(k, layout.get(k, "VARCHAR") if in_golden else "VARCHAR",
                           str(iri("hub", h.name, "key", k)), "business_key", expr))  # fmt: skip
        personal = {a for s in m.satellites if s.parent == h.name for a in s.personal}
        for s in m.satellites:
            if s.parent != h.name:
                continue
            for a in s.attributes:
                if a not in personal:
                    a_iri = str(iri.attribute("satellite", s.name, a))
                    add(MartColumn(a, layout[a], a_iri, "attribute", f"g.{_qi(a)}"))
        return out
    lk = next(x for x in m.links if x.name == e.link)
    for r in fact_roles(m, e):
        r_iri = str(iri("fact", e.name, "reference", str(r.position)))
        add(MartColumn(role_column(r.role), "VARCHAR", r_iri, "role_entity_id",
                       f"e.{_qi(r.column + '__entity_id')}"))  # fmt: skip
    rid = next(x for x in m.sources if x.name == lk.source).record_id[0]
    for a, dt in lk.payload.items():
        if a in lk.personal:
            continue
        a_iri = str(iri.attribute("link", lk.name, a))
        if lk.kind == "transaction":
            expr = f"e.{_qi(a)}" if a != rid else f"e.{_qi(rid)}"
        else:  # a relationship link's payload is its link satellite's
            expr = f"{_sat_alias(lk.name)}.{_qi(a)}"
        add(MartColumn(a, sql_type(dt), a_iri, "attribute", expr))
    for s in m.satellites:
        if s.parent != lk.name:
            continue
        for a, dt in s.attributes.items():
            if a in s.personal:
                continue
            c = MartColumn(a, sql_type(dt), str(iri.attribute("satellite", s.name, a)),
                           "attribute", f"{_sat_alias(s.name)}.{_qi(a)}")  # fmt: skip
            out.setdefault(f"{s.name}.{a}", c)  # as a fact names it when two have the name
            add(c)
    return out


def mart_columns(m: Model, e: Dimension | Fact, iri: _Iris | None = None) -> list[MartColumn]:
    """The columns of the mart as the model gives them now, in order. A dimension: the stable
    entity id (with type 2, ``business_from``, ``business_to`` and ``known_from``:
    ``TYPE2_TIMES``), the hub's business key (but its
    personal parts, which stay in the key crosswalk ``<hub>_keys``), then its columns; a fact: the stable entity id of each hub its link joins, named by role
    (``<role>_entity_id``), then its columns."""
    iri = iri or _Iris(m)
    have = _available(m, e, iri)
    if isinstance(e, Dimension):
        h = next(x for x in m.hubs if x.name == e.hub)
        names = ["entity_id", *(TYPE2_TIMES if e.history == "type2" else ()),
                 *(k for k in h.business_key if k not in h.personal)]  # fmt: skip
        names += [c for c in e.columns if c not in names]
        cols = [have[n] for n in names]
    else:
        cols = [have[role_column(r.role)] for r in fact_roles(m, e)]
        cols += [dataclasses.replace(have[c], name=c.rpartition(".")[2]) for c in e.columns]
    seen: dict[str, str] = {}
    for c in cols:
        if c.name.lower() in seen:
            raise GenerateRefused([
                f"{'dimension' if isinstance(e, Dimension) else 'fact'} {e.name!r}: its column "
                f"{c.name!r} would be both {seen[c.name.lower()]} and {c.role}: rename one in "
                "the model"
            ])  # fmt: skip
        seen[c.name.lower()] = c.role
    return cols


def mart_contract(m: Model, e: Dimension | Fact) -> list[list[str]]:
    """What a consumer of the mart relies on: its columns and their types, in order. A change
    to it is a new version of the mart (``mart_versions``)."""
    return [[c.name, _norm_type(c.data_type)] for c in mart_columns(m, e)]


def _sat_alias(name: str) -> str:
    return f"s_{name}"


def _dimension_sql(m: Model, e: Dimension, cols: list[MartColumn], version: int) -> str:
    """A version of a dimension's mart. Which golden rows it has depends on its columns: with
    ``business_from`` (type 2), the business history Concilium holds now; with ``valid_from``
    only (a type 2 version before business time, issue #34), each current row Concilium held,
    over processing time, as that version had; otherwise (type 1) each current row."""
    h = next(x for x in m.hubs if x.name == e.hub)
    names = {c.name for c in cols}
    select = ",\n    ".join(f"{c.expr} AS {_qi(c.name)}" for c in cols)
    frm = f"FROM {{{{ ref('{golden_model(h.name)}') }}}} AS g"
    if any(c.expr.startswith("k.") for c in cols):
        frm += (f"\nLEFT JOIN {{{{ ref('{business_key_model(h.name)}') }}}} AS k "
                "ON k.entity_id = g.entity_id")  # fmt: skip
    if "business_from" in names:
        rows = ("each period of each stable entity id's business history as Concilium holds it "
                "now (type 2: true at the sources from business_from to business_to, held since "
                "known_from)")  # fmt: skip
        where = "g.valid_to IS NULL"
    elif "valid_from" in names:
        rows = ("each current golden row Concilium held of each stable entity id (type 2 before "
                "business time: valid_from and valid_to are processing time)")  # fmt: skip
        where = "g.business_to IS NULL"
    else:
        rows = "one row per stable entity id, its current golden row (type 1)"
        where = " AND ".join(f"g.{x}" for x in CURRENT_ROW.split(" AND "))
    return (
        f"-- dimension {e.name} ({mart_model(e)}, version {version}) of hub {h.name}, golden view "
        f"{e.view}: {rows},\n-- with the hub's business key as survivorship chose it and the "
        "columns the model projects; nothing is computed here\n"
        f"SELECT\n    {select}\n{frm}\nWHERE {where}"
    )


def _fact_sql(m: Model, e: Fact, cols: list[MartColumn], version: int) -> str:
    lk = next(x for x in m.links if x.name == e.link)
    rid = next(x for x in m.sources if x.name == lk.source).record_id[0]
    hk = _qi(link_hk(lk.name))
    select = ",\n    ".join(f"{c.expr} AS {_qi(c.name)}" for c in cols)
    if lk.kind == "transaction":
        frm = f"FROM {{{{ ref('{lk.name}_entities') }}}} AS e"
        rows = "one row per row of the transaction link (each record, as the source has it now)"
    else:  # a relationship link's row is its hash key: the latest record that gives it
        frm = (f"FROM (\n    SELECT * FROM {{{{ ref('{lk.name}_entities') }}}}\n    QUALIFY "
               f"ROW_NUMBER() OVER (PARTITION BY {hk} ORDER BY loaded_at DESC, {_qi(rid)} DESC) "
               "= 1\n) AS e")  # fmt: skip
        rows = ("one row per row of the link (its hash key), with the stable entity ids of its "
                "latest record")  # fmt: skip
    used = sorted({c.expr.split(".")[0][2:] for c in cols if c.expr.startswith("s_")})
    for s in used:
        a = _sat_alias(s)
        frm += (f"\nLEFT JOIN {{{{ ref('sat_{s}') }}}} AS {a} ON {a}.{hk} = e.{hk} "
                f"AND {a}.is_current")  # fmt: skip
    grain = f" (one row per {', '.join(lk.one_row_per)})" if lk.one_row_per else ""
    return (
        f"-- fact {e.name} ({mart_model(e)}, version {version}) of link {lk.name}: {rows}"
        f"{grain},\n-- the stable entity id of each hub it joins (named by role) and the columns "
        "the model projects; nothing is computed here\n"
        f"SELECT\n    {select}\n{frm}"
    )


def _fact_grain(m: Model, e: Fact) -> list[str]:
    """The fact's columns of what one row of its link is (its one_row_per): each hub's role
    column, each payload column by its name."""
    lk = next(x for x in m.links if x.name == e.link)
    roles = {r.position: r for r in fact_roles(m, e)}
    out = []
    for part in row_grain(lk):
        out.append(role_column(roles[part.position].role) if part.kind == "reference"
                   else part.name)  # fmt: skip
    return out


def _mart_tests(m: Model, e: Dimension | Fact, cols: list[MartColumn], iri: _Iris,
                dims: dict[str, str]) -> tuple[dict[str, list], list]:  # fmt: skip
    """The data tests of one version of a mart: per column, and on the model. A dimension: its
    key unique and not null (type 2: the entity id and business_from together, or valid_from
    in a version before business time); a fact: a
    relationships test from each role column to its dimension, and its link's one_row_per as
    uniqueness of those columns (rows with a part missing aside). Failures are counts."""
    names = [c.name for c in cols]
    by: dict[str, list] = {}
    model_tests: list = []
    e_iri = str(iri("dimension" if isinstance(e, Dimension) else "fact", e.name))
    if isinstance(e, Dimension):
        start = next((x for x in ("business_from", "valid_from") if x in names), None)
        if start:
            # business_from is empty for an entity no source gave a time (true from no known
            # instant), so only valid_from, always set, is tested not null
            by["entity_id"] = [_test("not_null", e_iri)]
            if start == "valid_from":
                by["valid_from"] = [_test("not_null", e_iri)]
            t = _test(UNIQUE_ROWS, e_iri, {"columns": ["entity_id", start]})
            t[UNIQUE_ROWS]["config"]["meta"]["concilium_role"] = "dimension_key"
            model_tests.append(t)
        else:
            by["entity_id"] = [_test("unique", e_iri), _test("not_null", e_iri)]
        return by, model_tests
    for r in fact_roles(m, e):
        c = role_column(r.role)
        if c in names and r.dimensions and r.dimensions[0] in dims:
            r_iri = str(iri("fact", e.name, "reference", str(r.position)))
            by[c] = [_test("relationships", r_iri,
                           {"to": f"ref('{dims[r.dimensions[0]]}')", "field": "entity_id"})]  # fmt: skip
    grain = _fact_grain(m, e)
    if grain and all(g in names for g in grain):
        lk = next(x for x in m.links if x.name == e.link)
        t = _test(UNIQUE_ROWS, e_iri, {"columns": grain})
        cfg = t[UNIQUE_ROWS]["config"]
        cfg["meta"].update(concilium_role="fact_grain", concilium_one_row_per=list(lk.one_row_per))
        model_tests.append(t)
    return by, model_tests


def fresh_versions(m: Model) -> dict[str, dict]:
    """Each mart at version 1, as the model gives it now (a project generated for the first
    time)."""
    return {
        mart_model(e): {"latest": 1, "versions": {"1": {"columns": mart_contract(m, e)}}}
        for e in (*m.dimensions, *m.facts)
    }


def mart_versions(
    m: Model,
    previous: dict | None,
    *,
    now: Any = None,
    deprecation_days: int = DEPRECATION_DAYS,
    retire: Iterable[str] = (),
) -> tuple[dict[str, dict], list[str]]:
    """The versions of each mart, from the ones the project had (``previous``: its
    ``concilium-generated.json``'s ``marts``) and the model as it is now. A mart whose columns
    or types changed gets a new version beside the old one, which is kept unchanged with a
    deprecation date (``deprecation_days`` from ``now``, in UTC, with its offset); a version
    past its deprecation date, or named in ``retire`` (``dim_member_v1``), is removed. The
    latest version is never retired. Returns the versions and what changed, in words."""
    from datetime import UTC, datetime, timedelta

    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    now = now.astimezone(UTC).replace(microsecond=0)
    previous = previous or {}
    retire = set(retire)
    out: dict[str, dict] = {}
    said: list[str] = []
    known = set()
    for e in (*m.dimensions, *m.facts):
        name = mart_model(e)
        contract = mart_contract(m, e)
        old = previous.get(name)
        if not isinstance(old, dict) or not old.get("versions"):
            out[name] = {"latest": 1, "versions": {"1": {"columns": contract}}}
            continue
        versions = {str(k): dict(v) for k, v in old["versions"].items()}
        latest = int(old.get("latest", max(map(int, versions))))
        if versions.get(str(latest), {}).get("columns") != contract:
            until = (now + timedelta(days=deprecation_days)).isoformat()
            versions[str(latest)].setdefault("deprecation_date", until)
            latest = max(map(int, versions)) + 1
            versions[str(latest)] = {"columns": contract}
            said.append(f"{name}: its columns changed, so version {latest} is added "
                        f"({mart_relation(name, latest)}); the earlier versions stay as they were, "
                        "deprecated")  # fmt: skip
        for n in sorted(versions, key=int):
            rel = mart_relation(name, n)
            known.add(rel)
            if int(n) == latest:
                if rel in retire:
                    raise GenerateRefused([f"{rel} is the latest version of {name}, which the "
                                           "model generates: it cannot be retired"])  # fmt: skip
                continue
            date = versions[n].get("deprecation_date")
            expired = bool(date) and datetime.fromisoformat(date) <= now
            if rel in retire or expired:
                del versions[n]
                said.append(f"{rel}: retired ({'as asked' if rel in retire else 'its deprecation date passed'})")  # fmt: skip
        out[name] = {"latest": latest, "versions": versions}
    unknown = sorted(retire - known)
    if unknown:
        raise GenerateRefused([f"--retire {u}: not a version of a mart the model generates"
                               for u in unknown])  # fmt: skip
    return out, said


def _marts(w: _Writer, m: Model, iri: _Iris, versions: dict[str, dict] | None) -> None:
    """``models/marts``: a dbt model per dimension (``dim_<name>``) and fact (``fct_<name>``),
    each version ``<model>_v<n>`` a view (or a table rebuilt in full) of the vault, with an
    enforced contract (its columns and types, from the ontology), ``meta.concilium`` on the
    model and every column, and its data tests; older versions keep their columns and types,
    with their deprecation date."""
    if not (m.dimensions or m.facts):
        return
    versions = versions if versions is not None else fresh_versions(m)
    dims = {d.name: mart_model(d) for d in m.dimensions}
    docs = []
    for e in (*m.dimensions, *m.facts):
        name = mart_model(e)
        kind = "dimension" if isinstance(e, Dimension) else "fact"
        entry = versions.get(name) or fresh_versions(m)[name]
        have = _available(m, e, iri)
        if isinstance(e, Fact):  # a fact names a column by satellite where two have it
            for c in e.columns:
                if "." in c:
                    have[c.rpartition(".")[2]] = have[c]
        vdocs = []
        for n in sorted(entry["versions"], key=int, reverse=True):
            spec = entry["versions"][n]
            cols = []
            for c, t in spec["columns"]:
                col = have.get(c)
                if col is None:
                    until = spec.get("deprecation_date", "its deprecation date")
                    raise GenerateRefused([
                        f"{kind} {e.name!r}: version {n} ({mart_relation(name, n)}, deprecated "
                        f"until {until}) has the column {c!r}, which the model no longer gives "
                        "(or marks personal): keep it in the model until then, or retire that "
                        f"version now (--retire {mart_relation(name, n)})"
                    ])  # fmt: skip
                if _norm_type(col.data_type) != _norm_type(t):  # an older version keeps its type
                    col = dataclasses.replace(col, data_type=t, expr=f"CAST({col.expr} AS {t})")
                else:
                    col = dataclasses.replace(col, data_type=t)
                cols.append(col)
            sql = (_dimension_sql(m, e, cols, int(n)) if isinstance(e, Dimension)
                   else _fact_sql(m, e, cols, int(n)))  # fmt: skip
            w.add(f"{MARTS}/{mart_relation(name, n)}.sql", sql, "--")
            by, model_tests = _mart_tests(m, e, cols, iri, dims)
            vdoc: dict[str, Any] = {"v": int(n)}
            if spec.get("deprecation_date"):
                vdoc["deprecation_date"] = spec["deprecation_date"]
            vdoc["columns"] = [_col(c.name, c.iri, c.role, c.data_type, by.get(c.name))
                               for c in cols]  # fmt: skip
            if model_tests:
                vdoc["data_tests"] = model_tests
            vdocs.append(vdoc)
        e_iri = iri(kind, e.name)
        what = (f"dimension {e.name}: hub {e.hub}, golden view {e.view}, history {e.history}"
                if isinstance(e, Dimension) else f"fact {e.name}: link {e.link}")  # fmt: skip
        docs.append({
            "name": name,
            "description": f"{what} (an information mart, generated: edit the model)",
            "latest_version": int(entry["latest"]),
            "config": {"contract": {"enforced": True}, "materialized": e.materialized,
                       **_meta(e_iri, kind)},
            "versions": vdocs,
        })  # fmt: skip
    w.yml(f"{MARTS}/_marts.yml", {"version": 2, "models": docs},
          "Information marts: one dbt model per dimension and fact, a version per change of "
          "its columns")  # fmt: skip


KEYS_COLUMNS = ("entity_id", "source", "record_id", "observed_at")


def key_crosswalk_model(h: str) -> str:
    """The key crosswalk of a hub (reconciled layer): every source record's key and entity."""
    return f"{h}_keys"


def _crosswalk_possible(m: Model, h: Hub) -> bool:
    """A hub whose records the engine can name (each source's record id one column, or a
    transaction source, whose records are its distinct keys)."""
    from .model_store import transaction_source

    sources = {x.name: x for x in m.sources}
    return bool(h.sources) and all(
        src in sources and (len(sources[src].record_id) == 1 or transaction_source(m, h, src))
        for src in h.sources
    )


def _key_crosswalk(w: _Writer, m: Model, h: Hub, iri: _Iris) -> dict:
    """``<hub>_keys``, the key crosswalk: one row per record of the hub (each source's record,
    its current version; a transaction source's records are its distinct keys, as the engine
    reads them), with the stable entity id that holds it now (after merges and splits, from
    the export's ``<hub>__entities``), its source, record id and observed_at, and its business
    key as the source gives it (trimmed; none for a record keyed by ``when_key_missing``). The
    crosswalk a consumer uses for every key a source gives an entity; a dimension shows one
    (``<hub>_business_key``). A personal key part says so in its meta."""
    from .model_store import transaction_source

    keys = list(h.business_key)
    clash = sorted(set(keys) & set(KEYS_COLUMNS))
    if clash:
        raise GenerateRefused([
            f"hub {h.name!r}: its business key part {clash[0]!r} is also a column of the key "
            f"crosswalk {key_crosswalk_model(h.name)} ({', '.join(KEYS_COLUMNS)}): rename it"
        ])  # fmt: skip
    ks = ", ".join(_qi(k) for k in keys)
    parts = []
    for src in h.sources:
        s = next(x for x in m.sources if x.name == src)
        raw = [f"{_clean(_real(s, c))} AS {_qi(k)}"
               for k, c in zip(keys, h.columns_in(src), strict=True)]  # fmt: skip
        t = (_cast(_real(s, s.observed_at), "timestamp") if s.observed_at
             else "CAST(NULL AS TIMESTAMP)")  # fmt: skip
        rel = f"{{{{ source({_q(m.name)}, {_q(src)}) }}}}"
        if transaction_source(m, h, src):  # one record per distinct key, as the engine reads it
            parts.append(
                f"SELECT {_q(src)} AS source, {_q(src + ':')} || CONCAT_WS('|', {ks}) AS "
                f"record_id, MAX(observed_at) AS observed_at, {ks}\n    FROM (SELECT {t} AS "
                f"observed_at, {', '.join(raw)} FROM {rel} AS s) AS x\n    WHERE "
                + " AND ".join(f"{_qi(k)} IS NOT NULL" for k in keys)
                + f"\n    GROUP BY {ks}"
            )
        else:  # each record id's current row (its latest version)
            rid = _clean(_real(s, s.record_id[0]))
            parts.append(
                f"SELECT {_q(src)} AS source, record_id, observed_at, {ks}\n    FROM (SELECT "
                f"{rid} AS record_id, {t} AS observed_at, {', '.join(raw)} FROM {rel} AS s) AS x"
                "\n    WHERE record_id IS NOT NULL\n    QUALIFY ROW_NUMBER() OVER (PARTITION BY "
                "record_id ORDER BY observed_at DESC NULLS LAST) = 1"
            )
    sql = (
        f"-- hub {h.name}: the key crosswalk, one row per record of its sources ("
        + ", ".join(h.sources)
        + "), with the stable entity id\n-- that holds it now (a merge or a split moves it), "
        "its business key as the source gives it, and when the source said so\nWITH records AS ("
        "\n    " + "\n    UNION ALL\n    ".join(parts) + "\n)\n"
        f"SELECT e.entity_id, r.source, r.record_id, {', '.join('r.' + _qi(k) for k in keys)}, "
        "r.observed_at\nFROM records AS r\n"
        f"LEFT JOIN {{{{ source('concilium', '{h.name}__entities') }}}} AS e "
        "ON e.record_id = r.record_id"
    )
    w.add(f"models/reconciled/{key_crosswalk_model(h.name)}.sql", sql, "--")
    h_iri = iri.hub(h.name)
    personal = [k for k in keys if k in h.personal]
    cols = [
        _col("entity_id", h_iri, "entity_id", tests=[_test("not_null", h_iri)]),
        _col("source", h_iri, "source"),
        _col("record_id", h_iri, "record_id", tests=[_test("not_null", h_iri)]),
    ]
    for k in keys:
        c = _col(k, iri("hub", h.name, "key", k), "business_key")
        if k in h.personal:
            c["config"]["meta"]["concilium_personal"] = True
        cols.append(c)
    cols.append(_col("observed_at", h_iri, "observed_at"))
    t = _test(UNIQUE_ROWS, h_iri, {"columns": ["source", "record_id"]})
    t[UNIQUE_ROWS]["config"]["meta"]["concilium_role"] = "record_key"
    return {
        "name": key_crosswalk_model(h.name),
        "description": f"hub {h.name}: every source record's business key and the stable entity "
        "id that holds it now (the key crosswalk)"
        + (f"; personal: {', '.join(personal)}" if personal else ""),
        "config": {
            "materialized": "table",
            **_meta(h_iri, "key_crosswalk", **({"concilium_personal": True} if personal else {})),
        },  # fmt: skip
        "data_tests": [t],
        "columns": cols,
    }


def _business_key(w: _Writer, m: Model, h: Hub, iri: _Iris) -> dict:
    """``<hub>_business_key``: the business key each stable entity of the hub shows in its
    dimension (its parts that are not personal), chosen from the key crosswalk
    (``<hub>_keys``) by the survivorship of the hub's attributes (``model_store``):
    ``source_precedence`` (the hub's sources in their order), then ``most_recent`` (the
    record's observed_at), each rule applied only while the candidates still differ; candidates
    are compared in the hub's normal form, and the value shown is the chosen record's key as
    the source gives it (trimmed), the latest such record's (then the greatest record id) when
    several agree, as the engine picks a golden value's text. A record keyed by
    ``when_key_missing`` gives no candidate. When two keys still differ after both rules (which
    only a person's merge of two records of one source, observed at once, can bring about),
    the key is empty, as a golden value in conflict is."""
    keys = list(h.business_key)
    shown = [k for k in keys if k not in h.personal]
    norm = ", ".join(f"{_key_norm('c.' + _qi(k), h, k)} AS {_qi('n_' + k)}" for k in keys)
    nkey = " || '|' || ".join(_qi("n_" + k) for k in keys)
    filled = " AND ".join(f"{_qi('n_' + k)} IS NOT NULL" for k in keys)
    rank = " ".join(f"WHEN {_q(src)} THEN {i}" for i, src in enumerate(h.sources))
    by = "PARTITION BY entity_id"
    out = ", ".join(f"CASE WHEN nd = 1 THEN {_qi(k)} END AS {_qi(k)}" for k in shown)
    sql = (
        f"-- hub {h.name}: the business key each stable entity shows in its dimension, chosen as the "
        "hub's golden values are:\n-- source_precedence ("
        + ", ".join(h.sources)
        + "), then most_recent, while the candidates (in the hub's normal form) still differ;\n"
        "-- the chosen record's key as its source gives it. Keys that still differ give none (a "
        "conflict).\nWITH keyed AS (\n    SELECT *, "
        + nkey
        + " AS nkey FROM (\n        SELECT c.entity_id, c.record_id, c.observed_at, "
        f"CASE c.source {rank} END AS precedence,\n            "
        + ", ".join(f"c.{_qi(k)}" for k in keys)
        + f", {norm}\n        FROM {{{{ ref('{key_crosswalk_model(h.name)}') }}}} AS c\n"
        "        WHERE c.entity_id IS NOT NULL\n    ) AS x\n    WHERE "
        + filled
        + f"\n), r0 AS (\n    SELECT *, MAX(dn) OVER ({by}) AS nd, MIN(precedence) OVER ({by}) AS best\n"
        f"    FROM (SELECT *, DENSE_RANK() OVER ({by} ORDER BY nkey) AS dn FROM keyed) AS x\n"
        "), c1 AS (  -- source_precedence\n    SELECT * EXCLUDE (dn, nd, best) FROM r0 WHERE nd = 1 "
        "OR precedence = best\n"
        f"), r1 AS (\n    SELECT *, MAX(dn) OVER ({by}) AS nd FROM (SELECT *, DENSE_RANK() OVER "
        f"({by} ORDER BY nkey) AS dn,\n        DENSE_RANK() OVER ({by} ORDER BY observed_at DESC "
        "NULLS LAST) AS rk FROM c1) AS x\n"
        "), c2 AS (  -- most_recent\n    SELECT * EXCLUDE (dn, nd, rk) FROM r1 WHERE nd = 1 OR "
        "rk = 1\n"
        f"), r2 AS (\n    SELECT *, MAX(dn) OVER ({by}) AS nd FROM (SELECT *, DENSE_RANK() OVER "
        f"({by} ORDER BY nkey) AS dn,\n        ROW_NUMBER() OVER ({by} ORDER BY observed_at DESC "
        "NULLS LAST, record_id DESC) AS rn FROM c2) AS x\n"
        f")\nSELECT entity_id, {out}\nFROM r2\nWHERE rn = 1"
    )
    w.add(f"models/reconciled/{business_key_model(h.name)}.sql", sql, "--")
    h_iri = iri.hub(h.name)
    return {
        "name": business_key_model(h.name),
        "config": _meta(h_iri, "business_key"),
        "columns": [
            _col("entity_id", h_iri, "entity_id",
                 tests=[_test("unique", h_iri), _test("not_null", h_iri)]),
            *(_col(k, iri("hub", h.name, "key", k), "business_key") for k in shown),
        ],
    }  # fmt: skip


# ---------------------------------------------------------------------------- running dbt


def dbt_executable() -> str:
    """The dbt command: the one installed next to this Python (its virtual environment's
    ``bin`` or, on Windows, ``Scripts`` folder, as ``dbt.exe``), else the first on PATH."""
    return (
        shutil.which("dbt", path=str(Path(sys.executable).parent)) or shutil.which("dbt") or "dbt"
    )


def mf_executable() -> str:
    """MetricFlow's ``mf`` command (``dbt-metricflow``), found as ``dbt_executable`` finds dbt."""
    return shutil.which("mf", path=str(Path(sys.executable).parent)) or shutil.which("mf") or "mf"


def dbt_env(**extra: str) -> dict[str, str]:
    """The environment to run dbt in: this one, with Python's UTF-8 mode, so that dbt's output
    through a pipe is UTF-8 on every system (on Windows it would be the locale's code page,
    which cannot write every name); read it with ``encoding="utf-8"``."""
    return {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", **extra}
