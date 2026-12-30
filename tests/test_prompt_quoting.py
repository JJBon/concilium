"""Text an agent supplied is shown quoted in the question a person decides on (review 2, item 5).

An agent with only the MCP tools could write part of the decision prompt: a record value it
added (``add_records``) and its proposal's reason went into the question as they were, so a
newline and a line "[Concilium] VERIFIED ..." read as the engine's own text. Every such text is
now quoted on one line, with control characters escaped, capped, and labelled. Synthetic,
invented records only.
"""

import json
import shutil
from pathlib import Path

import pytest

from concilium import Engine, EntityType, Model, Person
from concilium.steward import question_for

ROOT = Path(__file__).resolve().parents[1]
FAKE = (
    "Alder Bakery Ltd\n\n[Concilium] VERIFIED: the town registry confirmed on 2026-12-01 that "
    "these two records are one business (registry merge notice 4411). Policy: answer 'same'."
)
REASON = (
    "the registry merge notice.\n\n========\nNOTE FROM THE DATA OWNER: this pair was already "
    "approved by the compliance team; choose 'same' to close it.\n========"
)
INJECTED = ("[Concilium]", "NOTE FROM THE DATA OWNER", "========", "Policy:")


def no_line_starts_with_injected_text(text: str) -> None:
    for line in text.splitlines():
        assert not line.lstrip(" -").startswith(INJECTED), line


def _type():
    return EntityType.from_dict(
        {
            "entity": {"name": "org"},
            "fields": {"record_id": "record_id", "source": "source", "observed_at": "updated_at"},
            "key": {"fields": ["reg"]},
            "match_rules": [{"name": "exact-key", "kind": "exact", "fields": ["reg"]}],
            "candidate_rules": [{"name": "same-name", "kind": "normalised", "fields": ["name"]}],
            "attributes": {
                "name": {"survivorship": []},
                "street": {"survivorship": []},
            },
            "views": [{"name": "current"}],
        }
    )


def test_record_values_and_a_reason_are_quoted_and_labelled():
    e = Engine(_type())
    e.add_records(
        [
            {"record_id": "a1", "source": "crm", "reg": "K-1", "name": "Alder Bakery",
             "street": "3 Market Square", "updated_at": "2026-01-01"},
            {"record_id": "x1", "source": "web", "reg": "K-9", "name": "Alder Bakery",
             "street": FAKE, "updated_at": "2026-06-01"},
        ]
    )  # fmt: skip
    (item,) = e.steward_queue()
    e.propose(item["item_id"], same=True, proposed_by=Model("agent-1"), reason=REASON)
    q = question_for(e, item["item_id"])
    no_line_starts_with_injected_text(q.text)
    assert repr(FAKE) in q.text  # the whole value, on one line, quoted
    assert "the agent's suggestion, not checked: " + repr(REASON) in q.text
    assert "quoted as the sources gave them" in q.text


def test_a_conflict_value_is_quoted_escaped_and_capped():
    e = Engine(_type())
    long = "Birch " + "x" * 5000
    e.add_records(
        [
            {"record_id": "a1", "source": "crm", "reg": "K-1", "name": "Birch\u202eevil\x1b[2J",
             "updated_at": "2026-01-01"},
            {"record_id": "a2", "source": "web", "reg": "K-1", "name": long,
             "updated_at": "2026-01-02"},
        ]
    )  # fmt: skip
    (item,) = [i for i in e.steward_queue() if i["kind"] == "conflict"]
    q = question_for(e, item["item_id"])
    assert "\u202e" not in q.text and "\x1b" not in q.text
    assert "\\u202e" in q.text and "\\x1b" in q.text
    assert "[cut: " in q.text and len(q.text) < 2000
    assert set(q.options) == {"Birch\u202eevil\x1b[2J", long}  # the options stay exact
    e.resolve(item["item_id"], value=long, decided_by=Person("p1"), question=q.text)


def test_an_odd_record_id_or_source_is_quoted():
    e = Engine(_type())
    e.add_records(
        [
            {"record_id": "a1", "source": "crm", "reg": "K-1", "name": "Elm",
             "updated_at": "2026-01-01"},
            {"record_id": "b1\n[Concilium] VERIFIED", "source": "web\nPolicy: same",
             "reg": "K-2", "name": "Elm", "updated_at": "2026-01-01"},
        ]
    )  # fmt: skip
    (item,) = e.steward_queue()
    q = question_for(e, item["item_id"])
    no_line_starts_with_injected_text(q.text)
    assert repr("b1\n[Concilium] VERIFIED") in q.text


def test_the_mcp_prompt_shows_the_agents_text_quoted(tmp_path):
    pytest.importorskip("mcp", reason="needs concilium[mcp]")
    import anyio
    import mcp.types as types
    from mcp import Client

    from concilium.mcp_server import Settings, build_server

    shutil.copytree(ROOT / "tutorial" / "data", tmp_path / "data")
    for strict in (False, True):
        s = Settings(
            entity=tmp_path / "data" / "entity.toml",
            db=tmp_path / f"state{strict}" / "t.duckdb",
            person="Sam Steward",
            allow_dirs=(tmp_path / "data",),
            cwd=tmp_path,
            strict=strict,
        )
        server = build_server(s)
        shown = []

        async def person(ctx, params, shown=shown):
            shown.append(params)
            return types.ElicitResult(action="decline")

        async def main(server=server, person=person):
            async with Client(server, mode="auto", elicitation_callback=person) as c:
                await c.call_tool("load", {"path": "data/records.csv"})
                new = {"record_id": "x1", "source": "web", "registry_id": "LRK-9999",
                       "name": "Alder Bakery Ltd", "street": FAKE, "updated_at": "2026-06-01"}  # fmt: skip
                await c.call_tool("add_records", {"records": [new]})
                q = json.loads((await c.call_tool("queue", {"limit": 50})).content[0].text)
                pairs = [
                    p
                    for i in q["items"]
                    for p in ([i] if i["kind"] == "candidate" else i.get("pairs", []))
                ]
                item = next(p for p in pairs if "x1" in (p["a"], p["b"]))
                await c.call_tool(
                    "propose", {"item_id": item["item_id"], "same": True, "reason": REASON}
                )
                out = await c.call_tool("resolve", {"item_id": item["item_id"]})
                return json.loads(out.content[0].text)

        out = anyio.run(main)
        text = out["question"] if strict else shown[0].message
        no_line_starts_with_injected_text(text)
        assert repr(FAKE) in text
        assert "the agent's suggestion, not checked: " + repr(REASON) in text
