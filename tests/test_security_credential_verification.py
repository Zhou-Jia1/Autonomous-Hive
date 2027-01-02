"""Native credential-backed checks use synthetic samples and disposable SQLite only."""

import json
import time

import pytest
from test_security_verification import payment
from test_security_verification import verification as _verification

from hive.security_workbench.assurance import AssuranceService
from hive.security_workbench.credentials import CREDENTIALS, CredentialService
from hive.security_workbench.verification import PaymentSample
from hive.store import AccessError, ConflictError, NotFoundError

verification = _verification
SECRET = "synthetic-private-hmac-key-1234"


def credential(env, key="credential", **changes):
    _, service, actor, project, *_ = env
    return CredentialService(service).create(
        actor,
        project["id"],
        {"name": "Synthetic payment key", "kind": "hmac_key", "secret": SECRET, **changes},
        key,
    )


def sample_for(saved, **changes):
    sample = payment(**changes)
    sample.pop("secret")
    return {**sample, "credential_id": saved["id"]}


def verify(env, sample, key="verify"):
    checker, _, actor, project, *_ = env
    return checker.verify(actor, project["id"], {"check_id": "payment.hmac", "sample": sample}, key)


def revoke(env, saved):
    _, service, actor, *_ = env
    return CredentialService(service).revoke(
        actor,
        saved["id"],
        {"version": saved["version"], "reason": "Synthetic local rotation"},
        "revoke:" + saved["id"],
    )


def test_reference_only_sample_is_archived_without_injected_secret_and_binds_receipt_version(
    verification, monkeypatch
):
    checker, service, actor, project, *_ = verification
    saved = credential(verification)
    sample = sample_for(saved)
    fingerprints = []
    original_command = service.repo.command

    def command(c, actor, operation, resource_id, body, key):
        if operation == "verification.verify":
            fingerprints.append(body)
        return original_command(c, actor, operation, resource_id, body, key)

    monkeypatch.setattr(service.repo, "command", command)
    result = verify(verification, sample)
    assert result["status"] == "verified_control"
    assert result["credential_id"] == saved["id"] and result["credential_version"] == saved["version"]
    assert fingerprints[0]["credential_id"] == saved["id"]
    assert fingerprints[0]["credential_version"] == saved["version"]
    assert verify(verification, sample) == result
    assert len(checker.list_results(actor, project["id"])) == 1
    archived = json.loads(service.evidence_content(actor, result["evidence_ids"][0]))
    assert archived == sample and "secret" not in archived
    assert archived["credential_id"] == saved["id"]
    with service.repo.read() as c:
        assert checker.verify_receipt(c, actor, result) is True
        persisted = [dict(row) for row in c.execute("SELECT * FROM documents")]
        persisted += [dict(row) for row in c.execute("SELECT * FROM events")]
    assert SECRET not in json.dumps([result, fingerprints, persisted], ensure_ascii=False)
    assert all(SECRET.encode() not in path.read_bytes() for path in service.archive.root.rglob("*.sealed"))


def test_existing_evidence_reference_resolves_privately_without_archiving_an_injected_sample(verification):
    checker, service, actor, project, *_ = verification
    saved = credential(verification)
    sample = sample_for(saved)
    evidence = service.record_evidence(
        actor,
        project["id"],
        {
            "content": json.dumps(sample),
            "evidence_type": "offline_verification_sample",
            "media_type": "application/json",
        },
        "reference-evidence",
    )
    result = checker.verify(
        actor, project["id"], {"check_id": "payment.hmac", "evidence_id": evidence["id"]}, "verify-ref"
    )
    assert result["status"] == "verified_control" and result["evidence_ids"] == [evidence["id"]]
    assert len(list(service.archive.root.rglob("*.sealed"))) == 1
    assert json.loads(service.evidence_content(actor, evidence["id"])) == sample


@pytest.mark.parametrize("reference", ["", 7, True, [], "x" * 201])
def test_payment_credential_reference_is_strict_and_has_bounded_nonempty_id(verification, reference):
    checker, _, actor, project, *_ = verification
    sample = sample_for({"id": reference})
    with pytest.raises(ValueError):
        verify(verification, sample)
    assert checker.list_results(actor, project["id"]) == []
    schema = PaymentSample.model_json_schema()["properties"]["credential_id"]
    reference_schema = next(item for item in schema["anyOf"] if item["type"] == "string")
    assert reference_schema["minLength"] == 1 and reference_schema["maxLength"] == 200


def test_plaintext_and_reference_cannot_be_combined_or_echoed_in_validation_errors(verification):
    saved = credential(verification)
    with pytest.raises(ValueError) as error:
        verify(verification, {**sample_for(saved), "secret": SECRET})
    assert SECRET not in str(error.value)


def test_revoke_invalidates_receipt_and_denies_even_idempotent_replay(verification):
    checker, service, actor, project, *_ = verification
    saved = credential(verification)
    sample = sample_for(saved)
    first = verify(verification, sample)
    revoke(verification, saved)
    for key in ("verify", "new-after-revoke"):
        with pytest.raises(AccessError, match="撤销或过期"):
            verify(verification, sample, key)
    with service.repo.read() as c:
        assert checker.verify_receipt(c, actor, first) is False
    assert checker.list_results(actor, project["id"]) == [first]


def test_receipt_revalidation_uses_read_snapshot_without_audit_writes_or_nested_transaction(
    verification, monkeypatch
):
    checker, service, actor, project, *_ = verification
    saved = credential(verification)
    first = verify(verification, sample_for(saved))

    def unexpected_write(*args, **kwargs):
        pytest.fail("Receipt verification attempted admission locks, audit writes or a nested transaction")

    with service.repo.read() as c:
        before = c.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        c.execute("PRAGMA query_only=ON")
        with monkeypatch.context() as patch:
            for name in ("event", "admit", "lock", "transaction"):
                patch.setattr(service.repo, name, unexpected_write)
            assert checker.verify_receipt(c, actor, first) is True
        assert c.execute("SELECT COUNT(*) FROM events").fetchone()[0] == before
        # Suppressing audit never grants an untrusted caller plaintext access.
        with pytest.raises(AccessError, match="安全领域事务"):
            CredentialService(service).resolve(
                c, actor, project["id"], saved["id"], purpose="payment.hmac", audit=False
            )


def test_expired_credential_invalidates_receipt_and_idempotent_replay(verification, monkeypatch):
    from hive.security_workbench import credentials as module

    checker, service, actor, *_ = verification
    now = time.time()
    saved = credential(verification, expires_at=now + 100)
    sample = sample_for(saved)
    first = verify(verification, sample)
    monkeypatch.setattr(module.time, "time", lambda: now + 101)
    with service.repo.read() as c:
        assert checker.verify_receipt(c, actor, first) is False
    with pytest.raises(AccessError, match="撤销或过期"):
        verify(verification, sample)


def test_current_grant_is_rechecked_for_readonly_receipt_and_idempotent_replay(verification):
    checker, service, actor, _, grant, _ = verification
    saved = credential(verification)
    sample = sample_for(saved)
    first = verify(verification, sample)
    service.store.update("grants", grant["id"], actor, {"revoked": True}, grant["version"])
    with service.repo.read() as c:
        assert checker.verify_receipt(c, actor, first) is False
    with pytest.raises(AccessError):
        verify(verification, sample)


def test_credential_version_is_bound_even_when_key_bytes_remain_equal(verification):
    checker, service, actor, *_ = verification
    saved = credential(verification)
    sample = sample_for(saved)
    first = verify(verification, sample)
    with service.repo.transaction() as c:
        # Simulate a later internal version below the immutable public API.
        current = service.store.system_get(CREDENTIALS, saved["id"], actor.tenant_id)
        service.store._update(c, current, actor, {"name": "Synthetic later version"}, saved["version"])
    with service.repo.read() as c:
        assert checker.verify_receipt(c, actor, first) is False
    with pytest.raises(ConflictError):
        verify(verification, sample)


def test_aliasing_same_secret_or_revoking_original_reference_cannot_reset_nonce_history(verification):
    first_key = credential(verification)
    first = verify(verification, sample_for(first_key, key_id="first-label"))
    assert first["status"] == "verified_control"
    revoke(verification, first_key)
    alias = credential(verification, key="same-secret-alias")
    duplicate = verify(verification, sample_for(alias, key_id="new-label"), "aliased")
    assert duplicate["status"] == "candidate"
    assert {item["code"]: item["outcome"] for item in duplicate["checks"]}["nonce_replay"] == "fail"
    assert duplicate["replay_fingerprint"] == first["replay_fingerprint"]


@pytest.mark.parametrize("kind", ["api_key", "bearer", "password"])
def test_incompatible_registered_credential_kinds_cannot_sign_payments(verification, kind):
    saved = credential(verification, kind=kind)
    with pytest.raises(AccessError, match="类型"):
        verify(verification, sample_for(saved))


def test_cross_project_and_missing_references_are_denied_before_creating_evidence(verification):
    checker, service, actor, project, grant, _ = verification
    other = service.create_project(
        actor,
        {"name": "Other", "grant_id": grant["id"], "targets": [{"url": "https://example.com"}]},
        "other",
    )
    foreign = CredentialService(service).create(
        actor, other["id"], {"name": "Other key", "kind": "hmac_key", "secret": SECRET}, "other-key"
    )
    for saved, error in ((foreign, AccessError), ({"id": "missing-local-credential"}, NotFoundError)):
        with pytest.raises(error):
            verify(verification, sample_for(saved))
    assert checker.list_results(actor, project["id"]) == []
    assert list(service.archive.root.rglob("*.sealed")) == []


def test_l3_goal_fresh_revalidation_stops_proving_after_credential_revoke(verification):
    checker, service, actor, project, *_ = verification
    saved = credential(verification)
    receipt = verify(verification, sample_for(saved))
    assurance = AssuranceService(service)
    goal = assurance.create_goal(
        actor,
        project["id"],
        {
            "title": "Synthetic payment control",
            "proof_ids": receipt["evidence_ids"],
            "criteria": [
                {
                    "id": "hmac-control",
                    "kind": "verification_proved",
                    "check_id": "payment.hmac",
                    "minimum_level": "L3",
                }
            ],
        },
        "goal",
    )
    proved = assurance.evaluate_goal(actor, goal["id"], {"version": goal["version"]}, "proved")
    assert proved["status"] == "proved" and proved["level"] == "L3"
    revoke(verification, saved)
    with service.repo.read() as c:
        c.execute("PRAGMA query_only=ON")
        fresh = assurance.evaluate_project(c, actor, project["id"])
        assert checker.verify_receipt(c, actor, receipt) is False
    assert fresh["status"] != "proved"
    assert fresh["goals"][0]["level"] is None
    evaluated = assurance.evaluate_goal(actor, goal["id"], {"version": proved["version"]}, "revoked")
    assert evaluated["status"] != "proved" and evaluated["level"] is None
    assert evaluated["criterion_results"][0]["receipt_ids"] == []
