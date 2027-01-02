"""Phase 3 (issue #5): `concilium model generate` writes a dbt project from the accepted model.
These tests need no dbt; test_model_dbt.py runs the project. Made-up data; counts only."""

import json
import re

import pytest
from library_accepted import LIBRARY, accept

from concilium import cli
from concilium.datatypes import strict_sql
from concilium.model import load_model
from concilium.model_dbt import MARKER, SEMANTIC, GenerateRefused, generate, plan, render


@pytest.fixture
def accepted(tmp_path):
    return load_model(accept(tmp_path / "library"))


def test_the_draft_example_is_refused_and_nothing_is_written(tmp_path):
    out = tmp_path / "dbt"
    with pytest.raises(GenerateRefused) as e:
        generate(load_model(LIBRARY / "model.toml"), out)
    assert e.value.reasons[0] == "no hub can be generated"
    assert "hub 'member': not accepted by a person (accepted_by)" in e.value.reasons
    assert not out.exists()
    assert cli.main(["model", "generate", str(LIBRARY / "model.toml"), "--out", str(out)]) == 2
    assert not out.exists()


def test_an_open_question_or_a_draft_blocks_by_name(tmp_path):
    path = accept(tmp_path / "lib")
    text = path.read_text(encoding="utf-8")
    text = text.replace(
        '[[links]]\nname = "loan"', '[[links]]\nname = "loan"\nask = "are these members?"'
    )
    text = text.replace(
        '[[satellites]]\nname = "member_events"',
        '[[satellites]]\nname = "member_events"\ndraft = true',
    )
    path.write_text(text, encoding="utf-8")
    with pytest.raises(GenerateRefused) as e:
        plan(load_model(path))
    assert e.value.reasons[:2] == [
        "link 'loan' has an open question: are these members?",
        "satellite 'member_events' is a draft (draft = true)",
    ]
    assert plan(load_model(path), allow_drafts=True).drafts


def test_a_draft_metric_blocks_by_name_and_an_unaccepted_one_is_left_out(tmp_path):
    path = accept(tmp_path / "lib")
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace('name = "late_fees"', 'name = "late_fees"\ndraft = true'),
                    encoding="utf-8")  # fmt: skip
    with pytest.raises(GenerateRefused) as e:
        plan(load_model(path))
    assert e.value.reasons[0] == "metric 'late_fees' is a draft (draft = true)"
    path = accept(tmp_path / "lib2", leave={"metrics": {"late_fees"}})
    p = plan(load_model(path))
    assert "metric 'late_fees': not accepted by a person (accepted_by)" in p.left_out
    assert [x.name for x in p.model.metrics] == ["loans_per_month", "average_loan_days"]
    _, w = render(load_model(path), tmp_path / "out")
    sem = w.data["models/semantic/_semantic_models.yml"]
    assert [x["name"] for x in sem["metrics"]] == ["loans_per_month", "average_loan_days"]
    loan = next(x for x in sem["semantic_models"] if x["name"] == "loan")
    assert [x["name"] for x in loan["measures"]] == ["loan_loan_id_count", "loan_days_average"]


def test_only_accepted_elements_and_what_depends_on_them(tmp_path):
    path = accept(tmp_path / "lib", leave={"satellites": {"member_events"}, "hubs": {"item"}})
    p = plan(load_model(path))
    assert [s.name for s in p.model.satellites] == ["member_members"]
    assert [h.name for h in p.model.hubs] == ["member"]
    assert p.model.links == ()  # loan joins item, which is left out
    assert "link 'loan': its hub 'item' is not generated" in p.left_out
    assert "check 'member_events.name': its element 'member_events' is not generated" in p.left_out
    assert "check 'loan.days': its element 'loan' is not generated" in p.left_out
    _, w = render(load_model(path), tmp_path / "out")
    assert "models/raw_vault/sat_member_events_v0.sql" not in w.files
    assert "models/raw_vault/nhl_loan.sql" not in w.files


def _nodes(w):
    """Every model, column, source and test of the project's YAML files."""
    models, columns, tests, sources = [], [], [], []

    def tests_of(owner, items):
        for t in items or []:
            ((name, body),) = t.items()
            tests.append((owner, name, body))

    for rel, data in w.data.items():
        if not rel.startswith("models/"):
            continue
        for m in data.get("models", []):
            # a versioned model (an information mart): each version is a model of its own
            for v in m.get("versions") or [m]:
                name = f"{m['name']}_v{v['v']}" if "v" in v else m["name"]
                models.append({**m, "name": name})
                tests_of(name, v.get("data_tests"))
                for c in v.get("columns", []):
                    columns.append((name, c))
                    tests_of(f"{name}.{c['name']}", c.get("data_tests"))
        for s in data.get("sources", []):
            sources += s["tables"]
    return models, columns, tests, sources


def test_every_node_names_the_element_it_implements(accepted, tmp_path):
    _, w = render(accepted, tmp_path / "out")
    models, columns, tests, sources = _nodes(w)
    sql = {
        f.rsplit("/", 1)[1][:-4] for f in w.files if f.startswith("models/") and f.endswith(".sql")
    }
    assert sql == {m["name"] for m in models}  # every model is described
    base = accepted.base
    for m in models:
        assert m["config"]["meta"]["concilium"].startswith(base), m["name"]
    for owner, c in columns:
        assert c["config"]["meta"]["concilium"].startswith(base), (owner, c["name"])
    for owner, name, body in tests:
        assert body["config"]["meta"]["concilium"].startswith(base), (owner, name)
    for s in sources:  # the files of the model's sources, and the export's tables
        owner = s["name"].split("__")[0]
        want = {
            "loan": f"{base}link/loan",
            "member": f"{base}hub/member",
            "item": f"{base}hub/item",
        }.get(owner, f"{base}source/{s['name']}")
        assert s["config"]["meta"]["concilium"] == want, s["name"]
    # 36: the semantic views are gone (#41): MetricFlow reads the marts; two PITs (#34)
    assert len(models) == 36 and len(tests) > 40
    # the semantic layer: every semantic model, entity, dimension, measure and metric too
    sem = w.data["models/semantic/_semantic_models.yml"]
    for sm in sem["semantic_models"]:
        assert sm["config"]["meta"]["concilium"].startswith(base), sm["name"]
        for part in ("entities", "dimensions", "measures"):
            for x in sm.get(part, []):
                assert x["config"]["meta"]["concilium"].startswith(base), (sm["name"], x["name"])
    assert [x["config"]["meta"]["concilium"] for x in sem["metrics"]] == [
        f"{base}metric/{n}" for n in ("loans_per_month", "average_loan_days", "late_fees")
    ]


def test_contracts_follow_the_one_cast_rule(accepted, tmp_path):
    _, w = render(accepted, tmp_path / "out")
    vault = {m["name"]: m for m in w.data["models/raw_vault/_raw_vault.yml"]["models"]}
    sat = vault["sat_member_members_v0"]
    assert sat["config"]["contract"] == {"enforced": True}
    types = {c["name"]: c.get("data_type") for c in sat["columns"]}
    assert types["joined_on"] == "DATE" and types["name"] == "VARCHAR"
    loan = {c["name"]: c.get("data_type") for c in vault["nhl_loan"]["columns"]}
    assert loan["days"] == "BIGINT" and loan["late_fee"] == "DECIMAL(8, 2)"
    # the staging casts with the macro written from strict_sql, the one implementation
    macros = w.files["macros/concilium_rules.sql"]
    for dt in ("date", "decimal(8,2)", "integer", "timestamp"):
        assert strict_sql("{{ x }}", dt) in macros
    prep = w.files["models/staging/prep_loans.sql"]
    assert "{{ concilium_cast('s.\"late_fee\"', 'decimal(8,2)') }} AS \"late_fee\"" in prep


def test_missing_keys_and_references_are_resolved_before_staging(accepted, tmp_path):
    _, w = render(accepted, tmp_path / "out")
    events = w.files["models/staging/prep_events.sql"]
    assert "LEFT JOIN {{ ref('key_member') }}" in events  # when_key_missing = name + phone
    assert "COUNT(DISTINCT" in w.files["models/staging/key_member.sql"]
    loans = w.files["models/staging/prep_loans.sql"]
    assert "LEFT JOIN {{ ref('ref_loan__member_ref') }}" in loans  # refers_to
    ref = w.files["models/staging/ref_loan__member_ref.sql"]
    assert "{{ ref('prep_members') }}" in ref and "{{ ref('prep_events') }}" in ref
    # the stage reads only rows that have every hub key; the others are held back and counted
    assert 'source_model: "keyed_events"' in w.files["models/staging/stg_events.sql"]
    assert "models/staging/held_events.sql" in w.files


def test_the_project_runs_on_utc_offline_with_the_pinned_packages(accepted, tmp_path):
    _, w = render(accepted, tmp_path / "out")
    prof = w.data["profiles.yml"]["library"]["outputs"]["dev"]
    assert prof["settings"] == {"TimeZone": "UTC"}
    proj = w.data["dbt_project.yml"]
    assert proj["flags"] == {"send_anonymous_usage_stats": False, "version_check": False}
    assert w.data["packages.yml"]["packages"][0] == {
        "package": "ScalefreeCOM/datavault4dbt",
        "version": "2.4.0",
    }
    sem = {m["name"]: m for m in w.data["models/semantic/_semantic.yml"]["models"]}
    assert sem["metricflow_time_spine"]["time_spine"] == {"standard_granularity_column": "date_day"}
    # the semantic layer is on the marts (#41): models/semantic holds the time spine alone
    assert sorted(f for f in w.files if f.startswith("models/semantic/")) == [
        "models/semantic/_semantic.yml", "models/semantic/_semantic_models.yml",
        "models/semantic/metricflow_time_spine.sql"]  # fmt: skip
    models = {s["name"]: s["model"] for s in w.data[SEMANTIC]["semantic_models"]}
    assert models == {"member": "ref('dim_member', v=1)", "item": "ref('dim_item', v=1)",
                      "loan": "ref('fct_loan', v=1)"}  # fmt: skip


def test_generate_writes_the_same_project_again_and_removes_what_is_gone(tmp_path):
    out = tmp_path / "out"
    lib = tmp_path / "lib"
    generate(load_model(accept(lib)), out)
    first = {p.relative_to(out): p.read_bytes() for p in out.rglob("*") if p.is_file()}
    assert (out / "shim" / "datavault4dbt_duckdb_shim" / "NOTICE").is_file()
    marker = json.loads((out / MARKER).read_text(encoding="utf-8"))
    assert marker["datavault4dbt"] == "2.4.0" and not marker["drafts"]
    generate(load_model(lib / "model.toml"), out)
    again = {p.relative_to(out): p.read_bytes() for p in out.rglob("*") if p.is_file()}
    assert again == first
    generate(load_model(accept(lib, leave={"satellites": {"member_events"}})), out)
    assert not (out / "models/raw_vault/sat_member_events_v0.sql").exists()
    assert (out / "models/raw_vault/sat_member_members_v0.sql").exists()


def test_generate_refuses_a_directory_it_did_not_write(accepted, tmp_path):
    out = tmp_path / "mine"
    out.mkdir()
    (out / "notes.txt").write_text("not a generated project", encoding="utf-8")
    with pytest.raises(GenerateRefused, match="not empty"):
        generate(accepted, out)
    assert sorted(p.name for p in out.iterdir()) == ["notes.txt"]


def test_cli_generate(tmp_path, capsys):
    path = accept(tmp_path / "lib")
    out = tmp_path / "dbt"
    assert cli.main(["model", "generate", str(path), "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert re.search(r"from accepted elements\): 36 models", text)
    assert "left out" not in text  # the information marts are generated too (issue #41)
    draft = tmp_path / "draft"
    args = ["model", "generate", str(LIBRARY / "model.toml"), "--out", str(draft)]
    assert cli.main([*args, "--allow-drafts"]) == 0
    assert "a first look, from drafts" in capsys.readouterr().out


def test_seed_copies_the_sources_into_the_project(accepted, tmp_path):
    out = tmp_path / "dbt"
    done = generate(accepted, out, seed=True)
    assert done["seeds"] == 3
    for name in ("members", "events", "loans"):
        assert (out / "seeds" / f"{name}.csv").read_bytes() == (
            LIBRARY / f"{name}.csv"
        ).read_bytes()
    _, w = render(accepted, out, seed=True)
    seeds = {s["name"]: s["config"] for s in w.data["seeds/_seeds.yml"]["seeds"]}
    assert set(seeds) == {"members", "events", "loans"}
    for name, cfg in seeds.items():  # every column text, as read_csv's all_varchar
        header = (LIBRARY / f"{name}.csv").read_text(encoding="utf-8").splitlines()[0].split(",")
        assert cfg["column_types"] == {c: "VARCHAR" for c in header}
        assert cfg["meta"] == {
            "concilium": f"urn:concilium:model:library/source/{name}",
            "concilium_role": "seed",
        }
    (src,) = w.data["models/sources.yml"]["sources"]
    assert src["schema"] == "{{ target.schema }}"
    assert all("external_location" not in t.get("config", {}) for t in src["tables"])
    # dbt seeds before the models that read the seeded tables
    prep = (out / "models" / "staging" / "prep_members.sql").read_text(encoding="utf-8")
    assert "-- depends_on: {{ ref('members') }}" in prep
    assert "read_csv" not in "".join(w.files[f] for f in w.files if f.startswith("models/"))
    assert json.loads((out / MARKER).read_text(encoding="utf-8"))["seed"] is True
    # generating again without --seed removes the seeds
    generate(accepted, out)
    assert not (out / "seeds").exists() or not any((out / "seeds").iterdir())


def test_seed_needs_the_source_files(tmp_path):
    path = accept(tmp_path / "lib")
    (tmp_path / "lib" / "loans.csv").unlink()
    with pytest.raises(GenerateRefused) as e:
        generate(load_model(path), tmp_path / "dbt", seed=True)
    assert e.value.reasons[0].startswith("source 'loans': cannot read")
    assert not (tmp_path / "dbt").exists()
