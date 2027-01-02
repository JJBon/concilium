"""Information marts generated (issue #41): each accepted ``[[dimensions]]`` is a dbt model
``dim_<name>`` and each ``[[facts]]`` a ``fct_<name>``, versioned, with enforced contracts from
the ontology, their tests, and ``meta.concilium`` on every node; ``model check --dbt`` refuses a
mart edited, added or removed by hand, and after a build compares each built relation with its
contract; a change to a mart's columns adds a version beside the old one.

The first tests need no dbt (what generate writes, its versions, what the loader refuses); the
others run dbt (concilium[dbt]) offline, with datavault4dbt from pytest's cache
(tests/dbt_run.py). The models are the examples accepted in temporary folders by "Test Person"
(tests/library_accepted.py). Made-up data; nothing prints a value.
"""

import json
import re
import shutil
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import pytest
from dbt_run import dbt, library_project, mf_rows, place_packages
from library_accepted import PERSON, accept

from concilium.build import EXPORT_NAME, BuildFailed, build, export_vars
from concilium.config import ConfigError
from concilium.dbt_check import check_dbt, joined_graph
from concilium.model import dump_model, load_model
from concilium.model_dbt import MARKER, GenerateRefused, generate, render
from concilium.ontology import query_text

INVOICES = Path(__file__).resolve().parents[1] / "examples" / "invoices"
NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)


def quiet(_line: str) -> None:
    pass


def edit(path: Path, change) -> Path:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(dump_model(data), encoding="utf-8")
    return path


def section(data: dict, kind: str, name: str) -> dict:
    return next(x for x in data[kind] if x["name"] == name)


def marker(out: Path) -> dict:
    return json.loads((out / MARKER).read_text(encoding="utf-8"))


def rows(db: Path, sql: str, params=None) -> list[tuple]:
    con = duckdb.connect(str(db), read_only=True)
    try:
        return con.execute(sql, params or []).fetchall()
    finally:
        con.close()


# ---------------------------------------------------------------------------- without dbt


def test_generate_writes_a_versioned_model_per_mart(tmp_path):
    out = tmp_path / "dbt"
    done = generate(load_model(accept(tmp_path / "lib")), out)
    assert done["left_out"] == [] and done["versions"] == []
    assert done["marts"] == {"dim_member": 1, "dim_item": 1, "fct_loan": 1}
    marts = sorted(p.name for p in (out / "models" / "marts").iterdir())
    assert marts == ["_marts.yml", "dim_item_v1.sql", "dim_member_v1.sql", "fct_loan_v1.sql"]
    _, w = render(load_model(tmp_path / "lib" / "model.toml"), out)
    docs = {m["name"]: m for m in w.data["models/marts/_marts.yml"]["models"]}
    member = docs["dim_member"]
    assert member["latest_version"] == 1 and member["config"]["contract"] == {"enforced": True}
    assert member["config"]["materialized"] == "view"
    assert member["config"]["meta"]["concilium"].endswith("/dimension/member")
    (v1,) = member["versions"]
    # the member key (email) is personal: the dimension shows the stable entity id only
    assert [(c["name"], c["data_type"]) for c in v1["columns"]] == [
        ("entity_id", "VARCHAR"),
        ("name", "VARCHAR"),
        ("joined_on", "DATE"),
        ("signed_up_on", "DATE"),
    ]
    assert all(c["config"]["meta"]["concilium"] for c in v1["columns"])
    assert "phone" not in {c["name"] for c in v1["columns"]}  # personal in both satellites
    assert "member_business_key" not in str(w.files)
    key = v1["columns"][0]["data_tests"]
    assert [next(iter(t)) for t in key] == ["unique", "not_null"]
    # the key only hub item: its business key is its golden value
    (item,) = docs["dim_item"]["versions"]
    assert [c["name"] for c in item["columns"]] == ["entity_id", "item_code"]
    assert "sat_item_golden" in w.files["models/marts/dim_item_v1.sql"]
    assert "item_business_key" not in str(w.files)
    # the key crosswalks: every record's key and entity, a personal key marked so
    rec = {m["name"]: m for m in w.data["models/reconciled/_reconciled.yml"]["models"]}
    keys = rec["member_keys"]
    assert [c["name"] for c in keys["columns"]] == ["entity_id", "source", "record_id", "email",
                                                   "observed_at"]  # fmt: skip
    email = next(c for c in keys["columns"] if c["name"] == "email")
    assert email["config"]["meta"]["concilium_personal"] is True
    assert keys["config"]["meta"]["concilium_role"] == "key_crosswalk"
    assert keys["config"]["meta"]["concilium_personal"] is True
    (unique,) = keys["data_tests"]
    assert unique["concilium_unique_rows"]["arguments"] == {"columns": ["source", "record_id"]}
    assert "concilium_personal" not in rec["item_keys"]["config"]["meta"]
    # the fact: each hub it joins by role, then its columns; a relationships test per role
    (loan,) = docs["fct_loan"]["versions"]
    cols = {c["name"]: c for c in loan["columns"]}
    assert list(cols) == ["member_entity_id", "item_entity_id", "loan_id", "loaned_on", "days",
                          "late_fee"]  # fmt: skip
    rel = cols["member_entity_id"]["data_tests"][0]["relationships"]["arguments"]
    assert rel == {"to": "ref('dim_member')", "field": "entity_id"}
    assert cols["late_fee"]["data_type"] == "DECIMAL(8, 2)"
    (grain,) = loan["data_tests"]
    args = grain["concilium_unique_rows"]["arguments"]
    assert args == {"columns": ["member_entity_id", "item_entity_id", "loaned_on"]}
    assert grain["concilium_unique_rows"]["config"]["meta"]["concilium_role"] == "fact_grain"
    # the marker records each version's contract
    assert marker(out)["marts"]["fct_loan"]["versions"]["1"]["columns"][-1] == [
        "late_fee",
        "DECIMAL(8, 2)",
    ]


def test_a_change_to_a_mart_adds_a_version_and_keeps_the_old_one(tmp_path):
    path = accept(tmp_path / "lib")
    out = tmp_path / "dbt"
    generate(load_model(path), out, now=NOW)
    v1 = (out / "models" / "marts" / "dim_member_v1.sql").read_bytes()
    # a person drops a column from the dimension and changes a fact column's type
    edit(path, lambda d: section(d, "dimensions", "member")["columns"].remove("signed_up_on"))
    edit(path, lambda d: section(d, "links", "loan")["payload"].update(days="decimal(10,2)"))
    done = generate(load_model(path), out, now=NOW)
    assert done["marts"] == {"dim_member": 2, "dim_item": 1, "fct_loan": 2}
    assert any("dim_member: its columns changed, so version 2 is added" in x
               for x in done["versions"])  # fmt: skip
    assert (out / "models" / "marts" / "dim_member_v1.sql").read_bytes() == v1  # unchanged
    assert "signed_up_on" not in (out / "models" / "marts" / "dim_member_v2.sql").read_text()
    m = marker(out)["marts"]["dim_member"]
    until = (NOW + timedelta(days=90)).isoformat()
    assert until == "2027-04-01T12:00:00+00:00"  # an explicit UTC offset
    assert m["latest"] == 2 and m["versions"]["1"]["deprecation_date"] == until
    assert "deprecation_date" not in m["versions"]["2"]
    _, w = render(load_model(path), out, versions=marker(out)["marts"])
    docs = {d["name"]: d for d in w.data["models/marts/_marts.yml"]["models"]}
    vs = {v["v"]: v for v in docs["fct_loan"]["versions"]}
    assert docs["fct_loan"]["latest_version"] == 2 and vs[1]["deprecation_date"] == until
    # version 1 keeps its type: the column is cast back to it
    assert ("days", "BIGINT") in [(c["name"], c["data_type"]) for c in vs[1]["columns"]]
    assert ("days", "DECIMAL(10, 2)") in [(c["name"], c["data_type"]) for c in vs[2]["columns"]]
    assert 'CAST(e."days" AS BIGINT)' in (out / "models/marts/fct_loan_v1.sql").read_text()
    # the same model again: nothing changes
    again = generate(load_model(path), out, now=NOW)
    assert again["versions"] == [] and marker(out)["marts"]["dim_member"] == m
    # retired early by name, or at the next generate after its date; the latest never
    with pytest.raises(GenerateRefused, match="dim_member_v2 is the latest version"):
        generate(load_model(path), out, now=NOW, retire=["dim_member_v2"])
    with pytest.raises(GenerateRefused, match="not a version of a mart"):
        generate(load_model(path), out, now=NOW, retire=["dim_member_v7"])
    done = generate(load_model(path), out, now=NOW, retire=["dim_member_v1"])
    assert done["versions"] == ["dim_member_v1: retired (as asked)"]
    assert not (out / "models" / "marts" / "dim_member_v1.sql").exists()
    done = generate(load_model(path), out, now=NOW + timedelta(days=91))
    assert done["versions"] == ["fct_loan_v1: retired (its deprecation date passed)"]
    assert marker(out)["marts"]["fct_loan"]["versions"].keys() == {"2"}


def test_a_column_an_old_version_needs_blocks_generate_until_it_is_retired(tmp_path):
    path = accept(tmp_path / "lib")
    out = tmp_path / "dbt"
    generate(load_model(path), out, now=NOW)
    edit(path, lambda d: section(d, "dimensions", "member")["columns"].remove("joined_on"))
    generate(load_model(path), out, now=NOW)

    def drop(d):  # the satellite no longer has the attribute version 1 shows
        sat = section(d, "satellites", "member_members")
        sat["attributes"].pop("joined_on")
        d["checks"] = [c for c in d.get("checks", []) if c["target"] != "member_members.joined_on"]

    edit(path, drop)
    with pytest.raises(GenerateRefused) as e:
        generate(load_model(path), out, now=NOW)
    (reason,) = e.value.reasons
    assert reason.startswith("dimension 'member': version 1 (dim_member_v1, deprecated until "
                             "2027-04-01T12:00:00+00:00) has the column 'joined_on'")  # fmt: skip
    assert "--retire dim_member_v1" in reason
    assert generate(load_model(path), out, now=NOW, retire=["dim_member_v1"])["marts"] == {
        "dim_member": 2, "dim_item": 1, "fct_loan": 1}  # fmt: skip


def test_incremental_marts_are_refused_until_the_change_set(tmp_path):
    path = accept(tmp_path / "lib")
    edit(path, lambda d: section(d, "facts", "loan").update(materialized="incremental"))
    with pytest.raises(ConfigError, match=r"'incremental' is not supported yet.*issue #32"):
        load_model(path)
    edit(path, lambda d: section(d, "facts", "loan").update(materialized="ephemeral"))
    with pytest.raises(ConfigError, match="one of view, table"):
        load_model(path)
    edit(path, lambda d: section(d, "facts", "loan").update(materialized="table"))
    _, w = render(load_model(path), tmp_path / "dbt")
    docs = {d["name"]: d for d in w.data["models/marts/_marts.yml"]["models"]}
    assert docs["fct_loan"]["config"]["materialized"] == "table"
    assert docs["dim_member"]["config"]["materialized"] == "view"


def test_a_mart_left_out_names_why(tmp_path):
    path = accept(tmp_path / "lib", leave={"satellites": {"member_events"}})
    done = generate(load_model(path), tmp_path / "dbt")
    assert "dimension 'member': its column 'signed_up_on' is in no satellite of the hub " \
           "'member' that is generated" in done["left_out"]  # fmt: skip
    assert "fact 'loan': its dimension 'member' is not generated" in done["left_out"]
    assert done["marts"] == {"dim_item": 1}


def test_the_not_accepted_counts_agree_with_model_check(tmp_path):
    from concilium.model import check_model
    from concilium.model_dbt import plan

    m = load_model(INVOICES / "model.toml")
    with pytest.raises(GenerateRefused) as e:
        plan(m)
    said = [r for r in e.value.reasons if r.endswith("not accepted by a person (accepted_by)")]
    assert len(said) == len(check_model(m).not_accepted) == 36


# ---------------------------------------------------------------------------- with dbt


@pytest.fixture(scope="module")
def built(packages, tmp_path_factory):
    tmp = tmp_path_factory.mktemp("marts")
    out = library_project(tmp, packages)
    model = tmp / "library" / "model.toml"
    done = build(model, db=tmp / "store.duckdb", dbt_dir=out, echo=quiet)
    return tmp, out, model, done


@pytest.mark.dbt
def test_the_marts_are_built_with_one_row_per_entity_and_per_link_row(built):
    _, out, _, done = built
    wh = out / "warehouse.duckdb"
    kinds = dict(rows(wh, "SELECT table_name, table_type FROM information_schema.tables WHERE "
                          "table_name LIKE 'dim_%' OR table_name LIKE 'fct_%'"))  # fmt: skip
    assert kinds == {"dim_member_v1": "VIEW", "dim_item_v1": "VIEW", "fct_loan_v1": "VIEW"}
    cols = [c for c, *_ in rows(wh, "DESCRIBE dim_member_v1")]
    assert cols == ["entity_id", "name", "joined_on", "signed_up_on"]  # the key is personal
    entities = {t: c["entities"] for t, c in done["load"].items()}
    assert rows(wh, "SELECT COUNT(*), COUNT(DISTINCT entity_id) FROM dim_member_v1") == [
        (entities["member"], entities["member"])]  # fmt: skip
    assert rows(wh, "SELECT COUNT(*) FROM dim_item_v1") == [(entities["item"],)]
    # the fact: one row per loan, each role's stable entity id in its dimension
    assert rows(wh, "SELECT COUNT(*) FROM fct_loan_v1") == [(done["records"][("loan", "loans")],)]
    orphans = ("SELECT COUNT(*) FROM fct_loan_v1 f LEFT JOIN dim_member_v1 d "
               "ON d.entity_id = f.member_entity_id WHERE d.entity_id IS NULL")  # fmt: skip
    assert rows(wh, orphans) == [(0,)]
    assert [c for c, *_ in rows(wh, "DESCRIBE fct_loan_v1")][:2] == ["member_entity_id",
                                                                    "item_entity_id"]  # fmt: skip
    # the mart is the golden view, projected: the same values as sat_member_golden's current rows
    same = ("SELECT COUNT(*) FROM dim_member_v1 d JOIN sat_member_golden g USING (entity_id) "
            "WHERE g.valid_to IS NULL AND g.business_to IS NULL "
            "AND d.name IS NOT DISTINCT FROM g.name "
            "AND d.joined_on IS NOT DISTINCT FROM g.joined_on")  # fmt: skip
    assert rows(wh, same) == [(entities["member"],)]


@pytest.mark.dbt
def test_the_key_crosswalk_has_every_record_and_its_entity(built):
    """member_keys: one row per record of the hub (57 members, 40 attendees), each with the
    stable entity id the engine gives it and its key as the source gives it (none for the
    attendees keyed by name and phone); item_keys: one per item code of the loans."""
    _, out, _, done = built
    wh = out / "warehouse.duckdb"
    export = out / EXPORT_NAME
    con = duckdb.connect(str(wh), read_only=True)
    con.execute(f"ATTACH '{export.as_posix()}' AS x (READ_ONLY)")
    try:
        assert con.execute("SELECT COUNT(*) FROM member_keys k FULL JOIN x.member__entities e "
                           "USING (record_id) WHERE k.entity_id IS DISTINCT FROM e.entity_id"
                           ).fetchone() == (0,)  # fmt: skip
        by = dict(con.execute("SELECT source, COUNT(*) FROM member_keys GROUP BY 1").fetchall())
        missing = con.execute("SELECT COUNT(*) FROM member_keys WHERE email IS NULL").fetchone()
        items = con.execute("SELECT COUNT(*), COUNT(DISTINCT entity_id), MIN(source) FROM "
                            "item_keys").fetchone()  # fmt: skip
    finally:
        con.close()
    assert by == {"members": 57, "events": 40}
    assert sum(by.values()) == sum(n for (t, _), n in done["records"].items() if t == "member")
    assert missing == (5,)  # the attendees keyed by when_key_missing
    assert items == (done["load"]["item"]["entities"],) * 2 + ("loans",)


@pytest.mark.dbt
def test_the_check_refuses_a_mart_edited_added_or_removed_by_hand(built, tmp_path):
    _, out, model, _ = built
    m = load_model(model)

    def check(change, parsed: bool = True) -> list[str]:
        p = tmp_path / f"p{len(list(tmp_path.iterdir()))}"
        shutil.copytree(out, p, ignore=shutil.ignore_patterns("target", "logs"))
        change(p / "models" / "marts")
        done = dbt(p, "parse", "--vars", export_vars(p / EXPORT_NAME))
        if not parsed:  # dbt refuses it before the check: its output is the answer
            assert done.returncode != 0
            return [done.stdout]
        assert done.returncode == 0, done.stdout[-2000:]
        return check_dbt(m, p, warehouse=p / "warehouse.duckdb").violations

    def sub(rel, old, new):
        def go(d: Path):
            f = d / rel
            text = f.read_text(encoding="utf-8")
            assert old in text
            f.write_text(text.replace(old, new, 1), encoding="utf-8")

        return go

    assert check(lambda d: None) == []
    v = check(sub("dim_member_v1.sql", "WHERE g.valid_to IS NULL", "WHERE TRUE"))
    assert v == ["models/marts/dim_member_v1.sql: not what was generated (edited by hand): edit "
                 "the model and generate again"]  # fmt: skip
    v = check(lambda d: (d / "dim_extra.sql").write_text("select 1 as x\n", encoding="utf-8"))
    assert any("dbt model 'dim_extra'" in x and "the model does not generate it" in x for x in v)
    v = check(sub("_marts.yml", "  - relationships:", "  - not_null:"))
    assert any("the relationships test on fct_loan_v1.member_entity_id: the model generates it, "
               "and it is not in the project's manifest" in x for x in v)  # fmt: skip
    v = check(sub("_marts.yml", "enforced: true", "enforced: false"))
    assert any("its contract_enforced is false in the project; the model generates true" in x
               for x in v)  # fmt: skip
    # the key crosswalk is checked the same way: its personal marker taken off by hand
    v = check(sub("../reconciled/_reconciled.yml", "concilium_personal: true",
                  "concilium_personal: false"))  # fmt: skip
    assert any("member_keys" in x and "its personal is false in the project; the model "
               "generates true" in x for x in v)  # fmt: skip
    # a mart removed by hand: MetricFlow's semantic model on it no longer parses (piece 4)
    v = check(lambda d: (d / "dim_item_v1.sql").unlink(), parsed=False)
    assert (
        "Semantic_Model 'semantic_model.library.item' (models/semantic/_semantic_models.yml) "
        "depends on a node named 'dim_item' with version '1' which was not found" in v[0]
    )

    def no_item(d: Path):  # the mart, and the semantic model on it, both removed by hand
        import yaml  # dbt's dependency

        (d / "dim_item_v1.sql").unlink()
        yml = d.parent / "semantic" / "_semantic_models.yml"
        sem = yaml.safe_load(yml.read_text(encoding="utf-8"))
        sem["semantic_models"] = [x for x in sem["semantic_models"] if x["name"] != "item"]
        yml.write_text(yaml.safe_dump(sem, sort_keys=False), encoding="utf-8")

    v = check(no_item)
    assert "dimension 'item': has no dbt model in the dbt project (an information mart: " \
           "dim_<name> or fct_<name>): edit the model and generate again" in v  # fmt: skip
    assert "dimension 'item': has no semantic model in the dbt project" in v, v

    def extra_column(d: Path):  # the warehouse holds a relation its contract does not say
        con = duckdb.connect(str(d.parent.parent / "warehouse.duckdb"))
        con.execute("CREATE OR REPLACE VIEW dim_item_v1 AS SELECT entity_id, item_code, "
                    "1 AS extra FROM sat_item_golden WHERE valid_to IS NULL")  # fmt: skip
        con.close()

    v = check(extra_column)
    assert len(v) == 1 and v[0].startswith("the relation dim_item_v1 as built: its columns and "
                                           "types is")  # fmt: skip
    assert v[0].endswith("in the warehouse; the model generates [[\"entity_id\", \"VARCHAR\"], "
                         "[\"item_code\", \"VARCHAR\"]]: build again (concilium build): the "
                         "relation is not what the project builds")  # fmt: skip
    # the model changed since the project was generated: generate again
    shutil.copytree(model.parent, tmp_path / "changed")
    changed = tmp_path / "changed" / "model.toml"
    edit(changed, lambda d: section(d, "dimensions", "member")["columns"].remove("name"))
    r = check_dbt(load_model(changed), out)
    assert any(x.startswith("dimension 'member': the model gives dim_member the columns ")
               and "generate again" in x for x in r.violations)  # fmt: skip


@pytest.mark.dbt
def test_mq15_names_each_mart_version(built):
    _, out, model, _ = built
    g = joined_graph(load_model(model), out)
    got = [r.asdict() for r in g.query(query_text("MQ15"))]
    rels = {(str(r["mart"]), str(r["relation"]), str(r["materialized"]), str(r["latest"]))
            for r in got}  # fmt: skip
    assert rels == {("member", "dim_member_v1", "view", "1"), ("item", "dim_item_v1", "view", "1"),
                    ("loan", "fct_loan_v1", "view", "1")}  # fmt: skip
    member = [str(r["column"]) for r in got if str(r["mart"]) == "member"]
    assert set(member) == {"entity_id", "name", "joined_on", "signed_up_on"}
    assert not any("deprecation" in r for r in got)


@pytest.mark.dbt
def test_contract_drift_fails_the_build(built, tmp_path):
    """A mart's SQL that gives a column its contract does not declare, or another type, fails
    dbt's contract: nothing is replaced."""
    tmp, out, model, _ = built
    p = tmp_path / "dbt"  # beside its library, as the project reads the files from ../library
    shutil.copytree(model.parent, tmp_path / "library")
    shutil.copytree(out, p, ignore=shutil.ignore_patterns("target", "logs", "warehouse*"))
    model = tmp_path / "library" / "model.toml"
    f = p / "models" / "marts" / "dim_item_v1.sql"
    f.write_text(f.read_text(encoding="utf-8").replace(
        'g."item_code" AS "item_code"', 'g."item_code" AS "item_code", 1 AS "extra"'),
        encoding="utf-8")  # fmt: skip
    g = p / "models" / "marts" / "fct_loan_v1.sql"
    g.write_text(g.read_text(encoding="utf-8").replace(
        'e."days" AS "days"', 'CAST(e."days" AS VARCHAR) AS "days"'), encoding="utf-8")  # fmt: skip
    with pytest.raises(BuildFailed) as e:
        build(model, db=tmp_path / "store.duckdb", dbt_dir=p, echo=quiet)
    assert e.value.step == "dbt build"
    text = str(e.value)
    assert "dim_item" in text and "fct_loan" in text
    assert not (p / "warehouse.duckdb").exists()


def _business_key_is_the_survivor(tmp: Path, out: Path) -> None:
    """As the engine reconciles a golden value: while the records' keys differ (in the normal
    form), source_precedence (members before events), then most_recent; the text shown is the
    latest agreeing record's, as its source gives it (trimmed). So an entity whose records all
    agree shows the latest one's text, whatever its source (Olga's events record, in upper
    case, is later than her members record)."""
    import csv

    wh = out / "warehouse.duckdb"
    export = out / EXPORT_NAME
    con = duckdb.connect(str(wh), read_only=True)
    con.execute(f"ATTACH '{export.as_posix()}' AS x (READ_ONLY)")
    try:
        entity = dict(con.execute("SELECT record_id, entity_id FROM x.member__entities").fetchall())
        shown = dict(
            con.execute(
                "SELECT entity_id, email FROM dim_member_v1 WHERE business_to IS NULL"
            ).fetchall()
        )
    finally:
        con.close()

    def latest(file, rid):
        best = {}
        with open(tmp / "library" / file, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                k = r[rid].strip()
                if k not in best or r["updated_at"] > best[k]["updated_at"]:
                    best[k] = r
        return best

    members, events = latest("members.csv", "member_no"), latest("events.csv", "attendee_id")
    checked = 0
    by_entity: dict[str, list] = {}
    for rid, r in members.items():
        by_entity.setdefault(entity[rid], []).append((0, r))
    for rid, r in events.items():
        by_entity.setdefault(entity[rid], []).append((1, r))

    def agree(rs) -> bool:
        return len({r["email"].strip().lower() for r in rs}) == 1

    upper = 0
    for eid, claims in by_entity.items():
        claims = [(p, r) for p, r in claims if r["email"].strip()]
        if not claims:
            assert shown[eid] is None
            continue
        rs = [r for _, r in claims]
        if not agree(rs):  # source_precedence, then most_recent
            best = min(p for p, _ in claims)
            rs = [r for p, r in claims if p == best]
        if not agree(rs):
            last = max(r["updated_at"] for r in rs)
            rs = [r for r in rs if r["updated_at"] == last]
        if agree(rs):
            want = max(rs, key=lambda r: r["updated_at"])["email"].strip()
            assert shown[eid] == want, eid
            upper += want != want.lower()
            checked += 1
    assert checked > 60 and upper >= 1


@pytest.mark.dbt
def test_type2_table_and_a_second_version_build(packages, tmp_path):
    """A type 2 dimension (a row per period of each entity's business history, keyed by entity
    id and business_from) whose key is not personal (so it shows the survivor), a fact built as
    a table, and, after a model change, version 2 beside version 1: both built, the fact's
    relationships test against the latest."""
    lib = tmp_path / "library"
    path = accept(lib)
    edit(path, lambda d: section(d, "hubs", "member").pop("personal"))
    edit(path, lambda d: section(d, "dimensions", "member").update(history="type2"))
    edit(path, lambda d: section(d, "facts", "loan").update(materialized="table"))
    out = tmp_path / "dbt"
    generate(load_model(path), out)
    place_packages(out, packages)
    done = build(path, db=tmp_path / "store.duckdb", dbt_dir=out, echo=quiet)
    wh = out / "warehouse.duckdb"
    cols = [c for c, *_ in rows(wh, "DESCRIBE dim_member_v1")]
    assert cols[:5] == ["entity_id", "business_from", "business_to", "known_from", "email"]
    _business_key_is_the_survivor(tmp_path, out)
    n, current = rows(wh, "SELECT COUNT(*), COUNT(DISTINCT entity_id) FILTER (WHERE business_to "
                          "IS NULL) FROM dim_member_v1")[0]  # fmt: skip
    assert current == done["load"]["member"]["entities"] and n > current
    assert rows(wh, "SELECT COUNT(*) FROM (SELECT entity_id, business_from FROM dim_member_v1 "
                    "GROUP BY ALL HAVING COUNT(*) > 1)") == [(0,)]  # fmt: skip
    # the periods of each entity follow one another, with no gap and no overlap
    assert rows(wh, "SELECT COUNT(*) FROM (SELECT business_to, LEAD(business_from) OVER (PARTITION "
                    "BY entity_id ORDER BY business_from) AS nxt FROM dim_member_v1) x WHERE "
                    "business_to IS DISTINCT FROM nxt") == [(0,)]  # fmt: skip
    kinds = dict(rows(wh, "SELECT table_name, table_type FROM information_schema.tables"))
    assert kinds["fct_loan_v1"] == "BASE TABLE" and kinds["dim_member_v1"] == "VIEW"
    # MetricFlow's slowly changing dimension: by the entity every loan counts; by an attribute,
    # a loan joins the version true at its date (business time, issue #34): each loan is under
    # its member's email, but for the few dated before any source said anything of the member
    # (no version was true then), which are under none. The same numbers from the export alone
    # are in tests/test_semantic_layer.py
    by = mf_rows(out, tmp_path / "by.csv", "--metrics", "loans_per_month", "--group-by", "member")
    assert sum(int(r["loans_per_month"]) for r in by) == 300 and all(r["member"] for r in by)
    attr = mf_rows(out, tmp_path / "attr.csv", "--metrics", "loans_per_month", "--group-by",
                   "member__email")  # fmt: skip
    got = {r["member__email"]: int(r["loans_per_month"]) for r in attr}
    (before,) = rows(wh, "SELECT COUNT(*) FROM fct_loan_v1 f WHERE NOT EXISTS (SELECT 1 FROM "
                         "dim_member_v1 d WHERE d.entity_id = f.member_entity_id AND "
                         "d.business_from <= f.loaned_on)")[0]  # fmt: skip
    assert sum(got.values()) == 300 and got.get("", 0) == before < 10 and len(got) > 50

    # a change to the fact: version 2 beside version 1 (its metric goes too: no fact projects it)
    def change(d):
        section(d, "facts", "loan")["columns"].remove("late_fee")
        d["metrics"] = [x for x in d["metrics"] if x["name"] != "late_fees"]

    edit(path, change)
    gen = generate(load_model(path), out, data_dir=lib)
    assert gen["marts"]["fct_loan"] == 2
    build(path, db=tmp_path / "store.duckdb", dbt_dir=out, echo=quiet)
    # MetricFlow moves to version 2; a semantic model pinned back to version 1 is refused
    yml = out / "models" / "semantic" / "_semantic_models.yml"
    text = yml.read_text(encoding="utf-8")
    assert "ref('fct_loan', v=2)" in text and "ref('fct_loan', v=1)" not in text
    yml.write_text(text.replace("ref('fct_loan', v=2)", "ref('fct_loan', v=1)"), encoding="utf-8")
    assert dbt(out, "parse", "--vars", export_vars(out / EXPORT_NAME)).returncode == 0
    assert "fact 'loan': its semantic model loan is not over the latest version of its mart " \
           "(its dbt model fct_<name>, pinned: ref('fct_<name>', v=<latest>))" in \
           check_dbt(load_model(path), out).violations  # fmt: skip
    yml.write_text(text, encoding="utf-8")
    assert dbt(out, "parse", "--vars", export_vars(out / EXPORT_NAME)).returncode == 0
    v1 = [c for c, *_ in rows(wh, "DESCRIBE fct_loan_v1")]
    v2 = [c for c, *_ in rows(wh, "DESCRIBE fct_loan_v2")]
    assert "late_fee" in v1 and "late_fee" not in v2
    assert rows(wh, "SELECT COUNT(*) FROM fct_loan_v1") == rows(wh, "SELECT COUNT(*) FROM "
                                                                    "fct_loan_v2")  # fmt: skip
    date = marker(out)["marts"]["fct_loan"]["versions"]["1"]["deprecation_date"]
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00", date)


@pytest.mark.dbt
def test_the_invoices_marts_build_end_to_end(packages, tmp_path):
    path = accept(tmp_path / "invoices", example=INVOICES)
    m = load_model(path)
    assert {e.accepted_by for e in m.dimensions + m.facts} == {PERSON}
    out = tmp_path / "dbt"
    done = generate(m, out)
    assert done["left_out"] == [] and len(done["marts"]) == 7
    place_packages(out, packages)
    built = build(path, db=tmp_path / "store.duckdb", dbt_dir=out, echo=quiet)
    wh = out / "warehouse.duckdb"
    ent = {t: c["entities"] for t, c in built["load"].items()}
    for d in ("customer", "invoice", "item"):
        assert rows(wh, f"SELECT COUNT(*) FROM dim_{d}_v1") == [(ent[d],)], d
    cols = [c for c, *_ in rows(wh, "DESCRIBE fct_invoice_line_v1")]
    assert cols[:2] == ["invoice_entity_id", "item_entity_id"]
    assert [c for c, *_ in rows(wh, "DESCRIBE dim_customer_v1")][:2] == ["entity_id", "tax_id"]
    for h in ("customer", "invoice", "item"):  # every record in its key crosswalk
        n = sum(v for (t, _), v in built["records"].items() if t == h)
        assert rows(wh, f"SELECT COUNT(*), COUNT(entity_id) FROM {h}_keys") == [(n, n)], h
