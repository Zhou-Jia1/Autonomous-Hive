"""Real-store assurance tests: no network, model or live workspace data."""

import hashlib
import hmac
import importlib
import json
from types import SimpleNamespace

import pytest

from hive.auth import Auth, SecretVault
from hive.store import AccessError, ConflictError, NotFoundError, Store


@pytest.fixture
def domain(tmp_path):
    try:
        module = importlib.import_module("hive.security_workbench.assurance")
    except ModuleNotFoundError:
        pytest.fail("AssuranceService must implement native graph and evidence-backed goal gates")
    from hive.security_workbench.service import SecurityService

    store = Store(tmp_path)
    auth = Auth(store)
    actor, _ = auth.register("assurance@example.com", "correct horse battery", "Assurance")
    grant = store.create(
        "grants", {"name": "Read only", "tools": ["security.*"], "domains": ["example.com"]}, actor
    )
    service = SecurityService(SimpleNamespace(store=store, vault=SecretVault(tmp_path), data_dir=tmp_path))
    project = service.create_project(
        actor,
        {
            "name": "Scoped",
            "grant_id": grant["id"],
            "targets": [{"url": "https://example.com", "path_prefix": "/app"}],
        },
        "project",
    )
    return SimpleNamespace(
        assurance=module.AssuranceService(service),
        service=service,
        store=store,
        auth=auth,
        actor=actor,
        project=project,
        grant=grant,
    )


def asset(d, path="/app", key="asset"):
    return d.service.add_asset(d.actor, d.project["id"], {"url": "https://example.com" + path}, key)


def run(d, key="run", assets=None):
    return d.service.create_run(d.actor, d.project["id"], {"assets": assets or []}, key)


def receipt(d, active, target, key="check", status="passed", content="sample"):
    return d.service.record_check_result(
        d.actor,
        active["id"],
        target["id"],
        "http.configuration",
        {
            "status": status,
            "evidence": [{"content": content, "evidence_type": "http_exchange"}],
            "observations": [{"title": "Recorded configuration", "classification": "observation"}],
        },
        key,
    )


def goal(d, **changes):
    return d.assurance.create_goal(
        d.actor,
        d.project["id"],
        {
            "title": "Read only configuration receipt",
            "criteria": [
                {
                    "id": "configuration",
                    "kind": "check_completed",
                    "check_id": "http.configuration",
                    "minimum_level": "L2",
                }
            ],
            **changes,
        },
        changes.get("title", "goal"),
    )


def test_graph_projects_real_receipt_lineage_and_deterministic_host_aggregation(domain):
    d = domain
    a, b = asset(d), asset(d, "/app/next", "second")
    active = run(d)
    saved = receipt(d, active, a)
    graph = d.assurance.graph(d.actor, d.project["id"])
    assert graph == d.assurance.graph(d.actor, d.project["id"])
    assert graph["hosts"][0]["hostname"] == "example.com"
    assert graph["hosts"][0]["asset_ids"] == sorted([a["id"], b["id"]])
    nodes = {node["id"]: node for node in graph["asset_graph"]["nodes"]}
    assert nodes[a["id"]]["type"] == "asset"
    assert nodes[saved["evidence_ids"][0]]["level"] == "L2"
    assert any(e["type"] == "evidence" and e["source"] == saved["id"] for e in graph["asset_graph"]["edges"])
    task_ids = {node["id"] for node in graph["task_graph"]["nodes"]}
    assert {active["id"], active["task_id"]} <= task_ids
    assert graph["coverage"]["summary"]["tested"] == 1
    assert "sample" not in str(graph)


def test_cross_project_proofs_and_private_boundaries_are_enforced(domain):
    d = domain
    proof = d.service.record_evidence(d.actor, d.project["id"], {"content": "private"}, "proof")
    other = d.service.create_project(
        d.actor,
        {
            "name": "Other",
            "grant_id": d.grant["id"],
            "targets": [{"url": "https://example.com"}],
        },
        "other",
    )
    with pytest.raises(AccessError):
        d.assurance.create_goal(
            d.actor,
            other["id"],
            {
                "title": "Foreign proof",
                "proof_ids": [proof["id"]],
                "criteria": [{"id": "proof", "kind": "evidence_present"}],
            },
            "foreign",
        )
    outsider, _ = d.auth.register("outsider@example.com", "correct horse battery", "Outsider")
    for method in (d.assurance.graph, d.assurance.goals):
        with pytest.raises((AccessError, NotFoundError)):
            method(outsider, d.project["id"])
    assert d.assurance.graph(d.actor, other["id"])["asset_graph"]["nodes"] == []


def test_goal_requires_real_receipts_and_run_gate_recomputes_current_state(domain):
    d = domain
    target = asset(d)
    active = run(d)
    saved = goal(d, run_id=active["id"])
    evaluated = d.assurance.evaluate_goal(d.actor, saved["id"], {"version": saved["version"]}, "eval")
    assert evaluated["status"] == "pending" and evaluated["level"] is None
    receipt(d, active, target)
    with d.service.repo.read() as c:
        gate = d.assurance.evaluate_run(c, d.actor, active)
    assert gate["status"] == "proved" and gate["goals"][0]["status"] == "proved"
    # Run gate is read only; stored evaluation deliberately remains pending until explicitly refreshed.
    assert d.assurance.goals(d.actor, d.project["id"])[0]["status"] == "pending"
    evaluated = d.assurance.evaluate_goal(d.actor, saved["id"], {"version": evaluated["version"]}, "eval2")
    assert evaluated["status"] == "proved" and evaluated["level"] == "L2"


def test_manual_claim_is_l1_only_and_cannot_satisfy_l2_or_l4(domain):
    d = domain
    proof = d.service.record_evidence(
        d.actor,
        d.project["id"],
        {
            "content": '{"level":"L4","proved":true}',
            "metadata": {"level": "L4", "origin": "verified_control"},
        },
        "manual",
    )
    saved = goal(
        d,
        proof_ids=[proof["id"]],
        criteria=[
            {"id": "manual", "kind": "evidence_present", "minimum_level": "L1"},
            {"id": "checked", "kind": "evidence_present", "minimum_level": "L2"},
            {"id": "exploit", "kind": "evidence_present", "minimum_level": "L4"},
        ],
    )
    result = d.assurance.evaluate_goal(d.actor, saved["id"], {"version": saved["version"]}, "eval")
    assert result["status"] == "blocked"
    criteria = {row["id"]: row for row in result["criterion_results"]}
    assert criteria["manual"]["status"] == "proved" and criteria["manual"]["level"] == "L1"
    assert criteria["checked"]["status"] != "proved"
    assert criteria["exploit"]["status"] == "blocked"


def test_failed_receipt_and_missing_archive_never_prove_goal(domain):
    d = domain
    target = asset(d)
    active = run(d)
    checked = receipt(d, active, target, status="failed")
    saved = goal(d)
    result = d.assurance.evaluate_goal(d.actor, saved["id"], {"version": saved["version"]}, "eval")
    assert result["status"] == "blocked"
    # Corrupt one disposable archive, without accessing any live evidence.
    proof = d.service.get_evidence(d.actor, checked["evidence_ids"][0])
    archived = next(d.service.archive.root.rglob(proof["sha256"] + ".sealed"))
    archived.write_text("corrupt", encoding="ascii")
    saved = goal(
        d,
        title="Archive check",
        proof_ids=[proof["id"]],
        criteria=[
            {"id": "artifact", "kind": "evidence_present", "minimum_level": "L1"},
        ],
    )
    result = d.assurance.evaluate_goal(d.actor, saved["id"], {"version": saved["version"]}, "eval-corrupt")
    assert result["status"] == "blocked"


def test_goal_versions_idempotency_and_protected_server_fields(domain):
    d = domain
    saved = goal(d)
    assert goal(d)["id"] == saved["id"]
    updated = d.assurance.update_goal(
        d.actor,
        saved["id"],
        {
            "version": saved["version"],
            "title": "Revised",
        },
        "update",
    )
    with pytest.raises(ConflictError):
        d.assurance.update_goal(
            d.actor, saved["id"], {"version": saved["version"], "title": "Stale"}, "stale"
        )
    with pytest.raises(ConflictError):
        d.assurance.evaluate_goal(d.actor, saved["id"], {"version": saved["version"]}, "eval-stale")
    assert updated["status"] == "pending"
    with pytest.raises(ValueError):
        d.assurance.update_goal(
            d.actor,
            saved["id"],
            {
                "version": updated["version"],
                "status": "proved",
                "level": "L4",
            },
            "forge",
        )
    with pytest.raises(AccessError):
        d.store.update(saved["kind"], saved["id"], d.actor, {"status": "proved"}, updated["version"])
    assert any(
        event["type"] == "security.goal.updated" for event in d.service.events(d.actor, d.project["id"])
    )


def test_goal_scope_preserves_committed_receipts_across_resume_generations(domain):
    d = domain
    target = asset(d)
    first = run(d)
    receipt(d, first, target)
    second = run(d, "run2")
    saved = goal(d, run_id=second["id"])
    result = d.assurance.evaluate_goal(d.actor, saved["id"], {"version": saved["version"]}, "eval")
    assert result["status"] == "pending"
    with d.service.repo.read() as c:
        assert d.assurance.evaluate_run(c, d.actor, first)["status"] == "proved"
    receipt(d, second, target, "check2")
    stopped = d.service.stop_run(d.actor, second["id"], {"version": second["version"]}, "stop")
    resumed = d.service.resume_run(d.actor, second["id"], {"version": stopped["version"]}, "resume")
    with d.service.repo.read() as c:
        assert d.assurance.evaluate_run(c, d.actor, resumed)["status"] == "proved"


def test_regression_snapshots_are_immutable_offline_and_missing_is_unknown(domain, monkeypatch):
    d = domain
    target = asset(d)
    first = run(d)
    checked = receipt(d, first, target)
    baseline = d.assurance.create_regression(d.actor, d.project["id"], {"run_id": first["id"]}, "base")
    baseline_text = str(baseline["snapshot"])
    second = run(d, "run2")
    monkeypatch.setattr(
        "socket.create_connection", lambda *args, **kwargs: pytest.fail("offline comparison network")
    )
    result = d.assurance.compare_regression(d.actor, baseline["id"], {"run_id": second["id"]}, "compare")
    assert result["offline"] is True and result["summary"]["unknown"] >= 1
    assert all(row["status"] != "fixed" for row in result["finding_changes"])
    assert result["check_changes"][0]["status"] == "unknown"
    assert str(baseline["snapshot"]) == baseline_text
    assert checked["id"] in baseline_text
    with pytest.raises(AccessError):
        d.store.update(baseline["kind"], baseline["id"], d.actor, {"snapshot": {}}, baseline["version"])
    repeated = d.assurance.compare_regression(d.actor, baseline["id"], {"run_id": second["id"]}, "compare")
    assert repeated["id"] == result["id"]


def test_regression_preserves_finding_metadata_and_does_not_promote_manual_fixed(domain):
    d = domain
    target = asset(d)
    active = run(d)
    checked = receipt(d, active, target)
    baseline = d.assurance.create_regression(d.actor, d.project["id"], {}, "base")
    finding = d.service.get_finding(d.actor, checked["finding_ids"][0])
    d.service.update_finding(
        d.actor,
        finding["id"],
        {
            "version": finding["version"],
            "status": "fixed",
            "reason": "operator statement",
        },
        "fixed",
    )
    result = d.assurance.compare_regression(d.actor, baseline["id"], {}, "compare")
    assert result["finding_changes"][0]["status"] == "metadata_changed"
    assert result["finding_changes"][0]["current"]["status"] == "fixed"
    assert result["finding_changes"][0]["verified_fixed"] is False
    assert baseline["snapshot"]["findings"][0]["status"] == "open"


def test_completion_requires_every_asset_not_one_successful_receipt(domain):
    d = domain
    first, second = asset(d), asset(d, "/app/unreviewed", "other-asset")
    active = run(d)
    receipt(d, active, first)
    saved = goal(d, run_id=active["id"])
    result = d.assurance.evaluate_goal(d.actor, saved["id"], {"version": saved["version"]}, "eval")
    assert result["status"] == "pending"
    receipt(d, active, second, "second-check")
    with d.service.repo.read() as c:
        assert d.assurance.evaluate_run(c, d.actor, active)["status"] == "proved"


def test_manual_evidence_named_like_verification_cannot_mint_l3(domain):
    d = domain
    proof = d.service.record_evidence(
        d.actor,
        d.project["id"],
        {
            "evidence_type": "security_verification_results",
            "content": '{"check_id":"payment.hmac","status":"verified_control","immutable":true}',
            "metadata": {"mode": "offline", "origin": "deterministic_offline_verification"},
        },
        "forgery",
    )
    saved = goal(
        d,
        proof_ids=[proof["id"]],
        criteria=[
            {
                "id": "offline",
                "kind": "verification_proved",
                "check_id": "payment.hmac",
                "minimum_level": "L3",
            },
        ],
    )
    result = d.assurance.evaluate_goal(d.actor, saved["id"], {"version": saved["version"]}, "eval")
    assert result["status"] != "proved" and result["level"] is None


def test_snapshot_and_compare_refs_cannot_cross_project_and_keys_are_payload_bound(domain):
    d = domain
    baseline = d.assurance.create_regression(d.actor, d.project["id"], {}, "base")
    assert d.assurance.create_regression(d.actor, d.project["id"], {}, "base")["id"] == baseline["id"]
    with pytest.raises(ConflictError):
        d.assurance.create_regression(d.actor, d.project["id"], {"title": "different"}, "base")
    other = d.service.create_project(
        d.actor,
        {
            "name": "Other",
            "grant_id": d.grant["id"],
            "targets": [{"url": "https://example.com"}],
        },
        "other",
    )
    foreign = d.service.create_run(d.actor, other["id"], {}, "foreign-run")
    with pytest.raises(AccessError):
        d.assurance.create_regression(d.actor, d.project["id"], {"run_id": foreign["id"]}, "foreign-base")
    with pytest.raises(AccessError):
        d.assurance.compare_regression(d.actor, baseline["id"], {"run_id": foreign["id"]}, "foreign-compare")


def test_l3_is_recomputed_from_real_offline_payment_receipt_and_bound_archive(domain):
    from hive.security_workbench.verification import VerificationService

    d = domain
    target = asset(d)
    active = run(d)
    sample = {
        "self_owned": True,
        "secret": "only-synthetic-key-123456",
        "payload": "local-only",
        "timestamp": 1700000000,
        "observed_at": 1700000002,
        "nonce": "local-assurance-1",
    }
    sample["signature"] = hmac.new(
        sample["secret"].encode(),
        f"{sample['timestamp']}.{sample['nonce']}.{sample['payload']}".encode(),
        hashlib.sha256,
    ).hexdigest()
    evidence = d.service.record_evidence(
        d.actor,
        d.project["id"],
        {
            "run_id": active["id"],
            "asset_id": target["id"],
            "content": json.dumps(sample),
            "evidence_type": "offline_verification_sample",
            "media_type": "application/json",
        },
        "payment-sample",
    )
    saved = goal(
        d,
        run_id=active["id"],
        proof_ids=[evidence["id"]],
        criteria=[
            {
                "id": "payment",
                "kind": "verification_proved",
                "check_id": "payment.hmac",
                "minimum_level": "L3",
            },
        ],
    )
    pending = d.assurance.evaluate_goal(d.actor, saved["id"], {"version": saved["version"]}, "not-verified")
    assert pending["status"] == "pending"
    VerificationService(d.service).verify(
        d.actor,
        d.project["id"],
        {
            "check_id": "payment.hmac",
            "evidence_id": evidence["id"],
        },
        "verify-payment",
    )
    proved = d.assurance.evaluate_goal(d.actor, saved["id"], {"version": pending["version"]}, "verified")
    assert proved["status"] == "proved" and proved["level"] == "L3"
    assert proved["criterion_results"][0]["proof_scope"] == "offline_supplied_sample_only"
    assert sample["secret"] not in str(proved) and sample["nonce"] not in str(proved)
    graph = d.assurance.graph(d.actor, d.project["id"])
    verification_nodes = [node for node in graph["asset_graph"]["nodes"] if node["type"] == "verification"]
    assert len(verification_nodes) == 1
    assert verification_nodes[0]["proof_scope"] == "offline_supplied_sample_only"
    assert any(
        edge["source"] == verification_nodes[0]["id"] and edge["target"] == evidence["id"]
        for edge in graph["asset_graph"]["edges"]
    )
    archived = next(d.service.archive.root.rglob(evidence["sha256"] + ".sealed"))
    archived.write_text("corrupt", encoding="ascii")
    with d.service.repo.read() as c:
        assert d.assurance.evaluate_run(c, d.actor, active)["status"] == "blocked"


def test_goal_event_and_command_commit_atomically(domain, monkeypatch):
    d = domain

    def reject_event(*args, **kwargs):
        raise RuntimeError("audit unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(d.assurance.repo, "event", reject_event)
        with pytest.raises(RuntimeError, match="audit unavailable"):
            goal(d)
    assert d.assurance.goals(d.actor, d.project["id"]) == []
    assert goal(d)["status"] == "pending"


def test_receipt_without_evidence_is_unknown_in_regression(domain):
    d = domain
    target = asset(d)
    active = run(d)
    d.service.record_check_result(
        d.actor,
        active["id"],
        target["id"],
        "http.configuration",
        {
            "status": "passed",
            "evidence": [],
        },
        "empty-check",
    )
    baseline = d.assurance.create_regression(d.actor, d.project["id"], {}, "baseline")
    comparison = d.assurance.compare_regression(d.actor, baseline["id"], {}, "compare")
    assert comparison["check_changes"][0]["status"] == "unknown"


def test_project_gate_aggregates_run_bindings_and_refreshes_current_evidence(domain):
    d = domain
    with d.service.repo.read() as c:
        assert d.assurance.evaluate_project(c, d.actor, d.project["id"]) == {"status": "proved", "goals": []}
    target = asset(d)
    first, second = run(d), run(d, "run-two")
    first_goal = goal(d, title="First run", run_id=first["id"])
    second_goal = goal(d, title="Second run", run_id=second["id"])
    receipt(d, first, target)
    with d.service.repo.read() as c:
        gate = d.assurance.evaluate_project(c, d.actor, d.project["id"])
    assert gate["status"] == "pending"
    results = {result["goal_id"]: result for result in gate["goals"]}
    assert results[first_goal["id"]]["status"] == "proved"
    assert results[second_goal["id"]]["status"] == "pending"
    receipt(d, second, target, "second-check")
    with d.service.repo.read() as c:
        assert d.assurance.evaluate_project(c, d.actor, d.project["id"])["status"] == "proved"
    # A project report can use the aggregate gate without inventing a run identifier.
    report = d.service.create_report(d.actor, d.project["id"], {}, "project-report")
    assert report["run_id"] is None


@pytest.mark.parametrize(
    "patch",
    [
        {"criteria": []},
        {"criteria": [{"id": "x", "kind": "check_completed"}]},
        {"criteria": [{"id": "x", "kind": "evidence_present"}, {"id": "x", "kind": "evidence_present"}]},
        {"criteria": [{"id": "x", "kind": "arbitrary_code"}]},
    ],
)
def test_goal_contract_rejects_unexecutable_or_ambiguous_criteria(domain, patch):
    with pytest.raises(ValueError):
        goal(domain, **patch)
