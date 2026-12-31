from pathlib import Path

import pytest

from concilium.build import BuildFailed, build


def test_build_reports_unaccepted_model_elements_before_generated_project_check(tmp_path):
    model = Path(__file__).parent.parent / "examples" / "invoices" / "model.toml"
    with pytest.raises(BuildFailed) as exc_info:
        build(model, db=tmp_path / "store.duckdb", dbt_dir=tmp_path / "not-generated")

    assert exc_info.value.step == "model acceptance"
    assert "29 elements are not yet accepted by a person" in str(exc_info.value)
    assert "source 'customers'" in str(exc_info.value)
    assert "source 'invoices'" in str(exc_info.value)
    assert "review the model and set accepted_by" in str(exc_info.value)
    assert "not a generated project" not in str(exc_info.value)
