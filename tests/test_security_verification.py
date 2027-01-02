"""Offline verification uses disposable stores and synthetic, self-owned samples."""

import base64
import hashlib
import hmac
import importlib
import json
from types import SimpleNamespace

import pytest

from hive.auth import Auth, SecretVault
from hive.store import AccessError, ConflictError, NotFoundError, Store


@pytest.fixture
def verification(tmp_path):
    try:
        module = importlib.import_module("hive.security_workbench.verification")
    except ModuleNotFoundError:
        pytest.fail("VerificationService must implement defensive offline sample validation")
    service_module = importlib.import_module("hive.security_workbench.service")
    store = Store(tmp_path)
    auth = Auth(store)
    actor, _ = auth.register("offline@example.com", "correct horse battery", "Offline")
    grant = store.create(
        "grants", {"name": "Synthetic", "tools": ["security.*"], "domains": ["example.com"]}, actor
    )
    service = service_module.SecurityService(
        SimpleNamespace(store=store, vault=SecretVault(tmp_path), data_dir=tmp_path)
    )
    project = service.create_project(
        actor,
        {"name": "Offline", "grant_id": grant["id"], "targets": [{"url": "https://example.com"}]},
        "project",
    )
    return module.VerificationService(service), service, actor, project, grant, auth


def verify(env, check_id, sample, key="verify"):
    checker, _, actor, project, _, _ = env
    return checker.verify(actor, project["id"], {"check_id": check_id, "sample": sample}, key)


def payment(**changes):
    sample = {
        "self_owned": True,
        "payload": '{"synthetic_order":"local-only","amount_minor":1250,"currency":"USD"}',
        "secret": "synthetic-private-hmac-key-1234",
        "timestamp": 1700000000,
        "observed_at": 1700000010,
        "nonce": "synthetic-nonce-1",
        "amount_minor": 1250,
        "expected_amount_minor": 1250,
        "currency": "USD",
        "expected_currency": "USD",
    }
    sample.update(changes)
    message = f"{sample['timestamp']}.{sample['nonce']}.{sample['payload']}".encode()
    sample.setdefault("signature", hmac.new(sample["secret"].encode(), message, hashlib.sha256).hexdigest())
    return sample


def jwt(header, payload):
    def part(value):
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    return f"{part(header)}.{part(payload)}.c3ludGhldGlj"


def test_catalogue_declares_real_offline_schemas_and_unavailable_live_capabilities(verification):
    checker, _, actor, project, _, _ = verification
    catalogue = checker.catalogue(actor, project["id"])
    assert catalogue["mode"] == "offline"
    assert {entry["id"] for entry in catalogue["checks"]} == {
        "access.comparison",
        "jwt.configuration",
        "cors.matrix",
        "graphql.exposure",
        "upload.policy",
        "payment.hmac",
    }
    assert all(entry["sample_schema"]["additionalProperties"] is False for entry in catalogue["checks"])
    assert catalogue["network_requests"] == 0


@pytest.mark.parametrize(
    "check_id,sample",
    [
        ("access.comparison", {}),
        ("jwt.configuration", {}),
        ("cors.matrix", {}),
        ("graphql.exposure", {}),
        ("upload.policy", {}),
        ("payment.hmac", {"self_owned": True}),
    ],
)
def test_missing_observations_return_unknown_instead_of_success(verification, check_id, sample):
    result = verify(verification, check_id, sample)
    assert result["status"] == "unknown"
    assert result["immutable"] is True
    assert result["scope"] == "private"
    assert result["mode"] == "offline"
    assert result["evidence_ids"]
    assert result["limitations"]


def test_access_matching_responses_are_only_candidates_and_identity_data_is_omitted(verification):
    sample = {
        "observations": [
            {
                "identity": "synthetic-owner",
                "endpoint": "/invoices?token=private",
                "status": 200,
                "response_sha256": "a" * 64,
                "expected_access": "allow",
            },
            {
                "identity": "synthetic-outsider",
                "endpoint": "/invoices?token=private",
                "status": 200,
                "response_sha256": "a" * 64,
                "expected_access": "deny",
            },
        ]
    }
    result = verify(verification, "access.comparison", sample)
    assert result["status"] == "candidate"
    assert result["proof_scope"] == "offline_supplied_sample_only"
    output = json.dumps(result)
    assert all(value not in output for value in ["synthetic-owner", "synthetic-outsider", "token=private"])
    sample["observations"] = sample["observations"][:1]
    assert verify(verification, "access.comparison", sample, "single")["status"] == "unknown"


def test_jwt_reports_structural_risks_without_claiming_signature_authenticity(verification):
    token = jwt({"alg": "none"}, {"sub": "synthetic-private-subject"})
    result = verify(verification, "jwt.configuration", {"token": token, "allowed_algorithms": ["none"]})
    assert result["status"] == "candidate"
    assert "synthetic-private-subject" not in json.dumps(result)
    assert token not in json.dumps(result)
    assert verify(verification, "jwt.configuration", {"token": "malformed"}, "bad")["status"] == "unknown"
    safe_shape = verify(
        verification,
        "jwt.configuration",
        {"token": jwt({"alg": "HS256"}, {"exp": 2000000000}), "allowed_algorithms": ["HS256"]},
        "signed",
    )
    assert safe_shape["status"] == "unknown"  # No signature/key validation was performed.


def test_cors_uses_captured_browser_matrix_and_does_not_probe_origins(verification):
    sample = {
        "trusted_origins": ["https://trusted.example"],
        "exchanges": [
            {"origin": "https://other.example", "credentials": True, "status": 200, "response_headers": {}}
        ],
    }
    assert verify(verification, "cors.matrix", sample)["status"] == "verified_control"
    sample["exchanges"][0]["response_headers"] = {
        "Access-Control-Allow-Origin": "https://other.example",
        "Access-Control-Allow-Credentials": "true",
    }
    assert verify(verification, "cors.matrix", sample, "allowed")["status"] == "candidate"
    sample["exchanges"][0]["response_headers"]["Access-Control-Allow-Origin"] = "*"
    wildcard = verify(verification, "cors.matrix", sample, "wildcard")
    assert wildcard["status"] == "candidate"
    assert any(check["code"] == "wildcard_credentials_configuration" for check in wildcard["checks"])


def test_graphql_schema_alone_is_unknown_and_recorded_anonymous_introspection_is_candidate(verification):
    assert (
        verify(verification, "graphql.exposure", {"schema": "type Query { public: String }"})["status"]
        == "unknown"
    )
    result = verify(
        verification,
        "graphql.exposure",
        {
            "unauthenticated": True,
            "introspection_response": {"data": {"__schema": {"types": [{"name": "SyntheticPrivateType"}]}}},
        },
        "exposure",
    )
    assert result["status"] == "candidate"
    assert "SyntheticPrivateType" not in json.dumps(result)


def test_upload_validates_metadata_against_policy_without_accepting_executable_content(verification):
    sample = {
        "filename": "synthetic.png",
        "declared_media_type": "image/png",
        "detected_media_type": "image/png",
        "size_bytes": 120,
        "policy": {
            "allowed_extensions": [".png"],
            "allowed_media_types": ["image/png"],
            "max_bytes": 1000,
            "serve_as_attachment": True,
            "execution_disabled": True,
        },
    }
    assert verify(verification, "upload.policy", sample)["status"] == "verified_control"
    sample["filename"] = "synthetic.png.exe"
    assert verify(verification, "upload.policy", sample, "extension")["status"] == "candidate"
    sample["payload"] = "never execute"
    with pytest.raises(ValueError):
        verify(verification, "upload.policy", sample, "payload")


def test_payment_signature_window_replay_and_idempotency_are_local_and_durable(verification):
    sample = payment()
    first = verify(verification, "payment.hmac", sample)
    assert first["status"] == "verified_control"
    assert verify(verification, "payment.hmac", sample)["id"] == first["id"]
    duplicate = verify(verification, "payment.hmac", sample, "repeat")
    assert duplicate["status"] == "candidate"
    assert {check["code"]: check["outcome"] for check in duplicate["checks"]}["nonce_replay"] == "fail"
    checker, service, actor, project, _, _ = verification
    assert [item["id"] for item in checker.list_results(actor, project["id"])] == [
        first["id"],
        duplicate["id"],
    ]
    with service.repo.read() as c:
        assert checker.verify_receipt(c, actor, first)
        assert checker.verify_receipt(c, actor, duplicate)


@pytest.mark.parametrize(
    "changes,code",
    [
        ({"signature": "0" * 64}, "hmac_sha256"),
        ({"observed_at": 1700001000}, "timestamp_window"),
        ({"timestamp": 1700001000}, "timestamp_window"),
        ({"expected_amount_minor": 1251}, "amount_match"),
        ({"expected_currency": "EUR"}, "currency_match"),
    ],
)
def test_payment_failures_never_become_verified_controls(verification, changes, code):
    result = verify(verification, "payment.hmac", payment(**changes))
    assert result["status"] == "candidate"
    assert {check["code"]: check["outcome"] for check in result["checks"]}[code] == "fail"


def test_payment_amount_comparison_is_bound_to_signed_payload(verification):
    sample = payment(payload='{"amount_minor":9999}', amount_minor=1250)
    result = verify(verification, "payment.hmac", sample)
    assert result["status"] == "candidate"
    assert {check["code"]: check["outcome"] for check in result["checks"]}["signed_amount_match"] == "fail"


def test_secrets_and_raw_samples_exist_only_in_encrypted_archive(verification):
    sample = payment()
    result = verify(verification, "payment.hmac", sample)
    _, service, actor, _, _, _ = verification
    with service.repo.read() as c:
        persisted = " ".join(str(tuple(row)) for row in c.execute("SELECT * FROM documents"))
        persisted += " ".join(str(tuple(row)) for row in c.execute("SELECT * FROM events"))
    assert all(
        value not in persisted + json.dumps(result)
        for value in [sample["secret"], sample["nonce"], sample["payload"]]
    )
    assert all(
        sample["secret"].encode() not in path.read_bytes() for path in service.archive.root.rglob("*.sealed")
    )
    evidence = service.get_evidence(actor, result["evidence_ids"][0])
    assert evidence["projection"].get("body") == "[BODY OMITTED]"
    assert json.loads(service.evidence_content(actor, evidence["id"])) == sample


def test_references_are_loaded_privately_and_cannot_cross_projects(verification):
    checker, service, actor, project, grant, _ = verification
    evidence = service.record_evidence(
        actor,
        project["id"],
        {
            "content": json.dumps(payment()),
            "evidence_type": "offline_verification_sample",
            "media_type": "application/json",
        },
        "import",
    )
    result = checker.verify(
        actor, project["id"], {"check_id": "payment.hmac", "evidence_id": evidence["id"]}, "ref"
    )
    assert result["status"] == "verified_control" and result["evidence_ids"] == [evidence["id"]]
    other = service.create_project(
        actor,
        {"name": "Other", "grant_id": grant["id"], "targets": [{"url": "https://example.com"}]},
        "other",
    )
    with pytest.raises(AccessError):
        checker.verify(
            actor, other["id"], {"check_id": "payment.hmac", "evidence_id": evidence["id"]}, "cross"
        )


def test_private_receipts_current_authority_and_generic_crud_are_enforced(verification):
    checker, service, actor, project, grant, auth = verification
    result = verify(verification, "payment.hmac", payment())
    outsider, _ = auth.register("outside@example.com", "correct horse battery", "Outside")
    for action in [checker.catalogue, checker.list_results]:
        with pytest.raises((AccessError, NotFoundError)):
            action(outsider, project["id"])
    with pytest.raises(AccessError):
        service.store.update(
            result["kind"], result["id"], actor, {"status": "verified_control"}, result["version"]
        )
    with pytest.raises(AccessError):
        service.store.create(
            result["kind"], {"project_id": project["id"], "status": "verified_control"}, actor
        )
    service.store.update("grants", grant["id"], actor, {"revoked": True}, grant["version"])
    with pytest.raises(AccessError):
        verify(verification, "payment.hmac", payment())  # Even idempotent replay rechecks current authority.


@pytest.mark.parametrize(
    "body",
    [
        {"check_id": "live.exploit", "sample": {}},
        {"check_id": "jwt.configuration"},
        {"check_id": "jwt.configuration", "sample": {}, "evidence_id": "two-inputs"},
        {"check_id": "payment.hmac", "sample": {"self_owned": False, "secret": "no-plaintext-error"}},
        {"check_id": "jwt.configuration", "sample": {}, "command": "never run"},
    ],
)
def test_strict_input_validation_rejects_unknown_execution_fields_without_leaking_samples(verification, body):
    checker, _, actor, project, _, _ = verification
    with pytest.raises(ValueError) as error:
        checker.verify(actor, project["id"], body, "invalid")
    assert "no-plaintext-error" not in str(error.value)
    assert checker.list_results(actor, project["id"]) == []


def test_receipt_evidence_integrity_is_rechecked_and_audit_is_atomic(verification, monkeypatch):
    checker, service, actor, project, _, _ = verification
    first = verify(verification, "payment.hmac", payment())
    evidence = service.get_evidence(actor, first["evidence_ids"][0])
    paths = list(service.archive.root.rglob(evidence["sha256"] + ".sealed"))
    paths[0].write_text("corrupted", encoding="ascii")
    with service.repo.read() as c:
        assert checker.verify_receipt(c, actor, first) is False
    count_before = len(checker.list_results(actor, project["id"]))

    def fail_event(*args, **kwargs):
        raise RuntimeError("synthetic audit failure")

    monkeypatch.setattr(service.repo, "event", fail_event)
    with pytest.raises(RuntimeError):
        verify(verification, "jwt.configuration", {"token": "synthetic"}, "atomic")
    assert len(checker.list_results(actor, project["id"])) == count_before


def test_unsigned_key_label_cannot_reset_payment_replay_journal(verification):
    sample = payment(key_id="synthetic-first-label")
    assert verify(verification, "payment.hmac", sample)["status"] == "verified_control"
    sample["key_id"] = "synthetic-new-label"
    assert verify(verification, "payment.hmac", sample, "relabeled")["status"] == "candidate"


def test_self_owned_requires_explicit_boolean_and_signature_bytes_are_not_trimmed(verification):
    with pytest.raises(ValueError):
        verify(verification, "payment.hmac", payment(self_owned=1))
    original = payment()
    original["payload"] += " "
    assert verify(verification, "payment.hmac", original, "changed-bytes")["status"] == "candidate"


def test_cors_preflight_safelisted_method_does_not_claim_denial_from_missing_allow_methods(verification):
    result = verify(
        verification,
        "cors.matrix",
        {
            "exchanges": [
                {
                    "origin": "https://other.example",
                    "preflight": True,
                    "status": 204,
                    "requested_method": "GET",
                    "response_headers": {"Access-Control-Allow-Origin": "*"},
                }
            ]
        },
    )
    assert result["status"] != "verified_control"


def test_cors_invalid_case_duplicate_headers_are_unknown(verification):
    result = verify(
        verification,
        "cors.matrix",
        {
            "exchanges": [
                {
                    "origin": "https://other.example",
                    "status": 200,
                    "response_headers": {
                        "Access-Control-Allow-Origin": "*",
                        "access-control-allow-origin": "https://other.example",
                    },
                }
            ]
        },
    )
    assert result["status"] == "unknown"


def test_idempotency_conflict_does_not_archive_a_second_sample(verification):
    first = verify(verification, "payment.hmac", payment())
    with pytest.raises(ConflictError):
        verify(verification, "payment.hmac", payment(nonce="different-local-nonce"))
    checker, service, actor, project, _, _ = verification
    assert len(checker.list_results(actor, project["id"])) == 1
    assert len(list(service.archive.root.rglob("*.sealed"))) == 1
    with service.repo.read() as c:
        assert checker.verify_receipt(c, actor, {**first, "status": "unknown"}) is False


def test_duplicate_json_keys_in_recorded_payment_are_unknown(verification):
    checker, service, actor, project, _, _ = verification
    sample = payment()
    content = json.dumps(sample).replace('"self_owned": true', '"self_owned": true, "self_owned": false')
    evidence = service.record_evidence(
        actor,
        project["id"],
        {
            "content": content,
            "media_type": "application/json",
            "evidence_type": "offline_verification_sample",
        },
        "duplicate-json",
    )
    result = checker.verify(
        actor, project["id"], {"check_id": "payment.hmac", "evidence_id": evidence["id"]}, "ref"
    )
    assert result["status"] == "unknown"


def test_payment_replay_is_persistent_across_service_instances(verification):
    from hive.security_workbench.verification import VerificationService

    _, service, actor, project, _, _ = verification
    assert verify(verification, "payment.hmac", payment())["status"] == "verified_control"
    restarted = VerificationService(service)
    assert (
        restarted.verify(actor, project["id"], {"check_id": "payment.hmac", "sample": payment()}, "restart")[
            "status"
        ]
        == "candidate"
    )


def test_payment_nonce_cannot_make_signing_envelope_ambiguous(verification):
    with pytest.raises(ValueError):
        verify(verification, "payment.hmac", payment(nonce="synthetic.period.nonce"))


def test_payment_concurrent_nonce_receipts_have_one_verified_winner(verification):
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(verify, verification, "payment.hmac", payment(), f"parallel-{index}")
            for index in range(2)
        ]
        results = [future.result() for future in futures]
    assert sorted(result["status"] for result in results) == ["candidate", "verified_control"]
    assert sorted(result["sequence"] for result in results) == [1, 2]


def test_cors_preflight_authorization_header_is_not_allowed_by_wildcard(verification):
    sample = {
        "trusted_origins": [],
        "exchanges": [
            {
                "origin": "https://other.example",
                "credentials": False,
                "preflight": True,
                "status": 204,
                "requested_headers": ["Authorization"],
                "response_headers": {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "*"},
            }
        ],
    }
    assert verify(verification, "cors.matrix", sample)["status"] == "verified_control"
    sample["exchanges"][0]["response_headers"]["Access-Control-Allow-Headers"] = "authorization"
    assert verify(verification, "cors.matrix", sample, "explicit")["status"] == "candidate"


def test_missing_captured_cors_headers_are_unknown_instead_of_verified(verification):
    result = verify(
        verification, "cors.matrix", {"exchanges": [{"origin": "https://other.example", "status": 200}]}
    )
    assert result["status"] == "unknown"


def test_recorded_invalid_unicode_payment_is_unknown_without_secret_disclosure(verification):
    checker, service, actor, project, _, _ = verification
    sample = payment()
    sample["secret"] = "synthetic-encoded-secret-" + chr(0xD800)
    evidence = service.record_evidence(
        actor,
        project["id"],
        {
            "content": json.dumps(sample),
            "media_type": "application/json",
            "evidence_type": "offline_verification_sample",
        },
        "unicode-json",
    )
    result = checker.verify(
        actor, project["id"], {"check_id": "payment.hmac", "evidence_id": evidence["id"]}, "ref"
    )
    assert result["status"] == "unknown"
    assert "synthetic-encoded-secret" not in json.dumps(result)
