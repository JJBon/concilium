"""`concilium model check --dbt` on a small hand-made manifest: the dbt shapes, without dbt.
test_model_dbt.py runs them on the generated library project. Made-up names only."""

import copy
import json

import pytest

from concilium import cli
from concilium.dbt_check import DBT, check_dbt, manifest_graph
from concilium.model import load_model

MODEL = """
[model]
name = "shop"

[[sources]]
name = "crm"
file = "crm.csv"
record_id = "cust_no"
why = "made up"
accepted_by = "Test Person"

[[hubs]]
name = "customer"
business_key = ["email"]
sources = ["crm"]
why = "made up"
accepted_by = "Test Person"
"""
BASE = "urn:concilium:model:shop/"


def meta(iri, role):
    return {"meta": {"concilium": BASE + iri, "concilium_role": role}}


def node(uid, kind, name, file, iri, role, **more):
    return {
        "unique_id": uid,
        "resource_type": kind,
        "package_name": "shop",
        "name": name,
        "original_file_path": file,
        "config": {**meta(iri, role), **more.pop("config", {})},
        **more,
    }


HUB = "model.shop.hub_customer"
MANIFEST = {
    "metadata": {"project_name": "shop"},
    "nodes": {
        HUB: node(
            HUB, "model", "hub_customer", "models/raw_vault/hub_customer.sql", "hub/customer",
            "hub", config={"materialized": "incremental", "contract": {"enforced": True}},
            columns={
                "hk_customer_h": {"name": "hk_customer_h", "data_type": "varchar",
                                  "config": meta("hub/customer", "hash_key")},
                "email": {"name": "email", "data_type": "varchar",
                          "config": meta("hub/customer/key/email", "business_key")},
            },
            depends_on={"nodes": []},
        ),
        "test.shop.unique_hk": node(
            "test.shop.unique_hk", "test", "unique_hub_customer_hk", "models/x.yml",
            "hub/customer", "test", attached_node=HUB, column_name="hk_customer_h",
            test_metadata={"name": "unique"}, depends_on={"nodes": [HUB]},
        ),
        "test.shop.not_null_hk": node(
            "test.shop.not_null_hk", "test", "not_null_hub_customer_hk", "models/x.yml",
            "hub/customer", "test", attached_node=HUB, column_name="hk_customer_h",
            test_metadata={"name": "not_null"}, depends_on={"nodes": [HUB]},
        ),
        # another package's model is not the project's: not mapped, not checked
        "model.datavault4dbt.x": {"resource_type": "model", "package_name": "datavault4dbt",
                                  "name": "x"},
    },
    "sources": {},
    # parsed without an export: dbt lists what is built from one as disabled, and the golden
    # satellites, reconciled and semantic layers are not checked (test_semantic_layer.py)
    "disabled": {"source.shop.concilium.customer__golden_current": [{}]},
}  # fmt: skip


@pytest.fixture
def project(tmp_path):
    (tmp_path / "model.toml").write_text(MODEL, encoding="utf-8")
    (tmp_path / "dbt" / "target").mkdir(parents=True)
    return tmp_path


def write(project, manifest, results=None):
    t = project / "dbt" / "target"
    (t / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    if results is not None:
        (t / "run_results.json").write_text(json.dumps(results), encoding="utf-8")


def check(project):
    return check_dbt(load_model(project / "model.toml"), project / "dbt").violations


def test_parsed_with_an_export_the_golden_satellite_and_semantic_model_are_required(project):
    m = copy.deepcopy(MANIFEST)
    del m["disabled"]  # nothing disabled: the project was parsed with an export
    write(project, m)
    assert check(project) == [
        "hub 'customer': has no golden satellite model in the dbt project (its reconciled values, "
        "by stable entity id)",
        "hub 'customer': has no semantic model in the dbt project",
    ]


def test_a_project_that_matches(project):
    write(project, MANIFEST, {"results": [{"unique_id": "test.shop.unique_hk", "status": "pass",
                                           "failures": 0}]})  # fmt: skip
    assert check(project) == []
    g = manifest_graph(MANIFEST)
    assert len(set(g.subjects(predicate=DBT.testKind))) == 2  # only the project's nodes


def test_a_dropped_test_is_named(project):
    m = copy.deepcopy(MANIFEST)
    del m["nodes"]["test.shop.not_null_hk"]
    write(project, m)
    assert check(project) == [
        "hub 'customer': its hub model hub_customer has no not_null test on its hash key "
        "hk_customer_h"
    ]


def test_a_dropped_model_is_named(project):
    m = copy.deepcopy(MANIFEST)
    for k in list(m["nodes"]):
        if k.startswith("test."):
            del m["nodes"][k]
    del m["nodes"][HUB]
    write(project, m)
    assert check(project) == ["hub 'customer': has no hub model in the dbt project"]


def test_a_windows_manifest_path_is_named_with_forward_slashes(project):
    """dbt writes original_file_path with backslashes on Windows; the messages and the graph
    use forward slashes on every system (the Windows CI run, issue #19)."""
    m = copy.deepcopy(MANIFEST)
    m["nodes"]["model.shop.extra"] = {
        "resource_type": "model", "package_name": "shop", "name": "extra",
        "original_file_path": "models\\raw_vault\\extra.sql", "config": {"materialized": "view"},
    }  # fmt: skip
    write(project, m)
    assert check(project)[0].startswith("dbt model 'extra' (models/raw_vault/extra.sql): ")
    files = {str(f) for f in manifest_graph(m).objects(None, DBT.file)}
    assert "models/raw_vault/extra.sql" in files and not any("\\" in f for f in files)


def test_drift_is_named(project):
    m = copy.deepcopy(MANIFEST)
    m["nodes"]["model.shop.extra"] = {
        "resource_type": "model", "package_name": "shop", "name": "extra",
        "original_file_path": "models/extra.sql", "config": {"materialized": "view"},
    }  # fmt: skip
    m["nodes"]["model.shop.gone"] = node(
        "model.shop.gone", "model", "gone", "models/gone.sql", "hub/supplier", "hub"
    )
    m["nodes"][HUB]["config"]["contract"] = {"enforced": False}
    write(project, m)
    assert check(project) == [
        "dbt model 'extra' (models/extra.sql): implements no element of the model (it has no "
        "meta.concilium): drift; add the element to the model and generate again, or remove "
        "the node",
        "dbt model 'gone' (models/gone.sql): has no enforced contract: dbt would build it with "
        "columns or types the model does not declare",
        "dbt model 'gone' (models/gone.sql): implements urn:concilium:model:shop/hub/supplier, "
        "which is not an element of the model (or not one that is generated): drift",
        "dbt model 'hub_customer' (models/raw_vault/hub_customer.sql): has no enforced "
        "contract: dbt would build it with columns or types the model does not declare",
    ]


def test_cli(project, capsys):
    write(project, MANIFEST)
    args = ["model", "check", str(project / "model.toml"), "--dbt", str(project / "dbt")]
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "matches the model 'shop' (1 models, 2 columns, 2 tests checked)" in out
    assert "no test has run yet" in out
    (project / "dbt" / "target" / "manifest.json").unlink()
    assert cli.main(args) == 2
    assert "run dbt parse" in capsys.readouterr().err
