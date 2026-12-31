"""The tutorial keeps its promises: every lesson command runs, and the story data behaves as told.

Lesson commands are read from the ```bash blocks of tutorial/lessons/*.md and run in lesson order,
with `.mdm-tutor/` redirected to a temporary folder. An `<!-- expect: text -->` comment after a
block names text the output must contain; `<!-- exit: N -->` names the exit code (default 0).
`<!-- person: ... -->` marks a block whose commands print a `concilium decide` (or a
`tour.py accept`) command for the learner to type: the test stands in for the person and runs
each printed command, with `--yes --person "Test Person"`, right after the command that printed
it.

Lesson 14 runs dbt and MetricFlow's mf (concilium[dbt]) from its project folder (`cd DIR`, then
`cd -`); without dbt its blocks are skipped. Its `dbt deps` fetches datavault4dbt from dbt Hub once (the only
network use), kept in pytest's cache with test_model_dbt.py's copy.
"""

from __future__ import annotations

import contextlib
import csv
import gc
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from collections import Counter
from pathlib import Path

import pytest
from conftest import HAVE

from concilium import Engine, EntityType, GuardError, Model, Person
from concilium import cli as concilium_cli
from concilium.model_dbt import dbt_env, dbt_executable, mf_executable

ROOT = Path(__file__).resolve().parents[1]
TUTORIAL = ROOT / "tutorial"
DATA = TUTORIAL / "data"
LESSONS = sorted((TUTORIAL / "lessons").glob("[0-9][0-9]-*.md"))
SKILLS = ROOT / ".claude" / "skills"

sys.path.insert(0, str(TUTORIAL))
import tour  # noqa: E402

ENTITY_TEXT = (DATA / "entity.toml").read_text(encoding="utf-8")
ANSWERS = json.loads((DATA / "answers.json").read_text(encoding="utf-8"))


def engine_for(text: str = ENTITY_TEXT) -> Engine:
    e = Engine(EntityType.from_dict(tomllib.loads(text)))
    e.load_batch(DATA / "records.csv")
    return e


@pytest.fixture
def town() -> Engine:
    return engine_for()


def same(e: Engine, *records: str) -> bool:
    return len({e.entity_of(r) for r in records}) == 1


def value(e: Engine, record: str, attribute: str, view: str = "current") -> dict:
    rows = [r for r in e.view(view, e.entity_of(record)) if r["attribute"] == attribute]
    return rows[0] if rows else {}


def with_change(old: str, new: str) -> str:
    assert old in ENTITY_TEXT
    return ENTITY_TEXT.replace(old, new)


CO = with_change('and = ""\n', 'and = ""\ncompany = "co"\n')
NO_KEY_GUARD = "when_key_missing = true    # only when"


# ---------------------------------------------------------------------- lesson commands


def lesson_blocks(path: Path) -> list[dict]:
    """Each ```bash block of a lesson, with the expectations in the comments after it."""
    lines = path.read_text(encoding="utf-8").splitlines()
    blocks, i = [], 0
    while i < len(lines):
        if lines[i].strip() == "```bash":
            j = i + 1
            cmds = []
            while lines[j].strip() != "```":
                if lines[j].strip() and not lines[j].lstrip().startswith("#"):
                    cmds.append(lines[j].strip())
                j += 1
            expect, code, person = [], 0, False
            k = j + 1
            while k < len(lines) and lines[k].startswith("<!--"):
                m = re.match(r"<!-- (expect|exit|person): (.*) -->$", lines[k])
                assert m, f"{path.name}: bad comment {lines[k]!r}"
                if m.group(1) == "expect":
                    expect.append(m.group(2))
                elif m.group(1) == "person":
                    person = True
                else:
                    code = int(m.group(2))
                k += 1
            blocks.append(
                {"line": i + 1, "cmds": cmds, "expect": expect, "exit": code, "person": person}
            )
            i = k
        else:
            i += 1
    return blocks


TEST_PERSON = "Test Person"  # the test stands in for the learner who types the command


def printed_decide_commands(output: str) -> list[str]:
    """The ``concilium decide`` (or ``tour.py accept``) commands that tour.py printed for the
    person to type."""
    pattern = r"^ {4}((?:concilium decide|python tutorial/tour\.py accept) .+)$"
    return [m.group(1) for m in re.finditer(pattern, output, re.M)]


DBT = dbt_executable()
DBT_CACHE: dict[str, Path] = {}  # "packages": pytest's cached copy of datavault4dbt
_DIRS: list[Path] = []  # cd's earlier folders, for cd -


def run_dbt(argv: list[str]) -> tuple[int, str]:
    """dbt as the learner runs it: in the current folder, which holds the project and its
    profiles.yml. ``dbt deps`` copies datavault4dbt from pytest's cache when it is there."""
    from concilium.model_dbt import SHIM

    if argv == ["dbt", "deps"] and (DBT_CACHE["packages"] / "datavault4dbt").is_dir():
        for name, src in (
            ("datavault4dbt", DBT_CACHE["packages"] / "datavault4dbt"),
            (SHIM, Path("shim") / SHIM),
        ):
            shutil.rmtree(Path("dbt_packages") / name, ignore_errors=True)
            shutil.copytree(src, Path("dbt_packages") / name)
        return 0, "Installed datavault4dbt (the test's cached copy) and the shim\n"
    env = dbt_env(DBT_SEND_ANONYMOUS_USAGE_STATS="false", DBT_USE_COLORS="false")
    for k in ("DBT_PROFILES_DIR", "DBT_PROJECT_DIR", "CONCILIUM_WAREHOUSE"):
        env.pop(k, None)
    done = subprocess.run(
        [DBT if argv[0] == "dbt" else mf_executable(), *argv[1:]], env=env, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=900,
    )  # fmt: skip
    if argv == ["dbt", "deps"] and done.returncode == 0:
        cache = DBT_CACHE["packages"]
        shutil.rmtree(cache / "datavault4dbt", ignore_errors=True)
        shutil.copytree(Path("dbt_packages") / "datavault4dbt", cache / "datavault4dbt")
    return done.returncode, done.stdout + done.stderr


def run_command(cmd: str, state: Path) -> tuple[int, str]:
    # forward slashes: shlex reads a backslash as an escape, so a Windows path would break
    argv = shlex.split(cmd.replace(".mdm-tutor/", f"{Path(state).as_posix()}/"))
    stdin = sys.stdin
    if argv[0] == "cat" and "|" in argv:  # cat FILE | concilium ...: the file on standard input
        cut = argv.index("|")
        assert cut == 2 and argv[3] == "concilium", (
            f"the test runs only cat FILE | concilium: {cmd}"
        )
        stdin = io.TextIOWrapper(io.BytesIO(Path(argv[1]).read_bytes()), encoding="utf-8")
        argv = argv[3:]
    out = io.StringIO()
    with (
        contextlib.redirect_stdout(out),
        contextlib.redirect_stderr(out),
        _stdin(stdin),
    ):
        try:
            if argv[:2] == ["python", "tutorial/tour.py"]:
                code = tour.main(argv[2:])
            elif argv[:3] == ["python", "-m", "concilium.cli"]:
                code = concilium_cli.main(argv[3:])
            elif argv[0] == "concilium":
                code = concilium_cli.main(argv[1:])
            elif argv[0] == "cp":
                Path(argv[2]).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(argv[1], argv[2])
                code = 0
            elif argv[0] == "rm":
                gc.collect()  # close the stores earlier commands opened (Windows)
                for p in argv[1:]:
                    Path(p).unlink(missing_ok=True)
                code = 0
            elif argv[0] == "cd":
                assert len(argv) == 2, cmd
                if argv[1] == "-":
                    os.chdir(_DIRS.pop())
                else:
                    _DIRS.append(Path.cwd())
                    os.chdir(argv[1])
                code = 0
            elif argv[0] in ("dbt", "mf"):
                code, text = run_dbt(argv)
                print(text)
            else:
                raise AssertionError(f"the test does not know how to run {cmd!r}")
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 1
            if not isinstance(e.code, int):
                print(e.code)
    return code, out.getvalue()


@contextlib.contextmanager
def _stdin(stream):
    old, sys.stdin = sys.stdin, stream
    try:
        yield
    finally:
        sys.stdin = old


def test_fourteen_lessons_with_the_same_sections():
    assert [p.name[:2] for p in LESSONS] == [f"{n:02d}" for n in range(1, 15)]
    for p in LESSONS:
        text = p.read_text(encoding="utf-8")
        for section in ("## The idea", "## Try it", "## What to look for", "## Check question"):
            assert section in text, f"{p.name} lacks {section!r}"
        assert "<details>" in text, f"{p.name} has no collapsed answer"
        assert "## Exercise" in text, f"{p.name} has no exercise"
        assert lesson_blocks(p), f"{p.name} has no command"


def test_every_lesson_command_runs_and_shows_what_it_promises(tmp_path, monkeypatch, request):
    from concilium.model_dbt import DATAVAULT4DBT

    monkeypatch.chdir(ROOT)
    monkeypatch.delenv("CONCILIUM_PERSON", raising=False)
    if HAVE["dbt"]:  # lesson 14's dbt deps: the copy test_model_dbt.py keeps too
        DBT_CACHE["packages"] = Path(
            request.config.cache.mkdir(f"concilium-datavault4dbt-{DATAVAULT4DBT}")
        )
    _DIRS.clear()
    state = tmp_path / "mdm-tutor"
    state.mkdir()
    for lesson in LESSONS:  # in order: lesson 8's decisions are used by lessons 9 to 11
        if lesson.name.startswith("14-") and not HAVE["dbt"]:
            continue  # lesson 14 runs dbt: pip install 'concilium[dbt]' (see the skip test)
        for block in lesson_blocks(lesson):
            if not HAVE["splink"] and any("fuzzy" in c for c in block["cmds"]):
                continue  # lesson 5's model needs concilium[splink]; nothing later reads it
            where = f"{lesson.name}:{block['line']}"
            output = ""
            for cmd in block["cmds"]:
                code, out = run_command(cmd, state)
                output += out
                assert code == block["exit"], f"{where}: {cmd!r} exited {code}\n{out}"
                if block["person"]:  # the learner types the printed command; the test does
                    (typed,) = printed_decide_commands(out)
                    assert "--person" not in typed and "--yes" not in typed, typed
                    code, out = run_command(
                        f"{typed} --yes --person {shlex.quote(TEST_PERSON)}", state
                    )
                    output += out
                    assert code == 0, f"{where}: the person's {typed!r} exited {code}\n{out}"
                    assert re.search(f"(decided|accepted) by {TEST_PERSON}", out), out
            for text in block["expect"]:
                assert text in output, f"{where}: expected {text!r} in the output of\n{output}"


@pytest.mark.skipif(HAVE["dbt"], reason="dbt is installed: lesson 14 runs above")
def test_lesson_14_is_skipped_without_dbt():
    """Without concilium[dbt], lesson 14's commands are not run (the lesson says how to
    install it); every other lesson still is."""
    text = (TUTORIAL / "lessons" / "14-from-model-to-vault-with-dbt.md").read_text()
    assert "pip install -e '.[dev,dbt]'" in text
    pytest.skip("lesson 14's commands need concilium[dbt]")


# ---------------------------------------------------------------------- the story data


def test_answer_key_covers_every_record_once():
    with open(DATA / "records.csv", newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    ids = [r["record_id"] for r in rows]
    assert len(ids) == 40 and len(set(ids)) == 40
    assert {r["source"] for r in rows} == {"registry", "crm", "invoicing"}
    in_key = Counter(r for e in ANSWERS["entities"] for r in e["records"])
    assert set(in_key) == set(ids) and set(in_key.values()) == {1}
    assert len(ANSWERS["entities"]) == 21
    attrs = set(EntityType.from_toml(DATA / "entity.toml").attribute_names)
    for e in ANSWERS["entities"]:
        assert e["idea"]
        assert set(e["values"]) == attrs, e["id"]
        assert all(v["reason"] for v in e["values"].values()), e["id"]
    for q in ANSWERS["steward_queue"]:
        assert set(q["records"]) <= set(ids) and q["reason"]


PRODUCTS = DATA / "products"


def test_the_product_answer_key_covers_every_record_once():
    with open(PRODUCTS / "records.csv", newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    ids = [r["record_id"] for r in rows]
    assert len(ids) == 44 and len(set(ids)) == 44
    assert {r["source"] for r in rows} == {"catalogue", "warehouse", "webshop"}
    answers = json.loads((PRODUCTS / "answers.json").read_text(encoding="utf-8"))
    assert set(answers) >= {"about", "sources", "entities", "steward_queue"}
    in_key = Counter(r for e in answers["entities"] for r in e["records"])
    assert set(in_key) == set(ids) and set(in_key.values()) == {1}
    assert len(answers["entities"]) == 17
    attrs = set(EntityType.from_toml(PRODUCTS / "entity.toml").attribute_names)
    for e in answers["entities"]:
        assert e["idea"] and set(e["values"]) == attrs, e["id"]
        assert all(v["reason"] for v in e["values"].values()), e["id"]
    for q in answers["steward_queue"]:
        assert set(q["records"]) <= set(ids) and q["reason"]
    new = [
        json.loads(line)
        for line in (PRODUCTS / "new-records.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert len(new) == 4 and not {r["record_id"] for r in new} & set(ids)


def test_lesson_13_the_product_data_behaves_as_told():
    et = EntityType.from_toml(PRODUCTS / "entity.toml")
    e = Engine(et)
    e.load_batch(PRODUCTS / "records.csv")
    answers = json.loads((PRODUCTS / "answers.json").read_text(encoding="utf-8"))
    s = tour.score_data(e, answers)
    assert (s["precision"], round(s["recall"], 3)) == (1.0, 0.974)
    assert [m["entity"] for m in s["missed"]] == ["tw-1020"]
    assert all(q["open"] for q in s["queue"])
    assert same(e, "cat01", "wh01", "web01") and not same(e, "cat04", "web05")
    # without the brand, the look-alike towel joins Tarnwell's
    text = (PRODUCTS / "entity.toml").read_text(encoding="utf-8")
    old = 'fields = ["name", "brand", "pack_size"]'
    assert old in text
    loose = Engine(
        EntityType.from_dict(tomllib.loads(text.replace(old, 'fields = ["name", "pack_size"]')))
    )
    loose.load_batch(PRODUCTS / "records.csv")
    assert round(tour.score_data(loose, answers)["precision"], 3) == 0.927
    # questions.md names the columns left out, and every definition line has a reason
    assert "`bin`" in (PRODUCTS / "questions.md").read_text(encoding="utf-8")
    for line in text.splitlines():  # every setting says why: a question or a profile fact
        if line.strip() and not line.startswith(("#", "[", " ")):
            assert re.search(r"# (Q\d|profile:|.{12,})", line), line


def test_the_data_is_made_up():
    text = (DATA / "records.csv").read_text(encoding="utf-8")
    assert all(p.startswith("555 01") for p in re.findall(r"\b\d{3} \d{4}\b", text))
    assert set(re.findall(r"\bLH\d\b", text.upper())) <= {f"LH{n}" for n in range(1, 6)}


def test_lesson_1_counts(town):
    assert town.stats() == {
        "records": 40,
        "entities": 23,
        "open_conflicts": 2,
        "open_candidates": 3,
        "oversized_blocks": 0,
        "unparsed_observed_at": 0,
    }


def test_lessons_2_and_3_which_rule_joins_which_pair(town):
    rules = {
        (p["a"], p["b"]): p["rule"] for p in town.db.query(f"SELECT a, b, rule FROM {town.t.pairs}")
    }
    assert rules[("crm01", "reg01")] == "exact-key"
    assert rules[("crm02", "reg02")] == "normalised-key"
    assert rules[("inv02", "reg02")] == "name-postcode"
    assert rules[("crm20", "inv20")] == "name-postcode"
    assert rules[("crm07", "reg07")] == "exact-key"  # the copied key: a wrong merge


def test_lesson_4_blocking(town):
    c = tour.blocking_counts(town)
    assert (c["all_pairs"], c["compared"]) == (780, 24)


def test_lesson_6_chain(town):
    assert same(town, "inv04", "crm04", "reg04")
    pairs = {(p["a"], p["b"]) for p in town.db.query(f"SELECT a, b FROM {town.t.pairs}")}
    assert ("inv04", "reg04") not in pairs and ("reg04", "inv04") not in pairs


def test_lesson_6_one_keyless_record_glues_two_companies(town):
    assert not same(town, "reg12", "reg13")
    town.add_record(
        {
            "record_id": "inv99",
            "source": "invoicing",
            "name": "Mill Lane Motors",
            "postcode": "LH2 5KK",
            "status": "confirmed",
            "updated_at": "2026-03-10 08:00:00",
        }
    )
    # by default a keyless record that links two keys merges with neither: a person is asked
    assert not same(town, "reg12", "inv99") and not same(town, "reg13", "inv99")
    (group,) = [
        i
        for i in town.steward_queue()
        if i["kind"] == "candidate_group" and "inv99" in i["records"]
    ]
    assert {(p["a"], p["b"]) for p in group["pairs"] if p["rule"] == "keyless-bridge"} == {
        ("inv99", "reg12"),
        ("inv99", "reg13"),
    }


def test_lesson_6_the_glue_when_bridges_merge():
    d = tour.read_toml(tour.DEFAULT_ENTITY)
    d["keyless"] = {"bridges": "merge"}
    glue = Engine(EntityType.from_dict(d, base_dir=DATA))
    glue.load_batch(DATA / "records.csv")
    glue.add_record(
        {
            "record_id": "inv99",
            "source": "invoicing",
            "name": "Mill Lane Motors",
            "postcode": "LH2 5KK",
            "status": "confirmed",
            "updated_at": "2026-03-10 08:00:00",
        }
    )
    assert same(glue, "reg12", "reg13", "inv99")


def test_misses_the_lessons_name(town):
    for a, b in (("reg06", "inv06"), ("reg08", "crm08"), ("reg16", "crm16")):
        assert not same(town, a, b)


def test_lesson_7_one_example_per_survivorship_rule(town):
    assert value(town, "reg03", "phone")["value"] == "555 0103"
    assert value(town, "reg03", "phone")["rule"] == "confirmed_beats_proposed"
    assert value(town, "reg05", "phone")["rule"] == "correction_supersedes"
    assert value(town, "reg01", "name")["value"] == "Alder Bakery Ltd"
    assert value(town, "reg01", "name")["rule"] == "source_precedence"
    assert value(town, "reg17", "street")["value"] == "19 Harbour Steps"
    assert value(town, "reg17", "street")["rule"] == "most_recent"
    assert value(town, "reg07", "street")["value"] == "11 Station Road"  # leaked by the merge


def test_lesson_8_the_queue(town):
    conflicts = [i for i in town.steward_queue() if i["kind"] == "conflict"]
    assert {c["view"] for c in conflicts} == {"current", "confirmed_only"}
    for c in conflicts:
        assert c["attribute"] == "founded_year" and c["entity_id"] == town.entity_of("reg14")
        assert {(x["source"], x["value"]) for x in c["claims"]} == {
            ("registry", "1987"),
            ("invoicing", "1988"),
        }
    assert {(c["a"], c["b"]) for c in town.open_candidates()} == {
        ("crm08", "reg08"),
        ("reg10", "reg11"),
        ("reg12", "reg13"),
    }


def test_lesson_8_the_guard(town):
    item = next(i for i in town.steward_queue() if i["kind"] == "conflict")
    before = town.view("current")
    town.propose(item["item_id"], value="1987", proposed_by=Model("tutor"), reason="registry")
    assert town.view("current") == before  # a proposal changes nothing
    with pytest.raises(GuardError):
        town.resolve(item["item_id"], value="1987", decided_by=Model("tutor"), question="Which?")
    with pytest.raises(GuardError):
        town.resolve(item["item_id"], value="1987", decided_by=Person("sam"), question=" ")


def test_lesson_9_views(town):
    assert value(town, "reg09", "street")["value"] == "12 Quay Road"
    assert value(town, "reg09", "street", "confirmed_only")["value"] == "4 Mill Lane"
    assert town.view("confirmed_only", town.entity_of("crm15")) == []
    assert value(town, "reg07", "street", "confirmed_only")["value"] == "5 Chapel Yard"


def test_lesson_11_scores_and_the_answer_key(town):
    s = tour.score_data(town, ANSWERS)
    assert (s["right_pairs"], s["predicted_pairs"], s["true_pairs"]) == (21, 22, 24)
    assert [(m["a"], m["b"]) for m in s["false_merges"]] == [("crm07", "reg07")]
    assert [m["entity"] for m in s["missed"]] == [
        "gorse-garage",
        "harbour-fish-bar",
        "wren-joinery",
    ]
    v = s["values"]
    assert (len(v["right"]), len(v["wrong"]), len(v["waiting"])) == (99, 5, 1)
    assert {w["entity"] for w in v["wrong"]} == {"juniper-accountants", "juniper-yoga"}
    assert all(q["open"] for q in s["queue"])


def test_answering_the_queue_as_the_key_says(town):
    for q in ANSWERS["steward_queue"]:
        for item in town.steward_queue():
            if q["kind"] == "conflict" and item["kind"] == "conflict":
                if item["entity_id"] == town.entity_of(q["records"][0]):
                    town.resolve(
                        item["item_id"],
                        value=q["right_answer"],
                        decided_by=Person("tester"),
                        question="Which founding year is right?",
                    )
            elif q["kind"] == "candidate" and item["kind"] == "candidate":
                if (item["a"], item["b"]) == tuple(sorted(q["records"])):
                    town.resolve(
                        item["item_id"],
                        same=q["right_answer"] == "same",
                        decided_by=Person("tester"),
                        question="Same business?",
                    )
    assert town.steward_queue() == []
    s = tour.score_data(town, ANSWERS)
    assert (s["right_pairs"], s["predicted_pairs"]) == (22, 23)
    assert value(town, "reg14", "founded_year")["value"] == "1987"
    assert (len(s["values"]["wrong"]), len(s["values"]["waiting"])) == (5, 0)


def test_lesson_12_rule_changes_and_their_trade_off():
    co = engine_for(CO)
    assert same(co, "reg16", "crm16")
    s = tour.score_data(co, ANSWERS)
    assert (s["right_pairs"], s["predicted_pairs"]) == (22, 23)  # recall up, nothing wrong added

    both = engine_for(CO.replace(NO_KEY_GUARD, "when_key_missing = false   # only when"))
    assert same(both, "reg12", "reg13")
    s = tour.score_data(both, ANSWERS)
    assert (s["right_pairs"], s["predicted_pairs"]) == (22, 24)  # precision down, recall flat
    assert both.entity_of("reg12") in {c["entity_id"] for c in both.open_conflicts()}

    recency = engine_for(
        with_change(
            'survivorship = ["correction_supersedes", "confirmed_beats_proposed"]\n',
            'survivorship = ["correction_supersedes", "confirmed_beats_proposed", "most_recent"]\n',
        )
    )
    assert value(recency, "reg14", "founded_year")["value"] == "1988"  # settled, and wrong


FUZZY = DATA / "fuzzy.toml"
GUARD = DATA / "key-guard.toml"


def engine_with(*overlays: Path, change=None) -> Engine:
    d = tour.read_toml(DATA / "entity.toml")
    for o in overlays:
        extra = tour.read_toml(o)
        if change:
            change(extra)
        d = tour.overlay(d, extra, o.parent)
    e = Engine(EntityType.from_dict(d, base_dir=DATA))
    e.load_batch(DATA / "records.csv")
    return e


def rules_of(e: Engine) -> dict:
    return {(p["a"], p["b"]): p["rule"] for p in e.db.query(f"SELECT a, b, rule FROM {e.t.pairs}")}


@pytest.mark.splink
def test_lesson_5_the_model_finds_the_three_misses():
    e = engine_with(FUZZY)
    want = ANSWERS["overlays"]["fuzzy.toml"]
    rules = rules_of(e)
    for a, b in want["merged_by_the_model"]:
        assert rules[(a, b)] == "larkhaven-model", (a, b)
    asked = {(c["a"], c["b"]): c for c in e.open_candidates()}
    for a, b in want["asked_by_the_model"]:
        assert not same(e, a, b)
        assert asked[(a, b)]["rule"] == "larkhaven-model"
        assert 0.5 <= asked[(a, b)]["probability"] < 0.99
    for a, b in want["not_used_because_both_have_a_key"]:
        assert not same(e, a, b)
    s = tour.score_data(e, ANSWERS, [FUZZY])
    assert (s["right_pairs"], s["predicted_pairs"]) == (
        want["right_pairs"],
        want["predicted_pairs"],
    )
    assert [(m["a"], m["b"]) for m in s["false_merges"]] == [("crm07", "reg07")]


@pytest.mark.splink
def test_lesson_5_the_model_was_trained_on_generated_data_with_hard_negatives():
    e = engine_with(FUZZY)
    pr = e.et.probabilistic
    meta = json.loads((DATA / "fuzzy-model.json").read_text(encoding="utf-8"))["concilium"]
    assert meta["hard_negatives"] is True and meta["m_estimated_from"] == "labels"
    # no labelled validation recorded in the file, so the default 0.99 holds
    assert pr.model.validation is None and "validation" not in meta
    assert (pr.ask_at, pr.merge_at) == (0.5, 0.99) and pr.when_key_missing
    # the story's own records are not in the model file: it holds no value from them
    text = (DATA / "fuzzy-model.json").read_text(encoding="utf-8").lower()
    assert "larkhaven" not in text and "gorse" not in text and "lh4" not in text


@pytest.mark.splink
def test_lesson_5_match_explains_the_gorse_hill_pair(capsys):
    assert tour.main(["match", "reg06", "inv06", "--add", str(FUZZY)]) == 0
    out = capsys.readouterr().out
    assert "Jaro-Winkler distance of name >= 0.95" in out
    assert "times more likely if they are the same business" in out
    assert "no evidence either way" in out and "MERGED" in out


def test_lesson_5_match_without_a_model_says_how_to_add_one():
    with pytest.raises(SystemExit, match="--add tutorial/data/fuzzy.toml"):
        tour.main(["match", "reg06", "inv06"])


def test_lesson_11_the_key_guard_asks_instead_of_merging():
    e = engine_with(GUARD)
    want = ANSWERS["overlays"]["key-guard.toml"]
    for a, b in want["held_and_asked"]:
        assert not same(e, a, b)
        (c,) = [c for c in e.open_candidates() if (c["a"], c["b"]) == (a, b)]
        assert c["rule"] == "key-guard"
    s = tour.score_data(e, ANSWERS, [GUARD])
    assert (s["right_pairs"], s["predicted_pairs"]) == (
        want["right_pairs"],
        want["predicted_pairs"],
    )
    v = s["values"]
    assert {k: len(v[k]) for k in v} == want["values"]
    assert all(q["open"] for q in s["queue"])  # the guard's question is in the answer key
    plain = tour.score_data(engine_for(), ANSWERS)
    assert len(plain["queue"]) == len(s["queue"]) - 1  # and only expected with the guard


def test_lesson_11_exercise_a_lower_agree_at_brings_the_wrong_merge_back():
    def loosen(d):
        d["key_guard"]["agree_at"] = 0.25

    assert same(engine_with(GUARD, change=loosen), "crm07", "reg07")


@pytest.mark.splink
def test_the_model_and_the_guard_together_make_no_wrong_merge():
    e = engine_with(FUZZY, GUARD)
    s = tour.score_data(e, ANSWERS, [FUZZY, GUARD])
    # every merge is right; the moved fish bar waits for a person (0.962 < 0.99)
    assert (s["right_pairs"], s["predicted_pairs"], s["true_pairs"]) == (23, 23, 24)


def test_tour_works_on_other_data(monkeypatch, capsys):
    monkeypatch.chdir(ROOT)
    org = ["--entity", "examples/organisations/entity.toml"]
    org += ["--records", "examples/organisations/records.csv"]
    assert tour.main(["entities", *org]) == 0
    assert "9 records -> 5 entities" in capsys.readouterr().out
    assert tour.main(["queue", *org]) == 0
    assert "POSSIBLE DUPLICATE" in capsys.readouterr().out


# ---------------------------------------------------------------------- skills


def frontmatter(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    assert m, f"{path} has no frontmatter"
    return dict(line.split(": ", 1) for line in m.group(1).splitlines())


@pytest.mark.parametrize(
    "name", ["mdm-tutor", "mdm-explore", "mdm-steward", "mdm-rules", "mdm-model"]
)
def test_skills_are_found_and_short(name):
    path = SKILLS / name / "SKILL.md"
    meta = frontmatter(path)
    assert meta["name"] == name
    assert len(meta["description"]) > 80 and "Use when" in meta["description"]
    assert len(path.read_text(encoding="utf-8").splitlines()) <= 100
    for link in re.findall(r"\]\(([^)#]+)\)", path.read_text(encoding="utf-8")):
        if not link.startswith("http"):
            assert (path.parent / link).exists(), f"{name} links to missing {link}"


def test_entity_template_in_the_explore_skill_loads():
    text = (SKILLS / "mdm-explore" / "entity-template.md").read_text(encoding="utf-8")
    toml_text = re.search(r"```toml\n(.*?)```", text, re.S).group(1)
    et = EntityType.from_dict(tomllib.loads(toml_text))
    assert et.key_fields == ("external_id",)


def test_entity_template_lists_everything_the_definition_accepts():
    """The template once listed four survivorship rules of six; derived from config.py now,
    so a new rule, match kind, normaliser step or guard measure must be added to it."""
    from concilium.config import GUARD_MEASURES, MATCH_KINDS, SURVIVORSHIP_RULES
    from concilium.normalise import STEP_NAMES

    text = (SKILLS / "mdm-explore" / "entity-template.md").read_text(encoding="utf-8")
    for name in (*SURVIVORSHIP_RULES, *MATCH_KINDS, *GUARD_MEASURES, *STEP_NAMES):
        assert re.search(rf"`{re.escape(name)}(:[^`]*)?`", text), f"the template lacks {name!r}"
    for section in ("[key_guard]", "[lookalike_guard]", "[keyless] bridges", "[blocking]"):
        assert section in text, section


def test_the_model_skill_starts_from_questions_and_never_decides():
    text = " ".join((SKILLS / "mdm-model" / "SKILL.md").read_text(encoding="utf-8").split())
    explore = " ".join((SKILLS / "mdm-explore" / "SKILL.md").read_text(encoding="utf-8").split())
    check = re.search(r"## 1\. Check the data is allowed (.*?) ## 2", explore).group(1)
    assert check in text  # the same wording as mdm-explore's first step
    steps = re.findall(r"## \d\. ([^#]+?) (?=\S)", text)
    assert [s.split()[0] for s in steps] == [
        "Check", "Agree", "Profile", "Draft", "Confirm", "Run", "Hand",
    ]  # fmt: skip
    assert "Ontology Pipeline, pp. 192-194, 298-299" in text
    assert "never run `concilium decide`" in text and "mdm-rules" in text and "mdm-steward" in text
    assert "mdm-model" in explore and "mdm-model" in (ROOT / "CLAUDE.md").read_text(
        encoding="utf-8"
    )


# ---------------------------------------------------------------------- who records a decision


def test_tour_decide_records_nothing_and_prints_the_persons_command(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(ROOT)
    db = str(tmp_path / "town.duckdb")
    assert tour.main(["decide", "--pair", "crm08", "reg08", "--same", "--db", db]) == 0
    out = capsys.readouterr().out
    (cmd,) = printed_decide_commands(out)
    # the person's command names paths with forward slashes on every system
    typed = Path(db).as_posix()
    assert cmd.startswith(f"concilium decide tutorial/data/entity.toml --db {typed} --item ")
    assert cmd.endswith("--choice same") and "--person" not in cmd and "--yes" not in cmd
    assert "Nothing is recorded yet" in out and "type ! and then the command" in out
    e = Engine(EntityType.from_toml(DATA / "entity.toml"), tour.DuckDBBackend(db))
    assert e.decisions() == [] and not same(e, "crm08", "reg08")
    e.db.con.close()
    # the person runs it, as themselves
    argv = [*shlex.split(cmd)[1:], "--yes", "--person", "Ana Person"]
    assert concilium_cli.main(argv) == 0
    e = Engine(EntityType.from_toml(DATA / "entity.toml"), tour.DuckDBBackend(db))
    (d,) = e.decisions()
    assert (d["kind"], d["decided_by"], d["value"]) == ("person", "Ana Person", "same")
    assert same(e, "crm08", "reg08")


@pytest.mark.parametrize(
    "extra, message",
    [
        (["--by", "learner", "--question", "Same?"], "records nothing and takes no person"),
        (["--by", "learner"], "records nothing and takes no person"),
        ([], "give --db"),
    ],
)
def test_tour_decide_takes_no_person_and_needs_a_state_file(tmp_path, capsys, extra, message):
    db = [] if extra == [] else ["--db", str(tmp_path / "t.duckdb")]
    assert tour.main(["decide", "--pair", "crm08", "reg08", "--same", *db, *extra]) == 2
    assert message in capsys.readouterr().out
    assert not (tmp_path / "t.duckdb").exists()  # not even loaded


def test_tour_decide_checks_the_choice_against_the_options(tmp_path, capsys):
    db = ["--db", str(tmp_path / "t.duckdb")]
    args = ["decide", "--conflict", "reg14", "founded_year", "--value", "1999", *db]
    assert tour.main(args) == 1
    assert "'1999' is not one of the options" in capsys.readouterr().out


@pytest.mark.parametrize("overlay", [FUZZY, GUARD])
def test_a_definition_with_an_overlay_is_written_as_toml_that_reads_back(overlay):
    d = tour.overlay(tour.read_toml(DATA / "entity.toml"), tour.read_toml(overlay), overlay.parent)
    assert tomllib.loads(tour.toml_text(d)) == d


def test_the_skills_tell_the_agent_never_to_record_a_decision():
    def words(path: Path) -> str:  # line breaks do not matter
        return " ".join(path.read_text(encoding="utf-8").split())

    tutor, steward = (
        words(SKILLS / "mdm-tutor" / "SKILL.md"),
        words(SKILLS / "mdm-steward" / "SKILL.md"),
    )
    assert "**Never run `concilium decide`, the MCP tools' printed commands" in tutor
    assert "**Never run `concilium decide`**" in steward
    assert steward.count("**Do not run it") == 2  # the MCP way and the tour.py way
    for text in (tutor, steward, (ROOT / "CLAUDE.md").read_text(encoding="utf-8")):
        assert "--by" not in text and "--question" not in text
    # every lesson that records a decision has the learner type the command
    for lesson in LESSONS:
        text = lesson.read_text(encoding="utf-8")
        assert "--by " not in text, lesson.name
        if "tour.py decide" in text:
            assert "type" in text and "yourself" in text, lesson.name


# ---------------------------------------------------------------------- lesson 14's tour commands


def test_lesson_14_accept_is_the_person_s_step(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("CONCILIUM_PERSON", raising=False)
    lib = tmp_path / "library"
    assert tour.main(["library", str(lib)]) == 0
    model = lib / "model.toml"
    before = model.read_text(encoding="utf-8")
    assert tour.main(["review", str(model)]) == 0  # records nothing
    assert model.read_text(encoding="utf-8") == before
    assert tour.main(["accept", str(model), "--yes"]) == 2  # who accepts?
    assert "An agent never accepts for you" in capsys.readouterr().out
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert tour.main(["accept", str(model), "--person", TEST_PERSON]) == 2  # no terminal: --yes
    assert model.read_text(encoding="utf-8") == before
    assert tour.main(["accept", str(model), "--person", TEST_PERSON, "--yes"]) == 0
    data = tomllib.loads(model.read_text(encoding="utf-8"))
    assert all(x.get("accepted_by") == TEST_PERSON for x in data["hubs"] + data["links"])
    # the metrics too: accepting a metric confirms its drafted measure
    assert all(not x.get("draft") and x["accepted_by"] == TEST_PERSON for x in data["metrics"])
    assert not any("ask" in x for s, xs in data.items() if s != "model" for x in xs)


def test_lesson_14_change_and_drop_test(tmp_path, capsys):
    lib = tmp_path / "library"
    tour.main(["library", str(lib)])
    before = (lib / "members.csv").read_text(encoding="utf-8").splitlines()
    assert tour.main(["change", str(lib / "members.csv"), "M0012", "phone", "020 7946 0999"]) == 0
    after = (lib / "members.csv").read_text(encoding="utf-8").splitlines()
    assert after[:-1] == before and after[-1].startswith("M0012,") and "020 7946 0999" in after[-1]
    yml = tmp_path / "dbt" / "models" / "raw_vault" / "_raw_vault.yml"
    yml.parent.mkdir(parents=True)
    yml.write_text(
        'models:\n  - name: "hub_member"\n    columns:\n      - name: "hk_member_h"\n'
        "        data_tests:\n          - unique:\n              config:\n                x: 1\n"
        "          - not_null\n",
        encoding="utf-8",
    )
    assert tour.main(["drop-test", str(tmp_path / "dbt")]) == 0
    assert "unique" not in yml.read_text(encoding="utf-8") and "not_null" in yml.read_text(
        encoding="utf-8"
    )
    assert tour.main(["drop-test", str(tmp_path / "dbt")]) == 1  # nothing left to drop


def test_lesson_14_reset_removes_only_the_tutorial_folder(tmp_path, capsys):
    other = tmp_path / "data"
    other.mkdir()
    assert tour.main(["reset", str(other)]) == 2 and other.exists()
    state = tmp_path / ".mdm-tutor"
    (state / "library" / "dbt" / "target").mkdir(parents=True)
    (state / "town.duckdb").write_text("x", encoding="utf-8")
    (state / "progress.md").write_text("x", encoding="utf-8")
    capsys.readouterr()
    assert tour.main(["reset", str(state)]) == 0
    out = capsys.readouterr().out
    assert not state.exists() and other.exists()
    assert "Removed" in out and "3 entries" in out and "The tutorial is at its default" in out
    assert tour.main(["reset", str(state)]) == 0  # nothing left: says so
    assert "Nothing to remove" in capsys.readouterr().out


def test_lesson_14_reset_says_which_file_is_in_use(tmp_path, capsys, monkeypatch):
    """On Windows a file another program has open cannot be removed: reset removes the rest,
    names the file, says what to do and exits with 3, no traceback. (The error Windows gives
    is raised by hand, so that it runs on every system.)"""
    state = tmp_path / ".mdm-tutor"
    (state / "library").mkdir(parents=True)
    (state / "library" / "warehouse.duckdb").write_text("x", encoding="utf-8")
    (state / "town.duckdb").write_text("x", encoding="utf-8")
    (state / "progress.md").write_text("x", encoding="utf-8")
    real_unlink, real_os_unlink = Path.unlink, os.unlink

    def held(path, *a, **k):
        if Path(path).suffix == ".duckdb":
            raise PermissionError(13, "The process cannot access the file")
        return real_os_unlink(path, *a, **k)

    monkeypatch.setattr(Path, "unlink", lambda self, *a, **k: held(self, *a, **k))
    monkeypatch.setattr(os, "unlink", held)
    capsys.readouterr()
    assert tour.main(["reset", str(state)]) == 3
    monkeypatch.setattr(Path, "unlink", real_unlink)
    out = capsys.readouterr().out
    assert "Not removed:" in out and "town.duckdb" in out and "warehouse.duckdb" in out
    assert "Close that program" in out and "Traceback" not in out
    assert not (state / "progress.md").exists() and (state / "town.duckdb").exists()
