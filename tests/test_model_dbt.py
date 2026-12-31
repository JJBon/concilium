"""Phase 3's acceptance on the library example (issue #5): the generated project builds with
dbt, a changed row becomes a new satellite row on the next load, the planted hazards come out
as answers.json expects, and the reconciled links carry Concilium's stable ids.

These tests run dbt (concilium[dbt]) and skip without it. datavault4dbt comes from dbt Hub:
the first run fetches it once (`dbt deps`, the only network use) into pytest's cache, and later
runs copy it from there; without the network they skip. Made-up data; nothing prints a value.
"""

import csv
import json
import shutil
import subprocess
from pathlib import Path

import duckdb
import pytest
from library_accepted import accept

from concilium.model import load_model
from concilium.model_dbt import (
    DATAVAULT4DBT,
    ERROR_KEY,
    SHIM,
    UNKNOWN_KEY,
    dbt_env,
    dbt_executable,
    generate,
)

pytestmark = pytest.mark.dbt
DBT = dbt_executable()
GHOSTS = (UNKNOWN_KEY, ERROR_KEY)


def dbt(project: Path, *args: str) -> subprocess.CompletedProcess:
    """dbt in the project's directory (its own profile), as a person runs it."""
    env = dbt_env(
        DBT_PROFILES_DIR=str(project),
        DBT_SEND_ANONYMOUS_USAGE_STATS="false",
        DBT_USE_COLORS="false",
    )
    env.pop("DBT_PROJECT_DIR", None)
    return subprocess.run(
        [DBT, *args], cwd=project, env=env, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=600,
    )  # fmt: skip


@pytest.fixture(scope="session")
def packages(request, tmp_path_factory):
    """datavault4dbt, fetched once (dbt deps) and kept in pytest's cache."""
    cache = Path(request.config.cache.mkdir(f"concilium-datavault4dbt-{DATAVAULT4DBT}"))
    if not (cache / "datavault4dbt" / "dbt_project.yml").is_file():
        lib = tmp_path_factory.mktemp("deps")
        out = lib / "dbt"
        generate(load_model(accept(lib / "library")), out)
        done = dbt(out, "deps")
        if done.returncode != 0:
            pytest.skip("dbt deps could not fetch datavault4dbt from dbt Hub (no network?)")
        shutil.rmtree(cache)
        shutil.copytree(out / "dbt_packages" / "datavault4dbt", cache / "datavault4dbt")
    return cache


def project(tmp: Path, packages: Path, seed: bool = False, **kw) -> Path:
    """The accepted library model, its files in tmp/library, its project in tmp/dbt with the
    packages in place (as dbt deps would leave them)."""
    out = tmp / "dbt"
    generate(load_model(accept(tmp / "library", **kw)), out, seed=seed)
    shutil.copytree(packages / "datavault4dbt", out / "dbt_packages" / "datavault4dbt")
    shutil.copytree(out / "shim" / SHIM, out / "dbt_packages" / SHIM)
    return out


def results(out: Path) -> dict[str, tuple[str, int]]:
    """Each node's status and failure count from target/run_results.json (counts only)."""
    data = json.loads((out / "target" / "run_results.json").read_text(encoding="utf-8"))
    return {r["unique_id"]: (r["status"], r.get("failures") or 0) for r in data["results"]}


def count(out: Path, sql: str):
    con = duckdb.connect(str(out / "warehouse.duckdb"), read_only=True)
    try:
        return con.execute(sql).fetchall()[0][0]
    finally:
        con.close()


def real(table: str, key: str) -> str:
    """A vault table's rows without datavault4dbt's ghost records."""
    return f"SELECT COUNT(*) FROM {table} WHERE {key} NOT IN {GHOSTS!r}"


def rows(lib: Path, name: str):
    with open(lib / name, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


@pytest.fixture(scope="module")
def built(packages, tmp_path_factory):
    tmp = tmp_path_factory.mktemp("built")
    out = project(tmp, packages)
    done = dbt(out, "build")
    assert done.returncode == 0, done.stdout[-3000:]
    return tmp, out


def test_dbt_build_passes_on_the_library(built):
    _, out = built
    res = results(out)
    bad = {k: v for k, v in res.items() if v[0] not in ("success", "pass", "warn")}
    assert bad == {}
    warned = {k.split(".")[2] for k, v in res.items() if v[0] == "warn"}
    # one events row has no email and no member with its name and phone: held, and counted
    assert warned == {"concilium_none_held_events_true"}
    assert res[next(k for k in res if "held_events_true" in k)][1] == 1


def test_the_vault_holds_what_the_files_say(built):
    tmp, out = built
    lib = tmp / "library"
    members, events, loans = (rows(lib, f) for f in ("members.csv", "events.csv", "loans.csv"))
    emails = {r["email"].strip().lower() for r in members + events if r["email"].strip()}
    assert count(out, real("hub_member", "hk_member_h")) == len(emails)  # 72: EV-009 normalised
    assert count(out, real("hub_item", "hk_item_h")) == len({r["item_code"] for r in loans})
    assert count(out, real("nhl_loan", "hk_loan_l")) == len(loans) == 300
    # every loan found its member (16 of them through events.attendee_id): no unknown key
    assert count(out, f"SELECT COUNT(*) FROM nhl_loan WHERE hk_member_h = '{UNKNOWN_KEY}' AND "
                 f"hk_loan_l NOT IN {GHOSTS!r}") == 0  # fmt: skip
    # members.csv: 60 rows of 57 records, 3 of them a second version: 60 satellite rows
    assert count(out, real("sat_member_members_v0", "hk_member_h")) == len(members) == 60
    no_email = [r for r in events if not r["email"].strip()]
    assert len(no_email) == 5
    assert (
        count(out, "SELECT COUNT(*) FROM prep_events WHERE member__key_from = 'when_key_missing'")
        == 4
    )
    assert count(out, real("sat_member_events_v0", "hk_member_h")) == len(events) - 1
    # two members named alike with different emails stay two hub rows
    alike = (
        "SELECT COUNT(DISTINCT hk_member_h) FROM stg_members WHERE member_no IN ('M0012', 'M0041')"
    )
    assert count(out, alike) == 2


def test_the_pit_shows_the_old_phone_before_the_change(built):
    tmp, out = built
    old, new = (r for r in rows(tmp / "library", "members.csv") if r["member_no"] == "M0007")
    sql = (
        "SELECT s.phone FROM pit_member p JOIN sat_member_members s ON "
        "s.hk_member_h = p.hk_sat_member_members AND s.ldts = p.ldts_sat_member_members "
        "WHERE p.hk_member_h = (SELECT DISTINCT hk_member_h FROM stg_members WHERE member_no = "
        "'M0007') AND CAST(p.sdts AS DATE) = DATE '{}'"
    )
    assert count(out, sql.format("2026-06-01")) == old["phone"]
    assert count(out, sql.format("2026-06-15")) == new["phone"]


def test_a_changed_row_is_a_new_satellite_row_on_the_second_load(packages, tmp_path):
    out = project(tmp_path, packages)
    assert dbt(out, "build", "--vars", "{load_date: '2026-11-30'}").returncode == 0
    sats = count(out, "SELECT COUNT(*) FROM sat_member_members_v0")
    hubs = count(out, "SELECT COUNT(*) FROM hub_member")
    links = count(out, "SELECT COUNT(*) FROM nhl_loan")
    pits = count(out, "SELECT COUNT(*) FROM pit_member")
    # the same files again: nothing new
    assert dbt(out, "build", "--vars", "{load_date: '2026-11-30'}").returncode == 0
    assert count(out, "SELECT COUNT(*) FROM sat_member_members_v0") == sats
    # the second load: a member changed phone (a new version row in members.csv)
    path = tmp_path / "library" / "members.csv"
    with open(path, newline="", encoding="utf-8") as f:
        data = list(csv.DictReader(f))
    row = dict(next(r for r in data if r["member_no"] == "M0012"))
    row["phone"] = "020 7946 0999"
    row["updated_at"] = "2026-12-01 09:00:00"
    with open(path, "a", newline="", encoding="utf-8") as f:
        csv.DictWriter(f, fieldnames=list(row), lineterminator="\n").writerow(row)
    assert dbt(out, "build", "--vars", "{load_date: '2026-12-02'}").returncode == 0
    assert count(out, "SELECT COUNT(*) FROM sat_member_members_v0") == sats + 1
    assert count(out, "SELECT COUNT(*) FROM hub_member") == hubs
    assert count(out, "SELECT COUNT(*) FROM nhl_loan") == links
    assert count(out, "SELECT COUNT(*) FROM pit_member") > pits  # two more daily snapshots
    current = "SELECT COUNT(*) FROM sat_member_members WHERE is_current AND phone = '020 7946 0999'"
    assert count(out, current) == 1


def test_the_reconciled_links_carry_concilium_s_stable_ids(packages, tmp_path):
    from concilium import DuckDBBackend
    from concilium.export import export_file
    from concilium.model_store import load

    out = project(tmp_path, packages)
    store = tmp_path / "store.duckdb"
    db = DuckDBBackend(store)
    load(load_model(tmp_path / "library" / "model.toml"), db)
    db.con.close()
    export_file(store, tmp_path / "export.duckdb")
    done = dbt(out, "build", "--vars", f"{{concilium_export: '{tmp_path / 'export.duckdb'}'}}")
    assert done.returncode == 0, done.stdout[-3000:]
    assert count(out, "SELECT COUNT(*) FROM loan_entities") == 300
    assert count(out, "SELECT COUNT(*) FROM loan_entities WHERE member_ref__entity_id IS NULL "
                 "OR item_code__entity_id IS NULL") == 0  # fmt: skip
    # the store, not dbt, says who is who: 16 loans by attendee ids point to members' entities
    con = duckdb.connect(str(tmp_path / "export.duckdb"), read_only=True)
    try:
        members = con.execute("SELECT COUNT(DISTINCT entity_id) FROM member__entities").fetchall()
    finally:
        con.close()
    assert (
        count(out, "SELECT COUNT(DISTINCT member_ref__entity_id) FROM loan_entities")
        <= members[0][0]
    )


# ---------------------------------------------------------------------------- model check --dbt


def test_the_generated_project_matches_its_model(built):
    from concilium.dbt_check import check_dbt, data_tests, joined_graph

    tmp, out = built
    m = load_model(tmp / "library" / "model.toml")
    r = check_dbt(m, out)
    assert r.violations == []
    assert r.counts["models"] == 28 and r.counts["tests"] > 40  # loan_entities: export only
    # MQ06: every check's tests, and how many rows broke each at the last run (counts only)
    rows = data_tests(joined_graph(m, out))
    phone = {(x["kind"], x["failures"]) for x in rows if (x["owner"], x["attribute"]) ==
             ("member_members", "phone")}  # fmt: skip
    assert phone == {("not_null", 0)}
    fee = {x["kind"] for x in rows if x["attribute"] == "late_fee"}
    assert fee == {"not_null", "concilium_casts"}
    assert all(x["status"] == "pass" for x in rows)
    # MQ11: every hub, link, satellite and attribute has a dbt node; no node traces to nothing
    from concilium.ontology import ontology_dir

    g = joined_graph(m, out)
    q = (ontology_dir() / "queries" / "mq11.rq").read_text(encoding="utf-8")
    found = [(str(r.kind), r.element, r.node) for r in g.query(q)]
    assert [x for x in found if x[1] is None] == []  # nothing untraced
    for kind in ("hub", "link", "satellite", "point-in-time", "attribute", "check", "source"):
        elements = {e for k, e, _ in found if k == kind}
        done = {e for k, e, n in found if k == kind and n is not None}
        assert elements and done == elements, kind


def test_a_hand_edit_is_refused_by_name(built, tmp_path):
    tmp, out = built
    edited = tmp_path / "dbt"
    shutil.copytree(out, edited, ignore=shutil.ignore_patterns("*.duckdb", "target", "logs"))
    yml = edited / "models" / "raw_vault" / "_raw_vault.yml"
    text = yml.read_text(encoding="utf-8")
    # drop the unique test on hub_member's hash key, and the column phone of a satellite
    test = (
        "          - unique:\n              config:\n                meta:\n"
        '                  concilium: "urn:concilium:model:library/hub/member"\n'
        '                  concilium_role: "test"\n'
    )
    assert test in text
    text = text.replace(test, "", 1)
    sat = text.index('  - name: "sat_member_members_v0"')
    a = text.index('      - name: "phone"', sat)
    b = text.index('      - name: "joined_on"', a)
    yml.write_text(text[:a] + text[b:], encoding="utf-8")
    (edited / "models" / "raw_vault" / "by_hand.sql").write_text(
        "select 1 as x\n", encoding="utf-8"
    )
    args = ["model", "check", str(tmp / "library" / "model.toml"), "--dbt", str(edited)]
    from concilium import cli

    assert cli.main([*args, "--parse"]) == 1
    from concilium.dbt_check import check_dbt

    r = check_dbt(load_model(tmp / "library" / "model.toml"), edited)
    assert r.violations == [
        "attribute 'phone' of satellite 'member_members': no column of sat_member_members_v0 "
        "implements it with the contract type VARCHAR",
        "dbt model 'by_hand' (models/raw_vault/by_hand.sql): implements no element of the "
        "model (it has no meta.concilium): drift; add the element to the model and generate "
        "again, or remove the node",
        "hub 'member': its hub model hub_member has no unique test on its hash key hk_member_h",
    ]


VAULT_COUNTS = (
    "SELECT (SELECT COUNT(*) FROM hub_member), (SELECT COUNT(*) FROM hub_item), "
    "(SELECT COUNT(*) FROM nhl_loan), (SELECT COUNT(*) FROM sat_member_members_v0), "
    "(SELECT COUNT(*) FROM sat_member_events_v0), (SELECT COUNT(*) FROM pit_member), "
    "(SELECT COUNT(*) FROM held_events), "
    "(SELECT COUNT(*) FROM prep_events WHERE member__key_from = 'when_key_missing')"
)


def all_counts(out: Path) -> tuple:
    con = duckdb.connect(str(out / "warehouse.duckdb"), read_only=True)
    try:
        return con.execute(VAULT_COUNTS).fetchone()
    finally:
        con.close()


def test_a_seeded_project_builds_the_same_vault(built, packages, tmp_path):
    from concilium.dbt_check import check_dbt

    _, plain = built
    out = project(tmp_path, packages, seed=True)
    seeded = dbt(out, "seed")
    assert seeded.returncode == 0, seeded.stdout[-3000:]
    done = dbt(out, "build")
    assert done.returncode == 0, done.stdout[-3000:]
    assert all_counts(out) == all_counts(plain)
    assert count(out, "SELECT COUNT(*) FROM members") == 60  # the seeded table, all text
    m = load_model(tmp_path / "library" / "model.toml")
    assert check_dbt(m, out).violations == []
    # a seed nobody generated is drift, named
    (out / "seeds" / "extra.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    assert dbt(out, "parse").returncode == 0
    assert check_dbt(m, out).violations == [
        "dbt seed 'extra' (seeds/extra.csv): implements no element of the model (it has no "
        "meta.concilium): drift; add the element to the model and generate again, or remove "
        "the node"
    ]
