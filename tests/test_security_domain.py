"""Security domain tests use a disposable real SQLite Store, never production data."""

import base64
import hashlib
import importlib
import io
import json
import time
import zipfile
from types import SimpleNamespace

import pytest

from hive.auth import Auth, SecretVault
from hive.store import AccessError, ConflictError, NotFoundError, Store


@pytest.fixture
def domain(tmp_path):
    # Assert a missing implementation as a meaningful red test, not collection failure.
    try:
        module = importlib.import_module("hive.security_workbench.service")
    except ModuleNotFoundError:
        pytest.fail("SecurityService must implement transaction-bound security projects")
    store = Store(tmp_path)
    auth = Auth(store)
    actor, _ = auth.register("security@example.com", "correct horse battery", "Security")
    grant = store.create(
        "grants",
        {"name": "Scoped", "tools": ["security.*"], "domains": ["example.com"], "revoked": False},
        actor,
    )
    runtime = SimpleNamespace(store=store, vault=SecretVault(tmp_path), data_dir=tmp_path)
    service = module.SecurityService(runtime)
    return service, actor, grant, auth


def body(grant, **changes):
    return {
        "name": "Website audit",
        "grant_id": grant["id"],
        "targets": [{"url": "https://example.com", "path_prefix": "/app"}],
        "allowed_checks": ["http.configuration"],
        **changes,
    }


def project(domain, **changes):
    service, actor, grant, _ = domain
    return service.create_project(actor, body(grant, **changes), "project")


def test_url_without_separate_prefix_preserves_its_path(domain):
    service, actor, grant, _ = domain
    saved = project(domain, targets=[{"url": "https://example.com/reports/weekly"}])
    assert saved["targets"] == [{"url": "https://example.com/", "path_prefix": "/reports/weekly", "include_subdomains": False}]
    service.add_asset(actor, saved["id"], {"url": "https://example.com/reports/weekly/current"}, "inside")
    with pytest.raises(AccessError):
        service.add_asset(actor, saved["id"], {"url": "https://example.com/reports/other"}, "outside")
    explicit = service.create_project(actor, body(grant, targets=[{"url": "https://example.com/reports", "path_prefix": "/"}]), "explicit")
    assert explicit["targets"][0]["path_prefix"] == "/"


def run(domain, project_id):
    service, actor, _, _ = domain
    asset = service.add_asset(actor, project_id, {"url": "https://example.com/app"}, "asset")
    created = service.create_run(
        actor, project_id, {"assets": [asset["id"]], "checks": ["http.configuration"]}, "run"
    )
    return created, asset


def activate_run(domain, snapshot):
    service, actor, _, _ = domain
    with service.repo.transaction() as c:
        current = service.get_run(actor, snapshot["id"], c=c)
        root = service.store._get(c, "tasks", current["task_id"], actor)
        service.store._update(c, root, actor, {"status": "running"})
        return service.store._update(c, current, actor, {"status": "running"})


def native_child(domain, snapshot):
    service, actor, _, _ = domain
    with service.repo.transaction() as c:
        return service.store._create(
            c,
            "tasks",
            {
                "title": "Native child",
                "status": "running",
                "lease_epoch": 7,
                "parent_id": snapshot["task_id"],
                "root_id": snapshot["task_id"],
                "security_project_id": snapshot["project_id"],
                "security_run_id": snapshot["id"],
                "security_generation": snapshot["generation"],
                "security_scope_digest": snapshot["scope_digest"],
            },
            actor,
            "private",
            None,
        )


def test_project_idempotency_payload_conflict_and_private_tenant_boundary(domain):
    service, actor, grant, auth = domain
    saved = project(domain)
    assert saved["scope"] == "private" and saved["kind"] == "security_projects"
    assert saved["id"] == service.create_project(actor, body(grant), "project")["id"]
    with pytest.raises(ConflictError):
        service.create_project(actor, body(grant, name="different"), "project")
    outsider, _ = auth.register("outside@example.com", "correct horse battery", "Outside")
    with pytest.raises((AccessError, NotFoundError)):
        service.project(outsider, saved["id"])
    assert service.list_projects(outsider) == []


@pytest.mark.parametrize(
    "targets",
    [
        [],
        [{"url": "https://*"}],
        [{"url": "file:///etc/passwd"}],
        [{"url": "http://127.0.0.1"}],
        [{"url": "http://10.1.1.1"}],
        [{"url": "https://user:pass@example.com"}],
        [{"url": "https://elsewhere.test"}],
    ],
)
def test_invalid_and_ungranted_targets_never_create_projects(domain, targets):
    service, actor, grant, _ = domain
    with pytest.raises((ValueError, AccessError)):
        service.create_project(actor, body(grant, targets=targets), "bad")
    assert service.list_projects(actor) == []


def test_project_cas_and_scope_revocation_fence_old_run(domain):
    service, actor, _, _ = domain
    saved = project(domain)
    created, asset = run(domain, saved["id"])
    task = service.store.get("tasks", created["task_id"], actor)
    assert task["engine"] == "security" and task["security_run_id"] == created["id"]
    assert task["security_project_id"] == saved["id"]
    assert task["security_scope_digest"] == created["scope_digest"]
    updated = service.update_project(
        actor,
        saved["id"],
        {"version": saved["version"], "targets": [{"url": "https://example.com", "path_prefix": "/other"}]},
        "edit",
    )
    with pytest.raises(ConflictError):
        service.update_project(actor, saved["id"], {"version": saved["version"], "name": "stale"}, "stale")
    with pytest.raises((AccessError, ConflictError)):
        service.admit_execution(actor, created, asset, "https://example.com/app")
    assert updated["version"] > saved["version"]


def test_revoked_or_nonsecurity_grant_cannot_execute(domain):
    service, actor, grant, _ = domain
    saved = project(domain)
    created, asset = run(domain, saved["id"])
    service.store.update("grants", grant["id"], actor, {"revoked": True}, grant["version"])
    with pytest.raises(AccessError):
        service.admit_execution(actor, created, asset)
    with pytest.raises(AccessError):
        service.create_run(actor, saved["id"], {}, "revoked")
    weak = service.store.create(
        "grants", {"name": "Read", "tools": ["web.read"], "domains": ["example.com"]}, actor
    )
    configured = service.create_project(actor, body(weak), "weak-project")
    with pytest.raises(AccessError):
        service.create_run(actor, configured["id"], {}, "weak-run")


def test_asset_normalization_dedup_is_project_local_and_path_bounded(domain):
    service, actor, grant, _ = domain
    saved = project(domain)
    first = service.add_asset(actor, saved["id"], {"url": "https://EXAMPLE.com:443/app#top"}, "one")
    second = service.add_asset(actor, saved["id"], {"url": "https://example.com/app"}, "two")
    assert first["id"] == second["id"] and first["asset_type"] == "url"
    with pytest.raises(AccessError):
        service.add_asset(actor, saved["id"], {"url": "https://example.com/application"}, "escape")
    other = service.create_project(actor, body(grant, name="Other"), "other")
    third = service.add_asset(actor, other["id"], {"url": first["url"]}, "three")
    assert third["id"] != first["id"]


def test_evidence_hash_immutable_redacted_and_bound_to_real_run_asset(domain):
    service, actor, _, _ = domain
    saved = project(domain)
    created, asset = run(domain, saved["id"])
    raw = json.dumps(
        {
            "request": {
                "url": "https://example.com/app?token=secret-token",
                "headers": {"Authorization": "Bearer credential", "Cookie": "sid=private"},
            },
            "response": {"headers": {"Set-Cookie": "session=private"}, "body": "account customer-data"},
        }
    )
    evidence = service.record_evidence(
        actor,
        saved["id"],
        {
            "run_id": created["id"],
            "asset_id": asset["id"],
            "check_id": "http.configuration",
            "evidence_type": "http_exchange",
            "content": raw,
            "media_type": "application/json",
        },
        "proof",
    )
    assert evidence["sha256"] == hashlib.sha256(raw.encode()).hexdigest()
    projection = json.dumps(evidence)
    assert all(
        value not in projection for value in ["secret-token", "credential", "sid=private", "customer-data"]
    )
    content = service.evidence_content(actor, evidence["id"])
    assert content == raw.encode()
    with pytest.raises(ConflictError):
        service.record_evidence(
            actor,
            saved["id"],
            {
                "run_id": created["id"],
                "asset_id": asset["id"],
                "check_id": "http.configuration",
                "content": "changed",
                "evidence_type": "http_exchange",
            },
            "proof",
        )
    with pytest.raises((AccessError, NotFoundError, ValueError)):
        service.record_evidence(
            actor,
            saved["id"],
            {
                "run_id": "forged",
                "asset_id": asset["id"],
                "content": "fake",
                "evidence_type": "http_exchange",
            },
            "forged",
        )


def test_finding_cannot_become_confirmed_from_text_or_static_candidate(domain):
    service, actor, _, _ = domain
    saved = project(domain)
    created, asset = run(domain, saved["id"])
    finding = service.create_finding(
        actor,
        saved["id"],
        {
            "title": "Candidate",
            "run_id": created["id"],
            "asset_id": asset["id"],
            "classification": "candidate",
            "severity": "info",
        },
        "finding",
    )
    with pytest.raises((ValueError, AccessError)):
        service.update_finding(
            actor,
            finding["id"],
            {"version": finding["version"], "status": "confirmed", "description": "I verified it"},
            "confirm",
        )
    assert service.get_finding(actor, finding["id"])["status"] == "open"


def test_coverage_comes_from_real_receipts_and_report_requires_current_access(domain):
    service, actor, _, _ = domain
    saved = project(domain)
    created, asset = run(domain, saved["id"])
    graph = service.coverage(actor, saved["id"])
    assert graph["summary"]["tested"] == 0
    service.record_check_result(
        actor,
        created["id"],
        asset["id"],
        "http.configuration",
        {"status": "blocked", "observations": [], "evidence": [], "metrics": {"requests": 0}},
        "receipt",
    )
    graph = service.coverage(actor, saved["id"])
    assert graph["summary"]["tested"] == 0 and graph["summary"]["blocked"] == 1
    report = service.create_report(actor, saved["id"], {}, "report")
    assert b"blocked" in service.report_content(actor, report["id"])
    service.update_project(actor, saved["id"], {"version": saved["version"], "status": "archived"}, "archive")
    assert service.report_content(actor, report["id"])


def test_har_import_redacts_values_and_rejects_cross_scope_entries_atomically(domain):
    service, actor, _, _ = domain
    saved = project(domain)
    payload = {
        "log": {
            "entries": [
                {
                    "request": {
                        "method": "GET",
                        "url": "https://example.com/app?token=secret",
                        "headers": [{"name": "Cookie", "value": "sid=secret"}],
                    },
                    "response": {"status": 200, "headers": [], "content": {"text": "private response"}},
                }
            ]
        }
    }
    imported = service.import_traffic(actor, saved["id"], {"har": payload}, "har")
    assert len(imported["traffic"]) == 1
    assert "secret" not in json.dumps(service.workspace(actor, saved["id"]))
    payload["log"]["entries"].append({"request": {"url": "https://other.test"}, "response": {}})
    with pytest.raises((ValueError, AccessError)):
        service.import_traffic(actor, saved["id"], {"har": payload}, "bad-har")
    assert len(service.workspace(actor, saved["id"])["traffic"]) == 1


def test_stopped_generation_cannot_commit_and_resume_preserves_prior_evidence(domain):
    service, actor, _, _ = domain
    saved = project(domain)
    created, asset = run(domain, saved["id"])
    stopped = service.stop_run(actor, created["id"], {"version": created["version"]}, "stop")
    assert stopped["status"] == "stopped" and stopped["generation"] == 2
    with pytest.raises(ConflictError):
        service.record_check_result(
            actor,
            created["id"],
            asset["id"],
            "http.configuration",
            {"status": "passed"},
            "late",
            generation=1,
        )
    resumed = service.resume_run(actor, created["id"], {"version": stopped["version"]}, "resume")
    assert resumed["status"] == "queued" and resumed["generation"] == 3
    with pytest.raises(ConflictError):
        service.admit_execution(actor, created, asset)
    receipt = service.record_check_result(
        actor,
        created["id"],
        asset["id"],
        "http.configuration",
        {"status": "blocked", "reason": "executor unavailable"},
        "new",
        generation=3,
    )
    assert receipt["reason"] == "executor unavailable"


def test_security_rules_are_bounded_and_changing_them_fences_execution(domain):
    service, actor, grant, _ = domain
    with pytest.raises(ValueError):
        service.create_project(actor, body(grant, rules={"requests_per_second": 10000}), "unbounded")
    saved = service.create_project(
        actor,
        body(grant, rules={"requests_per_second": 0.5, "timeout_seconds": 3, "max_response_bytes": 4096}),
        "bounded",
    )
    created, asset = run(domain, saved["id"])
    service.update_project(
        actor, saved["id"], {"version": saved["version"], "rules": {"requests_per_second": 0.25}}, "rules"
    )
    with pytest.raises(AccessError):
        service.admit_execution(actor, created, asset)


def test_fixed_lab_environment_never_accepts_user_target_or_lab_asset(domain):
    service, actor, grant, _ = domain
    saved = service.create_project(
        actor, body(grant, targets=[], environment="lab", allowed_checks=["lab.http_fixture"]), "lab"
    )
    with pytest.raises(AccessError):
        service.add_asset(actor, saved["id"], {"asset_type": "lab", "url": "http://localhost"}, "fake-lab")
    created = service.create_run(actor, saved["id"], {}, "lab-run")
    asset = service.list_assets(actor, saved["id"])[0]
    assert asset["platform_managed"] and asset["asset_type"] == "lab"
    service.admit_execution(actor, created, asset)
    with pytest.raises(AccessError):
        service.admit_execution(actor, created, asset, "http://127.0.0.1")


def test_source_project_uses_current_owned_import_and_snapshot_digest(domain):
    from hive.coding.service import CodingService

    service, actor, _, _ = domain
    grant = service.store.create(
        "grants", {"name": "Source", "tools": ["security.*", "coding.run"], "domains": []}, actor
    )
    coding = CodingService(service.store, service.vault, service.data_dir)
    service.runtime.tools = SimpleNamespace(coding=coding)
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as zipped:
        zipped.writestr("repository/main.py", "print('safe source')\n")
    source = coding.upload(actor, stream.getvalue(), "repo.zip", grant["id"])
    saved = service.create_project(
        actor,
        body(
            grant,
            targets=[],
            environment="source",
            source_ids=[source["id"]],
            allowed_checks=["source.static_candidates"],
        ),
        "source-project",
    )
    created = service.create_run(actor, saved["id"], {}, "source-run")
    asset = service.list_assets(actor, saved["id"])[0]
    allowed = service.read_source_for_check(actor, created, asset)
    assert allowed["sha256"] == source["sha256"]
    assert (allowed["directory"] / "main.py").exists()
    with pytest.raises(TimeoutError):
        service.read_source_for_check(actor, created, asset, deadline=time.monotonic() - 1)

    checkpoints = []

    def cancelled():
        checkpoints.append(True)
        if len(checkpoints) >= 3:
            raise ConflictError("cancelled during source prehash")

    with pytest.raises(ConflictError, match="cancelled during source prehash"):
        service.read_source_for_check(actor, created, asset, deadline=time.monotonic() + 10, cancel=cancelled)
    (allowed["directory"] / "main.py").write_text("print('changed')\n")
    with pytest.raises(ConflictError):
        service.read_source_for_check(actor, created, asset)


def test_assignment_company_department_binding_rechecked_on_every_read(domain):
    from hive.platform_v1.identity import IdentityService
    from hive.platform_v1.persistence import PlatformRepository
    from hive.security_workbench.access import readable

    service, actor, grant, _ = domain
    platform = PlatformRepository(service.store)
    service.store._security_platform_repository = platform
    organisation = IdentityService(platform).bootstrap(actor, {"company_name": "Test company"})
    assignment = organisation["assignment"]
    saved = service.create_project(actor, body(grant, assignment_id=assignment["id"]), "bound-project")
    created, _ = run(domain, saved["id"])
    created = activate_run(domain, created)
    with service.repo.trusted():
        artifact = service.store.create(
            "artifacts", {"type": "security receipt"}, actor, task_id=created["task_id"]
        )
    legacy_memory = {
        "kind": "memories",
        "id": "legacy-memory",
        "tenant_id": actor.tenant_id,
        "owner_id": actor.user_id,
        "scope": "private",
        "task_id": None,
        "source_task_ids": [created["task_id"]],
    }
    with service.store._read_snapshot() as c:
        assert readable(service.store, c, actor, artifact) is True
        assert readable(service.store, c, actor, legacy_memory) is True
    with platform.transaction() as c:
        platform.replace(
            c,
            "org_assignments",
            actor.tenant_id,
            assignment["id"],
            {**assignment, "status": "ended"},
            expected_version=assignment["data_version"],
        )
    with pytest.raises(AccessError):
        service.project(actor, saved["id"])
    with service.store._read_snapshot() as c:
        assert readable(service.store, c, actor, artifact) is False
        assert readable(service.store, c, actor, legacy_memory) is False
    assert service.list_projects(actor) == []


def test_har_import_produces_readonly_traffic_asset_for_real_coverage(domain):
    service, actor, grant, _ = domain
    saved = service.create_project(actor, body(grant, allowed_checks=["traffic.review"]), "traffic-project")
    imported = service.import_traffic(
        actor,
        saved["id"],
        {
            "har": {
                "log": {
                    "entries": [
                        {
                            "request": {"method": "GET", "url": "https://example.com/app"},
                            "response": {"status": 200, "content": {"text": "customer secret"}},
                        }
                    ]
                }
            }
        },
        "traffic",
    )
    assets = service.list_assets(actor, saved["id"])
    assert len(assets) == 1 and assets[0]["asset_type"] == "traffic"
    created = service.create_run(actor, saved["id"], {"assets": [assets[0]["id"]]}, "review-run")
    summary = service.read_traffic_for_check(actor, created, assets[0])
    assert len(summary["entries"]) == 1 and "customer secret" not in json.dumps(summary)
    assert imported["traffic"][0]["id"] == assets[0]["traffic_id"]


def test_no_secret_header_tuple_or_response_body_reaches_projection():
    from hive.security_workbench.evidence import redact

    value = redact({"headers": [("Authorization", "topsecret")], "response": {"body": "customer record"}})
    assert "topsecret" not in json.dumps(value)
    assert "customer record" not in json.dumps(value)


def test_environment_defaults_and_ordinary_rename_do_not_change_run_authority(domain):
    service, actor, grant, _ = domain
    lab = service.create_project(
        actor, {"name": "Fixed lab", "grant_id": grant["id"], "environment": "lab"}, "lab-default"
    )
    assert lab["allowed_checks"] == ["lab.http_fixture"]
    saved = project(domain)
    created, asset = run(domain, saved["id"])
    service.update_project(actor, saved["id"], {"version": saved["version"], "name": "Renamed"}, "rename")
    assert service.admit_execution(actor, created, asset)["project"]["name"] == "Renamed"
    receipt = service.record_check_result(
        actor, created["id"], asset["id"], "http.configuration", {"status": "passed"}, "stable-receipt"
    )
    assert receipt["receipt_key"] == "stable-receipt"
    assert service.workspace(actor, saved["id"])["checks"][0]["id"] == receipt["id"]


def test_readonly_security_grant_never_authorizes_a_network_check(domain):
    service, actor, _, _ = domain
    grant = service.store.create(
        "grants",
        {"name": "Read only", "tools": ["security.evidence.read"], "domains": ["example.com"]},
        actor,
    )
    saved = service.create_project(actor, body(grant), "read-only")
    with pytest.raises(AccessError):
        service.create_run(actor, saved["id"], {}, "execute")


def test_retest_has_distinct_root_and_evidence_without_copying_prior_confirmation(domain):
    service, actor, _, _ = domain
    saved = project(domain)
    created, asset = run(domain, saved["id"])
    service.record_check_result(
        actor,
        created["id"],
        asset["id"],
        "http.configuration",
        {
            "status": "observed",
            "observations": [{"title": "Header observation", "classification": "observation"}],
            "evidence": [{"content": "private response", "evidence_type": "http_exchange"}],
        },
        "original-proof",
    )
    retest = service.retest_run(actor, created["id"], {"version": created["version"]}, "retest")
    again = service.retest_run(actor, created["id"], {"version": created["version"]}, "retest")
    assert retest["id"] == again["id"] and retest["retest_of"] == created["id"]
    assert retest["task_id"] != created["task_id"]
    workspace = service.workspace(actor, saved["id"])
    assert all(proof["run_id"] != retest["id"] for proof in workspace["evidence"])
    assert all(finding["status"] == "open" for finding in workspace["findings"])


def test_security_writes_and_evidence_mutation_require_domain_authority(domain):
    from hive.security_workbench.access import check_create, check_update

    service, actor, _, _ = domain
    saved = project(domain)
    proof = service.record_evidence(
        actor, saved["id"], {"content": "sensitive", "evidence_type": "import"}, "evidence"
    )
    with service.store._transaction() as c:
        with pytest.raises(AccessError):
            check_create(service.store, c, "security_projects", {"name": "forged"}, actor, "private", None)
        with pytest.raises(AccessError):
            check_create(service.store, c, "tasks", {"engine": "security"}, actor, "private", None)
        with pytest.raises(AccessError):
            check_update(service.store, c, saved, actor, {"scope": "team"}, "team")
        with service.repo.trusted(), pytest.raises(AccessError):
            check_update(service.store, c, proof, actor, {"sha256": "0" * 64}, "private")
    # The capability is scoped to a context, not left enabled after a service call.
    with service.store._read_snapshot() as c, pytest.raises(AccessError):
        check_update(service.store, c, saved, actor, {"name": "forged"}, "private")


def test_concurrent_same_asset_and_project_idempotency_have_single_winner(domain):
    from concurrent.futures import ThreadPoolExecutor

    service, actor, grant, _ = domain
    with ThreadPoolExecutor(max_workers=4) as executor:
        projects = list(
            executor.map(lambda _: service.create_project(actor, body(grant), "concurrent"), range(4))
        )
    assert len({saved["id"] for saved in projects}) == 1
    saved = projects[0]
    with ThreadPoolExecutor(max_workers=4) as executor:
        assets = list(
            executor.map(
                lambda number: service.add_asset(
                    actor, saved["id"], {"url": "https://example.com/app"}, f"asset-{number}"
                ),
                range(4),
            )
        )
    assert len({asset["id"] for asset in assets}) == 1
    assert len(service.list_assets(actor, saved["id"])) == 1


def test_cross_project_evidence_and_run_asset_references_cannot_be_bound(domain):
    service, actor, grant, _ = domain
    first = project(domain)
    created, asset = run(domain, first["id"])
    proof = service.record_evidence(
        actor,
        first["id"],
        {
            "run_id": created["id"],
            "asset_id": asset["id"],
            "content": "private",
            "evidence_type": "http_exchange",
        },
        "proof",
    )
    second = service.create_project(actor, body(grant, name="Separate"), "separate")
    with pytest.raises(AccessError):
        service.create_finding(
            actor, second["id"], {"title": "Forged", "evidence_ids": [proof["id"]]}, "forged"
        )
    with pytest.raises(AccessError):
        service.create_run(actor, second["id"], {"assets": [asset["id"]]}, "foreign-asset")
    assert service.workspace(actor, second["id"])["findings"] == []


def test_receipt_failure_rolls_back_evidence_and_findings_together(domain):
    service, actor, _, _ = domain
    saved = project(domain)
    created, asset = run(domain, saved["id"])
    with pytest.raises(ValueError):
        service.record_check_result(
            actor,
            created["id"],
            asset["id"],
            "http.configuration",
            {
                "status": "observed",
                "observations": [{"title": "Forged confirmed", "classification": "vulnerability"}],
                "evidence": [{"content": "raw", "evidence_type": "http_exchange"}],
            },
            "bad-result",
        )
    workspace = service.workspace(actor, saved["id"])
    assert workspace["findings"] == workspace["evidence"] == workspace["checks"] == []


def test_encoded_response_bodies_never_reach_evidence_projection_or_report(domain):
    service, actor, _, _ = domain
    saved = project(domain)
    encoded = base64.b64encode(b"session_token=very-private-value").decode()
    raw = json.dumps(
        {
            "request": {"url": "https://example.com/app"},
            "response": {
                "body_base64": encoded,
                "raw_payload_base64": encoded,
                "content_b64": encoded,
                "response_body": "very-private-value",
            },
        }
    )
    proof = service.record_evidence(
        actor,
        saved["id"],
        {"content": raw, "evidence_type": "http_exchange", "media_type": "application/json"},
        "encoded",
    )
    assert encoded not in json.dumps(proof)
    assert "very-private-value" not in json.dumps(proof)
    assert service.evidence_content(actor, proof["id"]) == raw.encode()
    report = service.create_report(actor, saved["id"], {}, "encoded-report")
    assert encoded.encode() not in service.report_content(actor, report["id"])


def test_original_evidence_whitespace_is_not_normalized(domain):
    service, actor, _, _ = domain
    saved = project(domain)
    original = " \r\nrequest and response\t \r\n"
    proof = service.record_evidence(actor, saved["id"], {"content": original}, "exact-content")
    assert proof["sha256"] == hashlib.sha256(original.encode()).hexdigest()
    assert service.evidence_content(actor, proof["id"]) == original.encode()


def test_unrecognized_http_response_fields_do_not_expose_customer_payload(domain):
    service, actor, _, _ = domain
    saved = project(domain)
    raw = json.dumps(
        {
            "request": {"url": "https://example.com/app", "method": "GET", "arbitrary": "private customer"},
            "response": {"status": 200, "customer_record": {"full_name": "private customer"}},
        }
    )
    proof = service.record_evidence(
        actor, saved["id"], {"content": raw, "media_type": "application/json"}, "payload"
    )
    assert "private customer" not in json.dumps(proof)
    assert proof["projection"]["response"]["status"] == 200


def test_static_candidates_at_distinct_source_locations_are_distinct_findings(domain):
    service, actor, _, _ = domain
    saved = project(domain)
    created, asset = run(domain, saved["id"])
    service.record_check_result(
        actor,
        created["id"],
        asset["id"],
        "http.configuration",
        {
            "status": "observed",
            "observations": [
                {
                    "title": "Dynamic evaluation candidate",
                    "classification": "candidate",
                    "path": "one.py",
                    "line": 3,
                    "rule_id": "dynamic_eval",
                },
                {
                    "title": "Dynamic evaluation candidate",
                    "classification": "candidate",
                    "path": "two.py",
                    "line": 3,
                    "rule_id": "dynamic_eval",
                },
            ],
        },
        "locations",
    )
    findings = service.workspace(actor, saved["id"])["findings"]
    assert len(findings) == 2
    assert {finding["location"]["path"] for finding in findings} == {"one.py", "two.py"}


def test_old_native_child_is_fenced_after_run_resume_even_with_same_child_lease(domain):
    service, actor, _, _ = domain
    saved = project(domain)
    created, _ = run(domain, saved["id"])
    created = activate_run(domain, created)
    with service.repo.transaction() as c:
        child = service.store._create(
            c,
            "tasks",
            {
                "title": "Native child",
                "status": "running",
                "lease_epoch": 7,
                "parent_id": created["task_id"],
                "root_id": created["task_id"],
                "security_project_id": saved["id"],
                "security_run_id": created["id"],
                "security_generation": created["generation"],
                "security_scope_digest": created["scope_digest"],
            },
            actor,
            "private",
            None,
        )
    assert service.admit_task(actor, child, "security.check.execute")
    stopped = service.stop_run(actor, created["id"], {"version": created["version"]}, "stop-child")
    service.resume_run(actor, created["id"], {"version": stopped["version"]}, "resume-child")
    with pytest.raises((AccessError, ConflictError)):
        service.admit_task(actor, child, "security.check.execute")


def test_plain_store_cannot_create_or_mutate_security_task_artifacts(domain):
    from hive.security_workbench.access import check_create, check_update

    service, actor, _, _ = domain
    saved = project(domain)
    created, _ = run(domain, saved["id"])
    with service.store._transaction() as c, pytest.raises(AccessError):
        check_create(service.store, c, "artifacts", {"result": "fake"}, actor, "private", created["task_id"])
    activate_run(domain, created)
    with service.repo.trusted():
        artifact = service.store.create("artifacts", {"result": "actual"}, actor, task_id=created["task_id"])
    with service.store._transaction() as c, pytest.raises(AccessError):
        check_update(service.store, c, artifact, actor, {"result": "fake"}, "private")


def test_security_audit_objects_cannot_be_deleted_through_generic_storage(domain):
    from hive.security_workbench import access

    service, actor, _, _ = domain
    saved = project(domain)
    delete_guard = getattr(access, "check_delete", None)
    assert callable(delete_guard), "Security records need a generic Store deletion guard"
    with service.store._transaction() as c, pytest.raises(AccessError):
        delete_guard(service.store, c, actor, saved)


def test_retest_report_never_counts_old_run_receipts_as_current_coverage(domain):
    service, actor, _, _ = domain
    saved = project(domain)
    created, asset = run(domain, saved["id"])
    service.record_check_result(
        actor, created["id"], asset["id"], "http.configuration", {"status": "passed"}, "tested-original"
    )
    retest = service.retest_run(actor, created["id"], {}, "separate-retest")
    report = service.create_report(actor, saved["id"], {"run_id": retest["id"]}, "retest-report")
    snapshot = json.loads(service.report_content(actor, report["id"]))
    assert snapshot["coverage"]["summary"]["tested"] == 0
    assert snapshot["coverage"]["summary"]["unreviewed"] == 1
    assert snapshot["checks"] == []


def test_memory_source_task_bindings_cannot_bypass_read_or_write_protection(domain):
    from hive.security_workbench.access import check_create, check_delete, check_update, readable

    service, actor, _, _ = domain
    saved = project(domain)
    created, _ = run(domain, saved["id"])
    memory = {
        "kind": "memories",
        "id": "source-bound",
        "tenant_id": actor.tenant_id,
        "owner_id": actor.user_id,
        "scope": "private",
        "task_id": None,
        "source_task_ids": [created["task_id"]],
        "source_task_id": created["task_id"],
    }
    fields = {
        name: value
        for name, value in memory.items()
        if name not in {"kind", "id", "tenant_id", "owner_id", "scope", "task_id"}
    }
    with service.store._read_snapshot() as c:
        assert readable(service.store, c, actor, memory) is True
        with pytest.raises(AccessError):
            check_create(service.store, c, "memories", fields, actor, "private", None)
        with pytest.raises(AccessError):
            check_update(service.store, c, memory, actor, {"solution": "forged"}, "private")
        with pytest.raises(AccessError):
            check_delete(service.store, c, actor, memory)
        broken = {**memory, "source_task_ids": [created["task_id"], "nonexistent-source"]}
        assert readable(service.store, c, actor, broken) is False
        with service.repo.trusted(), pytest.raises(AccessError):
            check_create(
                service.store,
                c,
                "memories",
                {**fields, "source_task_ids": broken["source_task_ids"]},
                actor,
                "private",
                None,
            )
        with service.repo.trusted(), pytest.raises(AccessError):
            check_update(
                service.store, c, memory, actor, {"source_task_ids": [], "source_task_id": None}, "private"
            )


def test_admit_task_reads_callers_uncommitted_generation(domain):
    service, actor, _, _ = domain
    saved = project(domain)
    created, _ = run(domain, saved["id"])
    task = service.store.get("tasks", created["task_id"], actor)
    with service.repo.transaction() as c:
        assert service.admit_task(actor, task, c=c)
        current = service.get_run(actor, created["id"], c=c)
        service.store._update(c, current, actor, {"generation": current["generation"] + 1})
        current_task = service.store._get(c, "tasks", task["id"], actor)
        service.store._update(c, current_task, actor, {"security_generation": current["generation"] + 1})
        with pytest.raises(ConflictError):
            service.admit_task(actor, task, c=c)


@pytest.mark.parametrize("kind", ["artifacts", "decisions", "operations", "genes", "custom_derivatives"])
def test_trusted_derived_creation_rejects_old_child_generation_after_resume(domain, kind):
    service, actor, _, _ = domain
    saved = project(domain)
    created, _ = run(domain, saved["id"])
    active = activate_run(domain, created)
    child = native_child(domain, active)
    stopped = service.stop_run(actor, active["id"], {"version": active["version"]}, "stop-derived")
    resumed = service.resume_run(actor, active["id"], {"version": stopped["version"]}, "resume-derived")
    activate_run(domain, resumed)
    with service.repo.trusted(), pytest.raises((AccessError, ConflictError)):
        service.store.create(kind, {"summary": "late positive result"}, actor, task_id=child["id"])
    assert service.store.list(kind, actor, task_id=child["id"]) == []


def test_trusted_native_child_creation_cannot_use_old_parent_or_forge_fresh_generation(domain):
    service, actor, _, _ = domain
    saved = project(domain)
    created, _ = run(domain, saved["id"])
    active = activate_run(domain, created)
    child = native_child(domain, active)
    stopped = service.stop_run(actor, active["id"], {"version": active["version"]}, "stop-spawn")
    resumed = service.resume_run(actor, active["id"], {"version": stopped["version"]}, "resume-spawn")
    active = activate_run(domain, resumed)
    with service.repo.transaction() as c, pytest.raises((AccessError, ConflictError)):
        service.store._create(
            c,
            "tasks",
            {
                "title": "Forged fresh child",
                "status": "queued",
                "lease_epoch": 0,
                "parent_id": child["id"],
                "root_id": active["task_id"],
                "security_project_id": saved["id"],
                "security_run_id": active["id"],
                "security_generation": active["generation"],
                "security_scope_digest": active["scope_digest"],
            },
            actor,
            "private",
            None,
        )
    with service.repo.transaction() as c, pytest.raises((AccessError, ConflictError)):
        service.store._create(
            c,
            "tasks",
            {
                "title": "Old generation child",
                "status": "queued",
                "lease_epoch": 0,
                "parent_id": active["task_id"],
                "root_id": active["task_id"],
                "security_project_id": saved["id"],
                "security_run_id": active["id"],
                "security_generation": child["security_generation"],
                "security_scope_digest": active["scope_digest"],
            },
            actor,
            "private",
            None,
        )


def test_nonrunning_root_blocks_positive_outputs_but_stop_cleanup_still_commits(domain):
    service, actor, grant, _ = domain
    service.store.update("grants", grant["id"], actor, {"daily_tokens": None})
    saved = project(domain)
    created, _ = run(domain, saved["id"])
    with service.repo.trusted(), pytest.raises((AccessError, ConflictError)):
        service.store.create("artifacts", {"summary": "before claim"}, actor, task_id=created["task_id"])
    active = activate_run(domain, created)
    child = native_child(domain, active)
    with service.repo.trusted():
        operation = service.store.create(
            "operations", {"status": "started", "replay_safe": True}, actor, task_id=child["id"]
        )
        reservation = service.store.reserve_budget(
            actor, active["task_id"], grant["id"], "security-budget", 100, time.time() + 60
        )
    stopped = service.stop_run(actor, active["id"], {"version": active["version"]}, "stop-cleanup")
    with service.repo.transaction() as c:
        current = service.store._get(c, "tasks", child["id"], actor)
        service.store._update(c, current, actor, {"status": "paused", "lease_until": 0})
        current_operation = service.store._get(c, "operations", operation["id"], actor)
        service.store._update(c, current_operation, actor, {"status": "unknown", "error": "cancelled"})
    assert service.store.get("operations", operation["id"], actor)["status"] == "unknown"
    assert service.get_run(actor, stopped["id"])["status"] == "stopped"
    with service.repo.trusted():
        settled = service.store.settle_budget(actor, reservation["id"], 70)
    assert settled["status"] == "settled" and settled["actual_tokens"] == 70
    assert service.store.get("tasks", active["task_id"], actor)["tokens_reserved"] == 0


def test_unknown_native_operation_blocks_resume_without_creating_a_command(domain):
    service, actor, _, _ = domain
    saved = project(domain)
    created, asset = run(domain, saved["id"])
    active = activate_run(domain, created)
    child = native_child(domain, active)
    with service.repo.trusted():
        service.store.create(
            "operations",
            {
                "name": "security.check.execute",
                "operation_key": "uncertain",
                "status": "unknown",
                "replay_safe": False,
                "arguments": {"asset_id": asset["id"], "check_id": "http.configuration"},
            },
            actor,
            task_id=child["id"],
        )
    stopped = service.stop_run(actor, active["id"], {"version": active["version"]}, "stop-unknown")
    command_count = len(service.store.list("security_commands", actor))
    with pytest.raises(ConflictError, match="结果未确定"):
        service.resume_run(actor, active["id"], {"version": stopped["version"]}, "unsafe-resume")
    assert len(service.store.list("security_commands", actor)) == command_count
    assert service.get_run(actor, active["id"])["generation"] == stopped["generation"]


def test_fenced_model_receipt_preserves_bill_without_new_decision(domain):
    service, actor, _, _ = domain
    saved = project(domain)
    created, _ = run(domain, saved["id"])
    active = activate_run(domain, created)
    child = native_child(domain, active)
    service.stop_run(actor, active["id"], {"version": active["version"]}, "fence-model")
    with service.repo.trusted():
        receipt, _ = service.store.system_create_once(
            "operations",
            {
                "name": "provider.request",
                "operation_key": "fenced-model:retained",
                "status": "completed",
                "replay_safe": True,
                "execution_outcome": "retained_after_fence",
                "tokens": 70,
            },
            actor.tenant_id,
            actor.user_id,
            "fenced-model:retained",
            scope="private",
            task_id=child["id"],
        )
    assert receipt["tokens"] == 70 and receipt["scope"] == "private"
    assert service.store.list("decisions", actor, task_id=child["id"]) == []
    assert service.coverage(actor, saved["id"])["summary"]["tested"] == 0


def test_hive_finding_proposal_is_fenced_in_its_write_transaction(domain):
    service, actor, _, _ = domain
    saved = project(domain)
    created, asset = run(domain, saved["id"])
    active = activate_run(domain, created)
    old_child = native_child(domain, active)
    fields = {
        "title": "Native candidate",
        "classification": "candidate",
        "run_id": active["id"],
        "asset_id": asset["id"],
    }
    stopped = service.stop_run(actor, active["id"], {"version": active["version"]}, "stop-propose")
    resumed = service.resume_run(actor, active["id"], {"version": stopped["version"]}, "resume-propose")
    current = activate_run(domain, resumed)
    with pytest.raises((AccessError, ConflictError)):
        service.create_finding(actor, saved["id"], fields, "stale-propose", task=old_child)
    assert service.workspace(actor, saved["id"])["findings"] == []
    fresh_child = native_child(domain, current)
    finding = service.create_finding(actor, saved["id"], fields, "fresh-propose", task=fresh_child)
    assert finding["origin"] == "hive_proposal" and finding["source_task_id"] == fresh_child["id"]
    with pytest.raises(AccessError):
        service.create_finding(
            actor, saved["id"], {**fields, "run_id": None}, "unbound-propose", task=fresh_child
        )


def test_large_ordinary_memory_keeps_legacy_access_and_batches_source_discovery(domain):
    from hive.security_workbench.access import _memory_binding

    service, actor, _, _ = domain
    fields = {
        "problem": "ordinary history",
        "solution": "Retained method",
        "status": "active",
        "source_task_ids": [f"historical-{index}" for index in range(2000)],
    }
    observed_batches = []

    class ConnectionProbe:
        def __init__(self, connection):
            self.connection = connection

        def execute(self, statement, parameters=()):
            if "id IN (" in statement:
                observed_batches.append(len(parameters) - 1)
            return self.connection.execute(statement, parameters)

    with service.store._read_snapshot() as c:
        assert _memory_binding(service.store, ConnectionProbe(c), actor, fields) == (None, False)
    assert observed_batches == [400] * 5
    saved = service.store.create("memories", fields, actor)
    assert service.store.get("memories", saved["id"], actor)["solution"] == "Retained method"


@pytest.mark.parametrize("source_position", [500, 1999])
@pytest.mark.parametrize("all_sources_exist", [False, True])
def test_real_security_memory_source_after_first_500_entries_cannot_bypass_guards(
    domain, source_position, all_sources_exist
):
    from hive.security_workbench.access import check_create, readable

    service, actor, _, _ = domain
    saved = project(domain)
    created, _ = run(domain, saved["id"])
    ordinary = service.store.create("tasks", {"title": "Ordinary source", "status": "completed"}, actor)
    identifiers = (
        [ordinary["id"]] * 2000 if all_sources_exist else [f"historical-{index}" for index in range(2000)]
    )
    identifiers[source_position] = created["task_id"]
    memory = {
        "kind": "memories",
        "id": "long-source-card",
        "tenant_id": actor.tenant_id,
        "owner_id": actor.user_id,
        "scope": "private",
        "task_id": None,
        "source_task_ids": identifiers,
    }
    with service.store._read_snapshot() as c:
        assert readable(service.store, c, actor, memory) is all_sources_exist
        with pytest.raises(AccessError):
            check_create(
                service.store, c, "memories", {"source_task_ids": identifiers}, actor, "private", None
            )
        if not all_sources_exist:
            with service.repo.trusted(), pytest.raises(AccessError):
                check_create(
                    service.store, c, "memories", {"source_task_ids": identifiers}, actor, "private", None
                )


def test_project_cannot_move_old_evidence_between_two_current_department_assignments(domain):
    from hive.platform_v1.identity import IdentityService, today
    from hive.platform_v1.persistence import PlatformRepository

    service, actor, grant, _ = domain
    platform = PlatformRepository(service.store)
    service.store._security_platform_repository = platform
    initial = IdentityService(platform).bootstrap(actor, {"company_name": "Same company"})
    first_assignment = initial["assignment"]
    with platform.transaction() as c:
        department = platform.insert(
            c,
            "org_departments",
            actor.tenant_id,
            {
                "name": "Other department",
                "company_id": initial["company"]["id"],
                "parent_id": None,
                "systems": [],
                "active": True,
            },
            owner_id=actor.user_id,
        )
        position = platform.insert(
            c,
            "org_positions",
            actor.tenant_id,
            {
                "name": "Other position",
                "company_id": initial["company"]["id"],
                "dept_id": department["id"],
                "roles": initial["position"]["roles"],
                "active": True,
            },
            owner_id=actor.user_id,
        )
        second_assignment = platform.insert(
            c,
            "org_assignments",
            actor.tenant_id,
            {
                "user_id": actor.user_id,
                "company_id": initial["company"]["id"],
                "dept_id": department["id"],
                "position_id": position["id"],
                "kind": "secondary",
                "start": today(),
                "end": None,
                "status": "active",
            },
            owner_id=actor.user_id,
        )
    saved = service.create_project(
        actor, body(grant, assignment_id=first_assignment["id"]), "original-department"
    )
    proof = service.record_evidence(
        actor, saved["id"], {"content": "Original department private evidence"}, "department-proof"
    )
    second = service.create_project(
        actor, body(grant, assignment_id=second_assignment["id"]), "second-department"
    )
    assert saved["context"]["dept_id"] != second["context"]["dept_id"]
    with pytest.raises(AccessError, match="不能转移组织任职上下文"):
        service.update_project(
            actor,
            saved["id"],
            {"version": saved["version"], "assignment_id": second_assignment["id"]},
            "move-context",
        )
    with platform.transaction() as c:
        platform.replace(
            c,
            "org_assignments",
            actor.tenant_id,
            first_assignment["id"],
            {**first_assignment, "status": "ended"},
            expected_version=first_assignment["data_version"],
        )
    with pytest.raises(AccessError):
        service.get_evidence(actor, proof["id"])
    with pytest.raises(AccessError):
        service.evidence_content(actor, proof["id"])
    assert service.project(actor, second["id"])["context"]["assignment_id"] == second_assignment["id"]
