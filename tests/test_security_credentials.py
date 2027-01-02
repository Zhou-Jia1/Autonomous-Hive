"""Synthetic credential tests use disposable SQLite stores and no network calls."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from test_security_domain import body, project
from test_security_domain import domain as _domain

from hive.security_workbench.credentials import CREDENTIALS, CredentialService
from hive.store import AccessError, ConflictError, NotFoundError

domain = _domain
SECRET = "  synthetic-private-密钥\nwith-exact-spacing\t "


def test_secret_command_fingerprints_require_private_vault_key(tmp_path):
    from hive.auth import SecretVault
    from hive.security_workbench.credentials import _fingerprint

    body = {"name": "Known metadata", "secret": "low-entropy-test-password", "kind": "password"}
    first = SecretVault(tmp_path / "one")
    second = SecretVault(tmp_path / "two")
    assert _fingerprint(body, first) == _fingerprint(body, SecretVault(tmp_path / "one"))
    assert _fingerprint(body, first) != _fingerprint(body, second)


@pytest.fixture
def credentials(domain):
    service, actor, *_ = domain
    saved = project(domain)
    return CredentialService(service), actor, saved


def create(env, key="credential", **changes):
    credentials, actor, project = env
    return credentials.create(
        actor, project["id"], {"name": "Synthetic HMAC", "kind": "hmac_key", "secret": SECRET, **changes}, key
    )


def resolve(env, record, **changes):
    credentials, actor, project = env
    arguments = {
        "actor": actor,
        "project_id": project["id"],
        "credential_id": record["id"],
        "purpose": "payment.hmac",
        **changes,
    }
    with credentials.repo.transaction() as c:
        return credentials.resolve(c, **arguments)


def raw_record(credentials, actor, record):
    return credentials.store.system_get(CREDENTIALS, record["id"], actor.tenant_id)


def test_exact_value_is_encrypted_and_every_metadata_response_is_safe(credentials, tmp_path, monkeypatch):
    wrapper, actor, project = credentials
    observed_fingerprints = []
    original_command = wrapper.repo.command

    def command(c, actor, operation, resource_id, data, key):
        observed_fingerprints.append(data)
        return original_command(c, actor, operation, resource_id, data, key)

    monkeypatch.setattr(wrapper.repo, "command", command)
    monkeypatch.setattr(wrapper.service, "_replayed", lambda *args: pytest.fail("Unsafe general replay used"))
    saved = create(credentials)
    assert saved["kind"] == CREDENTIALS and saved["credential_kind"] == "hmac_key"
    assert saved["scope"] == "private" and saved["project_id"] == project["id"]
    assert saved["version"] == 1 and saved["active"] and not saved["revoked"]
    assert create(credentials) == saved
    assert wrapper.list_credentials(actor, project["id"]) == [saved]
    assert resolve(credentials, saved) == SECRET
    stored = raw_record(wrapper, actor, saved)
    assert wrapper.vault.open(stored["sealed_secret"]) == SECRET
    assert stored["sealed_secret"] != SECRET and stored["sealed_binding"] != SECRET
    assert all(
        set(value) == {"request_sha256"} and len(value["request_sha256"]) == 64
        for value in observed_fingerprints
    )
    assert not ({"secret", "sealed_secret", "sealed_binding"} & set(saved))
    with wrapper.store._connect() as c:
        command_rows = [
            dict(row) for row in c.execute("SELECT * FROM documents WHERE kind='security_commands'")
        ]
        events = [dict(row) for row in c.execute("SELECT * FROM events")]
    serialized = json.dumps([saved, command_rows, events], ensure_ascii=False)
    assert (
        SECRET not in serialized and "sealed_secret" not in serialized and "sealed_binding" not in serialized
    )
    assert [event["event_type"] for event in events].count("security.credential.created") == 1
    assert [event["event_type"] for event in events].count("security.credential.used") == 1
    assert all(SECRET.encode() not in path.read_bytes() for path in tmp_path.rglob("*") if path.is_file())


def test_same_key_with_changed_secret_conflicts_without_creating_another_record(credentials):
    wrapper, actor, project = credentials
    saved = create(credentials)
    with pytest.raises(ConflictError):
        create(credentials, secret=SECRET + "changed")
    assert wrapper.list_credentials(actor, project["id"]) == [saved]


@pytest.mark.parametrize(
    "changes",
    [
        {"name": " "},
        {"kind": "ssh_key"},
        {"secret": ""},
        {"secret": "x" * 8193},
        {"secret": 123},
        {"unknown": SECRET},
        {"expires_at": "9999999999"},
        {"expires_at": True},
        {"expires_at": float("inf")},
        {"expires_at": float("nan")},
        {"expires_at": 1.0},
    ],
)
def test_create_rejects_invalid_schema_and_does_not_echo_secret(credentials, changes):
    with pytest.raises(ValueError) as error:
        create(credentials, **changes)
    assert SECRET not in str(error.value)
    wrapper, actor, project = credentials
    assert wrapper.list_credentials(actor, project["id"]) == []


@pytest.mark.parametrize("changes", [{"version": True}, {"version": 0}, {"reason": " "}, {"extra": True}])
def test_revoke_schema_is_strict(credentials, changes):
    wrapper, actor, _ = credentials
    saved = create(credentials)
    with pytest.raises(ValueError):
        wrapper.revoke(
            actor, saved["id"], {"version": 1, "reason": "Synthetic rotation", **changes}, "revoke"
        )
    assert resolve(credentials, saved) == SECRET


def test_no_plaintext_resolution_outside_trusted_domain_and_no_unregistered_purposes(credentials):
    wrapper, actor, project = credentials
    saved = create(credentials)
    with wrapper.repo.read() as c, pytest.raises(AccessError, match="领域事务"):
        wrapper.resolve(c, actor, project["id"], saved["id"], purpose="payment.hmac")
    for purpose in ("network.login", "ssh", "payment", "", None, []):
        with pytest.raises(AccessError, match="用途"):
            resolve(credentials, saved, purpose=purpose)
    assert not hasattr(wrapper, "reveal") and not hasattr(wrapper, "get_secret")


@pytest.mark.parametrize("credential_kind", ["api_key", "bearer", "password"])
def test_other_kinds_can_be_stored_but_cannot_be_used_for_hmac(credentials, credential_kind):
    saved = create(credentials, kind=credential_kind)
    assert saved["credential_kind"] == credential_kind
    with pytest.raises(AccessError, match="类型"):
        resolve(credentials, saved)


def test_current_owner_tenant_and_project_are_rechecked_for_every_operation(credentials, domain):
    wrapper, actor, project = credentials
    saved = create(credentials)
    auth = domain[3]
    teammate, _ = auth.register(
        "teammate@example.com", "correct horse battery", "Teammate", invite_token=auth.invite(actor)
    )
    outsider, _ = auth.register("outsider@example.com", "correct horse battery", "Outsider")
    forged = replace(teammate, role="admin")
    for other in (teammate, outsider, forged):
        with pytest.raises((AccessError, NotFoundError)):
            wrapper.list_credentials(other, project["id"])
        with pytest.raises((AccessError, NotFoundError)):
            wrapper.create(
                other, project["id"], {"name": "Other", "kind": "hmac_key", "secret": "x"}, "other"
            )
        with pytest.raises((AccessError, NotFoundError)):
            wrapper.revoke(other, saved["id"], {"version": 1, "reason": "Other"}, "other")
        with pytest.raises((AccessError, NotFoundError)):
            resolve(credentials, saved, actor=other)
    another = wrapper.service.create_project(
        actor, body(domain[2], name="Another project"), "another-project"
    )
    assert wrapper.list_credentials(actor, another["id"]) == []
    with pytest.raises(AccessError, match="项目"):
        resolve(credentials, saved, project_id=another["id"])


def test_generic_create_update_and_delete_cannot_bypass_credential_service(credentials):
    wrapper, actor, project = credentials
    saved = create(credentials)
    with pytest.raises(AccessError):
        wrapper.store.create(CREDENTIALS, {"project_id": project["id"], "secret": SECRET}, actor)
    with pytest.raises(AccessError):
        wrapper.store.update(
            CREDENTIALS, saved["id"], actor, {"status": "active", "sealed_secret": "tampered"}
        )
    with pytest.raises(AccessError):
        wrapper.store.delete(CREDENTIALS, saved["id"], actor)


def test_revoke_is_versioned_idempotent_and_create_replay_returns_current_safe_state(credentials):
    wrapper, actor, project = credentials
    saved = create(credentials)
    request = {"version": 1, "reason": "Synthetic key rotation"}
    with pytest.raises(ConflictError):
        wrapper.revoke(actor, saved["id"], {**request, "version": 2}, "future-version")
    revoked = wrapper.revoke(actor, saved["id"], request, "revoke")
    assert revoked["status"] == "revoked" and revoked["revoked"] and not revoked["active"]
    assert revoked["version"] == 2 and revoked["revocation_reason"] == request["reason"]
    assert wrapper.revoke(actor, saved["id"], request, "revoke") == revoked
    assert create(credentials) == revoked
    assert wrapper.list_credentials(actor, project["id"]) == [revoked]
    with pytest.raises(ConflictError):
        wrapper.revoke(actor, saved["id"], request, "stale-version")
    with pytest.raises(ConflictError):
        wrapper.revoke(actor, saved["id"], {"version": 2, "reason": "Again"}, "already-revoked")
    with pytest.raises(AccessError, match="撤销或过期"):
        resolve(credentials, saved)
    assert "sealed_secret" not in json.dumps(revoked)


def test_expiry_applies_to_current_record_without_mutating_stored_history(credentials, monkeypatch):
    from hive.security_workbench import credentials as module

    wrapper, actor, project = credentials
    now = time.time()
    saved = create(credentials, expires_at=now + 100)
    assert resolve(credentials, saved) == SECRET
    monkeypatch.setattr(module.time, "time", lambda: now + 101)
    listed = wrapper.list_credentials(actor, project["id"])[0]
    assert listed["status"] == "expired" and not listed["active"] and listed["version"] == 1
    with pytest.raises(AccessError, match="撤销或过期"):
        resolve(credentials, saved)
    assert create(credentials, expires_at=now + 100) == listed
    assert raw_record(wrapper, actor, saved)["status"] == "active"


@pytest.mark.parametrize(
    "changes", [{"revoked": True}, {"tools": ["security.projects.read"]}, {"expires_at": 1.0}]
)
def test_current_grant_is_required_for_creation_replay_and_resolution_but_allows_cleanup(
    credentials, domain, changes
):
    wrapper, actor, project = credentials
    saved = create(credentials)
    grant = domain[2]
    wrapper.store.update("grants", grant["id"], actor, changes)
    with pytest.raises(AccessError):
        create(credentials)
    with pytest.raises(AccessError):
        create(credentials, key="new-key")
    with pytest.raises(AccessError):
        resolve(credentials, saved)
    assert wrapper.list_credentials(actor, project["id"]) == [saved]
    assert wrapper.revoke(actor, saved["id"], {"version": 1, "reason": "Access removed"}, "cleanup")[
        "revoked"
    ]


def test_archiving_project_stops_secret_use_and_new_credentials(credentials):
    wrapper, actor, project = credentials
    saved = create(credentials)
    wrapper.service.update_project(
        actor, project["id"], {"version": project["version"], "status": "archived"}, "archive"
    )
    with pytest.raises(AccessError):
        resolve(credentials, saved)
    with pytest.raises(AccessError):
        create(credentials, key="new-key")
    assert wrapper.revoke(actor, saved["id"], {"version": 1, "reason": "Archive cleanup"}, "cleanup")[
        "revoked"
    ]


def test_current_member_state_blocks_stale_actor_and_idempotent_replay(credentials, domain):
    wrapper, actor, project = credentials
    auth = domain[3]
    other_admin, _ = auth.register(
        "second-admin@example.com", "correct horse battery", "Admin", invite_token=auth.invite(actor)
    )
    with wrapper.store._transaction() as c:
        c.execute("UPDATE users SET role='admin' WHERE id=?", (other_admin.user_id,))
    other_admin = wrapper.store.principal(other_admin.user_id)
    saved = create(credentials)
    auth.set_member_status(
        other_admin, actor.user_id, {"enabled": False, "version": 0, "reason": "Synthetic suspension"}
    )
    for operation in (
        lambda: wrapper.list_credentials(actor, project["id"]),
        lambda: create(credentials),
        lambda: wrapper.revoke(actor, saved["id"], {"version": 1, "reason": "Cleanup"}, "cleanup"),
        lambda: resolve(credentials, saved),
    ):
        with pytest.raises(AccessError):
            operation()


def test_current_organization_assignment_is_rechecked_before_metadata_and_resolution(domain):
    from hive.platform_v1.identity import IdentityService
    from hive.platform_v1.persistence import PlatformRepository

    service, actor, grant, _ = domain
    platform = PlatformRepository(service.store)
    service.store._security_platform_repository = platform
    assignment = IdentityService(platform).bootstrap(actor, {"company_name": "Synthetic company"})[
        "assignment"
    ]
    saved_project = service.create_project(
        actor, body(grant, assignment_id=assignment["id"]), "bound-project"
    )
    env = CredentialService(service), actor, saved_project
    saved = create(env)
    with platform.transaction() as c:
        platform.replace(
            c,
            "org_assignments",
            actor.tenant_id,
            assignment["id"],
            {**assignment, "status": "ended"},
            expected_version=assignment["data_version"],
        )
    wrapper, actor, project = env
    for operation in (
        lambda: wrapper.list_credentials(actor, project["id"]),
        lambda: create(env),
        lambda: wrapper.revoke(actor, saved["id"], {"version": 1, "reason": "Cleanup"}, "cleanup"),
        lambda: resolve(env, saved),
    ):
        with pytest.raises(AccessError):
            operation()


@pytest.mark.parametrize("swap", ["ciphertext", "both", "project"])
def test_encrypted_private_binding_rejects_substitution_even_by_same_owner(credentials, domain, swap):
    wrapper, actor, project = credentials
    first = create(credentials)
    second = create(credentials, key="second", secret="another synthetic key")
    record = raw_record(wrapper, actor, second)
    if swap == "project":
        another = wrapper.service.create_project(actor, body(domain[2], name="Another"), "another")
        changes = {"project_id": another["id"]}
        project_id = another["id"]
    else:
        changes = {"sealed_secret": record["sealed_secret"]}
        if swap == "both":
            changes["sealed_binding"] = record["sealed_binding"]
        project_id = project["id"]
    with wrapper.repo.transaction() as c:
        # Simulate corruption below the transport; generic writes are separately fenced.
        wrapper.store._update(c, raw_record(wrapper, actor, first), actor, changes, 1)
    with pytest.raises(AccessError, match="绑定"):
        resolve(credentials, first, project_id=project_id)


def test_concurrent_duplicate_create_and_competing_revokes_are_atomic(credentials):
    wrapper, actor, project = credentials

    def repeated_create(_):
        return create(credentials)

    with ThreadPoolExecutor(max_workers=2) as pool:
        created = list(pool.map(repeated_create, range(2)))
    assert created[0] == created[1]
    assert wrapper.list_credentials(actor, project["id"]) == [created[0]]

    def competing_revoke(index):
        try:
            return wrapper.revoke(
                actor, created[0]["id"], {"version": 1, "reason": "Concurrent rotation"}, f"revoke-{index}"
            )
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        revoked = list(pool.map(competing_revoke, range(2)))
    assert sum(item is not None for item in revoked) == 1
    assert wrapper.list_credentials(actor, project["id"])[0]["version"] == 2
    with wrapper.store._connect() as c:
        events = [
            dict(row)
            for row in c.execute("SELECT * FROM events WHERE event_type='security.credential.revoked'")
        ]
    assert len(events) == 1
