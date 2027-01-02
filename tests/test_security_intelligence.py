"""Private advisory snapshots and literal correlations, using disposable SQLite only."""

import copy
import json
from types import SimpleNamespace

import pytest

from hive.auth import Auth, SecretVault
from hive.security_workbench.intelligence import IntelligenceService
from hive.security_workbench.service import SecurityService
from hive.store import AccessError, ConflictError, NotFoundError, Store


@pytest.fixture
def intel(tmp_path):
    store = Store(tmp_path)
    auth = Auth(store)
    actor, _ = auth.register("intelligence@example.com", "correct horse battery", "Intelligence owner")
    grant = store.create(
        "grants", {"name": "Metadata", "tools": ["security.*"], "domains": ["example.com"]}, actor
    )
    service = SecurityService(SimpleNamespace(store=store, vault=SecretVault(tmp_path), data_dir=tmp_path))
    project = service.create_project(actor, project_body(grant), "project")
    asset = service.add_asset(actor, project["id"], {"url": "https://example.com/app"}, "asset")
    return IntelligenceService(service), service, actor, project, asset, auth, grant


def project_body(grant):
    return {
        "name": "Advisory review",
        "grant_id": grant["id"],
        "targets": [{"url": "https://example.com"}],
        "allowed_checks": ["http.configuration"],
    }


def metadata(project, **changes):
    return {
        "project_version": project["version"],
        "source_type": "ghsa",
        "source_url": "https://github.com/advisories/GHSA-2345-6789-cfgh",
        "source_published_at": "2024-01-01T00:00:00Z",
        "source_modified_at": "2024-01-03T00:00:00Z",
        "records": [
            {
                "advisory_id": "CVE-2024-12345",
                "aliases": ["GHSA-2345-6789-cfgh"],
                "title": "Synthetic component metadata",
                "cwes": ["CWE-79"],
                "severity": "high",
                "published_at": "2024-01-01T00:00:00Z",
                "modified_at": "2024-01-02T00:00:00Z",
                "cvss": {"score": 7.5, "version": "3.1"},
                "affected": [{"ecosystem": "npm", "name": "example-component", "versions": ["1.2.3"]}],
            }
        ],
        **changes,
    }


def fingerprints(project, asset, **changes):
    return {
        "project_version": project["version"],
        "assets": [
            {
                "asset_id": asset["id"],
                "components": [
                    {"ecosystem": "npm", "name": "example-component", "version": "1.2.3", **changes}
                ],
            }
        ],
    }


def test_import_retains_unverified_private_snapshot_digest_and_timeline(intel):
    intelligence, service, actor, project, *_ = intel
    body = metadata(project)
    imported = intelligence.import_metadata(actor, project["id"], body, "original")
    assert imported["immutable"] and imported["scope"] == "private" and not imported["source_verified"]
    assert imported["provenance"] == "user_supplied_snapshot" and imported["source_version"] == 1
    assert imported["snapshot"]["records"] == body["records"] and len(imported["content_sha256"]) == 64
    workspace = intelligence.workspace(actor, project["id"])
    assert len(workspace["imports"]) == len(workspace["history"]) == len(workspace["advisories"]) == 1
    advisory = workspace["advisories"][0]
    assert advisory["advisory_id"] == "CVE-2024-12345" and not advisory["has_conflicts"]
    assert advisory["timeline"][0]["published_at"] == "2024-01-01T00:00:00Z"
    assert workspace["inventory"]["by_source_type"] == {"ghsa": 1}
    assert any(
        event["event_type"] == "security.intelligence.imported" for event in service.store.events(actor)
    )


def test_duplicate_then_newer_revision_preserves_every_snapshot(intel):
    intelligence, _, actor, project, *_ = intel
    original = intelligence.import_metadata(actor, project["id"], metadata(project), "original")
    duplicate = intelligence.import_metadata(actor, project["id"], metadata(project), "duplicate")
    assert duplicate["receipts"][0]["action"] == "duplicate" and duplicate["source_version"] == 2
    body = metadata(project)
    body["records"][0].update(title="Corrected title", modified_at="2024-01-03T00:00:00Z")
    updated = intelligence.import_metadata(actor, project["id"], body, "updated")
    assert updated["receipts"][0]["action"] == "updated"
    workspace = intelligence.workspace(actor, project["id"])
    assert workspace["imports"][0] == original
    assert workspace["advisories"][0]["sources"][0]["metadata"]["title"] == "Corrected title"
    assert [item["action"] for item in workspace["history"]] == ["created", "duplicate", "updated"]


def test_same_time_conflict_requires_later_revision_to_resolve(intel):
    intelligence, _, actor, project, asset, *_ = intel
    intelligence.import_metadata(actor, project["id"], metadata(project), "original")
    body = metadata(project)
    body["records"][0]["severity"] = "critical"
    receipt = intelligence.import_metadata(actor, project["id"], body, "dispute")
    assert receipt["receipts"][0]["action"] == "conflict_same_timestamp"
    advisory = intelligence.catalogue(actor, project["id"])["advisories"][0]
    assert advisory["has_conflicts"] and advisory["sources"][0]["metadata"]["severity"] == "high"
    body["records"][0]["modified_at"] = "2024-01-03T00:00:00Z"
    intelligence.import_metadata(actor, project["id"], body, "correction")
    advisory = intelligence.catalogue(actor, project["id"])["advisories"][0]
    assert not advisory["has_conflicts"] and len(advisory["timeline"]) == 3
    row = intelligence.match_assets(actor, project["id"], fingerprints(project, asset), "match")["results"][0]
    assert row["status"] == "metadata_match" and not row["confirmed_vulnerable"]


@pytest.mark.parametrize("fresh_metric", [False, True])
def test_older_advisory_never_overwrites_newer_metadata_even_with_fresh_metric(intel, fresh_metric):
    intelligence, _, actor, project, *_ = intel
    body = metadata(project)
    body["records"][0].update(title="Latest correction", modified_at="2024-01-03T00:00:00Z")
    intelligence.import_metadata(actor, project["id"], body, "latest")
    older = metadata(project, source_modified_at="2024-01-04T00:00:00Z")
    if fresh_metric:
        older["records"][0]["epss"] = {
            "score": 0.3,
            "as_of": "2024-01-04T00:00:00Z",
            "source_url": "https://api.first.org/data/v1/epss",
        }
    receipt = intelligence.import_metadata(actor, project["id"], older, "older")
    assert receipt["receipts"][0]["action"] == "ignored_older_source"
    assert (
        intelligence.catalogue(actor, project["id"])["advisories"][0]["sources"][0]["metadata"]["title"]
        == "Latest correction"
    )


def test_historical_metrics_have_independent_publication_dates(intel):
    intelligence, _, actor, project, *_ = intel
    body = metadata(project)
    record = body["records"][0]
    record["epss"] = {
        "score": 0.1,
        "as_of": "2024-01-02T00:00:00Z",
        "source_url": "https://api.first.org/data/v1/epss",
    }
    record["known_exploited"] = {
        "value": True,
        "as_of": "2024-01-02T00:00:00Z",
        "source_url": "https://www.cisa.gov/known-exploited-vulnerabilities-catalog",
    }
    intelligence.import_metadata(actor, project["id"], body, "day-one")
    record["epss"].update(score=0.2, as_of="2024-01-03T00:00:00Z")
    receipt = intelligence.import_metadata(actor, project["id"], body, "day-two")
    assert receipt["receipts"][0]["action"] == "updated"
    source = intelligence.catalogue(actor, project["id"])["advisories"][0]["sources"][0]
    assert source["metadata"]["epss"]["score"] == 0.2 and not source["source_verified"]
    assert source["metadata"]["modified_at"] == "2024-01-02T00:00:00Z"
    assert "current" not in json.dumps(source).lower()


def sourced_metric(name, as_of, value):
    return {
        "as_of": as_of,
        "source_url": "https://example.com/metric-source",
        "score" if name == "epss" else "value": value,
    }


@pytest.mark.parametrize("name", ["epss", "known_exploited"])
@pytest.mark.parametrize("advance", ["advisory", "other_metric"])
@pytest.mark.parametrize("switch_alias", [False, True])
def test_each_provided_metric_rejects_time_regression_even_when_other_fields_advance(
    intel, name, advance, switch_alias
):
    intelligence, service, actor, project, *_ = intel
    original = metadata(project, source_modified_at="2024-01-05T00:00:00Z")
    original["records"][0][name] = sourced_metric(
        name, "2024-01-03T00:00:00Z", 0.8 if name == "epss" else True
    )
    first = intelligence.import_metadata(actor, project["id"], original, "accepted-metric")
    previous = intelligence.catalogue(actor, project["id"])["advisories"][0]["sources"][0]
    stale = copy.deepcopy(original)
    record = stale["records"][0]
    record[name] = sourced_metric(name, "2024-01-02T00:00:00Z", 0.1 if name == "epss" else False)
    if advance == "advisory":
        record["modified_at"] = "2024-01-04T00:00:00Z"
    else:
        other = "known_exploited" if name == "epss" else "epss"
        record[other] = sourced_metric(
            other, "2024-01-04T00:00:00Z", True if other == "known_exploited" else 0.9
        )
    if switch_alias:
        record.update(advisory_id="GHSA-2345-6789-cfgh", aliases=["CVE-2024-12345"])
    receipt = intelligence.import_metadata(actor, project["id"], stale, "regressed-metric")
    assert receipt["receipts"][0]["action"] == "ignored_older_source"
    workspace = intelligence.workspace(actor, project["id"])
    assert workspace["advisories"][0]["sources"] == [previous]
    assert workspace["imports"][0] == first and workspace["imports"][1] == receipt
    assert receipt["snapshot"]["records"] == stale["records"] and receipt["source_version"] == 2
    assert workspace["history"][-1]["action"] == "ignored_older_source"
    assert workspace["history"][-1]["accepted_metadata_sha256"] == previous["metadata_sha256"]
    assert len(workspace["advisories"][0]["timeline"]) == 2
    restarted = IntelligenceService(SecurityService(service.runtime))
    assert restarted.import_metadata(actor, project["id"], stale, "regressed-metric") == receipt


@pytest.mark.parametrize("name", ["epss", "known_exploited"])
@pytest.mark.parametrize("missing", ["omitted", "null"])
def test_omitted_metric_is_unknown_instead_of_inventing_a_retained_value(intel, name, missing):
    intelligence, _, actor, project, *_ = intel
    original = metadata(project, source_modified_at="2024-01-05T00:00:00Z")
    original["records"][0][name] = sourced_metric(
        name, "2024-01-03T00:00:00Z", 0.8 if name == "epss" else True
    )
    intelligence.import_metadata(actor, project["id"], original, "accepted")
    revised = metadata(project, source_modified_at="2024-01-05T00:00:00Z")
    revised["records"][0]["modified_at"] = "2024-01-04T00:00:00Z"
    if missing == "null":
        revised["records"][0][name] = None
    receipt = intelligence.import_metadata(actor, project["id"], revised, "missing-metric")
    assert receipt["receipts"][0]["action"] == "updated"
    current = intelligence.catalogue(actor, project["id"])["advisories"][0]["sources"][0]["metadata"]
    assert current.get(name) is None
    assert (name in current) == (missing == "null")


@pytest.mark.parametrize("name,value", [("epss", 0.1), ("known_exploited", False)])
def test_newer_metric_may_lower_score_or_explicitly_declare_false(intel, name, value):
    intelligence, _, actor, project, *_ = intel
    body = metadata(project, source_modified_at="2024-01-05T00:00:00Z")
    body["records"][0][name] = sourced_metric(name, "2024-01-03T00:00:00Z", 0.8 if name == "epss" else True)
    intelligence.import_metadata(actor, project["id"], body, "accepted")
    body["records"][0][name] = sourced_metric(name, "2024-01-04T00:00:00Z", value)
    receipt = intelligence.import_metadata(actor, project["id"], body, "newer")
    assert receipt["receipts"][0]["action"] == "updated"
    current = intelligence.catalogue(actor, project["id"])["advisories"][0]["sources"][0]["metadata"][name]
    assert current["score" if name == "epss" else "value"] == value


@pytest.mark.parametrize("separate", ["source", "advisory"])
def test_metric_guard_does_not_compare_unrelated_sources_or_advisories(intel, separate):
    intelligence, _, actor, project, *_ = intel
    first = metadata(project, source_modified_at="2024-01-05T00:00:00Z")
    first["records"][0]["epss"] = sourced_metric("epss", "2024-01-04T00:00:00Z", 0.8)
    intelligence.import_metadata(actor, project["id"], first, "first")
    other = copy.deepcopy(first)
    other["records"][0]["epss"] = sourced_metric("epss", "2024-01-02T00:00:00Z", 0.1)
    if separate == "source":
        other["source_url"] = "https://example.com/other-source"
    else:
        other["records"][0].update(advisory_id="CVE-2024-54321", aliases=[])
    result = intelligence.import_metadata(actor, project["id"], other, "independent")
    assert result["receipts"][0]["action"] == "created"


def test_cve_ghsa_aliases_merge_without_title_or_publication_conflict(intel):
    intelligence, _, actor, project, *_ = intel
    intelligence.import_metadata(actor, project["id"], metadata(project), "cve")
    body = metadata(project, source_type="nvd", source_url="https://nvd.nist.gov/vuln/detail/CVE-2024-12345")
    body["records"][0].update(
        advisory_id="GHSA-2345-6789-cfgh",
        aliases=["CVE-2024-12345"],
        title="Alternate source title",
        published_at="2024-01-01T01:00:00Z",
    )
    intelligence.import_metadata(actor, project["id"], body, "ghsa")
    advisories = intelligence.catalogue(actor, project["id"])["advisories"]
    assert len(advisories) == 1 and advisories[0]["advisory_id"] == "CVE-2024-12345"
    assert advisories[0]["aliases"] == ["GHSA-2345-6789-cfgh"] and not advisories[0]["has_conflicts"]
    assert len(advisories[0]["sources"]) == len(advisories[0]["timeline"]) == 2


@pytest.mark.parametrize(
    "component,status,reason",
    [
        ({}, "metadata_match", "exact_component_and_version"),
        ({"version": None}, "unknown", "missing_component_version"),
        ({"version": "1.2.4"}, "unknown", "version_not_listed"),
        ({"ecosystem": "custom"}, "unknown", "unsupported_ecosystem"),
        ({"ecosystem": "pypi"}, "unknown", "no_component_metadata"),
        ({"name": "unrelated"}, "unknown", "no_component_metadata"),
    ],
)
def test_correlation_uses_only_structured_literal_component_versions(intel, component, status, reason):
    intelligence, service, actor, project, asset, *_ = intel
    intelligence.import_metadata(actor, project["id"], metadata(project), "import")
    receipt = intelligence.match_assets(
        actor, project["id"], fingerprints(project, asset, **component), "match"
    )
    row = receipt["results"][0]
    assert row["status"] == status and row["reason"] == reason and not row["confirmed_vulnerable"]
    assert row["fingerprint_provenance"] == "user_supplied_structured_metadata"
    assert receipt["immutable"] and len(receipt["catalogue_sha256"]) == 64
    assert service.store.list("security_findings", actor) == []


def test_ranges_are_retained_without_semver_evaluation(intel):
    intelligence, _, actor, project, asset, *_ = intel
    body = metadata(project)
    body["records"][0]["affected"][0] = {
        "ecosystem": "npm",
        "name": "example-component",
        "ranges": [{"scheme": "semver", "expression": ">=1 <2"}],
    }
    intelligence.import_metadata(actor, project["id"], body, "range")
    row = intelligence.match_assets(actor, project["id"], fingerprints(project, asset), "match")["results"][0]
    assert row["status"] == "potential" and row["reason"] == "range_not_evaluated"
    assert not row["confirmed_vulnerable"]


def test_conflicting_sources_never_silently_choose_positive_match(intel):
    intelligence, _, actor, project, asset, *_ = intel
    intelligence.import_metadata(actor, project["id"], metadata(project), "first-source")
    body = metadata(project, source_type="vendor", source_url="https://example.com/advisory")
    body["records"][0]["affected"][0]["versions"] = ["2.0.0"]
    intelligence.import_metadata(actor, project["id"], body, "other-source")
    advisory = intelligence.catalogue(actor, project["id"])["advisories"][0]
    assert advisory["has_conflicts"] and len(advisory["sources"]) == 2
    row = intelligence.match_assets(actor, project["id"], fingerprints(project, asset), "match")["results"][0]
    assert row["status"] == "potential" and row["reason"] == "conflicting_source_metadata"


def test_reinitialization_replays_exact_snapshot_after_later_source_change(intel):
    intelligence, service, actor, project, asset, *_ = intel
    body = metadata(project)
    imported = intelligence.import_metadata(actor, project["id"], body, "import")
    matched = intelligence.match_assets(actor, project["id"], fingerprints(project, asset), "match")
    later = metadata(project)
    later["records"][0].update(title="Later correction", modified_at="2024-01-03T00:00:00Z")
    intelligence.import_metadata(actor, project["id"], later, "later")
    restarted = IntelligenceService(SecurityService(service.runtime))
    assert restarted.import_metadata(actor, project["id"], body, "import") == imported
    assert restarted.match_assets(actor, project["id"], fingerprints(project, asset), "match") == matched
    with pytest.raises(ConflictError):
        restarted.import_metadata(actor, project["id"], later, "import")


def test_project_cas_and_actual_asset_binding_are_required(intel):
    intelligence, service, actor, project, asset, _, grant = intel
    other = service.create_project(actor, project_body(grant), "other")
    with pytest.raises(AccessError):
        intelligence.match_assets(actor, other["id"], fingerprints(other, asset), "cross-project")
    assert intelligence.workspace(actor, other["id"])["matches"] == []
    service.update_project(actor, project["id"], {"version": project["version"], "name": "Updated"}, "edit")
    with pytest.raises(ConflictError):
        intelligence.import_metadata(actor, project["id"], metadata(project), "stale-import")
    with pytest.raises(ConflictError):
        intelligence.match_assets(actor, project["id"], fingerprints(project, asset), "stale-match")


def test_current_owner_tenant_membership_and_grant_fence_replays(intel):
    intelligence, service, actor, project, asset, auth, grant = intel
    imported = intelligence.import_metadata(actor, project["id"], metadata(project), "import")
    teammate, _ = auth.register(
        "team-intel@example.com", "correct horse battery", "Teammate", invite_token=auth.invite(actor)
    )
    outsider, _ = auth.register("outside-intel@example.com", "correct horse battery", "Outsider")
    for other in (teammate, outsider):
        for operation in (intelligence.workspace, intelligence.catalogue):
            with pytest.raises((AccessError, NotFoundError)):
                operation(other, project["id"])
        with pytest.raises((AccessError, NotFoundError)):
            intelligence.import_metadata(other, project["id"], metadata(project), "import")
        with pytest.raises((AccessError, NotFoundError)):
            service.store.get(imported["kind"], imported["id"], other)
    service.store.update("grants", grant["id"], actor, {"revoked": True}, grant["version"])
    with pytest.raises(AccessError):
        intelligence.import_metadata(actor, project["id"], metadata(project), "import")
    with pytest.raises(AccessError):
        intelligence.match_assets(actor, project["id"], fingerprints(project, asset), "revoked")


def test_snapshots_are_immutable_and_generic_crud_cannot_forge_state(intel):
    intelligence, service, actor, project, *_ = intel
    snapshot = intelligence.import_metadata(actor, project["id"], metadata(project), "import")
    with pytest.raises(AccessError):
        service.store.update(snapshot["kind"], snapshot["id"], actor, {"snapshot": {}}, snapshot["version"])
    with pytest.raises(AccessError):
        service.store.delete(snapshot["kind"], snapshot["id"], actor)
    with pytest.raises(AccessError):
        service.store.create("security_intelligence_advisories", {"project_id": project["id"]}, actor)
    with pytest.raises(AccessError), service.repo.transaction() as c:
        service.store._update(c, snapshot, actor, {"snapshot": {}}, snapshot["version"])


@pytest.mark.parametrize(
    "change",
    [
        {"records": []},
        {"project_version": True},
        {"source_published_at": "2024-01-01"},
        {"source_published_at": "2099-01-01T00:00:00Z"},
        {"source_modified_at": "2023-12-01T00:00:00Z"},
        {"source_url": "https://user:secret@example.com/feed"},
        {"source_url": "https://example.com/feed?key=secret"},
        {"source_url": "https://example.com/feed#secret"},
        {"source_url": "file:///tmp/feed.json"},
    ],
)
def test_invalid_snapshot_envelopes_are_rejected_without_writes(intel, change):
    intelligence, _, actor, project, *_ = intel
    with pytest.raises(ValueError):
        intelligence.import_metadata(actor, project["id"], metadata(project, **change), "invalid")
    workspace = intelligence.workspace(actor, project["id"])
    assert workspace["imports"] == workspace["history"] == workspace["advisories"] == []


@pytest.mark.parametrize(
    "change",
    [
        {"advisory_id": "arbitrary positive label"},
        {"cwes": ["not-a-cwe"]},
        {"cvss": {"score": float("nan"), "version": "3.1"}},
        {"epss": {"score": 0.9}},
        {"known_exploited": True},
        {"unexpected_content": "forbidden extra data"},
        {"title": "x" * 301},
        {"title": "bad\u0000title"},
        {"modified_at": "2023-12-01T00:00:00Z"},
    ],
)
def test_invalid_or_unsourced_advisory_fields_are_rejected(intel, change):
    intelligence, _, actor, project, *_ = intel
    body = metadata(project)
    body["records"][0].update(change)
    with pytest.raises(ValueError):
        intelligence.import_metadata(actor, project["id"], body, "invalid")
    assert intelligence.workspace(actor, project["id"])["imports"] == []


@pytest.mark.parametrize("count", [2, 101])
def test_duplicate_and_overbound_record_batches_are_atomic(intel, count):
    intelligence, _, actor, project, *_ = intel
    body = metadata(project)
    body["records"] *= count
    with pytest.raises(ValueError):
        intelligence.import_metadata(actor, project["id"], body, "bad-batch")
    assert intelligence.workspace(actor, project["id"])["imports"] == []


@pytest.mark.parametrize("change", [{"version": ">=1.2.3"}, {"label": "arbitrary positive label"}])
def test_fingerprint_fields_cannot_supply_ranges_or_freeform_labels(intel, change):
    intelligence, _, actor, project, asset, *_ = intel
    with pytest.raises(ValueError):
        intelligence.match_assets(actor, project["id"], fingerprints(project, asset, **change), "invalid")
    assert intelligence.workspace(actor, project["id"])["matches"] == []


@pytest.mark.parametrize(
    "target,count", [("assets", 0), ("assets", 2), ("assets", 101), ("components", 0), ("components", 51)]
)
def test_fingerprint_batch_bounds_and_duplicates(intel, target, count):
    intelligence, _, actor, project, asset, *_ = intel
    body = fingerprints(project, asset)
    if target == "assets":
        body["assets"] *= count
    else:
        body["assets"][0]["components"] *= count
    with pytest.raises(ValueError):
        intelligence.match_assets(actor, project["id"], body, "invalid")
    assert intelligence.workspace(actor, project["id"])["matches"] == []


def test_failure_rolls_back_import_history_state_and_idempotency_command(intel, monkeypatch):
    intelligence, service, actor, project, *_ = intel
    original = service.repo.event

    def fail(*args, **kwargs):
        raise RuntimeError("injected event persistence failure")

    monkeypatch.setattr(service.repo, "event", fail)
    with pytest.raises(RuntimeError):
        intelligence.import_metadata(actor, project["id"], metadata(project), "retry")
    workspace = intelligence.workspace(actor, project["id"])
    assert workspace["imports"] == workspace["history"] == workspace["advisories"] == []
    monkeypatch.setattr(service.repo, "event", original)
    assert (
        intelligence.import_metadata(actor, project["id"], metadata(project), "retry")["source_version"] == 1
    )


def test_membership_authority_admission_precedes_project_lock(intel, monkeypatch):
    intelligence, service, actor, project, *_ = intel
    observed = []
    original_admit, original_lock, original_project = service.repo.admit, service.repo.lock, service.project

    def admit(*args):
        observed.append("admission")
        return original_admit(*args)

    def lock(c, principal, key):
        observed.append(key)
        return original_lock(c, principal, key)

    def project_read(*args, **kwargs):
        observed.append("project-read")
        return original_project(*args, **kwargs)

    monkeypatch.setattr(service.repo, "admit", admit)
    monkeypatch.setattr(service.repo, "lock", lock)
    monkeypatch.setattr(service, "project", project_read)
    intelligence.import_metadata(actor, project["id"], metadata(project), "ordered")
    assert observed[0] == "admission"
    assert observed.index("project:" + project["id"]) < observed.index("project-read")


def test_nonfirst_foreign_asset_rolls_back_all_correlations(intel):
    intelligence, service, actor, project, asset, _, grant = intel
    other = service.create_project(actor, project_body(grant), "other")
    foreign = service.add_asset(actor, other["id"], {"url": "https://example.com/other"}, "other-asset")
    body = fingerprints(project, asset)
    body["assets"].append(copy.deepcopy(body["assets"][0]))
    body["assets"][1]["asset_id"] = foreign["id"]
    with pytest.raises(AccessError):
        intelligence.match_assets(actor, project["id"], body, "cross-second")
    assert intelligence.workspace(actor, project["id"])["matches"] == []
