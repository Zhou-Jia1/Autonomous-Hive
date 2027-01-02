from copy import deepcopy

import pytest

from scripts.verify_feature_ledger import validate_ledger


def case(tmp_path):
    (tmp_path / "proof.txt").write_text("actual evidence", encoding="utf-8")
    baseline = {"features": [{"id": "X01-01", "module_id": "X01", "name": "功能", "layer": "基础"}]}
    ledger = {"schema_version": "1.0", "features": [{"id": "X01-01", "module_id": "X01", "name": "功能",
              "status": "partial", "evidence": ["proof.txt"], "remaining": ["移动端待验收"], "endpoints": ["api"]}]}
    return ledger, baseline


def test_partial_coverage_is_not_declared_complete(tmp_path):
    ledger, baseline = case(tmp_path)
    result = validate_ledger(ledger, baseline, tmp_path)
    assert result["total"] == 1 and result["status_counts"]["partial"] == 1
    assert result["all_features_verified"] is False


def test_completion_requires_evidence_and_no_remaining_conditions(tmp_path):
    ledger, baseline = case(tmp_path)
    ledger["features"][0]["status"] = "verified"
    with pytest.raises(ValueError):
        validate_ledger(ledger, baseline, tmp_path)
    ledger["features"][0]["remaining"] = []
    assert validate_ledger(ledger, baseline, tmp_path)["all_features_verified"] is True
    ledger["features"][0]["evidence"] = []
    with pytest.raises(ValueError):
        validate_ledger(ledger, baseline, tmp_path)


def test_missing_duplicate_or_renamed_feature_cannot_pass(tmp_path):
    ledger, baseline = case(tmp_path)
    bad = deepcopy(ledger)
    bad["features"] = []
    with pytest.raises(ValueError):
        validate_ledger(bad, baseline, tmp_path)
    bad = deepcopy(ledger)
    bad["features"].append(deepcopy(bad["features"][0]))
    with pytest.raises(ValueError):
        validate_ledger(bad, baseline, tmp_path)
    ledger["features"][0]["name"] = "替换为容易完成的目标"
    with pytest.raises(ValueError):
        validate_ledger(ledger, baseline, tmp_path)


def test_missing_evidence_or_out_of_scope_path_is_rejected(tmp_path):
    ledger, baseline = case(tmp_path)
    ledger["features"][0]["evidence"] = ["not-created.txt"]
    with pytest.raises(ValueError):
        validate_ledger(ledger, baseline, tmp_path)
    ledger["features"][0]["evidence"] = ["../proof.txt"]
    with pytest.raises(ValueError):
        validate_ledger(ledger, baseline, tmp_path)
