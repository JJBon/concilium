"""A small CLI for developers, tests and demos."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .config import EntityType
from .engine import DefinitionChanged, Engine


def main(argv: list[str] | None = None) -> int:
    """The concilium command. A store that another program holds stops any command with a
    plain message (which file, what to do) and exit 3, never a traceback."""
    from .backend import WriterBusy

    _utf8_when_redirected()
    try:
        return _main(argv)
    except WriterBusy as e:
        print(f"error: {e}", file=sys.stderr)
        return 3


def _toml_path(path: str, windows: bool | None = None) -> str:
    """A path as a TOML string to paste into a definition. A Windows path is written with
    forward slashes, which Windows reads too, so that its backslashes are not TOML escapes
    (``"C:\\models\\m.json"`` is not valid TOML); the string is escaped in any case."""
    import json
    import os
    from pathlib import PureWindowsPath

    if os.name == "nt" if windows is None else windows:
        path = PureWindowsPath(path).as_posix()
    return json.dumps(path, ensure_ascii=False)


def _utf8_when_redirected() -> None:
    """Output that goes to a pipe or a file is UTF-8 on every system. On Windows it would be the
    locale's code page (cp1252, say), which cannot write most names (Cyrillic, Greek, CJK): the
    command stopped with a UnicodeEncodeError, and a TOML or JSON file written with ``>`` must
    be UTF-8 anyway. A terminal is left as it is (Python already writes Unicode to a Windows
    console)."""
    for stream in (sys.stdout, sys.stderr):
        enc = (getattr(stream, "encoding", None) or "").lower().replace("-", "")
        if enc == "utf8" or not hasattr(stream, "reconfigure"):
            continue
        try:
            if stream.isatty():
                continue
            stream.reconfigure(encoding="utf-8")
        except (OSError, ValueError):
            pass


def _main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="concilium", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="load a table in batch mode and print a summary")
    run.add_argument("entity_type", help="entity type definition (TOML)")
    run.add_argument("source", help="CSV, Parquet or JSON file")
    run.add_argument("--db", help="DuckDB file to keep the state in (default: in memory)")
    run.add_argument("--queue", action="store_true", help="print the steward queue as JSON")
    run.add_argument("--rdf", help="write the lineage as Turtle to this file")
    run.add_argument(
        "--pairs",
        help="the pairs table of a matcher whose pairs are passed in (probabilistic.matcher): "
        "record_id_l, record_id_r, match_probability (see concilium.matching)",
    )
    rank = sub.add_parser(
        "rank-sources",
        help="estimate a source ranking from agreement between sources (no gold labels)",
    )
    rank.add_argument("entity_type", help="entity type definition (TOML)")
    rank.add_argument("source", help="CSV, Parquet or JSON file")
    rank.add_argument("--out", required=True, help="the ranking file to write (JSON)")
    rank.add_argument("--attribute", action="append", help="only these attributes (repeatable)")
    tr = sub.add_parser(
        "splink-train",
        help="train the probabilistic tier's Splink model (needs concilium[splink]); the engine "
        "never trains at run time",
    )
    tr.add_argument("entity_type", help="entity type definition with [probabilistic.training]")
    tr.add_argument("source", help="CSV, Parquet or JSON file to train on")
    tr.add_argument("--out", required=True, help="the model file to write (JSON, kept in git)")
    tr.add_argument(
        "--validate",
        metavar="FILE",
        help="a held-out labelled file, not used for training: the model's precision and recall "
        "at [probabilistic.training.validation] merge_at are written into the model file",
    )
    tr.add_argument("--validate-name", help="the name to record for that file (default: its name)")
    vm = sub.add_parser(
        "validate-matcher",
        help="compute the validation record of a matcher whose pairs are passed in, from its "
        "pairs on a held-out labelled set and that set's true clusters",
    )
    vm.add_argument("entity_type", help="entity type definition with [probabilistic] matcher")
    vm.add_argument("records", help="the held-out labelled set (CSV, Parquet or JSON)")
    vm.add_argument("--pairs", required=True, help="the matcher's pairs on that set")
    vm.add_argument(
        "--labels", required=True, help="the set's column with each record's true entity"
    )
    vm.add_argument(
        "--training",
        required=True,
        help="the records the matcher was trained or tuned on (the overlap is checked)",
    )
    vm.add_argument("--merge-at", type=float, default=0.99, help="the threshold (default 0.99)")
    vm.add_argument("--set-name", help="the name to record for the set (default: its file name)")
    vm.add_argument("--out", required=True, help="the validation record to write (JSON)")
    rl = sub.add_parser(
        "reload",
        help="score every stored record again (after a matcher or Splink upgrade); keeps "
        "people's decisions",
    )
    rl.add_argument("entity_type", help="entity type definition (TOML)")
    rl.add_argument("--db", required=True, help="the DuckDB file that keeps the state")
    rl.add_argument("--pairs", help="a matcher whose pairs are passed in: pairs of every record")
    ex = sub.add_parser(
        "export",
        help="write the store's outputs (golden satellites, references, the id registry) to a "
        "separate DuckDB file or Parquet files, for a warehouse such as dbt to read",
    )
    ex.add_argument("--db", required=True, help="the DuckDB file that keeps the state")
    ex.add_argument(
        "--out", required=True, help="a .duckdb file (replaced whole), or a directory for Parquet"
    )
    ex.add_argument("--type", action="append", dest="types", help="only this entity type")
    ex.add_argument("--format", choices=["duckdb", "parquet"], help="default: from --out")
    ex.add_argument(
        "--busy-timeout",
        type=float,
        default=30.0,
        help="while another process holds the store for writing, wait up to this many seconds "
        "(default 30)",
    )
    bd = sub.add_parser(
        "build",
        help="build a model's warehouse in order: model load (the engine reconciles), export, "
        "dbt build (vault, business vault, reconciled, marts, semantic), model check --dbt; "
        "stops at the first failure; counts only",
    )
    bd.add_argument("model", help="the model file (TOML)")
    bd.add_argument("--db", required=True, help="the DuckDB file that keeps the engine's state")
    bd.add_argument(
        "--dbt", required=True, metavar="DIR",
        help="the generated dbt project (concilium model generate; dbt deps run once)",
    )  # fmt: skip
    bd.add_argument(
        "--export", help="where the export is written (default: DIR/concilium-export.duckdb)"
    )
    bd.add_argument(
        "--busy-timeout",
        type=float,
        default=30.0,
        metavar="SECONDS",
        help="how long to wait for a store another process has open for writing (default 30)",
    )
    bd.add_argument(
        "--load-time",
        help="when this load happened, in UTC (YYYY-MM-DD, or YYYY-MM-DD HH:MM:SS): the raw "
        "vault's load date and the engine's time (default: now); later than the last load",
    )
    bd.add_argument(
        "--load-date",
        help="the day of this load, YYYY-MM-DD: the load-time point-in-time tables' last "
        "snapshot (default: the load time's day)",
    )
    bd.add_argument(
        "--full-refresh",
        action="store_true",
        help="rebuild the warehouse from the source files instead of loading into it (a "
        "warehouse from before load times needs it once); rows no longer in the files are "
        "not kept",
    )
    dc = sub.add_parser(
        "decide",
        help="a person answers one steward question (or revises a decision) in the terminal; "
        "recorded as the person running it",
    )
    dc.add_argument("entity_type", help="entity type definition (TOML)")
    dc.add_argument("--db", required=True, help="the DuckDB file that keeps the state")
    which = dc.add_mutually_exclusive_group(required=True)
    which.add_argument("--item", help="the queue item to answer (a conflict or a pair)")
    which.add_argument("--decision", help="an earlier decision of a person, to revise")
    dc.add_argument("--choice", help="the answer, one of the options shown (else asked)")
    dc.add_argument(
        "--person",
        default=os.environ.get("CONCILIUM_PERSON"),
        help="who decides: you (default: $CONCILIUM_PERSON)",
    )
    dc.add_argument(
        "--accepts",
        help="a model's proposal id that this answer accepts (kept only if it proposed the same "
        "answer)",
    )
    dc.add_argument(
        "--yes",
        action="store_true",
        help="record without asking for confirmation (in a terminal it shows the question and "
        "the choice and asks first; with no terminal to ask in, --yes is required)",
    )
    pf = sub.add_parser(
        "profile",
        help="profile a raw file before modelling it: per-column counts and format patterns, "
        "and suggested record id, source, time, keys and match pairs, each with a reason",
    )
    pf.add_argument(
        "file",
        nargs="+",
        help="CSV, Parquet or JSON (lines) file; with several, each is profiled and then they "
        "are profiled across each other (shapes, unique row ids, versions, inclusions)",
    )
    pf.add_argument(
        "--sample",
        type=int,
        default=None,
        help="profile at most this many rows, a repeatable random sample (default 100000)",
    )
    pf.add_argument(
        "--examples",
        type=int,
        default=0,
        metavar="K",
        help="also show up to K of each column's most common values (synthetic data only; "
        "default 0: no values, only counts and patterns)",
    )
    pf.add_argument("--json", action="store_true", help="print the profile as JSON, for agents")
    md = sub.add_parser(
        "model",
        help="a Data Vault model of several files: suggest a draft model.toml from their "
        "profiles, or check a model file (see docs/modelling.md)",
    )
    msub = md.add_subparsers(dest="model_cmd", required=True)
    ms = msub.add_parser(
        "suggest",
        help="profile the files together and write a draft model.toml, a why on every element "
        "and an ask where the evidence is weak; nothing is accepted for the person",
    )
    ms.add_argument("files", nargs="+", help="CSV, Parquet or JSON (lines) files")
    ms.add_argument(
        "--questions",
        help="questions.md (Q1: ..., Q2: ...): metrics are drafted only for questions that ask "
        "for a count, sum or average",
    )
    ms.add_argument("--name", help="the model's name (default: the first file's directory)")
    ms.add_argument(
        "--out", help="write the draft here (default: print it); file paths are made relative"
    )
    ms.add_argument("--force", action="store_true", help="overwrite --out if it exists")
    ms.add_argument(
        "--sample",
        type=int,
        default=None,
        help="profile at most this many rows of each file (default 100000)",
    )
    ms.add_argument(
        "--json", action="store_true", help="print the suggestion and its profile as JSON"
    )
    mk = msub.add_parser(
        "check",
        help="validate a model file: its form, then its RDF form against the model shapes; "
        "lists open questions and elements not yet accepted",
    )
    mk.add_argument("model", help="the model file (TOML)")
    mk.add_argument("--rdf", help="also write the model's RDF form as Turtle to this file")
    mk.add_argument(
        "--data",
        help="the directory with the source files (default: the paths in the model, relative "
        "to it); their headers are checked against the columns the model names",
    )
    mg = msub.add_parser(
        "generate",
        help="write the dbt project of the model's accepted elements: staging, raw vault, "
        "point-in-time tables, contracts and data tests on datavault4dbt (docs/modelling.md); "
        "refuses while an element has an ask or is a draft",
    )
    mg.add_argument("model", help="the model file (TOML)")
    mg.add_argument("--out", required=True, help="the project's directory (new, empty, or "
                    "generated before)")  # fmt: skip
    mg.add_argument(
        "--allow-drafts",
        action="store_true",
        help="generate a first look anyway: every element, accepted or not, asks and drafts too",
    )
    mg.add_argument(
        "--data",
        help="where the project reads the source files (default: the model's directory, "
        "relative to --out)",
    )
    mg.add_argument(
        "--seed",
        action="store_true",
        help="copy the source files into the project's seeds/ for dbt seed (every column as "
        "text), the sources pointing at the seeded tables: for sample data",
    )
    mg.add_argument(
        "--deprecation-days",
        type=int,
        default=90,
        metavar="N",
        help="when an information mart's columns change, its earlier version stays N days "
        "beside the new one, with that deprecation date (default 90)",
    )
    mg.add_argument(
        "--retire",
        action="append",
        default=[],
        metavar="VERSION",
        help="remove an earlier version of a mart now, before its deprecation date (as "
        "dim_member_v1; repeat for more)",
    )
    mk.add_argument(
        "--dbt",
        metavar="DIR",
        help="also check the dbt project in DIR against the model (its target/manifest.json, "
        "from dbt parse): every element has its models, columns and tests, and every dbt node "
        "traces back to an element",
    )
    mk.add_argument(
        "--parse",
        action="store_true",
        help="with --dbt: run dbt parse in DIR first (needs concilium[dbt]), so a hand edit is seen",
    )
    mk.add_argument(
        "--vault-only",
        action="store_true",
        help="with --dbt: accept a project parsed without an export, and check its vault only "
        "(without this, the golden satellites, reconciled, marts and semantic layers must be on)",
    )
    mk.add_argument(
        "--export",
        metavar="FILE",
        help="with --parse: the `concilium export` the project is built from (default: "
        "DIR/concilium-export.duckdb, as concilium build writes it); dbt parse reads only its "
        "name, so the layers built from it (golden satellites, reconciled, marts, semantic) are "
        "checked",
    )
    mk.add_argument(
        "--tests",
        action="store_true",
        help="with --dbt: per attribute, the data tests that apply to it and how many rows broke "
        "each at the last run (MQ06; counts only)",
    )
    me = msub.add_parser(
        "entities",
        help="write the entity definition of each hub and link (<type>.entity.toml, next to the "
        "model), derived from the model; --check only compares them",
    )
    me.add_argument("model", help="the model file (TOML)")
    me.add_argument("--out", help="the directory to write to (default: the model's)")
    me.add_argument(
        "--check",
        action="store_true",
        help="write nothing; exit 1 if a file is missing or differs from the model's derivation",
    )
    ml = msub.add_parser(
        "load",
        help="load every source file of the model into one store, a type per hub and link "
        "(batch mode: replaces each type's records, keeps people's decisions); prints counts",
    )
    ml.add_argument("model", help="the model file (TOML)")
    ml.add_argument("--db", required=True, help="the DuckDB file that keeps the state")
    ml.add_argument(
        "--rebuild",
        action="store_true",
        help="rebuild a type whose stored definition differs (default: refuse, naming the change)",
    )
    ig = sub.add_parser(
        "ingest",
        help="add JSON-lines records from a stream (or a file) in micro-batches, one "
        "transaction per batch; see docs/ingest.md",
    )
    ig.add_argument("--entity", required=True, help="entity type definition (TOML)")
    ig.add_argument("--db", required=True, help="the DuckDB file that keeps the state")
    ig.add_argument(
        "--jsonl", required=True, metavar="FILE", help="JSON lines to read; - for standard input"
    )
    ig.add_argument(
        "--batch-size", type=int, default=100, help="records per batch, at most (default 100)"
    )
    ig.add_argument(
        "--max-wait",
        type=float,
        default=2.0,
        help="seconds a record waits before its partial batch is added (default 2)",
    )
    ig.add_argument(
        "--on-error",
        choices=("stop", "skip"),
        default="stop",
        help="a bad line: stop there (default; the lines before it are added) or skip it",
    )
    ig.add_argument(
        "--busy-timeout",
        type=float,
        default=30.0,
        help="seconds a batch waits for another writer to finish (default 30), then stops",
    )
    mt = sub.add_parser(
        "metrics",
        help="read a build's metrics through MetricFlow, read-only (needs concilium[dbt]); see "
        "docs/metrics.md",
    )
    mtsub = mt.add_subparsers(dest="metrics_cmd", required=True)
    mtl = mtsub.add_parser(
        "list", help="each metric as a table: its columns, their types, whether it adds up"
    )
    mtq = mtsub.add_parser(
        "query", help="a metric by its dimensions, as MetricFlow answers it on the build"
    )
    for x in (mtl, mtq):
        x.add_argument("dbt", metavar="DBT_DIR", help="the built dbt project (concilium build)")
        x.add_argument(
            "--model",
            help="the model file to check the project against (model check --dbt; default: the "
            "one beside the project, that it was generated from)",
        )
    mtq.add_argument("--metric", action="append", required=True, help="a metric (repeatable)")
    mtq.add_argument(
        "--by",
        action="append",
        default=[],
        metavar="COLUMN",
        help="a column to group by (repeatable): member, member__name, metric_time__month",
    )
    mtq.add_argument(
        "--grain",
        choices=["day", "week", "month", "quarter", "year"],
        help="group by metric_time at this grain too (or, with --by metric_time, its grain)",
    )
    mtq.add_argument(
        "--where",
        action="append",
        default=[],
        help="a filter in MetricFlow's syntax (repeatable): "
        "\"{{ Dimension('member__name') }} = 'x'\"",
    )
    mtq.add_argument(
        "--order",
        action="append",
        default=[],
        help="order by a column or a metric (repeatable); --order=-name for descending",
    )
    mtq.add_argument("--limit", type=int, help="at most this many rows")
    mtq.add_argument("--sql", action="store_true", help="print MetricFlow's SQL after the rows")
    mc = sub.add_parser(
        "mcp",
        help="run the MCP server for agents over stdio (needs concilium[mcp]); see docs/mcp.md",
    )
    mc.add_argument("--entity", required=True, help="entity type definition (TOML), fixed")
    mc.add_argument("--db", required=True, help="the DuckDB file that keeps the state, fixed")
    mc.add_argument(
        "--person",
        default=os.environ.get("CONCILIUM_PERSON"),
        help="the person who answers the decision prompts (default: $CONCILIUM_PERSON); never "
        "taken from a tool call",
    )
    mc.add_argument(
        "--allow-dir",
        action="append",
        default=[],
        help="a directory the load and profile tools may read files from (repeatable; none: "
        "both are off)",
    )
    mc.add_argument(
        "--read-only", action="store_true", help="no load, profile, add, propose or decide"
    )
    mc.add_argument(
        "--agent", default="mcp-agent", help="the id proposals are recorded under (a Model)"
    )
    mc.add_argument(
        "--strict",
        action="store_true",
        default=_env_flag("CONCILIUM_STRICT"),
        help="no tool records a decision, even when the client can ask the person: resolve and "
        "revise return the question, the options and the concilium decide command for the "
        "person to run (default: $CONCILIUM_STRICT=1); recommended beyond the tutorial",
    )
    mc.add_argument(
        "--dbt",
        metavar="DIR",
        help="a built dbt project (concilium build): offers list_metrics and metric, its "
        "metrics through MetricFlow, read-only (needs concilium[dbt])",
    )
    mc.add_argument(
        "--model",
        help="with --dbt: the model file to check the project against (model check --dbt; "
        "default: the one beside the project)",
    )
    from .pg.cli import add_parser as _add_serve_parser

    _add_serve_parser(sub)
    args = p.parse_args(argv)

    if args.cmd == "decide":
        return _decide(args)
    if args.cmd == "build":
        return _build(args)
    if args.cmd == "metrics":
        return _metrics(args)
    if args.cmd == "serve":
        from .pg.cli import run as _serve

        return _serve(args)
    if args.cmd == "mcp":
        try:
            from .mcp_server import serve
        except ImportError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        return serve(
            entity=args.entity,
            db=args.db,
            person=args.person,
            allow_dirs=args.allow_dir,
            read_only=args.read_only,
            agent=args.agent,
            strict=args.strict,
            dbt=args.dbt,
            model=args.model,
        )

    if args.cmd == "profile":
        return _profile(args)
    if args.cmd == "model":
        return _model(args)
    if args.cmd == "ingest":
        return _ingest(args)

    from .backend import DuckDBBackend

    if args.cmd == "export":
        from .backend import WriterBusy
        from .export import export_file

        try:
            counts = export_file(
                args.db,
                args.out,
                types=args.types,
                format=args.format,
                busy_timeout=args.busy_timeout,
            )
        except WriterBusy as e:
            print(
                f"error: {e}; waited {args.busy_timeout:g} s. concilium mcp and concilium ingest "
                "close the store between calls, so try again (or a longer --busy-timeout); an "
                "application that keeps its engine open exports through it (Engine.export)",
                file=sys.stderr,
            )
            return 3
        except (ValueError, OSError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        print(json.dumps(counts))
        return 0

    if args.cmd == "splink-train":
        import tomllib
        from pathlib import Path

        from .splink_adapter import train

        with open(args.entity_type, "rb") as f:
            d = tomllib.load(f)
        done = train(
            d,
            args.source,
            args.out,
            base_dir=Path(args.entity_type).parent,
            validation=args.validate,
            validation_name=args.validate_name,
        )
        for t in done["tf_removed"]:
            print(f"# term-frequency adjustment removed: {t}", file=sys.stderr)
        for t in done["defaulted"]:
            print(f"# not trained, Splink's default written: {t}", file=sys.stderr)
        v = done["validation"]
        if v:
            print(
                f"# validated on {v['set']} at {v['merge_at']}: precision {v['precision']:.4f}, "
                f"recall {v['recall']:.4f} ({v['merged_pairs']} pairs merged, "
                f"{v['true_pairs']} true pairs)",
                file=sys.stderr,
            )
        default = min(v["merge_at"], 0.99) if v else 0.99
        print(f"# merge_at defaults to {default}", file=sys.stderr)
        print(f'model = {_toml_path(args.out)}\nmodel_sha256 = "{done["sha256"]}"')
        if done["term_frequencies"]:
            t = done["term_frequencies"]
            print(f"# term-frequency table {t['path']} (recorded in the model, used by default)")
        return 0

    if args.cmd == "validate-matcher":
        import tomllib
        from pathlib import Path

        from .matching import validate_matcher

        with open(args.entity_type, "rb") as f:
            d = tomllib.load(f)
        done = validate_matcher(
            d,
            args.records,
            args.pairs,
            labels=args.labels,
            training=args.training,
            out=args.out,
            merge_at=args.merge_at,
            set_name=args.set_name,
            base_dir=Path(args.entity_type).parent,
        )
        v = done["validation"]
        print(
            f"# validated {v['matcher']} {v['matcher_version']} on {v['set']} at "
            f"{v['merge_at']}: precision {v['precision']:.4f}, recall {v['recall']:.4f} "
            f"({v['merged_pairs']} pairs merged, {v['true_pairs']} true pairs, "
            f"{v['overlap']} records equal to training records)",
            file=sys.stderr,
        )
        print(f'validation = {_toml_path(args.out)}\nvalidation_sha256 = "{done["sha256"]}"')
        return 0

    if args.cmd == "reload":
        try:  # a reload rebuilds the store with the definition given, a changed one included
            engine = Engine(
                EntityType.from_toml(args.entity_type),
                DuckDBBackend(args.db),
                definition_changed="rebuild",
            )
            print(json.dumps(engine.reload(pairs=args.pairs)))
        except DefinitionChanged as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        return 0

    if args.cmd == "rank-sources":
        import tomllib
        from pathlib import Path

        from . import trust

        with open(args.entity_type, "rb") as f:
            d = trust.without_ranking(tomllib.load(f))
        et = EntityType.from_dict(d, base_dir=Path(args.entity_type).parent)
        engine = Engine(et, DuckDBBackend(None))
        engine.load_batch(args.source)
        digest = trust.write(trust.estimate(engine, args.attribute), args.out)
        print(f'ranking = {_toml_path(args.out)}\nranking_sha256 = "{digest}"')
        return 0

    # a batch load replaces every record and rebuilds every entity: a store built with another
    # definition is rebuilt with this one (people's decisions are kept)
    engine = Engine(
        EntityType.from_toml(args.entity_type), DuckDBBackend(args.db), definition_changed="rebuild"
    )
    stats = engine.load_batch(args.source, pairs=args.pairs)
    print(json.dumps(stats))
    if args.queue:
        print(json.dumps(engine.steward_queue(), indent=2, default=str))
    if args.rdf:
        from .ontology import validate

        g = engine.to_rdf()
        conforms, report = validate(g)
        g.serialize(args.rdf, format="turtle")
        if not conforms:
            print(report, file=sys.stderr)
            return 1
    return 0


def _profile(args) -> int:
    from .profile import DEFAULT_SAMPLE, format_profile, profile_file

    sample = DEFAULT_SAMPLE if args.sample is None else args.sample
    try:
        if len(args.file) > 1:
            from .crossprofile import format_profiles, profile_files

            p = profile_files(args.file, sample=sample, examples=args.examples)
            print(json.dumps(p, indent=2) if args.json else format_profiles(p))
            return 0
        p = profile_file(args.file[0], sample=sample, examples=args.examples)
    except (ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(json.dumps(p, indent=2) if args.json else format_profile(p))
    return 0


def _write_whole(path, write) -> None:
    """Write a file whole or not at all: ``write(tmp)`` writes a file next to it, which then
    replaces it; on an error the file is as it was, and the temporary one is removed."""
    import os
    import tempfile
    from pathlib import Path

    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent or ".", prefix=f".{path.name}.", suffix=".tmp")
    os.close(fd)
    try:
        write(Path(tmp))
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _model(args) -> int:
    from pathlib import Path

    from . import model as mdl
    from .config import ConfigError

    if args.model_cmd == "check":
        try:
            m = mdl.load_model(args.model)
        except ConfigError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        g = mdl.model_graph(m)
        result = mdl.check_model(m, data=args.data or True, graph=g)
        print(mdl.format_check(m, result))
        if args.rdf:
            try:
                _write_whole(Path(args.rdf), lambda tmp: g.serialize(str(tmp), format="turtle"))
            except Exception as e:  # nothing half-written is left
                print(f"error: cannot write {args.rdf}: {e}", file=sys.stderr)
                return 2
        if args.dbt:
            done = _model_check_dbt(m, args)
            if done:
                return done
        return 0 if result.conforms else 1

    if args.model_cmd in ("entities", "load"):
        return _model_store(args)

    if args.model_cmd == "generate":
        from .model_dbt import GenerateRefused, generate

        try:
            m = mdl.load_model(args.model)
            done = generate(
                m, args.out, allow_drafts=args.allow_drafts, data_dir=args.data, seed=args.seed,
                deprecation_days=args.deprecation_days, retire=args.retire,
            )  # fmt: skip
        except ConfigError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        except GenerateRefused as e:
            print(f"Nothing was written: the model {Path(args.model).name} cannot be generated "
                  f"yet ({len(e.reasons)}):", file=sys.stderr)  # fmt: skip
            for line in e.explain():
                print(line, file=sys.stderr)
            return 2
        what = "a first look, from drafts" if done["drafts"] else "from accepted elements"
        seeds = f", {done['seeds']} seeds" if done["seeds"] else ""
        print(f"wrote the dbt project {done['out']} ({what}): {done['models']} models"
              f"{seeds}, {done['files']} files")  # fmt: skip
        for x in done["versions"]:
            print(f"  - {x}")
        if done["left_out"]:
            print(f"left out ({len(done['left_out'])}):")
            for x in done["left_out"]:
                print(f"  - {x}")
        steps = "dbt deps && dbt seed && dbt build" if done["seeds"] else "dbt deps && dbt build"
        print(f"next: cd {done['out']} && {steps} (dbt deps needs the network once; dbt reads "
              "the project's own profiles.yml there)")  # fmt: skip
        return 0

    from .model_suggest import format_suggestion, suggest_model
    from .profile import DEFAULT_SAMPLE

    out = Path(args.out) if args.out else None
    if out and out.exists() and not args.force:
        print(f"error: {out} exists; nothing was written (--force to overwrite)", file=sys.stderr)
        return 2
    try:
        s = suggest_model(
            args.files,
            questions=args.questions,
            name=args.name,
            relative_to=out.parent if out else Path.cwd(),
            sample=DEFAULT_SAMPLE if args.sample is None else args.sample,
        )
    except (ValueError, OSError, ConfigError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({k: v for k, v in s.items()}, indent=2))
    elif not out:
        print(s["toml"], end="")
    if out:
        out.write_text(s["toml"], encoding="utf-8", newline="\n")
        print(f"# wrote {out}", file=sys.stderr)
    print(format_suggestion(s), file=sys.stderr)
    return 0


def _build(args) -> int:
    """``concilium build``: 0 when every step passed, 1 when dbt or the check found a problem, 2
    on an error, 3 when the store is busy."""
    from .build import BuildFailed, build

    try:
        build(args.model, db=args.db, dbt_dir=args.dbt, export=args.export,
              load_date=args.load_date, load_time=args.load_time,
              full_refresh=args.full_refresh, busy_timeout=args.busy_timeout)  # fmt: skip
    except BuildFailed as e:
        print(f"error: {e.step}: {e}", file=sys.stderr)
        return e.code
    return 0


def _metrics(args) -> int:
    """``concilium metrics list|query``: 0 when answered, 1 when refused, 2 on an error."""
    try:
        from .metrics import GroupBy, MetricQuery, MetricRefused, MetricService
    except ImportError as e:  # pragma: no cover
        print(f"error: {e}", file=sys.stderr)
        return 2
    try:
        svc = MetricService.open(Path(args.dbt), Path(args.model) if args.model else None)
    except ImportError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except (ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    try:
        if args.metrics_cmd == "list":
            if svc.refusal:
                print(f"refused: {svc.refusal}", file=sys.stderr)
                return 1
            print(f"build {svc.build}")
            for t in svc.tables():
                adds = "adds up" if t.additive else "does not add up: never sum its rows"
                print(f"\n{t.name} ({t.columns[0].type}; {adds}): {t.description}")
                for c in t.columns[1:]:
                    grain = f", by {c.grain}" if c.grain else ""
                    grain += " (its default grain)" if c.name == "metric_time" else ""
                    print(f"  {c.name}  {c.type}  {c.kind}{grain}")
            return 0
        by = [GroupBy(b) for b in args.by]
        if args.grain:
            at = [i for i, b in enumerate(by) if b.name == "metric_time"]
            if at:
                by[at[0]] = GroupBy("metric_time", args.grain)
            else:
                by.append(GroupBy("metric_time", args.grain))
        q = MetricQuery(tuple(args.metric), tuple(by), tuple(args.where), tuple(args.order),
                        args.limit)  # fmt: skip
        try:
            r = svc.query(q)
        except MetricRefused as e:
            print(f"refused: {e}", file=sys.stderr)
            return 1
        print(_table([c.name for c in r.columns], r.rows))
        print(f"({len(r.rows)} row{'s' if len(r.rows) != 1 else ''}; build {r.build})")
        if args.sql:
            print(r.sql)
        return 0
    finally:
        svc.close()


def _table(head: list[str], rows: list[tuple]) -> str:
    """Rows as a plain text table, numbers to the right."""
    from datetime import datetime
    from decimal import Decimal

    def cell(v) -> str:
        if v is None:
            return ""
        if isinstance(v, datetime):
            return v.isoformat(sep=" ") if v.time() != datetime.min.time() else str(v.date())
        return str(v)

    body = [[cell(v) for v in r] for r in rows]
    right = [bool(rows) and all(isinstance(r[i], (int, float, Decimal)) or r[i] is None
                                for r in rows) for i in range(len(head))]  # fmt: skip
    width = [max([len(h), *(len(r[i]) for r in body)]) for i, h in enumerate(head)]

    def line(cells):
        return "  ".join(c.rjust(w) if r else c.ljust(w)
                         for c, w, r in zip(cells, width, right, strict=True)).rstrip()  # fmt: skip

    return "\n".join([line(head), line(["-" * w for w in width]), *(line(r) for r in body)])


def _model_check_dbt(m, args) -> int:
    """``model check --dbt``: 0 when the project matches the model, 1 when not, 2 on an error."""
    import subprocess

    from . import dbt_check

    if args.parse:
        from .model_dbt import dbt_env, dbt_executable

        try:
            from .build import EXPORT_NAME, export_vars

            export = args.export or Path(args.dbt) / EXPORT_NAME
            done = subprocess.run(
                [dbt_executable(), "parse", "--vars", export_vars(export)], cwd=args.dbt,
                capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=600,
                env=dbt_env(DBT_PROFILES_DIR=str(Path(args.dbt).resolve())),
            )  # fmt: skip
        except OSError as e:
            print(
                f"error: cannot run dbt parse (pip install 'concilium[dbt]'): {e}", file=sys.stderr
            )
            return 2
        if done.returncode != 0:
            tail = "\n".join(done.stdout.splitlines()[-15:])
            print(f"error: dbt parse failed in {args.dbt}:\n{tail}", file=sys.stderr)
            return 2
    try:
        from .build import warehouse_path

        r = dbt_check.check_dbt(m, args.dbt, vault_only=args.vault_only,
                                warehouse=warehouse_path(Path(args.dbt)))  # fmt: skip
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(dbt_check.format_dbt_check(m, args.dbt, r))
    if args.tests and r.conforms:
        drafts = any("drafts" in n for n in r.notes)
        rows = dbt_check.data_tests(dbt_check.joined_graph(m, args.dbt, allow_drafts=drafts))
        print(f"Data tests per attribute (MQ06; {len(rows)}):")
        for x in rows:
            ran = x["status"] or "not run"
            broke = "" if x["failures"] is None else f", {x['failures']} rows broke it"
            print(f"  - {x['owner']}.{x['attribute']}: {x['kind']} ({ran}{broke})")
    return 0 if r.conforms else 1


def _model_store(args) -> int:
    from pathlib import Path

    from . import model_store
    from .backend import DuckDBBackend, WriterBusy
    from .config import ConfigError
    from .engine import DefinitionChanged
    from .model import load_model

    try:
        m = load_model(args.model)
        files = model_store.definition_files(m)
    except ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if args.model_cmd == "entities":
        out = Path(args.out) if args.out else Path(args.model).parent
        if args.check:
            bad = [f for f, text in files.items() if not (out / f).is_file()
                   or (out / f).read_text(encoding="utf-8") != text]  # fmt: skip
            for f in bad:
                print(f"{out / f}: differs from the model's derivation (or is missing)")
            return 1 if bad else 0
        out.mkdir(parents=True, exist_ok=True)
        for f, text in files.items():
            _write_whole(
                out / f, lambda tmp, text=text: tmp.write_text(text, encoding="utf-8", newline="\n")
            )
            print(f"# wrote {out / f}", file=sys.stderr)
        return 0
    try:
        db = DuckDBBackend(args.db)
    except WriterBusy as e:
        print(f"error: {e}", file=sys.stderr)
        return 3
    try:
        engines = model_store.load(
            m, db, definition_changed="rebuild" if args.rebuild else "refuse"
        )
        print(json.dumps(model_store.summary(engines), indent=2))
    except (ConfigError, DefinitionChanged, ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    finally:
        db.con.close()
    return 0


def _ingest(args) -> int:
    from .ingest import ingest

    try:
        if args.jsonl == "-":
            stream = getattr(sys.stdin, "buffer", sys.stdin)
            return ingest(
                args.entity,
                args.db,
                stream,
                batch_size=args.batch_size,
                max_wait=args.max_wait,
                on_error=args.on_error,
                busy_timeout=args.busy_timeout,
            )
        with open(args.jsonl, "rb") as f:
            return ingest(
                args.entity,
                args.db,
                f,
                batch_size=args.batch_size,
                max_wait=args.max_wait,
                on_error=args.on_error,
                busy_timeout=args.busy_timeout,
            )
    except (ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _decide(args) -> int:
    """``concilium decide``: shows the question, takes the person's choice, records it."""
    from .backend import DuckDBBackend, WriterBusy
    from .config import ConfigError
    from .engine import GuardError, Person
    from .steward import NotAnswerable, question_for, record, revision_for

    if not args.person or not args.person.strip():
        print(
            "error: who decides? give --person NAME or set CONCILIUM_PERSON: the decision is "
            "recorded as the person running this command",
            file=sys.stderr,
        )
        return 2
    try:
        engine = Engine(EntityType.from_toml(args.entity_type), DuckDBBackend(args.db))
        q = (
            revision_for(engine, args.decision)
            if args.decision
            else question_for(engine, args.item)
        )
        print(q.text)
        print()
        for i, o in enumerate(q.options, 1):
            print(f"  {i}. {o}" + (f"  ({q.labels[o]})" if o in q.labels else ""))
        choice = args.choice
        if choice is None:
            if not sys.stdin.isatty():
                print("error: give --choice (one of the options above)", file=sys.stderr)
                return 2
            got = input("Your answer (a number or the option; empty to leave it open): ").strip()
            if not got:
                print("Nothing recorded.")
                return 1
            choice = (
                q.options[int(got) - 1] if got.isdigit() and 0 < int(got) <= len(q.options) else got
            )
        if choice not in q.options:
            print(f"error: {choice!r} is not one of the options {list(q.options)}", file=sys.stderr)
            return 2
        if not args.yes:
            if not sys.stdin.isatty():
                print("error: confirm with --yes (no terminal to ask in)", file=sys.stderr)
                return 2
            ok = input(f"Record {choice!r} as the decision of {args.person}? [y/N] ")
            if ok.strip().lower() not in ("y", "yes"):
                print("Nothing recorded.")
                return 1
        ids = record(engine, q, choice, Person(args.person.strip()), accepts=args.accepts)
    except (NotAnswerable, ConfigError, GuardError, WriterBusy, ValueError, KeyError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(f"Recorded {', '.join(ids)}: {choice!r}, decided by {args.person.strip()}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
