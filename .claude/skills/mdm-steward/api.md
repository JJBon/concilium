# The steward API (src/concilium/engine.py)

```python
from concilium import Engine, EntityType, GuardError, Model, Person
from concilium.backend import DuckDBBackend

engine = Engine(
    EntityType.from_toml("tutorial/data/entity.toml"), DuckDBBackend(".mdm-tutor/town.duckdb")
)  # the file keeps decisions
engine.load_batch("tutorial/data/records.csv")  # person decisions survive reloads

for item in engine.steward_queue():  # open conflicts first, then possible duplicates
    ...
# conflict:  {"kind": "conflict", "item_id", "view", "entity_id", "attribute",
#             "claims": [{"record_id", "source", "value"}, ...]}
# candidate: {"kind": "candidate", "item_id", "a", "b", "rule"}

engine.records_of(entity_id)  # record ids of an entity
engine.view("current", entity_id)  # values, rule or decision, status
engine.lineage("current", entity_id, "name")  # records behind a value

# An agent's suggestion. Needs a written reason; changes no view.
pid = engine.propose(
    item_id,
    value="1987",
    proposed_by=Model("steward-agent"),
    reason="The registry records the legal founding date.",
)

# Recording a person's decision: for the application the person uses (concilium decide, the
# MCP server's prompt), NEVER called by an agent, even when asked. The guard checks that
# decided_by is a Person and that a question is given; it cannot check who is calling.
engine.resolve(
    item_id,
    value="1987",
    decided_by=Person("sam"),
    question="The registry says 1987 and invoicing says 1988. Which is right?",
    accepts=pid,
)
engine.resolve(
    candidate_id,
    same=True,
    decided_by=Person("sam"),
    question="Same name and phone, different address. Same fish bar after a move?",
)

engine.decisions()  # everything recorded, people's decisions and models' proposals
```

What the guard refuses (`GuardError`): `resolve` with a `Model`, with an empty person id, or with
an empty question; `propose` with a `Person`. `ValueError`: a value that is not one of the
conflicting values, `value=` on a candidate or `same=` on a conflict, an item already resolved,
or `accepts=` naming a proposal for another item.
