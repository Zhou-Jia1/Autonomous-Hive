"""Durable admission tests; all requests use disposable SQLite, never external targets."""

import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_security_domain import activate_run, project, run
from test_security_domain import domain as _domain

from hive.store import AccessError, ConflictError, NotFoundError

domain = _domain


def ready(domain):
    service, actor, *_ = domain
    p = project(domain)
    r, a = run(domain, p["id"])
    r = activate_run(domain, r)
    from hive.security_workbench.governance import GovernanceService

    return GovernanceService(service), actor, p, r, a


def test_budget_is_shared_by_instances_and_survives_new_wrapper(domain):
    g, actor, p, r, a = ready(domain)
    g.update(
        actor,
        p["id"],
        {"version": 0, "profile": "standard", "max_requests": 2, "per_host_requests": 2},
        "policy",
    )
    for _ in range(2):
        g.reserve(actor, r, a, a["url"], "GET", time.time() + 20)
    from hive.security_workbench.governance import GovernanceService

    with pytest.raises(AccessError, match="预算"):
        GovernanceService(g.service).reserve(actor, r, a, a["url"], "HEAD", time.time() + 20)
    current = g.workspace(actor, p["id"])
    assert current["usage"][0]["reserved_requests"] == 2


def test_concurrent_reservation_has_only_one_budget_winner(domain):
    g, actor, p, r, a = ready(domain)
    g.update(actor, p["id"], {"version": 0, "max_requests": 1, "per_host_requests": 1}, "policy")

    def reserve(_):
        try:
            g.reserve(actor, r, a, a["url"], "GET", time.time() + 20)
            return True
        except AccessError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(reserve, range(2))) == [False, True]


def test_policy_versions_and_mode_change_do_not_reset_usage(domain):
    g, actor, p, r, a = ready(domain)
    policy = g.update(actor, p["id"], {"version": 0, "profile": "low", "max_requests": 2}, "policy")
    assert policy == g.update(actor, p["id"], {"version": 0, "profile": "low", "max_requests": 2}, "policy")
    g.reserve(actor, r, a, a["url"], "GET", time.time() + 20)
    with pytest.raises(ConflictError):
        g.update(actor, p["id"], {"version": 0, "profile": "standard"}, "stale")
    policy = g.update(
        actor, p["id"], {"version": policy["version"], "profile": "controlled", "max_requests": 1}, "switch"
    )
    assert policy["profile"] == "controlled"
    with pytest.raises(AccessError, match="预算"):
        g.reserve(actor, r, a, a["url"], "GET", time.time() + 20)


def test_revocation_scope_generation_deadline_deny_before_reserving(domain):
    g, actor, p, r, a = ready(domain)
    with pytest.raises(AccessError):
        g.reserve(actor, r, a, "https://other.example.org/app", "GET", time.time() + 10)
    with pytest.raises(AccessError):
        g.reserve(actor, r, a, a["url"], "POST", time.time() + 10)
    with pytest.raises(TimeoutError):
        g.reserve(actor, r, a, a["url"], "GET", time.time() - 1)
    assert not g.workspace(actor, p["id"])["usage"]
    grant = domain[2]
    g.service.store.update("grants", grant["id"], actor, {"revoked": True})
    with pytest.raises(AccessError):
        g.reserve(actor, r, a, a["url"], "GET", time.time() + 10)


def test_schedule_is_global_and_capped_by_project_rule(domain):
    g, actor, p, r, a = ready(domain)
    g.update(actor, p["id"], {"version": 0, "profile": "controlled"}, "policy")
    first = g.reserve(actor, r, a, a["url"], "GET", time.time() + 20)
    second = g.reserve(actor, r, a, a["url"], "GET", time.time() + 20)
    assert second["scheduled_at"] - first["scheduled_at"] >= 0.99
    assert first["effective_rps"] == 1


def test_other_identity_and_generic_mutation_cannot_read_policy(domain):
    g, actor, p, *_ = ready(domain)
    policy = g.update(actor, p["id"], {"version": 0}, "policy")
    other, _ = domain[3].register("other@example.com", "correct horse battery", "Other")
    with pytest.raises((AccessError, NotFoundError)):
        g.workspace(other, p["id"])
    with pytest.raises(AccessError):
        g.service.store.update("security_governance", policy["id"], actor, {"max_requests": 999})


def test_late_waiters_cannot_burst_at_start_gate(domain, monkeypatch):
    g, actor, _, r, a = ready(domain)
    first = g.reserve(actor, r, a, a["url"], "GET", time.time() + 20)
    g.reserve(actor, r, a, a["url"], "GET", time.time() + 20)
    now = first["scheduled_at"] + 10
    monkeypatch.setattr("hive.security_workbench.governance.time.time", lambda: now)
    assert g._claim_start(actor, r, a, a["url"], "GET") == 0
    from hive.security_workbench.governance import GovernanceService

    assert GovernanceService(g.service)._claim_start(actor, r, a, a["url"], "GET") >= 0.99
