"""New versions of a record ([intake] versions = true): a record with a stored record id and a
later observed_at is a new version, not refused. Decisions behave as when a reload changes a
value: they hold while the claims they saw stand, and reopen where a decided value changed. The
default (immutable records, a stored id refused) is unchanged. Made-up members."""

import csv
import random
import warnings
from datetime import datetime

import pytest
from test_several_types import member, member_type

from concilium import DefinitionChanged, DuckDBBackend, Engine, Person
from concilium.config import ConfigError


def versioned(**over):
    return member_type(intake={"versions": True}, **over)


def v(no, email, name, phone=None, when="2026-01-01", system="members"):
    return member(no, email, name, phone, system=system, when=when)


def test_a_later_version_replaces_the_record():
    warnings.simplefilter("ignore")
    e = Engine(versioned())
    e.add_records([v("1", "ada@example.org", "Ada Birch", "555 0101")])
    ent = e.entity_of("1")
    e.add_records([v("1", "ada@example.org", "Ada Birch", "555 0199", when="2026-02-01")])
    assert e.entity_of("1") == ent and e.stats()["records"] == 1
    phone = next(x for x in e.view("current", ent) if x["attribute"] == "phone")
    assert phone["value"] == "555 0199"
    assert [r["phone"] for r in e.record_versions("1")] == ["555 0101", "555 0199"]


def test_an_older_version_arriving_late_is_kept_and_changes_only_the_past():
    """A late version changes no current value, only the business history: the entity's
    golden history gains the earlier period, and the current row stays as it was held."""
    warnings.simplefilter("ignore")
    e = Engine(versioned())
    e.add_records([v("1", "ada@example.org", "Ada Birch", "555 0199", when="2026-02-01")])
    before = e.snapshot()
    (current,) = e.golden("current")
    e.add_records([v("1", "ada@example.org", "Ada Birch", "555 0101", when="2026-01-01")])
    after = e.snapshot()
    assert len(e.record_versions("1")) == 2
    golden = "member__golden_current"
    assert {k: x for k, x in after.items() if "versions" not in k and k != golden} == {
        k: x for k, x in before.items() if "versions" not in k and k != golden
    }
    assert e.golden("current") == [current]  # held as it was, from the same instant
    past = e.golden("current", business_at=datetime(2026, 1, 15))
    assert [(r["phone"], r["business_from"], r["business_to"]) for r in past] == [
        ("555 0101", datetime(2026, 1, 1), datetime(2026, 2, 1))]  # fmt: skip


def test_replays_are_taken_once_and_unordered_versions_refused():
    warnings.simplefilter("ignore")
    e = Engine(versioned())
    first = v("1", "ada@example.org", "Ada Birch", "555 0101")
    e.add_records([first, first])
    e.add_records([first])  # a replay of a stored version: nothing new
    assert len(e.record_versions("1")) == 1
    with pytest.raises(ValueError, match="same observed_at differ"):
        e.add_records([v("1", "ada@example.org", "Ada Birch", "555 0102")])
    with pytest.raises(ValueError, match="cannot be ordered"):
        e.add_records([v("1", "ada@example.org", "Ada Birch", "555 0103", when=None)])
    with pytest.raises(ValueError, match="cannot be ordered"):
        e.add_records([v("1", "ada@example.org", "Ada", when="not a time")])
    assert len(e.record_versions("1")) == 1  # each refused operation rolled back


def test_the_default_still_refuses_a_stored_record_id():
    warnings.simplefilter("ignore")
    e = Engine(member_type())
    e.add_records([v("1", "ada@example.org", "Ada Birch")])
    with pytest.raises(ValueError, match="immutable"):
        e.add_records([v("1", "ada@example.org", "Ada Birch", when="2026-02-01")])
    assert e.record_versions() == []
    assert not e.db.has_table("member__record_versions")


def test_a_version_that_changes_the_key_moves_the_record():
    warnings.simplefilter("ignore")
    e = Engine(versioned())
    e.add_records([v("1", "ada@example.org", "Ada Birch"), v("2", "ada@example.org", "Ada B")])
    ada = e.entity_of("1")
    assert e.entity_of("2") == ada
    e.add_records([v("2", "bea@example.org", "Bea Oak", when="2026-02-01")])
    assert e.entity_of("2") != ada and e.records_of(ada) == ["1"]
    hist = e.entity_history(e.entity_of("2"))
    assert hist["origin"] == "split" and hist["parent"] == ada


def test_decisions_hold_while_their_claims_stand_and_reopen_when_a_value_changes():
    warnings.simplefilter("ignore")
    e = Engine(versioned(attributes={"name": {"survivorship": ["most_recent"]},
                                     "phone": {"survivorship": ["source_precedence"]}},
                         sources={"precedence": []}))  # fmt: skip
    e.add_records([v("1", "ada@example.org", "Ada", "555 0101"),
                   v("2", "ada@example.org", "Ada", "555 0102")])  # fmt: skip
    c = e.open_conflicts()[0]
    d = e.resolve(c["conflict_id"], value="555 0102", decided_by=Person("p1"), question="Which?")
    # a new version that changes another attribute only: the decision holds
    e.add_records([v("1", "ada@example.org", "Ada Birch", "555 0101", when="2026-02-01")])
    assert e.open_conflicts() == []
    ent = e.entity_of("1")
    phone = next(x for x in e.view("current", ent) if x["attribute"] == "phone")
    assert (phone["value"], phone["decision_id"]) == ("555 0102", d)
    # a new version of a record the person saw, with another phone: asked again
    e.add_records([v("1", "ada@example.org", "Ada Birch", "555 0109", when="2026-03-01")])
    (item,) = [i for i in e.steward_queue() if i["kind"] == "conflict"]
    (earlier,) = item["earlier_decisions"]
    assert earlier["decision_id"] == d and earlier["new_claims"] == ["1"]
    # the chosen value is no longer claimed by anyone: the decision lapses
    e.add_records([v("2", "ada@example.org", "Ada", "555 0109", when="2026-03-02")])
    phone = next(x for x in e.view("current", ent) if x["attribute"] == "phone")
    assert (phone["value"], phone["status"], phone["decision_id"]) == ("555 0109", "settled", None)


def test_a_reload_keeps_every_version(tmp_path):
    warnings.simplefilter("ignore")
    e = Engine(versioned(), DuckDBBackend(tmp_path / "s.duckdb"))
    e.add_records([v("1", "ada@example.org", "Ada", "555 0101")])
    e.add_records([v("1", "ada@example.org", "Ada", "555 0199", when="2026-02-01")])
    before = e.snapshot()
    e.reload()
    assert e.snapshot() == before
    assert len(e.record_versions("1")) == 2


def test_turning_versions_on_is_a_changed_definition(tmp_path):
    warnings.simplefilter("ignore")
    path = tmp_path / "s.duckdb"
    Engine(member_type(), DuckDBBackend(path)).add_records([v("1", "ada@example.org", "Ada")])
    with pytest.raises(DefinitionChanged, match="intake"):
        Engine(versioned(), DuckDBBackend(path))
    e = Engine(versioned(), DuckDBBackend(path), definition_changed="rebuild")
    e.reload()
    assert len(e.record_versions("1")) == 1
    e.add_records([v("1", "ada@example.org", "Ada", "555 0101", when="2026-02-01")])
    assert len(e.record_versions("1")) == 2


def test_versions_are_declared_plainly():
    with pytest.raises(ConfigError, match="intake"):
        member_type(intake={"versions": "yes"})
    with pytest.raises(ConfigError, match="intake"):
        member_type(intake={"update": True})


# -------------------------------------------------- batch and incremental agree, randomised

FIELDS = ["member_no", "system", "email", "name", "phone", "updated_at"]


def history(rng: random.Random, n: int) -> list[dict]:
    """Records with several versions each: the email, name and phone change between them."""
    out = []
    for i in range(n):
        days = rng.sample(range(1, 28), rng.randint(1, 3))  # distinct times per record
        for d in days:
            out.append(v(f"m{i:02d}", rng.choice([None, "a@x.org", "b@x.org", "A@x.org"]),
                         rng.choice(["Ada", "Ada B", "Bea", "Cy"]),
                         rng.choice([None, "1", "2"]), when=f"2026-01-{d:02d}",
                         system=rng.choice(["members", "events"])))  # fmt: skip
    return out


@pytest.mark.parametrize("seed", range(25))
def test_random_versions_in_any_order_give_the_batch_result(seed, tmp_path):
    warnings.simplefilter("ignore")
    rng = random.Random(seed)
    et = versioned(
        blocking={"max_block_size": 3},
        key_guard={"fields": ["name", "phone"], "min_compared": 1} if seed % 2 else None,
    ) if seed % 2 else versioned(blocking={"max_block_size": 3})  # fmt: skip
    rows = history(rng, rng.randint(3, 8))
    f = tmp_path / "r.csv"
    with open(f, "w", newline="") as fh:
        w = csv.DictWriter(fh, FIELDS)
        w.writeheader()
        w.writerows(rows)
    b = Engine(et)
    b.load_batch(str(f))
    order = rows[:]
    rng.shuffle(order)
    i = Engine(et)
    k = 0
    while k < len(order):
        n = rng.randint(1, 3)
        i.add_records(order[k : k + n], now=datetime(2026, 4, 1, 0, 0, k))
        k += n
    assert i.snapshot(canonical=True) == b.snapshot(canonical=True)


MEMBER_TOML = (
    '[entity]\nname = "member"\n[fields]\nrecord_id = "member_no"\nsource = "system"\n'
    'observed_at = "updated_at"\n[key]\nfields = ["email"]\n[intake]\nversions = true\n'
    '[[match_rules]]\nname = "exact-email"\nkind = "normalised"\nfields = ["email"]\n'
    '[attributes.name]\nsurvivorship = ["most_recent"]\n'
    '[attributes.phone]\nsurvivorship = ["most_recent"]\n[[views]]\nname = "current"\n'
)


def ingested(tmp_path, lines, **kw):
    import io
    import json

    from concilium.ingest import ingest

    toml = tmp_path / "member.toml"
    toml.write_text(MEMBER_TOML)
    out, err = io.StringIO(), io.StringIO()
    text = "".join(json.dumps(r) + "\n" for r in lines)
    code = ingest(toml, tmp_path / "s.duckdb", io.StringIO(text), out=out, err=err, **kw)
    return code, out.getvalue(), err.getvalue()


def test_ingest_skips_only_the_line_it_cannot_order(tmp_path):
    """Review 3 (p12): with --on-error skip, one unorderable line refused the whole batch and
    stopped the stream; a replay was counted as added."""
    warnings.simplefilter("ignore")
    lines = [v("1", "ann@x.org", "Ann", "1"), v("2", "bo@x.org", "Bo", "2"),
             v("1", "ann@x.org", "Ann", "9"),  # same time as line 1, other phone
             v("3", "cy@x.org", "Cy", "3"),
             v("1", "ann@x.org", "Ann", "1"),  # a replay of line 1
             v("1", "ann@x.org", "Ann", "7", when="2026-02-01"),  # a later version
             v("1", "ann@x.org", "Ann", "5", when="2025-12-01")]  # an earlier one  # fmt: skip
    code, out, err = ingested(tmp_path, lines, on_error="skip")
    assert code == 0, err
    assert "line 3: record '1' cannot be ordered" in err and "line 5" not in err
    assert "done: 7 lines read, 5 records added in 1 batch, of them 1 later and 1 earlier " \
        "version, 1 replay of a stored version not added, 1 bad line" in out  # fmt: skip
    from concilium import EntityType

    e = Engine(EntityType.from_toml(tmp_path / "member.toml"), DuckDBBackend(tmp_path / "s.duckdb"))
    assert e.stats()["records"] == 3
    assert [r["phone"] for r in e.record_versions("1")] == ["5", "1", "7"]
    # stop: the lines before the unorderable one are added, none from it on
    (tmp_path / "x").mkdir()
    code, out, err = ingested(tmp_path / "x", lines, on_error="stop")
    assert code == 1 and "stopped at line 3" in err
    # a replay of stored versions, one line per batch: nothing added
    code, out, err = ingested(tmp_path, lines[:2], batch_size=1)
    assert code == 0 and "0 records added in 0 batches, 2 replays" in out


def test_ingest_passes_versions_to_the_engine(tmp_path):
    import io
    import json

    from concilium.ingest import ingest

    warnings.simplefilter("ignore")
    toml = tmp_path / "member.toml"
    toml.write_text(
        '[entity]\nname = "member"\n[fields]\nrecord_id = "member_no"\nsource = "system"\n'
        'observed_at = "updated_at"\n[key]\nfields = ["email"]\n[intake]\nversions = true\n'
        '[[match_rules]]\nname = "exact-email"\nkind = "normalised"\nfields = ["email"]\n'
        '[attributes.name]\nsurvivorship = ["most_recent"]\n'
        '[attributes.phone]\nsurvivorship = ["most_recent"]\n[[views]]\nname = "current"\n'
    )
    db = tmp_path / "s.duckdb"
    lines = [v("1", "ada@example.org", "Ada", "555 0101"),
             v("1", "ada@example.org", "Ada", "555 0102", when="2026-02-01")]  # fmt: skip
    text = "".join(json.dumps(r) + "\n" for r in lines)
    for _ in range(2):  # the second run is a replay: nothing new
        out, err = io.StringIO(), io.StringIO()
        assert ingest(toml, db, io.StringIO(text), out=out, err=err, batch_size=1) == 0, (
            err.getvalue()
        )
    from concilium import EntityType

    e = Engine(EntityType.from_toml(toml), DuckDBBackend(db))
    assert [r["phone"] for r in e.record_versions("1")] == ["555 0101", "555 0102"]


def test_versions_are_ordered_on_the_utc_instant():
    """Review 3 (p16): 12:00+05:00 is 07:00Z, earlier than 09:00Z, whatever the wall times say."""
    warnings.simplefilter("ignore")
    e = Engine(versioned(attributes={"name": {"survivorship": ["most_recent"]},
                                     "phone": {"survivorship": ["most_recent"]},
                                     "seen": {"survivorship": ["most_recent"],
                                              "datatype": "timestamp"}}))  # fmt: skip
    a = {**v("1", "ann@x.org", "Ann", "phone A", when="2026-03-01T12:00:00+05:00"),
         "seen": "2026-03-01T12:00:00+05:00"}  # fmt: skip
    b = {**v("1", "ann@x.org", "Ann", "phone B", when="2026-03-01T09:00:00+00:00"),
         "seen": "2026-03-01T09:00:00+00:00"}  # fmt: skip
    e.add_records([a])
    e.add_records([b])
    assert [r["phone"] for r in e.record_versions("1")] == ["phone A", "phone B"]
    (g,) = e.golden("current")
    assert g["phone"] == "phone B" and str(g["seen"]) == "2026-03-01 09:00:00"
    assert g["seen__text"] == "2026-03-01T09:00:00+00:00"
