"""concilium model suggest on the library example: the draft, its evidence, MQ01-MQ05 and MQ12."""

import csv
import filecmp
import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from rdflib import Literal

from concilium import cli
from concilium.model import check_model, load_model, model_graph, parse_model
from concilium.model_suggest import suggest_model
from concilium.ontology import query_text

LIBRARY = Path(__file__).resolve().parents[1] / "examples" / "library"
FILES = [LIBRARY / "members.csv", LIBRARY / "events.csv", LIBRARY / "loans.csv"]
ANSWERS = json.loads((LIBRARY / "answers.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def suggestion():
    return suggest_model(FILES, questions=LIBRARY / "questions.md", relative_to=LIBRARY)


@pytest.fixture(scope="module")
def graph(suggestion):
    return model_graph(parse_model(tomllib.loads(suggestion["toml"]), base_dir=LIBRARY))


def rows(graph, mq, **bindings):
    out = []
    for r in graph.query(query_text(mq), initBindings=bindings):
        out.append(tuple(None if v is None else str(v) for v in r))
    return out


def element(s, section, name):
    return next(e for e in s["model"][section] if e["name"] == name)


def contains_all(text, facts):
    missing = [f for f in facts if f not in text]
    assert not missing, f"evidence lacks {missing}: {text}"


# ------------------------------------------------------------------ the committed files


def test_the_data_is_the_generators_output(tmp_path):
    subprocess.run(
        [sys.executable, str(LIBRARY / "generate.py"), str(tmp_path)], check=True, timeout=60
    )
    for name in ("members.csv", "events.csv", "loans.csv"):
        assert filecmp.cmp(tmp_path / name, LIBRARY / name, shallow=False), name


def test_the_committed_draft_is_the_suggestion(suggestion):
    assert (LIBRARY / "model.toml").read_text(encoding="utf-8") == suggestion["toml"]


def test_row_counts():
    for name, n in (("members.csv", 60), ("events.csv", 40), ("loans.csv", 300)):
        with open(LIBRARY / name, newline="", encoding="utf-8") as f:
            assert sum(1 for _ in csv.DictReader(f)) == n


# ------------------------------------------------------------------ MQ01-MQ05


def test_mq01_hubs_and_keys(graph, suggestion):
    got = [(h, k, sorted(s.split(", "))) for h, k, s in rows(graph, "MQ01")]
    assert got == [(a["hub"], a["key"], a["sources"]) for a in ANSWERS["MQ01"]]
    for a in ANSWERS["MQ01"]:
        h = element(suggestion, "hubs", a["hub"])
        contains_all(h["why"], a["evidence"])
        assert h.get("when_key_missing", []) == a.get("when_key_missing", [])
        assert h.get("personal", []) == a.get("personal", [])


def test_mq02_links_and_their_columns(graph, suggestion):
    got: dict[tuple, list] = {}
    for link, kind, hub, file, column, refers in rows(graph, "MQ02"):
        got.setdefault((link, kind, hub, file, column), [])
        if refers:
            got[(link, kind, hub, file, column)].append(refers)
    want = {
        (a["link"], a["kind"], a["hub"], a["file"], a["column"]): sorted(a["refers_to"])
        for a in ANSWERS["MQ02"]
    }
    assert {k: sorted(v) for k, v in got.items()} == want
    for name, facts in ANSWERS["MQ02_evidence"].items():
        contains_all(element(suggestion, "links", name)["why"], facts)
    for name, facts in ANSWERS["MQ02_ask"].items():
        contains_all(element(suggestion, "links", name)["ask"], facts)


@pytest.mark.parametrize("attribute", sorted(ANSWERS["MQ03"]))
def test_mq03_which_satellite_holds_an_attribute(graph, attribute):
    got = rows(graph, "MQ03", attribute=Literal(attribute))
    want = [
        (a["satellite"], a["parent"], a["source"], a["datatype"])
        for a in ANSWERS["MQ03"][attribute]
    ]
    assert got == want


def test_mq03_evidence(suggestion):
    for name, facts in ANSWERS["MQ03_evidence"].items():
        contains_all(element(suggestion, "satellites", name)["why"], facts)


def test_mq04_metrics(graph, suggestion):
    got = [(m, agg, meas, of, q, d) for m, agg, meas, of, q, _, d, *_ in rows(graph, "MQ04")]
    want = [
        (a["metric"], a["aggregation"], a["measure"], a["of"], a["question"], "true")
        for a in ANSWERS["MQ04"]
    ]
    assert got == want
    for a in ANSWERS["MQ04"]:
        m = element(suggestion, "metrics", a["metric"])
        assert m.get("time") == a["time"] and m.get("grain") == a.get("grain")
        assert m.get("by", []) == a.get("by", [])
    q1 = [u for u in suggestion["unanswered"] if u.startswith("Q1")]
    assert q1 and "no count, sum, average or rate" in q1[0] and "member" in q1[0]


def test_mq05_every_element_has_evidence_and_nobody_accepted_yet(graph):
    got = rows(graph, "MQ05")
    kinds: dict[str, set] = {}
    answers: dict[str, list] = {}
    for kind, name, evidence, question, accepted in got:
        assert evidence and accepted is None
        kinds.setdefault(kind, set()).add(name)
        if question:
            answers.setdefault(name, []).append(question)
    want = ANSWERS["MQ05"]["elements"]
    for kind, names in want.items():
        if isinstance(names, int):
            assert len(kinds[kind]) == names
        else:
            assert sorted(kinds[kind]) == names, kind
    assert set(kinds) == set(want)
    assert answers == ANSWERS["MQ05"]["answers"]
    evidence = {name: ev for _, name, ev, _, _ in got}
    for name, facts in ANSWERS["MQ05"]["evidence"].items():
        contains_all(evidence[name], facts)


def test_mq12_what_one_row_of_each_link_and_satellite_is(graph, suggestion):
    """MQ12 from the model alone: each link's and satellite's one_row_per, drafted from the
    smallest column set unique on the current rows, its hub references first (#40)."""
    want = [(a["element"], a["kind"], a["part"], a["part_kind"], a["column"])
            for a in ANSWERS["MQ12"]]  # fmt: skip
    assert rows(graph, "MQ12") == want
    assert element(suggestion, "links", "loan")["one_row_per"] == ["member", "item", "loaned_on"]
    for name, facts in ANSWERS["MQ12_evidence"].items():
        section = "links" if name == "loan" else "satellites"
        contains_all(element(suggestion, section, name)["why"], facts)
    assert rows(graph, "MQ12", element=Literal("member_events")) == want[3:4]


def test_mq05_names_who_accepted(suggestion):
    data = tomllib.loads(suggestion["toml"])
    data["hubs"][0]["accepted_by"] = "a steward"
    g = model_graph(parse_model(data, base_dir=LIBRARY))
    accepted = {name: who for _, name, _, _, who in rows(g, "MQ05") if who}
    assert accepted == {data["hubs"][0]["name"]: "a steward"}


# ------------------------------------------------------------------ the draft


def test_the_draft_is_well_formed_with_open_questions(suggestion):
    m = load_model(LIBRARY / "model.toml")
    r = check_model(m)
    assert r.conforms, r.violations
    assert len(r.open) == 4  # the attendee-id loans, and three draft metrics
    assert len(r.not_accepted) == len(m.elements()) == 25
    assert [a["element"] for a in suggestion["asks"]] == ["link loan"]


def test_no_metrics_without_questions():
    s = suggest_model(FILES, relative_to=LIBRARY)
    assert s["model"]["metrics"] == []
    assert "questions" not in s["model"]["model"]
    assert not any("answers" in h for h in s["model"]["hubs"])


def test_no_record_values_in_the_draft(suggestion):
    values = set()
    for f in FILES:
        with open(f, newline="", encoding="utf-8") as fh:
            values |= {v for r in csv.DictReader(fh) for v in r.values() if v and len(v) > 3}
    names = {c for f in suggestion["profile"]["files"] for c in f["columns"]}
    leaked = [v for v in values if v in suggestion["toml"] and v not in names]
    assert not leaked, leaked[:5]


def test_deterministic(suggestion):
    again = suggest_model(FILES, questions=LIBRARY / "questions.md", relative_to=LIBRARY)
    assert again["toml"] == suggestion["toml"]


# ------------------------------------------------------------------ weak evidence


def _write(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)


def test_a_weak_reference_is_asked_not_chosen(tmp_path):
    """Only 60% of orders name a customer in customers.csv: the link is kept with an ask."""
    _write(
        tmp_path / "customers.csv",
        ["customer_no", "name", "email"],
        [[f"C{i:04d}", f"Person {chr(65 + i % 26)}{i}", f"p{i}@example.org"] for i in range(30)],
    )
    _write(
        tmp_path / "shop.csv",
        ["shopper_id", "name", "email"],
        [[f"S{i:03d}", f"Person {chr(65 + i % 26)}{i}", f"p{i}@example.org"] for i in range(20)],
    )
    orders = []
    for k in range(100):
        cust = f"C{k % 30:04d}" if k % 5 < 3 else f"X{k % 7:04d}"  # 60% found
        orders.append(
            [
                f"O{k:05d}",
                cust,
                f"P-{100 + k % 9}",
                f"2026-0{1 + k % 9}-1{k % 9}",
                str(1 + k % 4),
                f"{(k % 13) * 1.5:.2f}",
            ]
        )
    _write(
        tmp_path / "orders.csv",
        ["order_id", "customer_ref", "product_code", "ordered_on", "qty", "amount"],
        orders,
    )
    s = suggest_model(
        [tmp_path / "customers.csv", tmp_path / "shop.csv", tmp_path / "orders.csv"],
        relative_to=tmp_path,
    )
    link = s["model"]["links"][0]
    assert link["hubs"] == ["customer", "product"]
    assert "Only 60% of orders.customer_ref" in link["ask"]
    assert [h["business_key"] for h in s["model"]["hubs"]] == [["email"], ["product_code"]]


def test_a_rate_question_is_not_drafted(tmp_path):
    q = tmp_path / "q.md"
    q.write_text(
        "Q1: What share of loans are late?\nQ2: How many loans each week?\n", encoding="utf-8"
    )
    s = suggest_model(FILES, questions=q, relative_to=tmp_path)
    assert [m["name"] for m in s["model"]["metrics"]] == ["loans_per_week"]
    assert any(u.startswith("Q1 asks for a rate") for u in s["unanswered"])


# ------------------------------------------------------------------ the CLI


def test_cli_suggest_and_check(tmp_path, capsys):
    out = tmp_path / "model.toml"
    args = ["model", "suggest", *map(str, FILES), "--questions", str(LIBRARY / "questions.md")]
    assert cli.main([*args, "--out", str(out)]) == 0
    err = capsys.readouterr().err
    assert "hub member: key email" in err and "Questions for the person" in err
    m = load_model(out)
    assert m.sources[0].file.endswith("examples/library/members.csv")
    assert cli.main([*args, "--out", str(out)]) == 2  # not overwritten without --force
    assert "exists" in capsys.readouterr().err
    assert cli.main(["model", "check", str(out), "--rdf", str(tmp_path / "m.ttl")]) == 0
    assert "well formed" in capsys.readouterr().out
    assert (tmp_path / "m.ttl").stat().st_size > 1000
    assert cli.main([*args[:-2]]) == 0
    assert capsys.readouterr().out.startswith("# Draft model")
