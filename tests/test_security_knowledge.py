"""Knowledge governance uses disposable SQLite, real evidence and the real vault."""

import copy
import importlib
import json
from types import SimpleNamespace

import pytest

from hive.auth import Auth, SecretVault
from hive.security_workbench.service import SecurityService
from hive.store import AccessError, ConflictError, NotFoundError, Store


@pytest.fixture
def knowledge(tmp_path):
    try:
        module = importlib.import_module("hive.security_workbench.knowledge")
    except ModuleNotFoundError:
        pytest.fail("KnowledgeService must implement reviewed data-only knowledge packs")
    store = Store(tmp_path)
    auth = Auth(store)
    actor, _ = auth.register("knowledge@example.com", "correct horse battery", "Knowledge owner")
    grant = store.create(
        "grants",
        {
            "name": "Knowledge test",
            "tools": ["security.*"],
            "domains": ["example.com"],
        },
        actor,
    )
    service = SecurityService(SimpleNamespace(store=store, vault=SecretVault(tmp_path), data_dir=tmp_path))
    project = service.create_project(
        actor,
        {
            "name": "Reviewed knowledge",
            "grant_id": grant["id"],
            "targets": [{"url": "https://example.com", "path_prefix": "/"}],
            "allowed_checks": ["http.configuration"],
        },
        "project",
    )
    evidence = service.record_evidence(
        actor,
        project["id"],
        {
            "evidence_type": "manual_observation",
            "content": "TLS response sample",
            "media_type": "text/plain",
        },
        "evidence",
    )
    return module.KnowledgeService(service), service, actor, project, evidence, auth, grant


def proposal_body(evidence, **changes):
    return {
        "name": "Transport review",
        "domain": "web",
        "summary": "Owner reviewed transport observations.",
        "entries": [
            {
                "title": "TLS observation",
                "summary": "Inspect certificate lifecycle and response policy.",
                "evidence_ids": [evidence["id"]],
            }
        ],
        **changes,
    }


def propose(knowledge, **changes):
    ks, _, actor, project, evidence, *_ = knowledge
    return ks.propose(actor, project["id"], proposal_body(evidence, **changes), changes.get("name", "draft"))


def review(ks, actor, proposal, decision, key=None):
    return ks.review(
        actor,
        proposal["id"],
        {
            "version": proposal["version"],
            "decision": decision,
            "reason": "Owner explicitly checked evidence and content.",
            "human_confirmed": True,
        },
        key or decision + proposal["id"],
    )


def publish(knowledge, **changes):
    ks, _, actor, *_ = knowledge
    draft = propose(knowledge, **changes)
    approved = review(ks, actor, draft, "approve")
    return review(ks, actor, approved, "publish")


def test_draft_and_approved_content_excluded_until_explicit_publication(knowledge):
    ks, _, actor, project, evidence, *_ = knowledge
    draft = propose(knowledge)
    assert draft["status"] == "draft"
    assert ks.search(actor, project["id"], "certificate")["results"] == []
    with pytest.raises(ConflictError):
        review(ks, actor, draft, "publish")
    approved = review(ks, actor, draft, "approve")
    assert ks.search(actor, project["id"], "certificate")["results"] == []
    published = review(ks, actor, approved, "publish")
    result = ks.search(actor, project["id"], "certificate")["results"][0]
    assert published["status"] == "published"
    assert result["provenance"]["proposal_id"] == published["id"]
    assert result["provenance"]["approval"]["reviewer_id"] == actor.user_id
    assert result["evidence"] == [{"id": evidence["id"], "sha256": evidence["sha256"]}]
    assert result["verification_status"] == "reviewed_summary"
    workspace = ks.workspace(actor, project["id"])
    assert workspace["review_policy"] == "explicit_private_owner_review"
    assert {row["id"] for row in workspace["taxonomy"]} == {
        "windows",
        "ci",
        "cloud",
        "java_dotnet",
        "network",
        "web",
    }


def test_review_requires_explicit_confirmation_and_version(knowledge):
    ks, _, actor, *_ = knowledge
    draft = propose(knowledge)
    with pytest.raises(ValueError):
        ks.review(
            actor,
            draft["id"],
            {"version": draft["version"], "decision": "approve", "reason": "checked"},
            "missing",
        )
    with pytest.raises(ValueError):
        ks.review(
            actor,
            draft["id"],
            {
                "version": draft["version"],
                "decision": "approve",
                "reason": "checked",
                "human_confirmed": False,
            },
            "false",
        )
    approved = review(ks, actor, draft, "approve")
    with pytest.raises(ConflictError):
        review(ks, actor, draft, "reject", "stale")
    assert approved["status"] == "approved"
    from hive.security_workbench.tools import DEFINITIONS

    assert not any(
        "knowledge" in item["name"]
        and any(action in item["name"] for action in ("approve", "review", "publish"))
        for item in DEFINITIONS
    )


def test_revoke_removes_retrieval_and_signed_export_immediately(knowledge):
    ks, _, actor, project, *_ = knowledge
    published = publish(knowledge)
    archive = ks.export_pack(actor, published["pack_id"])
    revoked = review(ks, actor, published, "revoke")
    assert revoked["status"] == "revoked"
    assert ks.search(actor, project["id"], "certificate")["results"] == []
    with pytest.raises(ConflictError):
        ks.export_pack(actor, published["pack_id"])
    with pytest.raises(ConflictError):
        ks.import_pack(actor, project["id"], {"archive": archive}, "stale-import")


def test_pack_versions_are_cas_bound_and_keep_immutable_history(knowledge):
    ks, _, actor, project, evidence, *_ = knowledge
    first = publish(knowledge)
    pack = ks.workspace(actor, project["id"])["packs"][0]
    second = propose(
        knowledge,
        name="Second revision",
        pack_id=pack["id"],
        base_version=pack["version"],
        summary="Corrected reviewed summary.",
    )
    rival = propose(knowledge, name="Concurrent revision", pack_id=pack["id"], base_version=pack["version"])
    second = review(ks, actor, review(ks, actor, second, "approve"), "publish")
    rival = review(ks, actor, rival, "approve")
    with pytest.raises(ConflictError):
        review(ks, actor, rival, "publish")
    workspace = ks.workspace(actor, project["id"])
    assert workspace["packs"][0]["version"] > pack["version"]
    versions = [item for item in workspace["history"] if item["action"] == "publish"]
    assert len(versions) == 2
    assert versions[0]["content"]["summary"] == proposal_body(evidence)["summary"]
    assert versions[1]["content"]["summary"] == "Corrected reviewed summary."
    review(ks, actor, first, "revoke")
    assert (
        ks.search(actor, project["id"], "certificate")["results"][0]["provenance"]["proposal_id"]
        == second["id"]
    )


def test_proposal_and_review_idempotency_audit_and_protected_crud(knowledge):
    ks, service, actor, project, evidence, *_ = knowledge
    draft = propose(knowledge)
    assert ks.propose(actor, project["id"], proposal_body(evidence), "draft")["id"] == draft["id"]
    with pytest.raises(ConflictError):
        ks.propose(actor, project["id"], proposal_body(evidence, name="changed"), "draft")
    approved = review(ks, actor, draft, "approve", "once")
    assert review(ks, actor, draft, "approve", "once")["id"] == approved["id"]
    with pytest.raises(ConflictError):
        review(ks, actor, draft, "reject", "once")
    events = service.store.events(actor)
    assert any(item["event_type"] == "security.knowledge.proposed" for item in events)
    assert any(item["event_type"] == "security.knowledge.approved" for item in events)
    with pytest.raises(AccessError):
        service.store.update(draft["kind"], draft["id"], actor, {"status": "published"}, approved["version"])
    with pytest.raises(AccessError):
        service.store.create(
            "security_knowledge_packs", {"project_id": project["id"], "status": "published"}, actor
        )


def test_same_team_other_owner_and_other_tenant_cannot_read_review_or_import(knowledge):
    ks, _, actor, project, _, auth, *_ = knowledge
    published = publish(knowledge)
    archive = ks.export_pack(actor, published["pack_id"])
    teammate, _ = auth.register(
        "team@example.com", "correct horse battery", "Team", invite_token=auth.invite(actor)
    )
    outsider, _ = auth.register("outside@example.com", "correct horse battery", "Outside")
    for other in (teammate, outsider):
        with pytest.raises((AccessError, NotFoundError)):
            ks.workspace(other, project["id"])
        with pytest.raises((AccessError, NotFoundError)):
            ks.search(other, project["id"], "certificate")
        with pytest.raises((AccessError, NotFoundError)):
            review(ks, other, published, "revoke")
        with pytest.raises((AccessError, NotFoundError)):
            ks.export_pack(other, published["pack_id"])
        with pytest.raises((AccessError, NotFoundError)):
            ks.import_pack(other, project["id"], {"archive": archive}, "steal")


def test_cross_project_references_and_archive_transfer_are_rejected(knowledge):
    ks, service, actor, _project, evidence, _, grant = knowledge
    other = service.create_project(
        actor,
        {
            "name": "Other",
            "grant_id": grant["id"],
            "targets": [{"url": "https://example.com"}],
            "allowed_checks": ["http.configuration"],
        },
        "other-project",
    )
    with pytest.raises(AccessError):
        ks.propose(actor, other["id"], proposal_body(evidence), "cross-evidence")
    published = publish(knowledge)
    archive = ks.export_pack(actor, published["pack_id"])
    with pytest.raises(AccessError):
        ks.import_pack(actor, other["id"], {"archive": archive}, "cross-archive")
    assert ks.workspace(actor, other["id"])["proposals"] == []


def test_signed_roundtrip_creates_draft_survives_service_restart_and_has_no_key(knowledge):
    ks, service, actor, project, *_ = knowledge
    published = publish(knowledge)
    archive = ks.export_pack(actor, published["pack_id"])
    assert archive["algorithm"] == "hmac-sha256"
    assert set(archive) == {"algorithm", "key_id", "manifest", "signature"}
    assert "private_key" not in json.dumps(archive) and "sealed" not in json.dumps(archive)
    restarted = type(ks)(service)
    draft = restarted.import_pack(actor, project["id"], {"archive": archive}, "import")
    assert draft["status"] == "draft" and draft["origin"]["source_pack_id"] == published["pack_id"]
    assert restarted.import_pack(actor, project["id"], {"archive": archive}, "import")["id"] == draft["id"]
    assert len(restarted.search(actor, project["id"], "certificate")["results"]) == 1


@pytest.mark.parametrize("field", ["summary", "summary_whitespace", "signature", "key_id", "source_version"])
def test_signature_tamper_is_rejected_without_records(knowledge, field):
    ks, _, actor, project, *_ = knowledge
    published = publish(knowledge)
    archive = copy.deepcopy(ks.export_pack(actor, published["pack_id"]))
    if field == "summary":
        archive["manifest"]["content"]["summary"] = "Tampered summary"
    elif field == "summary_whitespace":
        archive["manifest"]["content"]["summary"] += "\n"
    elif field == "source_version":
        archive["manifest"][field] += 1
    else:
        archive[field] = "0" * len(archive[field])
    before = len(ks.workspace(actor, project["id"])["proposals"])
    with pytest.raises((AccessError, ValueError)):
        ks.import_pack(actor, project["id"], {"archive": archive}, "tampered")
    assert len(ks.workspace(actor, project["id"])["proposals"]) == before


@pytest.mark.parametrize(
    "extra",
    [
        {"tools": [{"shell": "echo bad"}]},
        {"script": "bad"},
        {"url": "https://example.com/package.json"},
        {"rules": []},
    ],
)
def test_data_only_schema_rejects_executable_or_remote_loading_fields(knowledge, extra):
    ks, _, actor, project, evidence, *_ = knowledge
    with pytest.raises(ValueError):
        ks.propose(actor, project["id"], proposal_body(evidence, **extra), "executable")
    body = proposal_body(evidence)
    body["entries"][0].update(extra)
    with pytest.raises(ValueError):
        ks.propose(actor, project["id"], body, "nested-executable")


def test_archive_cannot_self_trust_or_add_executable_fields(knowledge):
    ks, _, actor, project, *_ = knowledge
    published = publish(knowledge)
    archive = ks.export_pack(actor, published["pack_id"])
    archive["public_key"] = "attacker-supplied-key"
    with pytest.raises(ValueError):
        ks.import_pack(actor, project["id"], {"archive": archive}, "self-trust")


def test_rejected_draft_never_becomes_searchable(knowledge):
    ks, _, actor, project, *_ = knowledge
    rejected = review(ks, actor, propose(knowledge), "reject")
    with pytest.raises(ConflictError):
        review(ks, actor, rejected, "approve")
    assert ks.search(actor, project["id"], "TLS")["results"] == []


def test_foreign_server_vault_cannot_validate_own_key_as_the_archive_signer(knowledge, tmp_path):
    ks, service, actor, project, *_ = knowledge
    published = publish(knowledge)
    archive = ks.export_pack(actor, published["pack_id"])
    service.vault = SecretVault(tmp_path / "different-server")
    with pytest.raises(AccessError):
        ks.import_pack(actor, project["id"], {"archive": archive}, "foreign-vault")


def test_superseded_archive_fails_even_with_a_valid_signature(knowledge):
    ks, _, actor, project, *_ = knowledge
    published = publish(knowledge)
    archive = ks.export_pack(actor, published["pack_id"])
    pack = ks.workspace(actor, project["id"])["packs"][0]
    publish(knowledge, name="Updated version", pack_id=pack["id"], base_version=pack["version"])
    with pytest.raises(ConflictError):
        ks.import_pack(actor, project["id"], {"archive": archive}, "old-valid-signature")


def test_fixed_classifier_uses_anchored_metadata_with_per_signal_cap(knowledge):
    ks, service, actor, project, *_ = knowledge
    references = []
    for index in range(5):
        item = service.record_evidence(
            actor,
            project["id"],
            {
                "content": "inert sample",
                "evidence_type": "metadata_sample",
                "metadata": {"technology": "Microsoft Windows Server"},
            },
            f"metadata-{index}",
        )
        references.append(item["id"])
    result = ks.classify(actor, project["id"], {"evidence_ids": references})
    assert result["rules_version"] == "technical-domains-v1"
    assert result["status"] == "candidate"
    assert result["knowledge_used"] is False
    candidate = next(item for item in result["candidates"] if item["domain"] == "windows")
    assert candidate["verification_status"] == "unverified_metadata_candidate"
    assert candidate["score"] == 40
    assert candidate["signals"][0]["score"] == candidate["signals"][0]["cap"] == 40
    assert {item["id"] for item in candidate["signals"][0]["evidence"]} == set(references)


def test_classifier_ignores_drafts_bodies_and_unknown_metadata(knowledge):
    ks, service, actor, project, evidence, *_ = knowledge
    propose(knowledge, summary="Windows Linux Azure AWS .NET Jenkins")
    hidden = service.record_evidence(
        actor,
        project["id"],
        {
            "content": "Windows Azure .NET Jenkins",
            "evidence_type": "plain_text",
            "metadata": {"arbitrary_text": "Windows Azure .NET Jenkins"},
        },
        "hidden-body",
    )
    result = ks.classify(actor, project["id"], {"evidence_ids": [evidence["id"], hidden["id"]]})
    assert result["status"] == "unknown" and result["candidates"] == []


@pytest.mark.parametrize(
    "domain,technology",
    [
        ("windows", "Windows"),
        ("ci", "Jenkins"),
        ("cloud", "Kubernetes"),
        ("java_dotnet", "ASP.NET"),
        ("network", "TLS"),
        ("web", "GraphQL"),
    ],
)
def test_classifier_covers_each_technical_domain_as_candidates(knowledge, domain, technology):
    ks, service, actor, project, *_ = knowledge
    item = service.record_evidence(
        actor,
        project["id"],
        {
            "content": "sample",
            "metadata": {"technology": technology},
        },
        "technical-domain",
    )
    result = ks.classify(actor, project["id"], {"evidence_ids": [item["id"]]})
    assert result["candidates"][0]["domain"] == domain


def test_classifier_rejects_cross_project_and_caller_supplied_rule_changes(knowledge):
    ks, service, actor, _project, evidence, _, grant = knowledge
    other = service.create_project(
        actor,
        {
            "name": "Other classification",
            "grant_id": grant["id"],
            "targets": [{"url": "https://example.com"}],
            "allowed_checks": ["http.configuration"],
        },
        "classifier-other",
    )
    with pytest.raises(AccessError):
        ks.classify(actor, other["id"], {"evidence_ids": [evidence["id"]]})
    with pytest.raises(ValueError):
        ks.classify(actor, other["id"], {"evidence_ids": [evidence["id"]], "weights": {"windows": 100}})
