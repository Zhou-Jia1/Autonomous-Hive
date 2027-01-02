"""Grant matching and persisted run scope boundaries. No network or production data."""

import pytest
from test_security_domain import domain as _domain
from test_security_domain import project, run

from hive.security_workbench import access
from hive.security_workbench import service as service_module
from hive.security_workbench.policy import domain_allowed, scope_digest, scope_matches
from hive.store import AccessError, ConflictError
from hive.web import host_matches

domain = _domain


@pytest.mark.parametrize(
    ("hostname", "pattern", "expected"),
    [
        ("docs.example.test", "*.example.test", True),
        ("EXAMPLE.test.", "*.example.test", False),
        ("EXAMPLE.test.", "example.test", True),
        ("example.test", "*", True),
        ("other.invalid", "*.example.test", False),
    ],
)
def test_http_grant_matchers_agree(hostname, pattern, expected):
    assert host_matches(hostname, pattern) is expected
    assert domain_allowed(hostname, [pattern]) is expected


def test_effective_descendant_scope_preserves_redundancy_and_detects_narrowing():
    p = {"targets": [{"url": "https://www.example.test/", "include_subdomains": True}]}
    base = "www.example.test"
    narrow = [base, "docs." + base, "*.review." + base]
    grant = {"id": "g", "tools": ["security.check.execute"], "domains": narrow}
    original = scope_digest(p, grant)
    assert scope_matches(
        original,
        p,
        {
            **grant,
            "domains": [*reversed(narrow), "other.invalid", "one.review." + base, "*.one.review." + base],
        },
    )
    for edit in ([base], [*narrow, "new." + base], [*narrow, "review." + base], [base, "*." + base]):
        assert not scope_matches(original, p, {**grant, "domains": edit})
    full = {**grant, "domains": [base, "*." + base]}
    assert scope_digest(p, full) == scope_digest(p, {**grant, "domains": ["*.example.test"]})
    assert scope_digest(p, full) == scope_digest(p, {**grant, "domains": ["*"]})
    assert scope_digest(p, full) != scope_digest(p, {**grant, "domains": ["*." + base]})


def test_grant_domain_edits_do_not_change_offline_scope():
    for environment in ("lab", "source"):
        p = {"environment": environment, "source_ids": ["file"]}
        grant = {"tools": ["security.check.execute"], "domains": []}
        original = scope_digest(p, grant)
        assert scope_matches(original, p, {**grant, "domains": ["elsewhere.test"]})
        assert not scope_matches(original, p, {**grant, "tools": []})
        assert not scope_matches(original, {**p, "source_ids": []}, grant)
        assert not scope_matches("v9:" + original, p, grant)
        assert not scope_matches("invalid", p, grant)


@pytest.mark.parametrize("legacy", [False, True])
def test_live_admission_and_resume_with_persisted_grant_snapshot(domain, monkeypatch, legacy):
    svc, actor, grant, _ = domain
    saved = project(domain)
    with monkeypatch.context() as ctx:
        if legacy:
            # Emulate old writers only while creating the fixture. The readers below are the current code.
            def old_snapshot(p, g):
                return scope_digest(p, g, legacy=True)

            ctx.setattr(access, "scope_digest", old_snapshot)
            ctx.setattr(service_module, "scope_digest", old_snapshot)
        created, asset = run(domain, saved["id"])
    assert created["scope_digest"].startswith("v2:") is (not legacy)
    svc.admit_execution(actor, created, asset)
    svc.store.update("grants", grant["id"], actor, {"domains": [*grant["domains"], "unrelated.test"]})
    if legacy:
        with pytest.raises(AccessError):
            svc.admit_execution(actor, created, asset)
        stopped = svc.stop_run(actor, created["id"], {"version": created["version"]}, "stop")
        with pytest.raises(ConflictError):
            svc.resume_run(actor, created["id"], {"version": stopped["version"]}, "resume")
        return
    svc.admit_execution(actor, created, asset)
    stopped = svc.stop_run(actor, created["id"], {"version": created["version"]}, "stop")
    current = svc.resume_run(actor, created["id"], {"version": stopped["version"]}, "resume")
    assert current["generation"] > created["generation"]
    svc.admit_execution(actor, current, asset)
    svc.store.update("grants", grant["id"], actor, {"domains": ["unrelated.test"]})
    with pytest.raises(AccessError):
        svc.admit_execution(actor, current, asset)
