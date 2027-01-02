import json

import pytest

from hive.security_workbench.deployment_readiness import deployment_catalogue, evaluate_deployment


@pytest.fixture
def observed():
    return {
        "client_arch": "arm64", "package_arch": "arm64", "package_kind": "windows_setup",
        "expected_sha256": "AB" * 32, "actual_sha256": "ab" * 32,
        "client_install": "installed", "client_launch": "ready", "server_profile": "linux_distribution",
        "server_os": "linux", "connection": "reachable", "authentication": "accepted",
        "authorization_before": "granted", "page_before": "available",
        "restart_confirmed": "observed",
        "instance_before": "26BF74A5-7A33-49AE-A2E4-22B120BD9634",
        "instance_after": "4718F177-20E1-4CCE-BC69-7950F3E11150",
        "authorization_after": "granted", "page_after": "available", "smoke_after": "passed",
    }


def test_manual_acceptance_never_implies_independent_execution(observed):
    original = dict(observed)
    result = evaluate_deployment(observed)
    assert observed == original
    assert result["status"] == "passed"
    assert result["source"] == "manual_observations" and result["independently_verified"] is False
    assert all(stage["status"] == "passed" for stage in result["stages"])
    assert observed["actual_sha256"] not in json.dumps(result)
    assert observed["instance_after"].lower() not in json.dumps(result).lower()


def test_missing_or_unknown_observation_never_passes(observed):
    assert all(row["status"] == "unknown" for row in evaluate_deployment({})["stages"])
    fields = deployment_catalogue()["fields"]
    assert {field["key"] for field in fields} == set(observed)
    for field in fields:
        partial = dict(observed)
        partial.pop(field["key"])
        expected = "passed" if field["key"] == "server_profile" else "unknown"
        assert evaluate_deployment(partial)["status"] == expected, field["key"]
        if field["kind"] == "choice":
            assert field["default"] == ("linux_distribution" if field["key"] == "server_profile" else "unknown")
            partial[field["key"]] = "unknown"
            assert evaluate_deployment(partial)["status"] == "unknown", field["key"]


@pytest.mark.parametrize(("patch", "stage", "code"), [
    ({"client_arch": "x64"}, "package", "architecture"),
    ({"package_kind": "archive"}, "package", "package_type"),
    ({"package_arch": "other"}, "package", "architecture"),
    ({"actual_sha256": "cd" * 32}, "integrity", "digest_mismatch"),
    ({"client_install": "failed"}, "client_install", "failed"),
    ({"client_launch": "failed"}, "client_launch", "failed"),
    ({"server_os": "windows"}, "server_os", "windows"),
    ({"connection": "unreachable"}, "connection", "unreachable"),
    ({"authentication": "denied"}, "authentication", "denied"),
    ({"authorization_before": "denied"}, "authorization_before", "denied"),
    ({"authorization_after": "expired"}, "authorization_after", "expired"),
    ({"page_before": "unavailable"}, "page_before", "unavailable"),
    ({"page_after": "unavailable"}, "page_after", "unavailable"),
    ({"smoke_after": "failed"}, "smoke_after", "failed"),
    ({"restart_confirmed": "not_observed"}, "restart", "restart_not_performed"),
    ({"instance_after": "26bf74a5-7a33-49ae-a2e4-22b120bd9634"}, "restart", "instance_unchanged"),
])
def test_known_failure_blocks_acceptance(observed, patch, stage, code):
    result = evaluate_deployment({**observed, **patch})
    assert result["status"] == "failed"
    row = next(row for row in result["stages"] if row["key"] == stage)
    assert row["status"] == "failed" and row["code"] == code and row["guidance"]


def test_denied_authorization_and_page_success_remain_independent():
    result = evaluate_deployment({"authorization_after": "denied", "page_after": "available"})
    assert result["status"] == "failed"
    rows = {row["key"]: row["status"] for row in result["stages"]}
    assert rows["authorization_after"] == "failed" and rows["page_after"] == "passed"
    assert rows["restart"] == "unknown"


@pytest.mark.parametrize(("profile", "server_os", "expected"), [
    (None, "linux", "passed"), (None, "windows", "failed"),
    ("linux_distribution", "windows", "failed"), ("native_hive", "linux", "passed"),
    ("native_hive", "windows", "passed"), ("unknown", "windows", "unknown"),
    ("native_hive", "other", "failed"), ("unknown", "other", "failed"),
])
def test_profile_selects_server_operating_systems(observed, profile, server_os, expected):
    observed.pop("server_profile")
    if profile is not None:
        observed["server_profile"] = profile
    result = evaluate_deployment({**observed, "server_os": server_os})
    assert result["status"] == expected
    assert next(row for row in result["stages"] if row["key"] == "server_os")["status"] == expected


def test_package_metadata_does_not_establish_installation_or_launch(observed):
    only_package = {key: observed[key] for key in ("client_arch", "package_arch", "package_kind", "expected_sha256", "actual_sha256")}
    result = evaluate_deployment(only_package)
    stages = {row["key"]: row["status"] for row in result["stages"]}
    assert stages["package"] == stages["integrity"] == "passed"
    assert stages["client_install"] == stages["client_launch"] == result["status"] == "unknown"


def test_distinct_processes_without_a_confirmed_restart_cannot_prove_recovery(observed):
    result = evaluate_deployment({**observed, "restart_confirmed": "unknown"})
    stage = next(row for row in result["stages"] if row["key"] == "restart")
    assert result["status"] == stage["status"] == "unknown"
    assert stage["code"] == "restart_unconfirmed"


@pytest.mark.parametrize("invalid", [
    [], {"password": "PRIVATE-MARKER"}, {"target_url": "PRIVATE-MARKER"}, {"prompt": "PRIVATE-MARKER"},
    {"status": "passed"}, {"independently_verified": True}, {"authentication": True},
    {"server_os": ["linux"]}, {"authorization_after": 200}, {"package_arch": "PRIVATE-MARKER"},
    {"expected_sha256": None}, {"actual_sha256": " " + "0" * 64},
    {"instance_before": "PRIVATE-MARKER"}, {"instance_after": "00000000-0000-0000-0000-000000000000"},
])
def test_malformed_or_extra_input_rejected_without_echo(invalid):
    with pytest.raises(ValueError) as error:
        evaluate_deployment(invalid)
    assert "PRIVATE-MARKER" not in str(error.value)


def test_external_mutation_cannot_change_catalogue_or_rules(observed):
    first = deployment_catalogue()
    first["fields"][0]["options"].clear()
    assert deployment_catalogue()["fields"][0]["options"]
    assert evaluate_deployment(observed)["status"] == "passed"
