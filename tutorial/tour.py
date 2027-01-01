"""A guided tour of the engine's results, in plain tables, for the tutorial in tutorial/.

    python tutorial/tour.py <command> [options]

Every command loads the records in batch mode with the public API and prints one thing in plain
words. By default it uses the tutorial's story data; --entity and --records point at any other
data. --db keeps the state (and people's decisions) in a DuckDB file between commands. --add
lays a small TOML file over the definition (its sections are added, its settings win), to try
one feature without editing the definition: tutorial/data/fuzzy.toml (lesson 5) and
tutorial/data/key-guard.toml (lesson 11).

It is a teaching aid, not part of the engine: it calls no model and sends nothing anywhere.
It records no person's decision: `decide` prints the `concilium decide` command that the person
runs themselves (in Claude Code typed after `!`, so that the person runs it, not the agent).
`propose` records a suggestion, as a model; a suggestion changes nothing.
"""

from __future__ import annotations

import argparse
import copy
import csv
import json
import os
import sys
import tomllib
from collections import defaultdict, deque
from itertools import combinations
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))  # run from a checkout without installing

from concilium import Engine, EntityType, GuardError, Model, sql  # noqa: E402
from concilium.backend import DuckDBBackend, quote_literal  # noqa: E402
from concilium.config import NORM_PREFIX  # noqa: E402
from concilium.steward import NotAnswerable, decide_command, question_for  # noqa: E402

DATA = HERE / "data"
DEFAULT_ENTITY = DATA / "entity.toml"
DEFAULT_RECORDS = DATA / "records.csv"
DEFAULT_ANSWERS = DATA / "answers.json"


# ---------------------------------------------------------------------- helpers


def read_toml(path: str | Path) -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f)


def overlay(base: dict, extra: dict, extra_dir: Path | None = None) -> dict:
    """``base`` with ``extra`` laid over it: tables are merged, other settings replaced. File
    paths in ``extra``'s [probabilistic] are read relative to ``extra_dir``."""
    out = copy.deepcopy(base)
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = overlay(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    if extra_dir is not None:
        spec = out.get("probabilistic", {})
        for k in ("model", "term_frequencies"):
            if k in extra.get("probabilistic", {}):
                spec[k] = str((extra_dir / extra["probabilistic"][k]).resolve())
    return out


def toml_text(d: dict, prefix: tuple[str, ...] = ()) -> str:
    """``d`` as TOML (tables, strings, numbers, booleans, lists; a list of tables inline), so
    that ``tomllib.loads(toml_text(d)) == d``. For a definition with --add laid over it."""

    def key(k: str) -> str:
        return k if k and all(c.isalnum() or c in "_-" for c in k) else json.dumps(k)

    def value(v) -> str:
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, (int, float)):
            return repr(v)
        if isinstance(v, str):
            return json.dumps(v)
        if isinstance(v, list):
            return "[" + ", ".join(value(x) for x in v) + "]"
        if isinstance(v, dict):
            return "{" + ", ".join(f"{key(k)} = {value(x)}" for k, x in v.items()) + "}"
        raise TypeError(f"cannot write {type(v).__name__} as TOML")

    lines = [f"{key(k)} = {value(v)}" for k, v in d.items() if not isinstance(v, dict)]
    for k, v in d.items():
        if isinstance(v, dict):
            lines.append(f"\n[{'.'.join(key(x) for x in (*prefix, k))}]")
            lines.append(toml_text(v, (*prefix, k)))
    return "\n".join(x for x in lines if x)


def shown_path(path: str | Path) -> str:
    """A path as a person would type it: relative to the current folder when inside it."""
    p = Path(path).resolve()
    try:  # with forward slashes, as the lessons show it (Windows reads them too)
        return p.relative_to(Path.cwd()).as_posix()
    except ValueError:
        return Path(path).as_posix()


def definition_file(args) -> str:
    """The TOML file that ``concilium decide`` reads: --entity itself, or, with --add, the
    definition with the overlays laid over it, written next to the state file."""
    if not args.add:
        return shown_path(args.entity)
    d = read_toml(args.entity)
    for extra in args.add:
        d = overlay(d, read_toml(extra), Path(extra).parent)
    out = Path(args.db).with_suffix(".entity.toml")
    head = (
        f"# Written by tutorial/tour.py: {shown_path(args.entity)} with "
        f"{', '.join(args.add)} laid over it. Do not edit: it is written again each time.\n"
    )
    out.write_text(head + toml_text(d) + "\n", encoding="utf-8")
    return shown_path(out)


def entity_type(args) -> EntityType:
    d = read_toml(args.entity)
    for extra in args.add or []:
        d = overlay(d, read_toml(extra), Path(extra).parent)
    return EntityType.from_dict(d, base_dir=Path(args.entity).parent)


def load(args) -> Engine:
    """The engine with the records loaded in batch mode (decisions in --db are kept). With
    --store, the store in --db as `concilium model load` left it, nothing loaded (lesson 14)."""
    et = entity_type(args)
    if getattr(args, "store", False):
        if not args.db or not Path(args.db).is_file():
            raise SystemExit(
                "--store opens a store that is there already: give --db, the file that "
                "concilium model load wrote"
            )
        return Engine(et, DuckDBBackend(args.db))
    if args.db:
        Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    # every command loads the records in batch, which rebuilds the store with the definition
    # given (with or without --add)
    engine = Engine(et, DuckDBBackend(args.db), definition_changed="rebuild")
    engine.load_batch(args.records)
    return engine


def table(rows: list[dict], cols: list[str], headers: list[str] | None = None) -> None:
    headers = headers or cols
    cells = [[_cell(r.get(c)) for c in cols] for r in rows]
    widths = [max([len(h)] + [len(row[i]) for row in cells]) for i, h in enumerate(headers)]
    print("  " + "  ".join(h.ljust(w) for h, w in zip(headers, widths, strict=True)).rstrip())
    print("  " + "  ".join("-" * w for w in widths))
    for row in cells:
        print("  " + "  ".join(v.ljust(w) for v, w in zip(row, widths, strict=True)).rstrip())


def _cell(v) -> str:
    if v is None or v == "":
        return "-"
    if hasattr(v, "date") and hasattr(v, "hour"):
        return v.strftime("%Y-%m-%d")
    return str(v)


def records(engine: Engine) -> dict[str, dict]:
    rows = engine.db.query(f"SELECT * FROM {engine.t.records} ORDER BY record_id")
    for r in rows:
        r["status"] = "confirmed" if r["confirmed"] else "proposed"
        r["updated"] = r["observed_at"]
    return {r["record_id"]: r for r in rows}


def members(engine: Engine) -> dict[str, list[str]]:
    out: dict[str, list[str]] = defaultdict(list)
    for r in engine.db.query(
        f"SELECT record_id, entity_id FROM {engine.t.entities} ORDER BY record_id"
    ):
        out[r["entity_id"]].append(r["record_id"])
    return dict(out)


def label(engine: Engine, entity_id: str) -> str:
    """A readable name for an entity: its first attribute in the first view, or its first record."""
    first = engine.et.attribute_names[0]
    view = engine.et.views[0].name
    for row in engine.view(view, entity_id):
        if row["attribute"] == first and row["value"]:
            return row["value"]
    recs = engine.records_of(entity_id)
    return recs[0] if recs else entity_id


def entity_of(engine: Engine, record_id: str) -> str:
    ent = engine.entity_of(record_id)
    if ent is None:
        raise SystemExit(
            f"no record {record_id!r}; list them with: python tutorial/tour.py records"
        )
    return ent


def compact_cols(et: EntityType) -> list[str]:
    match_fields = [f for r in et.match_rules for f in r.fields]
    cols = ["record_id", "source", *et.key_fields, *match_fields]
    return list(dict.fromkeys(cols)) + ["status"]


def all_cols(et: EntityType) -> list[str]:
    cols = ["record_id", "source", *et.key_fields, *et.attribute_names, "status", "updated"]
    if et.corrects:
        cols.append("corrects")
    return list(dict.fromkeys(cols))


def norm_text(engine: Engine, text: str | None) -> str | None:
    if text is None:
        return None
    return engine.db.query(f"SELECT {sql.norm(quote_literal(text), engine.et)} AS n")[0]["n"]


def person_links(engine: Engine) -> list[dict]:
    return engine.db.query(
        f"SELECT rec_a AS a, rec_b AS b, decided_by FROM {engine.t.decisions} WHERE kind = 'person' "
        "AND item_type = 'candidate' AND value = 'same'"
    )


def rule_order(engine: Engine, attribute: str) -> str:
    for a in engine.et.attributes:
        if a.name == attribute:
            return " -> ".join(a.survivorship) or "(no rules: values must agree)"
    raise SystemExit(f"no attribute {attribute!r}; known: {', '.join(engine.et.attribute_names)}")


def how(row: dict, engine: Engine) -> str:
    if row["status"] == "conflict":
        return "CONFLICT: waiting for a person"
    if row["status"] == "decided":
        d = engine.db.query(
            f"SELECT decided_by FROM {engine.t.decisions} WHERE decision_id = {quote_literal(row['decision_id'])}"
        )
        return f"decided by {d[0]['decided_by']}" if d else "decided by a person"
    return f"rule: {row['rule']}"


# ---------------------------------------------------------------------- commands


def cmd_records(args) -> int:
    engine = load(args)
    recs = records(engine)
    rows = [r for r in recs.values() if not args.ids or r["record_id"] in args.ids]
    if args.source:
        rows = [r for r in rows if r["source"] == args.source]
    cols = all_cols(engine.et) if args.all else compact_cols(engine.et)
    print(f"{len(rows)} of {len(recs)} records")
    table(rows, cols)
    if not args.all:
        print("\n(--all shows every column)")
    return 0


def cmd_entities(args) -> int:
    engine = load(args)
    recs = records(engine)
    groups = members(engine)
    rows = []
    for ent, ids in groups.items():
        sources = sorted({recs[i]["source"] for i in ids})
        rows.append(
            {
                "entity": label(engine, ent),
                "n": len(ids),
                "sources": ", ".join(sources),
                "records": ", ".join(ids),
            }
        )
    rows.sort(key=lambda r: (str(r["entity"]).lower(), r["records"]))
    print(f"{len(recs)} records -> {len(groups)} entities")
    table(rows, ["entity", "n", "sources", "records"], ["entity", "records", "sources", "ids"])
    multi = sum(1 for r in rows if r["n"] > 1)
    print(f"\n{multi} entities joined records; {len(rows) - multi} stand alone (one record each).")
    return 0


def cmd_pairs(args) -> int:
    engine = load(args)
    recs = records(engine)
    rules = {r.name: r for r in engine.et.match_rules}
    rows = []
    for p in engine.db.query(f"SELECT a, b, rule FROM {engine.t.pairs} ORDER BY rule, a, b"):
        if args.rule and p["rule"] != args.rule:
            continue
        rule = rules.get(p["rule"])
        fields = rule.fields if rule else ()
        on = "; ".join(f"{f}: {recs[p['a']][f]!r} = {recs[p['b']][f]!r}" for f in fields)
        rows.append({**p, "on": on})
    for p in person_links(engine):
        rows.append({**p, "rule": f"person: {p['decided_by']}", "on": "a person said: same"})
    print(f"{len(rows)} matched pairs (each pair: the first rule that matched it)")
    table(rows, ["a", "b", "rule", "on"], ["record", "record", "rule", "compared values"])
    return 0


def cmd_normalise(args) -> int:
    et = entity_type(args)
    engine = Engine(et)
    print("Normalising: lower case, punctuation to spaces, then these word replacements:")
    for old, new in et.replacements:
        print(f"  {old!r} -> {new!r}")
    rows = [{"text": t, "norm": norm_text(engine, t)} for t in args.text]
    table(rows, ["text", "norm"], ["you typed", "normalised"])
    if len(rows) > 1:
        same = len({r["norm"] for r in rows}) == 1
        print("\nAll the same after normalising." if same else "\nStill different.")
    return 0


def _evidence(level) -> str:
    if level is None:
        return "no level"
    if level.get("is_null_level"):
        return "no evidence either way (a value is missing)"
    bf = max(level["m_probability"], 1e-300) / max(level["u_probability"], 1e-300)
    if bf >= 1:
        n = f"{bf:,.1f}" if bf < 10 else f"{bf:,.0f}"
        return f"{n} times more likely if they are the same business"
    n = f"{1 / bf:,.1f}" if 1 / bf < 10 else f"{1 / bf:,.0f}"
    return f"{n} times LESS likely if they are the same business (evidence against)"


def cmd_match(args) -> int:
    """What the matching model says about two records, in plain words (Splink scores them,
    through the engine's adapter)."""
    engine = load(args)
    pr = engine.et.probabilistic
    if not pr:
        raise SystemExit(
            "this definition has no matching model; add one, e.g. --add tutorial/data/fuzzy.toml"
        )
    if pr.external:
        raise SystemExit("this definition's matcher gives its pairs from outside the engine")
    recs = records(engine)
    a, b = sorted(args.pair_ids)
    for r in (a, b):
        entity_of(engine, r)
    model = pr.model
    fields = ["record_id", "source", *dict.fromkeys(model.columns)]
    table([recs[a], recs[b]], fields)
    m = engine._matcher()
    m.scorer.put(
        "mdm_pair",
        engine.db.query(
            m._projection(engine.t.records)
            + f" WHERE record_id IN ({quote_literal(a)}, {quote_literal(b)})"
        ),
    )
    rows = m.scorer.predict_all("mdm_pair", at_least=0.0)
    print(
        f"\nThe matching model {pr.name!r} (Splink {m.version}, model file SHA-256 {model.sha256[:12]}...):"
    )
    if not rows:
        print(
            "  never compares these two: they share no value it blocks on "
            "(lesson 4: it only compares records that share something)."
        )
        return 0
    _, _, prob, explanation = rows[0]
    prior = model.settings["probability_two_random_records_match"]
    print(
        f"  Before looking at any field, it expects about 1 pair in {round(1 / prior):,} "
        "to be the same business."
    )
    print("  Each field then adds evidence, from the level it falls in:")
    by_name = {c["output_column_name"]: c for c in model.settings["comparisons"]}
    out = []
    for part in explanation.split("; "):
        comp, _, lab = part.partition(": ")
        levels = by_name[comp]["comparison_levels"]
        lv = next((x for x in levels if x.get("label_for_charts") == lab), None)
        out.append({"field": comp, "level": lab, "evidence": _evidence(lv)})
    table(out, ["field", "level", "evidence"])
    shown = "more than 0.999" if 0.999 < prob < 1 else f"{prob:.3f}"
    print(f"\n  All together: a probability of {shown} that they are the same business.")
    print(
        f"  The definition merges at {pr.merge_at:.2f} or more and asks a person from "
        f"{pr.ask_at:.2f}; below that, nothing happens."
    )
    pairs = {
        (p["a"], p["b"]): p["rule"]
        for p in engine.db.query(f"SELECT a, b, rule FROM {engine.t.pairs}")
    }
    asked = {(c["a"], c["b"]): c["rule"] for c in engine.open_candidates()}
    rule = pairs.get((a, b))
    keyed = recs[a]["key_raw"] is not None and recs[b]["key_raw"] is not None
    if rule == pr.name:
        print("  So the engine MERGED them, by this model (decider kind: rule; the model's hash")
        print("  and the probability are in the lineage).")
    elif rule:
        print(f"  The rule {rule!r} joined them first: deterministic rules come before the model.")
    elif asked.get((a, b)) == pr.name:
        print("  So the engine ASKS a person: see it with python tutorial/tour.py queue.")
    elif pr.when_key_missing and keyed:
        print("  But both records have a key, and this model is only used when one has none")
        print("  (when_key_missing = true): the different keys keep them apart.")
        if asked.get((a, b)):
            print(f"  The candidate rule {asked[(a, b)]!r} still asks a person about them.")
    elif asked.get((a, b)):
        print(f"  The engine asks a person about them ({asked[(a, b)]!r}): see the queue.")
    elif prob < pr.ask_at:
        print("  So nothing happens: the evidence is too weak to ask anyone.")
    else:
        print("  The engine keeps them apart (a guard held the merge); see the queue.")
    return 0


def blocking_counts(engine: Engine) -> dict:
    recs = list(records(engine).values())
    n = len(recs)
    out = {"records": n, "all_pairs": n * (n - 1) // 2, "rules": []}
    union = set()
    for kind, rules in (("match", engine.et.match_rules), ("candidate", engine.et.candidate_rules)):
        for rule in rules:
            blocks = defaultdict(list)
            for r in recs:
                key = tuple(
                    r[f] if rule.kind == "exact" else r[NORM_PREFIX + f] for f in rule.fields
                )
                if all(v is not None for v in key):
                    blocks[key].append(r)
            pairs = set()
            for block in blocks.values():
                for a, b in combinations(block, 2):
                    if rule.when_key_missing and a["key_raw"] and b["key_raw"]:
                        continue
                    pairs.add(tuple(sorted((a["record_id"], b["record_id"]))))
            union |= pairs
            out["rules"].append(
                {"rule": rule.name, "use": kind, "kind": rule.kind, "pairs": len(pairs)}
            )
    out["compared"] = len(union)
    return out


def cmd_blocking(args) -> int:
    engine = load(args)
    c = blocking_counts(engine)
    print(
        f"{c['records']} records. Comparing every record with every other: {c['all_pairs']} pairs."
    )
    print("Blocking: each rule only looks at records that share its comparison values.")
    table(c["rules"], ["rule", "use", "kind", "pairs"], ["rule", "used to", "kind", "pairs"])
    share = c["compared"] / c["all_pairs"] if c["all_pairs"] else 0
    print(f"\nAll rules together look at {c['compared']} pairs: {share:.1%} of all pairs.")
    big = 1_000_000
    print(f"At {big:,} records, all against all would be {big * (big - 1) // 2:,} pairs.")
    return 0


def cmd_entity(args) -> int:
    engine = load(args)
    recs = records(engine)
    ent = entity_of(engine, args.record)
    ids = engine.records_of(ent)
    print(f"Entity {label(engine, ent)!r} ({ent}) has {len(ids)} record(s):")
    table([recs[i] for i in ids], all_cols(engine.et))
    inside = set(ids)
    links = [
        p
        for p in engine.db.query(f"SELECT a, b, rule FROM {engine.t.pairs} ORDER BY a, b")
        if p["a"] in inside
    ]
    links += [
        {**p, "rule": f"person: {p['decided_by']}"}
        for p in person_links(engine)
        if p["a"] in inside
    ]
    if links:
        print(
            "\nWhat joined them (each line: two records and the rule or person that matched them):"
        )
        table(links, ["a", "b", "rule"], ["record", "record", "matched by"])
    graph = defaultdict(set)
    for p in links:
        graph[p["a"]].add(p["b"])
        graph[p["b"]].add(p["a"])
    chains = []
    for x, y in combinations(ids, 2):
        if y not in graph[x]:
            path = _paths(graph, x).get(y)
            if path:
                chains.append(path)
    for path in chains[:5]:
        print(f"\n{path[0]} and {path[-1]} never matched directly; a chain joins them:")
        print("  " + " -> ".join(path))
    if len(chains) > 5:
        print(f"  ... and {len(chains) - 5} more chains")
    if len(ids) > 1 and not chains:
        print("\nEvery record matched every other directly: no chains.")
    return 0


def _paths(graph: dict, root: str) -> dict[str, list[str]]:
    paths = {root: [root]}
    queue = deque([root])
    while queue:
        cur = queue.popleft()
        for nxt in sorted(graph[cur]):
            if nxt not in paths:
                paths[nxt] = paths[cur] + [nxt]
                queue.append(nxt)
    return paths


def cmd_values(args) -> int:
    engine = load(args)
    ent = entity_of(engine, args.record) if args.record else None
    rows = []
    for row in engine.view(args.view, ent):
        rows.append({**row, "entity": label(engine, row["entity_id"]), "how": how(row, engine)})
    rows.sort(key=lambda r: (str(r["entity"]).lower(), r["entity_id"], r["attribute"]))
    print(f"View {args.view!r}: {len(rows)} values")
    table(
        rows, ["entity", "attribute", "value", "how"], ["entity", "attribute", "value", "chosen by"]
    )
    return 0


def cmd_views(args) -> int:
    engine = load(args)
    ent = entity_of(engine, args.record)
    names = [v.name for v in engine.et.views]
    by = {n: {r["attribute"]: r for r in engine.view(n, ent)} for n in names}
    rows = []
    for attr in engine.et.attribute_names:
        row = {"attribute": attr}
        for n in names:
            v = by[n].get(attr)
            row[n] = "(conflict)" if v and v["status"] == "conflict" else (v or {}).get("value")
        row["differ"] = "<- differs" if len({str(row[n]) for n in names}) > 1 else " "
        rows.append(row)
    print(f"Entity {label(engine, ent)!r}, one column per view ('-' = no value in that view):")
    table(rows, ["attribute", *names, "differ"], ["attribute", *names, ""])
    return 0


def cmd_lineage(args) -> int:
    engine = load(args)
    recs = records(engine)
    ent = entity_of(engine, args.record)
    order = rule_order(engine, args.attribute)
    rows = [r for r in engine.view(args.view, ent) if r["attribute"] == args.attribute]
    print(f"Entity {label(engine, ent)!r}, attribute {args.attribute!r}, view {args.view!r}")
    if not rows:
        print("No value in this view: no record that the view may use gives one.")
        return 0
    row = rows[0]
    print(f"  value:     {_cell(row['value'])}")
    print(f"  chosen by: {how(row, engine)}")
    print(f"  rule order for {args.attribute}: {order}")
    if row["status"] == "decided":
        d = engine.db.query(
            f"SELECT decided_by, question, accepts FROM {engine.t.decisions} "
            f"WHERE decision_id = {quote_literal(row['decision_id'])}"
        )[0]
        print(f"  the person was asked: {d['question']!r}")
        if d["accepts"]:
            print(f"  it accepted proposal {d['accepts']}")
    used = set(engine.lineage(args.view, ent, args.attribute))
    corrected = {
        r["corrects"]: r["record_id"]
        for r in recs.values()
        if r["corrects"] and r.get(args.attribute) is not None
    }
    only_confirmed = next(v.only_confirmed for v in engine.et.views if v.name == args.view)
    out = []
    for rid in engine.records_of(ent):
        r = recs[rid]
        if r.get(args.attribute) is None:
            continue
        if rid in used:
            note = "used: the value comes from here"
        elif only_confirmed and not r["confirmed"]:
            note = "not in this view (proposed)"
        elif rid in corrected:
            note = f"corrected by {corrected[rid]}"
        elif row["status"] == "conflict":
            note = "in conflict"
        elif row["status"] == "decided":
            note = "not chosen by the person"
        else:
            note = "lost to a rule"
        out.append({**r, "value": r[args.attribute], "note": note})
    print("\nEvery record of this entity that gives a value:")
    table(out, ["record_id", "source", "value", "status", "updated", "note"])
    return 0


def queue_items(engine: Engine) -> list[dict]:
    recs = records(engine)
    items = []
    for item in engine.steward_queue():
        if item["kind"] == "conflict":
            claims = []
            for c in item["claims"]:
                r = recs[c["record_id"]]
                claims.append({**c, "status": r["status"], "updated": r["updated"]})
            first = sorted(c["record_id"] for c in item["claims"])[0]
            items.append(
                {
                    **item,
                    "claims": claims,
                    "selector": f"--conflict {first} {item['attribute']} --view {item['view']}",
                }
            )
        elif item["kind"] == "candidate_group":  # one item in the engine, a pair per line here
            for p in item["pairs"]:
                items.append({**p, "selector": f"--pair {p['a']} {p['b']}", "group": item})
        else:
            items.append({**item, "selector": f"--pair {item['a']} {item['b']}"})
    return items


def cmd_queue(args) -> int:
    engine = load(args)
    recs = records(engine)
    items = queue_items(engine)
    if not items:
        print("The steward queue is empty: nothing needs a person.")
        return 0
    print(f"The steward queue has {len(items)} item(s) that need a person.\n")
    for n, item in enumerate(items, start=1):
        if item["kind"] == "conflict":
            print(
                f"{n}. CONFLICT on {item['attribute']!r} of {label(engine, item['entity_id'])!r} "
                f"(view {item['view']}) [item {item['item_id'][:8]}]"
            )
            table(item["claims"], ["source", "record_id", "value", "status", "updated"])
            print(
                f"   Rule order: {rule_order(engine, item['attribute'])}; none of them settles it."
            )
            for d in item.get("earlier_decisions", []):
                print(
                    f"   Asked again: {d['decided_by']} chose {d['value']!r} before; since then "
                    f"record(s) {', '.join(d['new_claims'] or [])} brought another value."
                )
            answer = "--value <one of the values>"
        else:
            a, b = recs[item["a"]], recs[item["b"]]
            print(
                f"{n}. POSSIBLE DUPLICATE, found by candidate rule {item['rule']!r} "
                f"[item {item['item_id'][:8]}]"
            )
            print(f"   The question: {item['question']}")
            if "group" in item:
                g = item["group"]
                print(
                    f"   Part of one group: {g['pair_count']} pairs link records "
                    f"{', '.join(g['records'])}; each pair is answered on its own."
                )
            fields = [
                "source",
                *engine.et.key_fields,
                *engine.et.attribute_names,
                "status",
                "updated",
            ]
            rows = [{"field": f, "a": a.get(f), "b": b.get(f)} for f in dict.fromkeys(fields)]
            table(rows, ["field", "a", "b"], ["field", a["record_id"], b["record_id"]])
            answer = "--same | --different"
        where = (
            f"--entity {shown_path(args.entity)} --db {shown_path(args.db)} --store"
            if args.store
            else "--db <state file>"
        )
        print(
            f"   To answer it: python tutorial/tour.py decide {item['selector']} {answer} "
            f"{where}\n   (it records nothing: it prints the command you run yourself)\n"
        )
    return 0


def find_item(engine: Engine, args) -> dict:
    items = queue_items(engine)
    if args.item:
        hits = [i for i in items if i["item_id"].startswith(args.item)]
    elif args.pair:
        want = tuple(sorted(args.pair))
        hits = [i for i in items if i["kind"] == "candidate" and (i["a"], i["b"]) == want]
    elif args.conflict:
        rec, attr = args.conflict
        ent = entity_of(engine, rec)
        hits = [
            i
            for i in items
            if i["kind"] == "conflict"
            and i["entity_id"] == ent
            and i["attribute"] == attr
            and i["view"] == args.view
        ]
    else:
        raise SystemExit("name the item: an item id, --pair A B, or --conflict RECORD ATTRIBUTE")
    if len(hits) != 1:
        raise SystemExit(
            f"found {len(hits)} open items that fit; see them with: python tutorial/tour.py queue"
        )
    return hits[0]


def _answer(args, item) -> dict:
    if item["kind"] == "conflict":
        if args.value is None:
            raise SystemExit("a conflict is answered with --value")
        return {"value": args.value}
    if args.same == args.different:
        raise SystemExit("a possible duplicate is answered with --same or --different")
    return {"same": bool(args.same)}


def _choice(q, args, item) -> str:
    """The option of the question ``q`` that --value, --same or --different names."""
    answer = _answer(args, item)
    if q.kind == "conflict":
        return str(answer["value"])
    if q.kind == "side":  # a record linked to both sides: which side is it on?
        other = item["b"] if q.contested == item["a"] else item["a"]
        return other if answer["same"] else "<choice>"
    return "same" if answer["same"] else "different"


def cmd_decide(args) -> int:
    """Print the command the person runs to record their answer. Records nothing."""
    if args.by is not None or args.question is not None:
        print(
            "Refused: tour.py decide records nothing and takes no person or question. It prints "
            "the concilium decide command, which the person runs themselves: it shows them the "
            "question and records their answer under their own name."
        )
        return 2
    if not args.db:
        print(
            "Refused: give --db <state file>. A decision is kept in a state file, and the command "
            "you run opens it."
        )
        return 2
    engine = load(args)
    item = find_item(engine, args)
    try:
        q = question_for(engine, item["item_id"])
        choice = _choice(q, args, item)
    except NotAnswerable as e:
        print(f"Refused: {e}")
        return 1
    if choice != "<choice>" and choice not in q.options:
        print(f"Refused: {choice!r} is not one of the options {list(q.options)}.")
        return 1
    cmd = decide_command(
        engine,
        item["item_id"],
        person=None,
        choice=choice,
        accepts=args.accepts,
        definition=definition_file(args),
    )
    engine.db.con.close()  # the person's command opens the state file next
    print("Nothing is recorded yet: only you decide. Run this command yourself:\n")
    print(f"    {cmd}\n")
    if choice == "<choice>":
        print(f"Replace <choice> with one of: {', '.join(q.options)}.")
    print(
        "It shows you the question and the options and records your answer under your name\n"
        '($CONCILIUM_PERSON, or add --person "Your Name"). In a terminal it asks you to confirm.\n'
        "In Claude Code, type ! and then the command, so that you run it and not the agent; add\n"
        "--yes there, since it has no terminal to ask in (typing --yes is your confirmation)."
    )
    return 0


def cmd_propose(args) -> int:
    engine = load(args)
    item = find_item(engine, args)
    answer = _answer(args, item)
    try:
        pid = engine.propose(
            item["item_id"], proposed_by=Model(args.model), reason=args.reason, **answer
        )
    except (GuardError, ValueError) as e:
        print(f"Refused: {e}")
        return 1
    print(f"Recorded proposal {pid} by {args.model}. A proposal changes no view;")
    print("the person sees it as a suggestion when they decide, and may accept it:")
    print(f"python tutorial/tour.py decide ... --accepts {pid}")
    return 0


def cmd_decisions(args) -> int:
    engine = load(args)
    rows = engine.decisions()
    for r in rows:
        r["said"] = r["question"] if r["kind"] == "person" else f"reason: {r['reason']}"
    print(f"{len(rows)} decision(s) and proposal(s)")
    if rows:
        table(
            rows,
            ["decided_at", "kind", "item_type", "value", "decided_by", "said", "accepts"],
            ["when", "kind", "about", "answer", "by", "question shown / reason", "accepts"],
        )
    return 0


# ---------------------------------------------------------------------- lesson 14: the vault

LIBRARY = HERE.parent / "examples" / "library"
LIBRARY_FILES = ("members.csv", "events.csv", "loans.csv", "questions.md", "model.toml")


def cmd_library(args) -> int:
    """Copy the library example's sample data and its draft model into a folder of its own."""
    to = Path(args.folder)
    to.mkdir(parents=True, exist_ok=True)
    replaced = [f for f in LIBRARY_FILES if (to / f).exists()]
    for f in LIBRARY_FILES:
        (to / f).write_bytes((LIBRARY / f).read_bytes())
    rows = {}
    for f in LIBRARY_FILES:
        if f.endswith(".csv"):
            with open(to / f, newline="", encoding="utf-8") as fh:
                rows[f] = sum(1 for _ in csv.DictReader(fh))
    print(f"Copied the library example (made-up data) to {shown_path(to)}:")
    for f, n in rows.items():
        print(f"  {f}: {n} rows")
    print("  questions.md: the questions the model must answer")
    print("  model.toml: the draft model of concilium model suggest (nothing accepted yet)")
    if replaced:
        print(f"Replaced {len(replaced)} file(s) that were there: {', '.join(replaced)}.")
    return 0


def _elements(data: dict):
    """(section, element, a readable name) for each element of a model's TOML data."""
    for section, items in data.items():
        if section == "model":
            continue
        for item in items:
            name = item.get("name") or item.get("target") or ",".join(item.get("pit", []))
            yield section, item, name


KINDS = {
    "sources": "source",
    "hubs": "hub",
    "links": "link",
    "satellites": "satellite",
    "business_vault": "point-in-time",
    "dimensions": "dimension",
    "facts": "fact",
    "metrics": "metric",
    "checks": "check",
}


def _open_elements(data: dict) -> list[tuple[str, dict, str]]:
    """The elements a person has still to accept (a metric's draft too: accepting it confirms
    the drafted measure)."""
    return [(s, item, name) for s, item, name in _elements(data) if not item.get("accepted_by")]


def cmd_review(args) -> int:
    """Show each element of a model not yet accepted, its evidence and its question. Records
    nothing: it prints the command the person runs to accept them."""
    data = read_toml(args.model)
    todo = _open_elements(data)
    if not todo:
        print("Every element is accepted already.")
        return 0
    print(f"{len(todo)} element(s) wait for a person. Read each why; answer each ask.\n")
    for n, (section, item, name) in enumerate(todo, start=1):
        print(f"{n}. {KINDS.get(section, section)} {name!r}")
        print(f"   why: {item.get('why', '(none)')}")
        if item.get("ask"):
            print(f"   ASK: {item['ask']}")
            print(
                "   Accepting it as drafted answers yes; to answer no, edit the element first "
                "(for the link loan: take events.attendee_id out of refers_to)."
            )
        if section == "metrics":
            m = item.get("measure", {})
            print(
                f"   measure: the {m.get('agg')} of {m.get('column')} on "
                f"{m.get('link') or m.get('satellite')}; accepting it confirms the draft"
            )
    print(
        "\nNothing is accepted yet: only you accept. When you have read them, run this yourself:\n"
    )
    print(f"    python tutorial/tour.py accept {shown_path(args.model)}\n")
    print(
        'It records you ($CONCILIUM_PERSON, or add --person "Your Name") as accepted_by on each\n'
        "element above and takes out the asks you answered. In a terminal it asks you to confirm.\n"
        "In Claude Code, type ! and then the command, so that you run it and not the agent; add\n"
        "--yes there (typing --yes is your confirmation)."
    )
    return 0


def cmd_accept(args) -> int:
    """The person accepts every element `review` showed: accepted_by = the person."""
    from concilium.model import dump_model, load_model

    person = (args.person or os.environ.get("CONCILIUM_PERSON") or "").strip()
    if not person:
        print(
            'Refused: who accepts? Give --person "Your Name" or set CONCILIUM_PERSON: the model '
            "records the person who accepted each element. An agent never accepts for you."
        )
        return 2
    path = Path(args.model)
    text = path.read_text(encoding="utf-8")
    data = tomllib.loads(text)
    todo = _open_elements(data)
    if not todo:
        print("Every element is accepted already.")
        return 0
    asks = [name for _, item, name in todo if item.get("ask")]
    if not args.yes:
        if not sys.stdin.isatty():
            print("error: confirm with --yes (no terminal to ask in)", file=sys.stderr)
            return 2
        what = f"Accept {len(todo)} element(s) as {person}"
        if asks:
            what += f", answering the ask of {', '.join(asks)} as drafted"
        if input(f"{what}? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Nothing accepted.")
            return 1
    for _, item, _ in todo:
        item.pop("ask", None)
        item.pop("draft", None)
        item["accepted_by"] = person
    first = text.splitlines()[0][2:] if text.startswith("# ") else "A model."
    header = [
        first,
        f"Reviewed and accepted by {person} (tutorial/tour.py accept).",
        "Check it with: concilium model check <this file>",
    ]
    tmp = path.with_suffix(".toml.tmp")  # the file must still be a model before it replaces
    tmp.write_text(dump_model(data, header=header), encoding="utf-8")
    try:
        load_model(tmp)
    except Exception as e:
        tmp.unlink()
        print(f"error: the model would not load after accepting: {e}", file=sys.stderr)
        return 2
    tmp.replace(path)
    print(f"Accepted {len(todo)} element(s), accepted by {person}.", end="")
    print(f" Answered the ask of {', '.join(asks)} as drafted." if asks else "")
    return 0


def cmd_sql(args) -> int:
    """A read-only query on a DuckDB file (the warehouse dbt built), printed as a table."""
    import duckdb

    if not Path(args.database).is_file():
        print(f"error: no database {args.database}: build it first", file=sys.stderr)
        return 2
    con = duckdb.connect(args.database, read_only=True)
    try:
        for extra in args.attach or []:  # as its file name: export.duckdb is export
            con.execute(f"ATTACH {quote_literal(extra)} AS {Path(extra).stem} (READ_ONLY)")
        cur = con.execute(args.query)
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
    except duckdb.Error as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    finally:
        con.close()
    print(f"{len(rows)} row(s)")
    if rows:
        table(rows, cols)
    return 0


def cmd_change(args) -> int:
    """Append a new version of one record to a source file: one column changed, observed now."""
    from datetime import UTC, datetime

    path = Path(args.file)
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        print(f"error: {path} has no rows", file=sys.stderr)
        return 2
    cols = list(rows[0])
    key, at = cols[0], args.observed_at
    if args.column not in cols or at not in cols:
        print(f"error: {path} has no column {args.column!r} or {at!r}", file=sys.stderr)
        return 2
    versions = [r for r in rows if r[key] == args.record]
    if not versions:
        print(f"error: no record {args.record!r} in {path}", file=sys.stderr)
        return 2
    row = dict(max(versions, key=lambda r: r[at]))
    old = row[args.column]
    row[args.column] = args.value
    row[at] = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    with open(path, "a", newline="", encoding="utf-8") as f:
        csv.DictWriter(f, fieldnames=cols, lineterminator="\n").writerow(row)
    print(
        f"Added a new version of {args.record} to {shown_path(path)}: {args.column} "
        f"{old!r} -> {args.value!r}, {at} {row[at]}. The old row stays: a source keeps history."
    )
    return 0


def cmd_drop_test(args) -> int:
    """A hand edit, as a colleague might make it: take the unique test off the first hub's hash
    key in the generated project (lesson 14 shows that the ontology check catches it)."""
    path = Path(args.project) / "models" / "raw_vault" / "_raw_vault.yml"
    if not path.is_file():
        print(f"error: {path} is not there: generate the project first", file=sys.stderr)
        return 2
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    hub = next((i for i, x in enumerate(lines) if x.startswith('  - name: "hub_')), None)
    start = None
    if hub is not None:
        for i in range(hub + 1, len(lines)):
            if lines[i].startswith("  - name: "):
                break
            if lines[i].strip() == "- unique:":
                start = i
                break
    if start is None:
        print("Nothing to drop: the first hub has no unique test (edited already?)")
        return 1
    indent = len(lines[start]) - len(lines[start].lstrip())
    end = start + 1
    while end < len(lines) and len(lines[end]) - len(lines[end].lstrip()) > indent:
        end += 1
    model = lines[hub].split('"')[1]
    del lines[start:end]
    path.write_text("".join(lines), encoding="utf-8")
    print(
        f"Hand edit: dropped the unique test on {model}'s hash key from "
        f"{shown_path(path)} ({end - start} lines)."
    )
    return 0


def cmd_reset(args) -> int:
    """Remove everything the lessons wrote: the tutorial's own folder, .mdm-tutor/."""
    import shutil
    import subprocess

    folder = Path(args.folder)
    if not folder.name.endswith("mdm-tutor"):
        print(f"Refused: reset removes only the tutorial's folder (.mdm-tutor/), not {folder}.")
        return 2
    if not folder.exists():
        print(
            f"Nothing to remove: {shown_path(folder)} is not there. The tutorial is at its default."
        )
        return 0
    try:  # never a file git keeps
        tracked = subprocess.run(
            ["git", "ls-files", "--", str(folder)], capture_output=True, text=True, timeout=30
        ).stdout.split()
    except OSError:
        tracked = []
    if tracked:
        print(f"Refused: git keeps {len(tracked)} file(s) in {shown_path(folder)}; remove none.")
        return 2
    import gc

    gc.collect()  # close this process's stores in the folder (Windows cannot remove open files)
    entries = sorted(folder.iterdir())
    busy: list[str] = []

    def in_use(func, path, exc):  # shutil.rmtree's onexc: a file another program has open
        if isinstance(exc, PermissionError):
            busy.append(shown_path(path))
        elif not (busy and func is os.rmdir):  # a folder still holding a file in use: kept
            raise exc

    for e in entries:
        n = sum(1 for _ in e.rglob("*")) + 1 if e.is_dir() else 1
        before = len(busy)
        if e.is_dir():
            shutil.rmtree(e, **_onexc(in_use))
        else:
            try:
                e.unlink()
            except PermissionError:
                busy.append(shown_path(e))
        if len(busy) == before:
            print(f"  removed {shown_path(e)}{'/' if e.is_dir() else ''} ({n} file(s) and folders)")
    if busy:
        print(
            f"Not removed: {', '.join(busy)}, open in another program (on Windows a file in use "
            "cannot be removed). Close that program (a database viewer, a Python session, "
            "another concilium command) and run reset again; the rest is removed."
        )
        return 3
    folder.rmdir()
    print(
        f"Removed {shown_path(folder)} ({len(entries)} entries): every lesson's state, the "
        "library copy, its store, export, dbt project and warehouse. The tutorial is at its "
        "default; git status shows nothing new."
    )
    return 0


def _onexc(handler) -> dict:
    """shutil.rmtree's error handler: ``onexc`` from Python 3.12, ``onerror`` before."""
    if sys.version_info >= (3, 12):
        return {"onexc": handler}
    return {"onerror": lambda func, path, info: handler(func, path, info[1])}


NO_PARAM_CQS = ("CQ06", "CQ10", "CQ11", "CQ13")


def cmd_check(args) -> int:
    from concilium.ontology import query_text, validate

    engine = load(args)
    g = engine.to_rdf()
    conforms, report = validate(g)
    print(f"Lineage exported as RDF: {len(g)} triples.")
    print(f"SHACL check against ontology/shapes.ttl: {'conforms' if conforms else 'FAILS'}")
    if not conforms:
        print(report)
    if args.rdf:
        g.serialize(args.rdf, format="turtle")
        print(f"Written to {args.rdf}")
    for cq in args.cq or NO_PARAM_CQS:
        text = query_text(cq)
        question = text.splitlines()[0].lstrip("# ").split(" ", 1)[1]
        rows = list(g.query(text))
        print(f"\n{cq}: {question}")
        print(
            f"  {len(rows)} answer(s)" + (" (empty is the expected answer)" if cq == "CQ13" else "")
        )
        for row in rows:
            print("  - " + ", ".join(_short(v) for v in row))
    return 0 if conforms else 1


def _short(v) -> str:
    s = str(v) if v is not None else "-"
    return s.rsplit("/", 1)[-1] if s.startswith("urn:") else s


def score_data(engine: Engine, answers: dict, overlays=()) -> dict:
    """Compare the engine's clusters, current values and queue with an answer key. A queue
    item marked with an ``overlay`` is only expected when that file is laid over the
    definition (--add)."""
    active = {Path(o).name for o in overlays}
    truth = {r: e["id"] for e in answers["entities"] for r in e["records"]}
    idea = {e["id"]: e["idea"] for e in answers["entities"]}
    ent_of = {r: engine.entity_of(r) for r in truth}
    true_pairs = {p for p in combinations(sorted(truth), 2) if truth[p[0]] == truth[p[1]]}
    got_pairs = {p for p in combinations(sorted(truth), 2) if ent_of[p[0]] == ent_of[p[1]]}
    right = true_pairs & got_pairs
    false_merges = sorted(got_pairs - true_pairs)
    by_true = defaultdict(set)
    for r, t in truth.items():
        by_true[t].add(ent_of[r])
    missed = sorted(t for t, ents in by_true.items() if len(ents) > 1)

    view = engine.et.views[0].name
    values = {"right": [], "wrong": [], "waiting": []}
    for e in answers["entities"]:
        got = {r["attribute"]: r for r in engine.view(view, ent_of[e["records"][0]])}
        for attr, want in e["values"].items():
            row = got.get(attr)
            item = {
                "entity": e["id"],
                "attribute": attr,
                "want": want["value"],
                "reason": want["reason"],
            }
            if row and row["status"] == "conflict":
                values["waiting"].append({**item, "got": None})
            elif norm_text(engine, (row or {}).get("value")) == norm_text(engine, want["value"]):
                values["right"].append({**item, "got": (row or {}).get("value")})
            else:
                values["wrong"].append({**item, "got": (row or {}).get("value")})

    open_conf = {(c["entity_id"], c["attribute"]) for c in engine.open_conflicts()}
    open_cand = {(c["a"], c["b"]) for c in engine.open_candidates()}
    queue = []
    for q in answers.get("steward_queue", []):
        if q.get("overlay") and q["overlay"] not in active:
            continue
        if q["kind"] == "conflict":
            asked = (ent_of[q["records"][0]], q["attribute"]) in open_conf
        else:
            asked = tuple(sorted(q["records"])) in open_cand
        queue.append({**q, "open": asked})
    return {
        "true_pairs": len(true_pairs),
        "predicted_pairs": len(got_pairs),
        "right_pairs": len(right),
        "precision": len(right) / len(got_pairs) if got_pairs else 1.0,
        "recall": len(right) / len(true_pairs) if true_pairs else 1.0,
        "false_merges": [
            {"a": a, "b": b, "true_a": truth[a], "true_b": truth[b], "idea": idea[truth[a]]}
            for a, b in false_merges
        ],
        "missed": [
            {"entity": t, "records": sorted(r for r in truth if truth[r] == t), "idea": idea[t]}
            for t in missed
        ],
        "values": values,
        "queue": queue,
    }


def cmd_score(args) -> int:
    engine = load(args)
    answers = json.loads(Path(args.answers).read_text(encoding="utf-8"))
    s = score_data(engine, answers, args.add or [])
    print("Matching: pairs of records that belong to the same entity")
    print(f"  pairs in the answer key:         {s['true_pairs']}")
    print(f"  pairs the engine put together:   {s['predicted_pairs']}")
    print(f"  of those, right:                 {s['right_pairs']}")
    print(f"  precision {s['precision']:.3f}  (of the pairs it joined, the share that is right)")
    print(f"  recall    {s['recall']:.3f}  (of the pairs it should join, the share it found)")
    if s["false_merges"]:
        print("\nWrong merges (they lower precision):")
        for m in s["false_merges"]:
            print(f"  {m['a']} + {m['b']}: {m['true_a']} is not {m['true_b']}. {m['idea']}")
    if s["missed"]:
        print("\nMissed (they lower recall):")
        for m in s["missed"]:
            print(f"  {m['entity']} ({', '.join(m['records'])}): {m['idea']}")
    v = s["values"]
    total = sum(len(x) for x in v.values())
    print(f"\nValues in the {engine.et.views[0].name!r} view: {total}")
    print(
        f"  right {len(v['right'])}, wrong {len(v['wrong'])}, waiting for a person {len(v['waiting'])}"
    )
    for w in v["wrong"]:
        print(
            f"  wrong: {w['entity']} {w['attribute']} = {w['got']!r}, answer {w['want']!r}. {w['reason']}"
        )
    for w in v["waiting"]:
        print(f"  waiting: {w['entity']} {w['attribute']}, answer {w['want']!r}. {w['reason']}")
    if s["queue"]:
        print("\nThe steward questions in the answer key:")
        for q in s["queue"]:
            state = "open in the queue" if q["open"] else "not open (decided, or not asked)"
            what = q.get("attribute", "same or different?")
            print(
                f"  {', '.join(q['records'])} {what}: {state}; right answer {q['right_answer']!r}"
            )
    return 0


# ---------------------------------------------------------------------- parser


def parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--entity", default=str(DEFAULT_ENTITY), help="entity definition (TOML)")
    common.add_argument("--records", default=str(DEFAULT_RECORDS), help="records (CSV, Parquet)")
    common.add_argument("--db", help="DuckDB file that keeps state and decisions between commands")
    common.add_argument(
        "--add",
        action="append",
        metavar="TOML",
        help="lay this file over the definition (repeatable), e.g. tutorial/data/fuzzy.toml",
    )
    common.add_argument(
        "--store",
        action="store_true",
        help="open the store in --db as concilium model load wrote it, without loading --records "
        "(lesson 14)",
    )

    p = argparse.ArgumentParser(prog="tour", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, func, help_):
        s = sub.add_parser(name, parents=[common], help=help_)
        s.set_defaults(func=func)
        return s

    s = add("records", cmd_records, "show the source records")
    s.add_argument("ids", nargs="*", help="only these record ids")
    s.add_argument("--source", help="only this source")
    s.add_argument("--all", action="store_true", help="every column")
    add("entities", cmd_entities, "the entities and the records in each")
    s = add("pairs", cmd_pairs, "the matched pairs and the rule behind each")
    s.add_argument("--rule", help="only this rule")
    s = add("normalise", cmd_normalise, "show how values look after normalising")
    s.add_argument("text", nargs="+")
    add("blocking", cmd_blocking, "how many pairs blocking saves")
    s = add("match", cmd_match, "what the matching model says about two records (lesson 5)")
    s.add_argument("pair_ids", nargs=2, metavar=("A", "B"))
    s = add("entity", cmd_entity, "one entity: its records and what joined them")
    s.add_argument("record", help="any record of the entity")
    s = add("values", cmd_values, "the values of a view and the rule behind each")
    s.add_argument("record", nargs="?", help="only the entity of this record")
    s.add_argument("--view", default="current")
    s = add("views", cmd_views, "one entity, one column per view")
    s.add_argument("record")
    s = add("lineage", cmd_lineage, "why is this value here?")
    s.add_argument("record")
    s.add_argument("attribute")
    s.add_argument("--view", default="current")
    add("queue", cmd_queue, "the steward queue, item by item")
    for name, func, help_ in (
        (
            "decide",
            cmd_decide,
            "the command a person runs to answer a queue item (records nothing itself)",
        ),
        ("propose", cmd_propose, "a model or agent proposes an answer (changes nothing)"),
    ):
        s = add(name, func, help_)
        s.add_argument("item", nargs="?", help="item id (or its first characters)")
        s.add_argument("--pair", nargs=2, metavar=("A", "B"), help="a possible duplicate")
        s.add_argument("--conflict", nargs=2, metavar=("RECORD", "ATTRIBUTE"), help="a conflict")
        s.add_argument("--view", default="current", help="the view of the conflict")
        s.add_argument("--value", help="the chosen value, for a conflict")
        s.add_argument("--same", action="store_true", help="the two records are one entity")
        s.add_argument("--different", action="store_true", help="the two records are not")
        if name == "decide":
            s.add_argument("--accepts", help="the proposal id the person's answer accepts")
            # gone: the person runs concilium decide, which records them and its own question
            s.add_argument("--by", help=argparse.SUPPRESS)
            s.add_argument("--question", help=argparse.SUPPRESS)
        else:
            s.add_argument("--model", required=True, help="the model or agent that proposes")
            s.add_argument("--reason", required=True, help="why")
    add("decisions", cmd_decisions, "the decisions and proposals recorded")
    s = add("check", cmd_check, "export lineage as RDF, check it with SHACL, ask the CQs")
    s.add_argument("--rdf", help="also write the Turtle to this file")
    s.add_argument("--cq", action="append", help=f"a question to ask; default {NO_PARAM_CQS}")
    s = add("score", cmd_score, "compare the result with an answer key")
    s.add_argument("--answers", default=str(DEFAULT_ANSWERS))

    def plain(name, func, help_):  # lesson 14's commands take no definition or records
        s = sub.add_parser(name, help=help_)
        s.set_defaults(func=func)
        return s

    s = plain("library", cmd_library, "copy the library example's files and draft model")
    s.add_argument("folder")
    s = plain("review", cmd_review, "a model's elements that wait for a person (records nothing)")
    s.add_argument("model")
    s = plain("accept", cmd_accept, "the person accepts the elements review showed")
    s.add_argument("model")
    s.add_argument("--person", help="who accepts: you (default: $CONCILIUM_PERSON)")
    s.add_argument("--yes", action="store_true", help="accept without asking to confirm")
    s = plain("sql", cmd_sql, "a read-only query on a DuckDB file, as a table")
    s.add_argument("database")
    s.add_argument("query")
    s.add_argument("--attach", action="append", help="also attach this DuckDB file (read-only)")
    s = plain("change", cmd_change, "add a new version of a record to a source file")
    s.add_argument("file")
    s.add_argument("record", help="the record id (the file's first column)")
    s.add_argument("column")
    s.add_argument("value")
    s.add_argument("--observed-at", default="updated_at", help="the version column")
    s = plain("drop-test", cmd_drop_test, "a hand edit: drop a test from a generated project")
    s.add_argument("project")
    s = plain("reset", cmd_reset, "remove everything the lessons wrote (.mdm-tutor/)")
    s.add_argument("folder", nargs="?", default=".mdm-tutor")
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
