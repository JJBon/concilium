"""The MCP server (concilium[mcp]): the agent reads and suggests, only the person decides.

Every test talks to the server through the SDK's own in-memory client, in both protocol eras:
``auto`` (2026-07-28: elicitation rides an input-required result and the client retries) and
``legacy`` (2025-11-25 and before: elicitation is a request from the server mid-call).
"""

import json
import os
import shutil
from pathlib import Path

import pytest

pytest.importorskip("mcp", reason="needs concilium[mcp]")

import anyio  # noqa: E402
import mcp.types as types  # noqa: E402
from conftest import symlink  # noqa: E402
from mcp import Client  # noqa: E402

from concilium.mcp_server import Settings, build_server  # noqa: E402

pytestmark = pytest.mark.mcp

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "tutorial" / "data"
MODES = ["auto", "legacy"]
WRITE_TOOLS = {"load", "add_records", "propose", "resolve", "revise"}
READ_TOOLS = {"stats", "queue", "explain_item", "entity", "why_value", "decisions"}
# read files an agent names: like load, not with --read-only
FILE_TOOLS = {"profile", "model_suggest"}


class Person:
    """A person at the client: answers each prompt as told, and remembers what was shown."""

    def __init__(self, action="accept", choice=None):
        self.action, self.choice, self.shown = action, choice, []

    async def __call__(self, context, params):
        self.shown.append(params)
        if self.action != "accept":
            return types.ElicitResult(action=self.action)
        options = params.requested_schema["properties"]["choice"]["enum"]
        choice = self.choice(options) if callable(self.choice) else self.choice or options[0]
        return types.ElicitResult(action="accept", content={"choice": choice})


def settings(tmp_path, **kw) -> Settings:
    data = tmp_path / "data"
    if not data.exists():
        shutil.copytree(DATA, data)
    base = {
        "entity": data / "entity.toml",
        "db": tmp_path / "state" / "town.duckdb",
        "person": "Sam Steward",
        "allow_dirs": (data,),
        "cwd": tmp_path,
    }
    return Settings(**{**base, **kw})


def run(fn):
    return anyio.run(fn)


def call(server, steps, *, mode="auto", person=None, **client):
    """Run ``steps(c)`` against the server with a client; returns what steps returns."""

    async def main():
        kw = {"elicitation_callback": person} if person is not None else {}
        async with Client(server, mode=mode, **kw, **client) as c:
            return await steps(c)

    return run(main)


def data(result) -> dict:
    assert not result.is_error, result.content[0].text
    return json.loads(result.content[0].text)


def text(result) -> str:
    return result.content[0].text


async def loaded(c):
    data(await c.call_tool("load", {"path": "data/records.csv"}))


class Live:
    """The server's database, opened for each call as the server does (so that it never holds
    the file between calls)."""

    def __init__(self, state):
        self.state = state

    def __getattr__(self, name):
        def call(*args, **kwargs):
            with self.state.open() as e:
                return getattr(e, name)(*args, **kwargs)

        return call


def engine(server):
    return Live(server._concilium)


def first(server, kind):
    return next(i for i in engine(server).steward_queue() if i["kind"] == kind)


# ------------------------------------------------------------------------ the tools


def test_the_tools_and_their_arguments(tmp_path):
    server = build_server(settings(tmp_path))

    async def steps(c):
        return {t.name: t for t in (await c.list_tools()).tools}

    tools = call(server, steps)
    assert set(tools) == READ_TOOLS | WRITE_TOOLS | FILE_TOOLS
    for t in tools.values():
        assert t.description and len(t.description) > 60, t.name
        props = set(t.input_schema.get("properties", {}))
        assert not props & {"decided_by", "person", "proposed_by", "by"}, t.name
    # the person's answer is not an argument: resolve takes the item, revise the decision
    assert set(tools["resolve"].input_schema["properties"]) == {"item_id", "proposal_id"}
    assert set(tools["revise"].input_schema["properties"]) == {"decision_id"}
    assert set(tools["profile"].input_schema["properties"]) == {"path", "sample", "examples"}
    assert tools["profile"].annotations.read_only_hint is True
    assert set(tools["model_suggest"].input_schema["properties"]) == {
        "paths",
        "questions",
        "sample",
    }
    assert tools["model_suggest"].annotations.read_only_hint is True
    assert tools["queue"].annotations.read_only_hint is True


@pytest.mark.parametrize("mode", MODES)
def test_every_reading_tool_runs(tmp_path, mode):
    server = build_server(settings(tmp_path))

    async def steps(c):
        await loaded(c)
        out = {"stats": data(await c.call_tool("stats", {}))}
        out["queue"] = data(await c.call_tool("queue", {"limit": 10}))
        items = out["queue"]["items"]
        conflict = next(i for i in items if i["kind"] == "conflict")
        cand = next(i for i in items if i["kind"] == "candidate")
        out["conflict"] = data(await c.call_tool("explain_item", {"item_id": conflict["item_id"]}))
        out["candidate"] = data(await c.call_tool("explain_item", {"item_id": cand["item_id"]}))
        out["entity"] = data(await c.call_tool("entity", {"entity_or_record_id": "reg01"}))
        out["why"] = data(
            await c.call_tool("why_value", {"entity_or_record_id": "reg01", "attribute": "name"})
        )
        out["decisions"] = data(await c.call_tool("decisions", {}))
        return out

    out = call(server, steps, mode=mode)
    assert out["stats"]["records"] == 40 and out["stats"]["entity_type"] == "business"
    assert out["stats"]["person"] == "Sam Steward" and out["stats"]["queue_items"] == 5
    assert out["queue"]["total"] == 5
    c = out["conflict"]
    assert c["open"] and c["kind"] == "conflict" and len(c["claims"]) >= 2
    assert "only a person decides" in c["text"].lower() and c["survivorship"]
    k = out["candidate"]
    assert k["kind"] == "candidate" and len(k["records"]) == 2 and "rule" in k
    e = out["entity"]
    assert "reg01" in e["records"] and set(e["views"]) == {"current", "confirmed_only"}
    assert all(v["lineage"] for v in e["views"]["current"])
    w = out["why"]
    assert w["lineage"] and "comes from" in w["text"] and w["survivorship"]
    assert out["decisions"]["total"] == 0


def test_add_records_and_load_report_what_happened(tmp_path):
    server = build_server(settings(tmp_path))

    async def steps(c):
        await loaded(c)
        new = {
            "record_id": "web01",
            "source": "invoicing",
            "registry_id": "LH-0001",
            "name": "Harbour Fish Bar",
            "updated_at": "2026-06-01",
        }
        return data(await c.call_tool("add_records", {"records": [new]}))

    out = call(server, steps)
    assert out["records"] == 41 and out["entity_of"]["web01"].startswith("ent-")


# ------------------------------------------------------------- deciding: elicitation


@pytest.mark.parametrize("mode", MODES)
def test_an_accepted_prompt_records_the_configured_persons_decision(tmp_path, mode):
    server = build_server(settings(tmp_path))
    person = Person(choice=lambda options: options[-1])

    async def steps(c):
        await loaded(c)
        item = first(server, "conflict")
        return item, data(await c.call_tool("resolve", {"item_id": item["item_id"]}))

    item, out = call(server, steps, mode=mode, person=person)
    (shown,) = person.shown
    assert out["recorded"] and out["decided_by"] == "Sam Steward"
    assert out["question"] == shown.message  # recorded exactly as shown
    claimed = [str(c["value"]) for c in item["claims"]]
    assert shown.requested_schema["properties"]["choice"]["enum"] == list(dict.fromkeys(claimed))
    for v in claimed:
        assert repr(v) in shown.message  # the options are in the question too
    (d,) = engine(server).decisions()
    assert (d["kind"], d["decided_by"], d["item_id"]) == ("person", "Sam Steward", item["item_id"])
    assert d["question"] == shown.message and d["value"] == out["choice"]
    assert item["item_id"] not in {i["item_id"] for i in engine(server).steward_queue()}


@pytest.mark.parametrize("mode", MODES)
def test_a_possible_duplicate_is_answered_same_or_different(tmp_path, mode):
    server = build_server(settings(tmp_path))
    person = Person(choice="different")

    async def steps(c):
        await loaded(c)
        item = first(server, "candidate")
        return item, data(await c.call_tool("resolve", {"item_id": item["item_id"]}))

    item, out = call(server, steps, mode=mode, person=person)
    assert person.shown[0].requested_schema["properties"]["choice"]["enum"] == ["same", "different"]
    assert out["choice"] == "different"
    (d,) = engine(server).decisions()
    assert (d["value"], d["rec_a"], d["rec_b"]) == ("different", item["a"], item["b"])
    assert engine(server).entity_of(item["a"]) != engine(server).entity_of(item["b"])


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("action", ["decline", "cancel"])
def test_a_declined_or_cancelled_prompt_records_nothing(tmp_path, mode, action):
    server = build_server(settings(tmp_path))
    person = Person(action=action)

    async def steps(c):
        await loaded(c)
        before = engine(server).snapshot()
        item = first(server, "conflict")
        out = data(await c.call_tool("resolve", {"item_id": item["item_id"]}))
        return before, item, out

    before, item, out = call(server, steps, mode=mode, person=person)
    assert out == {
        "recorded": False,
        "answer": action,
        "message": f"The person {action}d: nothing was recorded; it stays open.",
    }
    assert len(person.shown) == 1
    assert engine(server).decisions() == [] and engine(server).snapshot() == before
    assert item["item_id"] in {i["item_id"] for i in engine(server).steward_queue()}


@pytest.mark.parametrize("mode", MODES)
def test_without_elicitation_resolve_refuses_and_gives_the_cli_command(tmp_path, mode):
    server = build_server(settings(tmp_path))

    async def steps(c):
        await loaded(c)
        item = first(server, "conflict")
        return item, await c.call_tool("resolve", {"item_id": item["item_id"]})

    item, out = call(server, steps, mode=mode)  # no elicitation callback: not supported
    assert out.is_error
    msg = text(out)
    assert "does not support MCP elicitation" in msg and "Nothing was recorded" in msg
    db = settings(tmp_path).db
    toml = (tmp_path / "data" / "entity.toml").as_posix()
    assert f"concilium decide {toml} --db {Path(db).as_posix()} --item {item['item_id']}" in msg
    assert "--choice <choice> --person 'Sam Steward'" in msg
    assert engine(server).decisions() == []


def test_an_answer_outside_the_options_records_nothing(tmp_path):
    server = build_server(settings(tmp_path))
    person = Person(choice="2042")  # not claimed by any source

    async def steps(c):
        await loaded(c)
        return await c.call_tool("resolve", {"item_id": first(server, "conflict")["item_id"]})

    out = call(server, steps, mode="legacy", person=person)
    assert out.is_error and "Traceback" not in text(out)
    assert engine(server).decisions() == []


@pytest.mark.parametrize("mode", MODES)
def test_revise_asks_the_person_and_supersedes_the_decision(tmp_path, mode):
    server = build_server(settings(tmp_path))
    person = Person(choice=lambda options: options[0])

    async def steps(c):
        await loaded(c)
        item = first(server, "conflict")
        first_answer = data(await c.call_tool("resolve", {"item_id": item["item_id"]}))
        (did,) = first_answer["decision_ids"]
        return first_answer, data(await c.call_tool("revise", {"decision_id": did}))

    before, out = call(server, steps, mode=mode, person=person)
    assert out["recorded"] and out["decided_by"] == "Sam Steward"
    assert out["choice"] != before["choice"]
    shown = person.shown[1]
    assert (
        "Revise it" in shown.message
        and before["choice"] not in (shown.requested_schema["properties"]["choice"]["enum"])
    )
    old, new = engine(server).decisions()
    assert new["supersedes"] == old["decision_id"] and new["question"] == shown.message


@pytest.mark.parametrize("mode", MODES)
def test_a_proposal_changes_nothing_and_is_shown_as_a_suggestion(tmp_path, mode):
    server = build_server(settings(tmp_path))
    person = Person(choice=lambda options: options[0])

    async def steps(c):
        await loaded(c)
        before = engine(server).snapshot()
        item = first(server, "conflict")
        value = str(item["claims"][0]["value"])
        p = data(
            await c.call_tool(
                "propose",
                {"item_id": item["item_id"], "value": value, "reason": "The registry is legal."},
            )
        )
        after = engine(server).snapshot()
        out = data(
            await c.call_tool(
                "resolve", {"item_id": item["item_id"], "proposal_id": p["proposal_id"]}
            )
        )
        return before, after, p, out, value

    before, after, p, out, value = call(server, steps, mode=mode, person=person)
    assert before == after  # a proposal changes nothing
    assert p["changed"].startswith("nothing") and p["recorded_as"] == "model mcp-agent"
    shown = person.shown[0].message
    assert "A suggestion (not a decision)" in shown and "The registry is legal." in shown
    proposal, decision = engine(server).decisions()
    assert (proposal["kind"], proposal["decided_by"]) == ("model", "mcp-agent")
    assert decision["kind"] == "person" and decision["decided_by"] == "Sam Steward"
    assert decision["accepts"] == (p["proposal_id"] if out["choice"] == value else None)


# ------------------------------------------------------------------------ strict mode


def handed_over(out) -> dict:
    """A strict-mode result: nothing recorded, the question, the options and the command."""
    d = data(out)
    assert d["recorded"] is False and d["strict"] is True
    assert d["command"] in d["message"] and "Do not run it yourself" in d["message"]
    return d


def test_strict_mode_offers_the_same_tools_and_arguments(tmp_path):
    async def steps(c):
        return {
            t.name: set(t.input_schema.get("properties", {})) for t in (await c.list_tools()).tools
        }

    plain = call(build_server(settings(tmp_path)), steps)
    strict = call(build_server(settings(tmp_path, strict=True)), steps)
    assert strict == plain and Settings(entity=Path("e"), db=Path("d")).strict is False


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("kind", ["conflict", "candidate"])
def test_strict_resolve_records_nothing_even_with_elicitation(tmp_path, mode, kind):
    from concilium.steward import question_for

    server = build_server(settings(tmp_path, strict=True))
    person = Person()  # the client can ask, and would accept

    async def steps(c):
        await loaded(c)
        before = engine(server).snapshot()
        item = first(server, kind)
        out = handed_over(await c.call_tool("resolve", {"item_id": item["item_id"]}))
        stats = data(await c.call_tool("stats", {}))
        return before, item, out, stats

    before, item, out, stats = call(server, steps, mode=mode, person=person)
    assert person.shown == []  # never asked through the client
    assert engine(server).decisions() == [] and engine(server).snapshot() == before
    with server._concilium.open() as e:
        q = question_for(e, item["item_id"])
    assert out["question"] == q.text and out["options"] == list(q.options)
    db = settings(tmp_path).db
    assert out["command"] == (
        f"concilium decide {(tmp_path / 'data' / 'entity.toml').as_posix()} --db "
        f"{Path(db).as_posix()} --item {item['item_id']} "
        "--choice <choice> --person 'Sam Steward'"
    )
    assert stats["strict"] is True


@pytest.mark.parametrize("mode", MODES)
def test_strict_revise_records_nothing_and_the_persons_command_does(tmp_path, mode):
    import shlex

    from concilium.cli import main

    server = build_server(settings(tmp_path, strict=True, person=None))
    person = Person()

    async def steps(c):
        await loaded(c)
        item = first(server, "candidate")
        p = data(
            await c.call_tool(
                "propose", {"item_id": item["item_id"], "same": True, "reason": "same phone"}
            )
        )
        a = handed_over(
            await c.call_tool(
                "resolve", {"item_id": item["item_id"], "proposal_id": p["proposal_id"]}
            )
        )
        # the person types it, as themselves (the test stands in for them)
        argv = shlex.split(a["command"].replace("<choice>", "same"))[1:]
        assert main([*argv, "--yes", "--person", "Pat Person"]) == 0
        (d,) = [x for x in engine(server).decisions() if x["kind"] == "person"]
        r = handed_over(await c.call_tool("revise", {"decision_id": d["decision_id"]}))
        return p, a, d, r

    p, a, d, r = call(server, steps, mode=mode, person=person)
    assert person.shown == []
    assert "--person" not in a["command"]  # no person configured: the command takes theirs
    assert f"--accepts {p['proposal_id']}" in a["command"]
    assert (d["decided_by"], d["value"], d["accepts"]) == ("Pat Person", "same", p["proposal_id"])
    assert f"--decision {d['decision_id']} --choice <choice>" in r["command"]
    assert r["options"] == ["different"] and "Revise it" in r["question"]
    assert len(engine(server).decisions()) == 2  # the proposal and the person's decision


def test_strict_mode_refuses_an_unknown_item_clearly(tmp_path):
    server = build_server(settings(tmp_path, strict=True))

    async def steps(c):
        await loaded(c)
        return await c.call_tool("resolve", {"item_id": "no-such-item"})

    out = call(server, steps, person=Person())
    assert out.is_error and "no open conflict or possible duplicate" in text(out)


# ----------------------------------------------------------- the person is not an argument


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    "tool, extra",
    [
        ("resolve", {"decided_by": "Mallory"}),
        ("resolve", {"person": "Mallory"}),
        ("revise", {"decided_by": "Mallory"}),
        ("propose", {"proposed_by": "Sam Steward", "value": "x", "reason": "r"}),
        ("resolve", {"colour": "red"}),
    ],
)
def test_a_call_naming_a_person_or_an_unknown_argument_is_refused(tmp_path, mode, tool, extra):
    server = build_server(settings(tmp_path))
    person = Person()

    async def steps(c):
        await loaded(c)
        item = first(server, "conflict")
        args = {"decision_id": "dec-x"} if tool == "revise" else {"item_id": item["item_id"]}
        return await c.call_tool(tool, {**args, **extra})

    out = call(server, steps, mode=mode, person=person)
    assert out.is_error and "Refused" in text(out)
    if set(extra) & {"decided_by", "person", "proposed_by"}:
        assert "an agent cannot name them" in text(out)
    assert person.shown == []  # not even asked
    assert engine(server).decisions() == []


def test_without_a_configured_person_resolve_refuses(tmp_path):
    server = build_server(settings(tmp_path, person=None))
    person = Person()

    async def steps(c):
        await loaded(c)
        return await c.call_tool("resolve", {"item_id": first(server, "conflict")["item_id"]})

    out = call(server, steps, person=person)
    assert out.is_error and "no person configured" in text(out) and person.shown == []


# ------------------------------------------------------- the SDK contracts (maintenance)


def test_the_sdk_contracts_the_server_relies_on(tmp_path):
    """The server relies on the mcp SDK beyond its stable decorators in three small functions
    (src/concilium/mcp_server.py, "the mcp SDK (maintenance)"). If this test fails after an
    SDK upgrade, the argument guard may no longer work: fix those functions, not this test."""
    import inspect
    from collections.abc import Mapping

    from mcp.server.mcpserver import MCPServer

    from concilium import mcp_server as ms

    # no private SDK attribute anywhere in the server
    source = Path(ms.__file__).read_text(encoding="utf-8")
    assert "_tool_manager" not in source and "_lowlevel_server" not in source
    # 1. public: MCPServer.list_tools() gives each tool's input schema
    assert inspect.iscoroutinefunction(MCPServer.list_tools)
    server = build_server(settings(tmp_path))
    declared = run(lambda: ms._declared_arguments(server))
    assert declared["resolve"] == {"item_id", "proposal_id"}
    assert declared["revise"] == {"decision_id"} and declared["stats"] == set()
    assert declared["profile"] == {"path", "sample", "examples"}
    # 2. provisional: MCPServer.middleware is the chain, a list, and the guard is in it
    assert isinstance(server.middleware, list)
    assert any(
        getattr(m, "__qualname__", "").startswith("_refuse_undeclared") for m in server.middleware
    )
    # 3. provisional: a middleware sees ctx.method and the raw params of a tools/call
    seen = []

    async def probe(ctx, call_next):
        seen.append((ctx.method, ctx.params, ms._tool_call_of(ctx)))
        return await call_next(ctx)

    ms._install_middleware(server, probe)

    async def steps(c):
        return await c.call_tool("queue", {"limit": 3})

    for mode in MODES:
        seen.clear()
        assert not call(server, steps, mode=mode).is_error
        calls = [x for x in seen if x[0] == "tools/call"]
        assert calls, f"{mode}: the middleware saw no tools/call"
        for _, params, parsed in calls:
            assert isinstance(params, Mapping) and params["name"] == "queue"
            assert parsed == ("queue", {"limit": 3})


@pytest.mark.parametrize(
    "params",
    [None, ["queue"], {"name": 3, "arguments": {}}, {"name": "queue", "arguments": ["x"]}],
)
def test_the_argument_guard_fails_closed(tmp_path, params):
    """A tools/call whose arguments the guard cannot read is refused, not passed on."""
    from types import SimpleNamespace

    from concilium.mcp_server import _refuse_undeclared_arguments

    server = build_server(settings(tmp_path))
    guard = _refuse_undeclared_arguments(server)
    passed = []

    async def call_next(ctx):
        passed.append(ctx)

    out = run(lambda: guard(SimpleNamespace(method="tools/call", params=params), call_next))
    assert out.is_error and "cannot check the call's arguments" in out.content[0].text
    assert passed == []
    run(lambda: guard(SimpleNamespace(method="tools/list", params=None), call_next))
    assert len(passed) == 1  # other messages pass


# ------------------------------------------------------------------- read-only, paths


def test_read_only_mode_offers_no_writing_tool_and_writes_nothing(tmp_path):
    s = settings(tmp_path)
    writer = build_server(s)
    call(writer, loaded)
    size = s.db.stat().st_size
    server = build_server(settings(tmp_path, read_only=True))

    async def steps(c):
        names = {t.name for t in (await c.list_tools()).tools}
        q = data(await c.call_tool("queue", {}))
        refused = await c.call_tool("resolve", {"item_id": q["items"][0]["item_id"]})
        return names, q, refused

    names, q, refused = call(server, steps, person=Person())
    assert names == READ_TOOLS and q["total"] == 5
    assert refused.is_error
    assert engine(server).decisions() == [] and s.db.stat().st_size == size


def test_read_only_needs_an_existing_store(tmp_path):
    with pytest.raises(ValueError, match="existing file"):
        build_server(settings(tmp_path, read_only=True))


@pytest.mark.parametrize(
    "path, message",
    [
        ("{outside}/records.csv", "not in a directory this server may read"),
        ("data/../outside/records.csv", "not in a directory this server may read"),
        ("data/link.csv", "not in a directory this server may read"),  # a symlink to outside
        ("data/entity.toml", "only .csv"),
        ("data/missing.csv", "no file"),
        ("business__decisions", "not in a directory"),  # a table name is not a file
    ],
)
def test_load_reads_only_files_in_the_allowed_directories(tmp_path, path, message):
    s = settings(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.copy(DATA / "records.csv", outside / "records.csv")
    if "link" in path:  # the one case that needs a symbolic link
        symlink(outside / "records.csv", tmp_path / "data" / "link.csv")
    server = build_server(s)

    async def steps(c):
        return await c.call_tool("load", {"path": path.format(outside=outside)})

    out = call(server, steps)
    assert out.is_error and message in text(out)
    assert engine(server).stats()["records"] == 0


@pytest.mark.parametrize(
    "path, message",
    [
        ("{outside}/records.csv", "not in a directory this server may read"),
        ("data/../outside/records.csv", "not in a directory this server may read"),
        ("data/link.csv", "not in a directory this server may read"),
        ("data/entity.toml", "only .csv"),
        ("data/missing.csv", "no file"),
    ],
)
def test_profile_reads_only_files_in_the_allowed_directories(tmp_path, path, message):
    s = settings(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.copy(DATA / "records.csv", outside / "records.csv")
    if "link" in path:  # the one case that needs a symbolic link
        symlink(outside / "records.csv", tmp_path / "data" / "link.csv")
    server = build_server(s)

    async def steps(c):
        return await c.call_tool("profile", {"path": path.format(outside=outside)})

    out = call(server, steps)
    assert out.is_error and message in text(out)


def test_profile_suggests_with_reasons_and_shows_no_values_by_default(tmp_path):
    server = build_server(settings(tmp_path))

    async def steps(c):
        plain = data(await c.call_tool("profile", {"path": "data/records.csv"}))
        shown = data(await c.call_tool("profile", {"path": "data/records.csv", "examples": 2}))
        too_many = await c.call_tool("profile", {"path": "data/records.csv", "examples": 6})
        sampled = data(await c.call_tool("profile", {"path": "data/records.csv", "sample": 10}))
        return plain, shown, too_many, sampled

    plain, shown, too_many, sampled = call(server, steps)
    assert plain["file"] == "data/records.csv" and plain["rows"] == 40
    keys = plain["suggestions"]["business_keys"]
    assert keys[0]["column"] == "registry_id" and keys[0]["reason"]
    assert "Alder Bakery" not in json.dumps(plain) and not plain["values_shown"]
    assert "examples" in shown["columns"][0] and shown["values_shown"]
    assert too_many.is_error
    assert sampled["profiled_rows"] == 10 and sampled["sample"]
    assert engine(server).stats()["records"] == 0  # profiling loads nothing


@pytest.mark.parametrize("extra", [{"person": "Mallory"}, {"colour": "red"}])
def test_profile_refuses_an_argument_it_does_not_declare(tmp_path, extra):
    server = build_server(settings(tmp_path))

    async def steps(c):
        return await c.call_tool("profile", {"path": "data/records.csv", **extra})

    out = call(server, steps)
    assert out.is_error and "Refused" in text(out)


def test_without_allowed_directories_profile_is_off(tmp_path):
    server = build_server(settings(tmp_path, allow_dirs=()))

    async def steps(c):
        return await c.call_tool("profile", {"path": "data/records.csv"})

    out = call(server, steps)
    assert out.is_error and "reads no file an agent names" in text(out)


def test_without_allowed_directories_load_is_off(tmp_path):
    server = build_server(settings(tmp_path, allow_dirs=()))

    async def steps(c):
        return await c.call_tool("load", {"path": "data/records.csv"})

    out = call(server, steps)
    assert out.is_error and "loading files is off" in text(out)


# ---------------------------------------------------------------- bounds and errors


@pytest.mark.parametrize(
    "tool, args",
    [
        ("queue", {"limit": 1000}),
        ("explain_item", {"item_id": "x" * 500}),
        ("propose", {"item_id": "c1", "reason": ""}),
        ("add_records", {"records": []}),
        ("add_records", {"records": [{"record_id": "z", "colour": "red"}]}),
        ("add_records", {"records": [{"record_id": "z", "name": "y" * 20000}]}),
        ("explain_item", {"item_id": "no-such-item"}),
        ("entity", {"entity_or_record_id": "nobody"}),
        ("why_value", {"entity_or_record_id": "reg01", "attribute": "colour"}),
    ],
)
def test_bad_input_gets_a_clear_error_without_a_stack_trace(tmp_path, tool, args):
    server = build_server(settings(tmp_path))

    async def steps(c):
        await loaded(c)
        return await c.call_tool(tool, args)

    out = call(server, steps)
    assert out.is_error
    assert "Traceback" not in text(out) and 'File "' not in text(out)


def test_the_resources(tmp_path):
    server = build_server(settings(tmp_path))

    async def steps(c):
        await loaded(c)
        eid = engine(server).entity_of("reg01")
        views = await c.read_resource(f"concilium://entity/{eid}/views")
        stats = await c.read_resource("concilium://stats")
        return eid, json.loads(views.contents[0].text), json.loads(stats.contents[0].text)

    eid, views, stats = call(server, steps)
    assert views["entity_id"] == eid and "current" in views["views"]
    assert stats["records"] == 40


# ------------------------------------------------------------- the real command, stdio


@pytest.mark.parametrize("mode", MODES)
def test_concilium_mcp_over_stdio(tmp_path, mode):
    """`concilium mcp` as a client starts it: a subprocess over stdin and stdout."""
    import sys

    from mcp import StdioServerParameters

    s = settings(tmp_path)
    cmd = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "concilium.cli",
            "mcp",
            "--entity",
            str(s.entity),
            "--db",
            str(s.db),
            "--allow-dir",
            str(tmp_path / "data"),
        ],
        env={**os.environ, "CONCILIUM_PERSON": "Sam Steward"},
        cwd=str(tmp_path),
    )
    person = Person(choice="same")

    async def main():
        async with Client(cmd, mode=mode, elicitation_callback=person) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            await loaded(c)
            q = data(await c.call_tool("queue", {}))
            item = next(i for i in q["items"] if i["kind"] == "candidate")
            refused = await c.call_tool("resolve", {"item_id": item["item_id"], "by": "Eve"})
            out = data(await c.call_tool("resolve", {"item_id": item["item_id"]}))
            history = data(await c.call_tool("decisions", {}))
            return names, refused, out, history

    names, refused, out, history = run(main)
    assert names == READ_TOOLS | WRITE_TOOLS | FILE_TOOLS
    assert refused.is_error and "an agent cannot name them" in text(refused)
    assert out["recorded"] and out["decided_by"] == "Sam Steward"
    (d,) = history["decisions"]
    assert d["decided_by"] == "Sam Steward" and d["question"] == person.shown[0].message


@pytest.mark.parametrize("how", ["--strict", "CONCILIUM_STRICT=1"])
def test_concilium_mcp_strict_over_stdio(tmp_path, how):
    """`concilium mcp --strict` (or CONCILIUM_STRICT=1) as a client starts it, with a client
    that can ask the person: resolve records nothing and returns the command; the person runs
    it (here a subprocess with --yes) and it records them."""
    import shlex
    import subprocess
    import sys

    from mcp import StdioServerParameters

    s = settings(tmp_path)
    args = ["-m", "concilium.cli", "mcp", "--entity", str(s.entity), "--db", str(s.db)]
    args += ["--allow-dir", str(tmp_path / "data")]
    env = {k: v for k, v in os.environ.items() if k not in ("CONCILIUM_PERSON", "CONCILIUM_STRICT")}
    if how == "--strict":
        args.append("--strict")
    else:
        env["CONCILIUM_STRICT"] = "1"
    cmd = StdioServerParameters(command=sys.executable, args=args, env=env, cwd=str(tmp_path))
    person = Person(choice="same")

    async def main():
        async with Client(cmd, mode="auto", elicitation_callback=person) as c:
            await loaded(c)
            q = data(await c.call_tool("queue", {}))
            item = next(i for i in q["items"] if i["kind"] == "candidate")
            out = handed_over(await c.call_tool("resolve", {"item_id": item["item_id"]}))
            before = data(await c.call_tool("decisions", {}))
            typed = shlex.split(out["command"].replace("<choice>", "same"))
            argv = [sys.executable, "-m", "concilium.cli", *typed[1:], "--yes"]
            done = subprocess.run(
                [*argv, "--person", "Pat Person"], capture_output=True, text=True, timeout=120
            )
            after = data(await c.call_tool("decisions", {}))
            return item, out, before, done, after

    item, out, before, done, after = run(main)
    assert person.shown == [] and before["total"] == 0
    assert done.returncode == 0, done.stderr
    (d,) = after["decisions"]
    assert (d["decided_by"], d["value"], d["item_id"]) == ("Pat Person", "same", item["item_id"])
    assert d["question"] == out["question"]  # the question returned is the one recorded


def test_concilium_mcp_refuses_a_bad_start(tmp_path, capsys):
    from concilium.cli import main

    s = settings(tmp_path)
    args = ["mcp", "--entity", str(s.entity), "--db", str(s.db)]
    assert main([*args, "--allow-dir", str(tmp_path / "nowhere")]) == 2
    assert "not a directory" in capsys.readouterr().err
    assert main([*args, "--read-only"]) == 2
    assert "existing file" in capsys.readouterr().err


def test_the_person_can_run_decide_while_the_server_runs(tmp_path):
    """The refusal's command works in another process while the server is up: the server opens
    the database only during a call (DuckDB lets one process at a time write to a file)."""
    import subprocess
    import sys

    server = build_server(settings(tmp_path))

    async def steps(c):
        await loaded(c)
        item = first(server, "candidate")
        refused = text(await c.call_tool("resolve", {"item_id": item["item_id"]}))
        cmd = next(line.strip() for line in refused.splitlines() if "concilium decide" in line)
        cmd = cmd.replace("<choice>", "same").replace("concilium decide", "decide", 1)
        import shlex

        argv = [sys.executable, "-m", "concilium.cli", *shlex.split(cmd), "--yes"]
        done = subprocess.run(argv, capture_output=True, text=True, timeout=120)
        after = data(await c.call_tool("decisions", {}))
        return done, after

    done, after = call(server, steps)  # no elicitation: resolve refuses with the command
    assert done.returncode == 0, done.stderr
    (d,) = after["decisions"]
    assert (d["decided_by"], d["value"]) == ("Sam Steward", "same")


def test_a_server_on_a_store_built_with_another_definition_does_not_start(tmp_path):
    from concilium import DefinitionChanged

    call(build_server(settings(tmp_path)), loaded)
    entity = tmp_path / "data" / "entity.toml"
    text_ = entity.read_text(encoding="utf-8")
    entity.write_text(text_.replace('limited = "ltd"', 'limited = "ltd"\ngmbh = "ltd"'), "utf-8")
    with pytest.raises(DefinitionChanged) as caught:  # so no tool adds records the old way
        build_server(settings(tmp_path))
    assert "normalisers: changed word replacements" in str(caught.value)
    assert "concilium reload" in str(caught.value)


def _long_parquet(path, rows, length, column="name"):
    """A small Parquet file whose values expand far beyond its size on disk (dictionary
    encoding and compression). Synthetic."""
    import duckdb

    con = duckdb.connect()
    con.execute(
        f"COPY (SELECT 'r' || i AS record_id, 'registry' AS source, 'LRK-' || i AS registry_id, "
        f"repeat('x', {length}) AS {column}, '2026-01-01' AS updated_at FROM range({rows}) t(i)) "
        f"TO '{path}' (FORMAT parquet, COMPRESSION zstd)"
    )
    con.close()


def test_a_small_parquet_file_with_long_values_is_not_loaded(tmp_path):
    """Review 2: a 2 kB Parquet file with 400 values of 1 MB passed the size limit."""
    s = settings(tmp_path)
    _long_parquet(tmp_path / "data" / "long.parquet", 50, 20_000)
    server = build_server(s)

    async def steps(c):
        return await c.call_tool("load", {"path": "data/long.parquet"})

    out = call(server, steps)
    assert out.is_error and "longer than 10000 characters" in text(out)
    assert engine(server).stats()["records"] == 0


def test_load_and_profile_refuse_a_file_with_too_many_rows(tmp_path):
    s = settings(tmp_path, max_file_rows=100)
    _long_parquet(tmp_path / "data" / "many.parquet", 101, 3)
    server = build_server(s)

    async def steps(c):
        return (
            await c.call_tool("load", {"path": "data/many.parquet"}),
            await c.call_tool("profile", {"path": "data/many.parquet"}),
        )

    for out in call(server, steps):
        assert out.is_error and "has 101 rows, more than the 100" in text(out)
    assert engine(server).stats()["records"] == 0


# ------------------------------------------------------------------------ model_suggest

LIBRARY = ROOT / "examples" / "library"


def _library(tmp_path):
    lib = tmp_path / "data" / "library"
    lib.mkdir(parents=True, exist_ok=True)
    for name in ("members.csv", "events.csv", "loans.csv", "questions.md"):
        shutil.copy(LIBRARY / name, lib / name)
    return lib


def test_model_suggest_drafts_a_model_and_writes_nothing(tmp_path):
    s = settings(tmp_path)
    lib = _library(tmp_path)
    before = sorted(p.name for p in lib.iterdir())
    server = build_server(s)
    paths = [f"data/library/{n}" for n in ("members.csv", "events.csv", "loans.csv")]

    async def steps(c):
        return data(
            await c.call_tool(
                "model_suggest", {"paths": paths, "questions": "data/library/questions.md"}
            )
        )

    out = call(server, steps)
    assert out["written"] is False
    assert out["toml"] == (LIBRARY / "model.toml").read_text(encoding="utf-8").replace(
        'file = "', 'file = "data/library/'
    ).replace('questions = "', 'questions = "data/library/')
    assert "hub member: key email" in out["summary"]
    assert [a["element"] for a in out["asks"]] == ["link loan"]
    assert "rosa.lind" not in json.dumps(out)
    assert sorted(p.name for p in lib.iterdir()) == before


@pytest.mark.parametrize(
    "args, message",
    [
        ({"paths": ["data/library/members.csv", "{outside}/x.csv"]}, "not in a directory"),
        ({"paths": ["data/library/members.csv"], "questions": "data/entity.toml"}, "only .md"),
        ({"paths": ["data/library/members.csv"] * 2}, "named twice"),
        # review 3, m6: the same file by two spellings
        ({"paths": ["data/library/members.csv", "data/./library/members.csv"]}, "named twice"),
        # review 3, m7: the size is checked on the file as read
        ({"paths": ["data/library/members.csv"], "questions": "data/library/big.md"}, "64 kB"),
        ({"paths": ["data/library/members.csv"], "person": "Mallory"}, "Refused"),
    ],
)
def test_model_suggest_reads_only_allowed_files(tmp_path, args, message):
    s = settings(tmp_path)
    _library(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.copy(LIBRARY / "members.csv", outside / "x.csv")
    (tmp_path / "data" / "library" / "big.md").write_text(
        "Q1: x\n" + "y" * 70_000, encoding="utf-8"
    )
    args = {
        k: ([p.format(outside=outside) for p in v] if isinstance(v, list) else v)
        for k, v in args.items()
    }
    server = build_server(s)

    async def steps(c):
        return await c.call_tool("model_suggest", args)

    out = call(server, steps)
    assert out.is_error and message in text(out)


def test_model_suggest_is_off_without_allowed_directories(tmp_path):
    s = settings(tmp_path, allow_dirs=())
    _library(tmp_path)
    server = build_server(s)

    async def steps(c):
        return await c.call_tool("model_suggest", {"paths": ["data/library/members.csv"]})

    out = call(server, steps)
    assert out.is_error and "reads no file an agent names" in text(out)
