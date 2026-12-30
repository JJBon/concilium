import copy
import re
import tomllib

import pytest
from conftest import ORG_TYPE

from concilium import ConfigError, EntityType


def base() -> dict:
    with open(ORG_TYPE, "rb") as f:
        return tomllib.load(f)


def test_loads_example(org_type):
    assert org_type.name == "organisation"
    assert org_type.key_fields == ("registry_id",)
    assert [r.name for r in org_type.match_rules] == [
        "exact-key",
        "normalised-key",
        "name-postcode",
    ]
    assert org_type.match_rules[2].when_key_missing
    assert [v.name for v in org_type.views] == ["current", "confirmed_only"]
    assert ("limited", "ltd") in org_type.replacements


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["fields"].update(record_id="id; DROP TABLE x"),
        lambda d: d["attributes"].update({"bad name": {"survivorship": []}}),
        lambda d: d["attributes"]["name"].update(survivorship=["coin_flip"]),
        lambda d: d["match_rules"][0].update(kind="fuzzy"),
        lambda d: d["match_rules"][0].update(fields=["registry_id) OR (1=1"]),
        lambda d: d.update(key={"fields": []}),
        lambda d: d.update(match_rules=[]),
        lambda d: d.update(attributes={}),
        lambda d: d["attributes"].update({"entity_id": {"survivorship": []}}),
        lambda d: d["normalise"]["replace"].update({"it's": "it"}),
        lambda d: d.update(views=[{"name": "a"}, {"name": "a"}]),
    ],
)
def test_rejects_bad_definitions(mutate):
    d = copy.deepcopy(base())
    mutate(d)
    with pytest.raises(ConfigError):
        EntityType.from_dict(d)


@pytest.mark.parametrize(
    "mutate, said",
    [
        (lambda d: d["attributes"].update({"updated_at": {"survivorship": []}}),
         "'updated_at' is fields.observed_at and also an attribute"),
        (lambda d: d["attributes"].update({"status": {"survivorship": []}}),
         "'status' is fields.status and also an attribute"),
        (lambda d: d["match_rules"][0].update(fields=["source"]),
         "'source' is fields.source and also a field of rule exact-key"),
        (lambda d: d["key"].update(fields=["record_id"]),
         "'record_id' is fields.record_id and also a key field"),
        (lambda d: d["fields"].update(status="updated_at"),
         "different columns"),
    ],
)  # fmt: skip
def test_a_bookkeeping_column_used_as_a_value_is_refused_clearly(mutate, said):
    """Review 2: an attribute that is also observed_at or status was a binder error."""
    d = copy.deepcopy(base())
    mutate(d)
    with pytest.raises(ConfigError, match=re.escape(said)):
        EntityType.from_dict(d)
