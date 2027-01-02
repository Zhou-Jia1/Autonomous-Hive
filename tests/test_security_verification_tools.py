"""Native offline validation uses real stores and immutable supplied evidence."""

import asyncio
import json

import pytest
from test_security_hive import start
from test_security_hive import system as _system_fixture
from test_security_verification import jwt, payment

from hive.security_workbench.tools import DEFINITIONS, model_context, operation_result
from hive.security_workbench.verification import RESULTS, SCHEMAS, VerificationService
from hive.store import AccessError, ConflictError

system = _system_fixture


def supplied(system, *, run=None, asset_id=None, check_id="payment.hmac", sample=None, key="sample"):
    app, actor, _, _, project, _ = system
    body = {
        "evidence_type": "offline_verification_sample",
        "content": json.dumps(payment() if sample is None else sample),
        "media_type": "application/json",
        "metadata": {"check_id": check_id, "mode": "offline"},
    }
    if run is not None:
        body["run_id"] = run["id"]
    if asset_id is not None:
        body["asset_id"] = asset_id
    return app.state.runtime.security_workbench.record_evidence(actor, project["id"], body, key)


def execute(system, task, arguments, key="offline"):
    app, actor, *_ = system
    service = app.state.runtime.security_workbench
    with service.repo.trusted():
        return asyncio.run(
            app.state.runtime.tools.execute(actor, task, "security.verification.execute", arguments, key)
        )


def test_native_execute_is_a_fixed_evidence_reference_write_contract():
    definitions = {item["name"]: item for item in DEFINITIONS}
    assert "security.verification.execute" in definitions
    definition = definitions["security.verification.execute"]
    assert definition["read_only"] is False
    schema = definition["input_schema"]
    assert set(schema["required"]) == {"check_id", "evidence_id", "asset_id"}
    assert set(schema["properties"]) == set(schema["required"])
    assert set(schema["properties"]["check_id"]["enum"]) == set(SCHEMAS)
    assert schema["additionalProperties"] is False


def test_native_execution_commits_task_bound_receipt_and_safe_tool_ledger(system):
    app, actor, _, _, project, _ = system
    runner, run, task = start(system)
    evidence = supplied(system, run=run, asset_id=run["assets"][0])
    arguments = {"check_id": "payment.hmac", "evidence_id": evidence["id"], "asset_id": run["assets"][0]}
    receipt = execute(system, task, arguments)
    assert receipt["operation_id"]
    results = VerificationService(runner.service).list_results(actor, project["id"])
    assert len(results) == 1
    result = results[0]
    assert result["status"] == "verified_control"
    assert result["proof_scope"] == "offline_supplied_sample_only"
    assert result["network_requests"] == 0
    assert result["task_id"] == task["id"]
    assert result["run_id"] == run["id"]
    assert result["asset_id"] == arguments["asset_id"]
    assert result["generation"] == run["generation"]
    assert result["scope_digest"] == run["scope_digest"]
    assert result["receipt_key"] == "hive:offline"
    assert result["evidence_sha256"] == {evidence["id"]: evidence["sha256"]}
    operations = app.state.store.query("operations", actor, filters={"task_id": task["id"]}, limit=20)
    assert len(operations) == 1 and operations[0]["replay_safe"] is False
    safe = json.dumps([receipt, operations, model_context(runner.service, actor, task)])
    for marker in (payment()["secret"], payment()["payload"], payment()["signature"], payment()["nonce"]):
        assert marker not in safe
    with runner.service.repo.read() as c:
        assert VerificationService(runner.service).verify_receipt(c, actor, result) is True
    with runner.service.repo.trusted(), pytest.raises(AccessError):
        app.state.store.update(RESULTS, result["id"], actor, {"status": "candidate"})


@pytest.mark.parametrize("check_id", list(SCHEMAS))
def test_each_registered_validator_executes_only_supplied_evidence(system, check_id):
    _, actor, _, _, project, _ = system
    runner, run, task = start(system)
    sample = {"self_owned": True} if check_id == "payment.hmac" else {}
    evidence = supplied(system, run=run, check_id=check_id, sample=sample)
    execute(system, task, {"check_id": check_id, "evidence_id": evidence["id"], "asset_id": run["assets"][0]})
    result = VerificationService(runner.service).list_results(actor, project["id"])[0]
    assert result["check_id"] == check_id and result["status"] == "unknown"


def test_unbound_project_sample_is_not_admitted_or_offered_to_native_worker(system):
    app, actor, _, _, project, _ = system
    evidence = supplied(system)
    runner, run, task = start(system)
    context = model_context(runner.service, actor, task)
    assert evidence["id"] not in json.dumps(context)
    with pytest.raises(AccessError):
        execute(
            system,
            task,
            {"check_id": "payment.hmac", "evidence_id": evidence["id"], "asset_id": run["assets"][0]},
        )
    assert VerificationService(runner.service).list_results(actor, project["id"]) == []
    operations = app.state.store.query("operations", actor, filters={"task_id": task["id"]}, limit=10)
    assert len(operations) == 1 and operations[0]["status"] == "failed"


def test_native_context_offers_only_reference_metadata_for_run_admitted_sources(system):
    _, actor, *_ = system
    runner, run, task = start(system)
    evidence = supplied(system, run=run, check_id="payment.hmac")
    context = model_context(runner.service, actor, task)
    assert context.get("verification_sources") == [
        {
            "evidence_id": evidence["id"],
            "asset_ids": run["assets"],
            "check_id": "payment.hmac",
            "sha256": evidence["sha256"],
            "mode": "offline",
        }
    ]
    assert payment()["secret"] not in json.dumps(context)


def test_unadmitted_original_is_rejected_before_its_archive_is_decrypted(system, monkeypatch):
    _, actor, _, _, project, _ = system
    evidence = supplied(system)
    runner, run, task = start(system)

    def never_read(*args, **kwargs):
        pytest.fail("unadmitted sample must be rejected before archive decryption")

    monkeypatch.setattr(runner.service.archive, "read", never_read)
    with pytest.raises(AccessError):
        VerificationService(runner.service).verify(
            actor,
            project["id"],
            {
                "check_id": "payment.hmac",
                "evidence_id": evidence["id"],
            },
            "hive:forbidden",
            task=task,
            asset_id=run["assets"][0],
        )


def test_selected_traffic_asset_admits_its_original_without_admitting_unrelated_project_evidence(system):
    app, actor, _, grant, _, _ = system
    service = app.state.runtime.security_workbench
    app.state.store.update("grants", grant["id"], actor, {"domains": ["example.com"]})
    project = service.create_project(
        actor,
        {
            "name": "Supplied HAR",
            "grant_id": grant["id"],
            "targets": [{"url": "https://example.com"}],
            "allowed_checks": ["traffic.review"],
        },
        "http-project",
    )
    token = jwt({"alg": "none"}, {"sub": "private-har-marker"})
    captured = service.import_traffic(
        actor,
        project["id"],
        {
            "har": {
                "log": {
                    "entries": [
                        {
                            "request": {
                                "url": "https://example.com/session",
                                "method": "GET",
                                "headers": [{"name": "Authorization", "value": "Bearer " + token}],
                            },
                            "response": {
                                "status": 200,
                                "headers": [],
                                "content": {"text": "private-response-marker"},
                            },
                        }
                    ]
                }
            }
        },
        "har",
    )["traffic"][0]
    asset = next(
        row for row in service.list_assets(actor, project["id"]) if row.get("traffic_id") == captured["id"]
    )
    run = service.create_run(
        actor, project["id"], {"assets": [asset["id"]], "checks": ["traffic.review"]}, "har-run"
    )
    from hive.security_workbench.worker import SecurityRunner

    runner = SecurityRunner(service)
    run, task = runner.claim(actor, run["id"])
    sources = model_context(service, actor, task)["verification_sources"]
    assert {item["check_id"] for item in sources} == {"jwt.configuration", "cors.matrix"}
    assert all(item["evidence_id"] == captured["evidence_id"] for item in sources)
    execute(
        system,
        task,
        {"check_id": "jwt.configuration", "evidence_id": captured["evidence_id"], "asset_id": asset["id"]},
    )
    result = VerificationService(service).list_results(actor, project["id"])[0]
    assert result["source_admission"] == "selected_asset_reference"
    assert result["source_format"] == "recorded_http_exchange"
    assert result["status"] == "candidate"


def test_verify_rechecks_current_task_inside_its_write_transaction(system, monkeypatch):
    _, actor, _, _, project, _ = system
    runner, run, task = start(system)
    evidence = supplied(system, run=run)
    service, seen = runner.service, []
    original = service.admit_task

    def admitted(principal, snapshot, tool=None, *, c=None):
        seen.append(c)
        return original(principal, snapshot, tool, c=c)

    monkeypatch.setattr(service, "admit_task", admitted)
    result = VerificationService(service).verify(
        actor,
        project["id"],
        {
            "check_id": "payment.hmac",
            "evidence_id": evidence["id"],
        },
        "hive:transaction",
        task=task,
        asset_id=run["assets"][0],
    )
    assert seen and all(c is not None for c in seen)
    assert result["task_id"] == task["id"]


@pytest.mark.parametrize("key", ["", None, 12, "x" * 206])
def test_native_command_requires_a_bounded_original_idempotency_key(system, key):
    _, actor, _, _, project, _ = system
    runner, run, task = start(system)
    evidence = supplied(system, run=run)
    with pytest.raises(ValueError):
        VerificationService(runner.service).verify(
            actor,
            project["id"],
            {
                "check_id": "payment.hmac",
                "evidence_id": evidence["id"],
            },
            key,
            task=task,
            asset_id=run["assets"][0],
        )


@pytest.mark.parametrize("fence", ["stop", "resume", "revoke", "replace_lease"])
def test_stale_worker_cannot_commit_an_offline_receipt(system, fence):
    app, actor, _, grant, project, _ = system
    runner, run, task = start(system)
    evidence = supplied(system, run=run)
    service = runner.service
    if fence in {"stop", "resume"}:
        stopped = service.stop_run(actor, run["id"], {"version": run["version"]}, "stop")
        if fence == "resume":
            service.resume_run(actor, run["id"], {"version": stopped["version"]}, "resume")
    elif fence == "revoke":
        app.state.store.update("grants", grant["id"], actor, {"tools": []})
    else:
        with service.repo.trusted():
            app.state.store.update("tasks", task["id"], actor, {"lease_epoch": task["lease_epoch"] + 1})
    with pytest.raises((AccessError, ConflictError)):
        VerificationService(service).verify(
            actor,
            project["id"],
            {
                "check_id": "payment.hmac",
                "evidence_id": evidence["id"],
            },
            "hive:stale",
            task=task,
            asset_id=run["assets"][0],
        )
    with service.repo.read() as c:
        assert not c.execute("SELECT id FROM documents WHERE kind=?", (RESULTS,)).fetchall()


def test_unknown_tool_outcome_recovers_payment_receipt_without_consuming_nonce_again(system, monkeypatch):
    app, actor, _, _, project, _ = system
    runner, run, task = start(system)
    evidence = supplied(system, run=run)
    arguments = {"check_id": "payment.hmac", "evidence_id": evidence["id"], "asset_id": run["assets"][0]}
    tools, original = app.state.runtime.tools, app.state.runtime.tools.archive

    def outage(*args, **kwargs):
        raise OSError("simulated tool receipt outage")

    monkeypatch.setattr(tools, "archive", outage)
    with pytest.raises(OSError):
        execute(system, task, arguments)
    monkeypatch.setattr(tools, "archive", original)

    def never_evaluate(*args, **kwargs):
        pytest.fail("durable verification receipt must recover without evaluating or consuming a nonce")

    monkeypatch.setattr(VerificationService, "_evaluate", never_evaluate)
    receipt = execute(system, task, arguments)
    assert receipt["operation_id"]
    results = VerificationService(runner.service).list_results(actor, project["id"])
    assert len(results) == 1 and results[0]["status"] == "verified_control"
    with runner.service.repo.trusted():
        assert (
            operation_result(
                runner.service, actor, task, "offline", arguments, name="security.verification.execute"
            )["id"]
            == results[0]["id"]
        )


def test_recorded_bearer_token_is_evaluated_without_exposing_it(system):
    _, actor, _, _, project, _ = system
    runner, run, task = start(system)
    token = jwt({"alg": "none"}, {"sub": "private-bearer-marker"})
    exchange = {
        "request": {"method": "GET", "headers": [{"name": "Authorization", "value": "Bearer " + token}]},
        "response": {"status": 200, "headers": [], "content": {"text": "private-body-marker"}},
    }
    evidence = supplied(system, run=run, check_id="jwt.configuration", sample=exchange)
    receipt = execute(
        system,
        task,
        {"check_id": "jwt.configuration", "evidence_id": evidence["id"], "asset_id": run["assets"][0]},
    )
    result = VerificationService(runner.service).list_results(actor, project["id"])[0]
    assert result["status"] == "candidate"
    assert result["source_format"] == "recorded_http_exchange"
    assert {item["code"]: item["outcome"] for item in result["checks"]}[
        "signed_algorithm_structure"
    ] == "fail"
    assert token not in json.dumps(receipt)
    assert "private-body-marker" not in json.dumps(receipt)
    with runner.service.repo.read() as c:
        assert VerificationService(runner.service).verify_receipt(c, actor, result)


@pytest.mark.parametrize("policy_recorded", [False, True])
def test_recorded_cors_headers_never_guess_missing_browser_or_origin_policy(system, policy_recorded):
    _, actor, _, _, project, _ = system
    runner, run, task = start(system)
    exchange = {
        "request": {"method": "GET", "headers": [{"name": "Origin", "value": "https://untrusted.test"}]},
        "response": {
            "status": 200,
            "headers": [{"name": "Access-Control-Allow-Origin", "value": "https://untrusted.test"}],
        },
    }
    if policy_recorded:
        exchange["trusted_origins"] = ["https://trusted.test"]
        exchange["request"]["credentials"] = False
    evidence = supplied(system, run=run, check_id="cors.matrix", sample=exchange)
    execute(
        system, task, {"check_id": "cors.matrix", "evidence_id": evidence["id"], "asset_id": run["assets"][0]}
    )
    result = VerificationService(runner.service).list_results(actor, project["id"])[0]
    assert result["source_format"] == "recorded_http_exchange"
    assert result["status"] == ("candidate" if policy_recorded else "unknown")
    outcomes = {item["code"]: item["outcome"] for item in result["checks"]}
    assert outcomes["recorded_http_exchange"] == "pass"
    if not policy_recorded:
        assert outcomes["recorded_browser_credentials"] == "unknown"
        assert outcomes["recorded_trusted_origin_policy"] == "unknown"
    with runner.service.repo.read() as c:
        assert VerificationService(runner.service).verify_receipt(c, actor, result)


@pytest.mark.parametrize("path", ["manual", "native"])
@pytest.mark.parametrize("omitted", ["trusted_origins", "credentials"])
def test_structured_cors_sample_keeps_unrecorded_policy_and_browser_context_unknown(system, path, omitted):
    _, actor, _, _, project, _ = system
    runner, run, task = start(system)
    sample = {
        "trusted_origins": [],
        "exchanges": [
            {"origin": "https://external.test", "credentials": False, "status": 200, "response_headers": {}}
        ],
    }
    if omitted == "trusted_origins":
        sample.pop("trusted_origins")
    else:
        sample["exchanges"][0].pop("credentials")
    verifier = VerificationService(runner.service)
    if path == "manual":
        result = verifier.verify(
            actor, project["id"], {"check_id": "cors.matrix", "sample": sample}, "manual-cors"
        )
    else:
        evidence = supplied(system, run=run, check_id="cors.matrix", sample=sample)
        execute(
            system,
            task,
            {"check_id": "cors.matrix", "evidence_id": evidence["id"], "asset_id": run["assets"][0]},
        )
        result = verifier.list_results(actor, project["id"])[0]
    assert result["status"] == "unknown"
    code = (
        "recorded_trusted_origin_policy" if omitted == "trusted_origins" else "recorded_browser_credentials"
    )
    assert {item["code"]: item["outcome"] for item in result["checks"]}[code] == "unknown"
    with runner.service.repo.read() as c:
        assert verifier.verify_receipt(c, actor, result)


@pytest.mark.parametrize("path", ["manual", "native", "har"])
@pytest.mark.parametrize("whitespace_header", ["acao", "acac"])
def test_cors_http_optional_whitespace_does_not_turn_permitted_capture_into_verified_denial(
    system, path, whitespace_header
):
    from hive.security_workbench.worker import SecurityRunner

    app, actor, _, grant, project, _ = system
    service = app.state.runtime.security_workbench
    credentials = whitespace_header == "acac"
    headers = {
        "Access-Control-Allow-Origin": "https://external.test",
        "Access-Control-Allow-Credentials": "true",
    }
    header = "Access-Control-Allow-Credentials" if credentials else "Access-Control-Allow-Origin"
    headers[header] = " \t" + headers[header] + "\t "
    sample = {
        "trusted_origins": [],
        "exchanges": [
            {
                "origin": "https://external.test",
                "credentials": credentials,
                "status": 200,
                "response_headers": headers,
            }
        ],
    }
    if path == "manual":
        result = VerificationService(service).verify(
            actor,
            project["id"],
            {
                "check_id": "cors.matrix",
                "sample": sample,
            },
            "ows-manual",
        )
    else:
        if path == "har":
            app.state.store.update("grants", grant["id"], actor, {"domains": ["example.com"]})
            project = service.create_project(
                actor,
                {
                    "name": "Captured CORS whitespace",
                    "grant_id": grant["id"],
                    "targets": [{"url": "https://example.com"}],
                    "allowed_checks": ["traffic.review"],
                },
                "ows-project",
            )
            capture = {
                "trusted_origins": [],
                "request": {
                    "url": "https://example.com/session",
                    "method": "GET",
                    "credentials": credentials,
                    "headers": [{"name": "Origin", "value": "https://external.test"}],
                },
                "response": {
                    "status": 200,
                    "headers": [{"name": key, "value": value} for key, value in headers.items()],
                },
            }
            traffic = service.import_traffic(
                actor,
                project["id"],
                {
                    "har": {"log": {"entries": [capture]}},
                },
                "ows-har",
            )["traffic"][0]
            asset = next(
                row
                for row in service.list_assets(actor, project["id"])
                if row.get("traffic_id") == traffic["id"]
            )
            run = service.create_run(
                actor,
                project["id"],
                {
                    "assets": [asset["id"]],
                    "checks": ["traffic.review"],
                },
                "ows-run",
            )
            runner = SecurityRunner(service)
            run, task = runner.claim(actor, run["id"])
            evidence_id = traffic["evidence_id"]
        else:
            runner, run, task = start(system)
            evidence_id = supplied(system, run=run, check_id="cors.matrix", sample=sample)["id"]
        execute(
            system,
            task,
            {"check_id": "cors.matrix", "evidence_id": evidence_id, "asset_id": run["assets"][0]},
        )
        result = VerificationService(service).list_results(actor, project["id"])[0]
    assert result["status"] == "candidate"
    assert {item["code"]: item["outcome"] for item in result["checks"]}["captured_origin_policy_1"] == "fail"
    with service.repo.read() as c:
        assert VerificationService(service).verify_receipt(c, actor, result)


def test_unknown_recovery_requires_exact_task_asset_source_and_operation_bindings(system):
    _, actor, *_ = system
    runner, run, task = start(system)
    evidence = supplied(system, run=run)
    arguments = {"check_id": "payment.hmac", "evidence_id": evidence["id"], "asset_id": run["assets"][0]}
    execute(system, task, arguments)
    original = operation_result(
        runner.service, actor, task, "offline", arguments, name="security.verification.execute"
    )
    assert original["id"]
    assert (
        operation_result(
            runner.service, actor, task, "different", arguments, name="security.verification.execute"
        )
        is None
    )
    assert (
        operation_result(
            runner.service,
            actor,
            task,
            "offline",
            {**arguments, "check_id": "jwt.configuration"},
            name="security.verification.execute",
        )
        is None
    )
    another = supplied(system, run=run, key="another")
    assert (
        operation_result(
            runner.service,
            actor,
            task,
            "offline",
            {**arguments, "evidence_id": another["id"]},
            name="security.verification.execute",
        )
        is None
    )


def test_unknown_offline_operation_without_durable_proof_is_never_reexecuted(system, monkeypatch):
    from hive.tools import ToolError

    _, actor, _, _, project, _ = system
    runner, run, task = start(system)
    evidence = supplied(system, run=run)
    arguments = {"check_id": "payment.hmac", "evidence_id": evidence["id"], "asset_id": run["assets"][0]}

    def outage(*args, **kwargs):
        raise OSError("simulated uncertain local transaction outcome")

    monkeypatch.setattr(VerificationService, "_evaluate", outage)
    with pytest.raises(OSError):
        execute(system, task, arguments)

    def never_repeat(*args, **kwargs):
        pytest.fail("an unknown intent with no immutable proof cannot be repeated")

    monkeypatch.setattr(VerificationService, "_evaluate", never_repeat)
    with pytest.raises(ToolError, match="unconfirmed"):
        execute(system, task, arguments)
    assert VerificationService(runner.service).list_results(actor, project["id"]) == []


def test_same_native_operation_key_is_scoped_to_each_real_worker(system):
    from hive.models import TaskCreate

    app, actor, _, grant, project, _ = system
    runner, run, task = start(system)
    evidence = supplied(system, run=run)
    arguments = {"check_id": "payment.hmac", "evidence_id": evidence["id"], "asset_id": run["assets"][0]}
    first = execute(system, task, arguments)
    assert execute(system, task, arguments) == first
    with runner.service.repo.trusted():
        child = app.state.runtime.create_task(
            actor,
            TaskCreate(
                title="Offline independent worker",
                goal="Use the supplied reference",
                grant_id=grant["id"],
            ),
            parent_id=task["id"],
        )
        child = app.state.runtime.claim(actor, child["id"])
    execute(system, child, arguments)
    results = VerificationService(runner.service).list_results(actor, project["id"])
    assert len(results) == 2
    by_worker = {item["task_id"]: item for item in results}
    assert by_worker[task["id"]]["status"] == "verified_control"
    assert by_worker[child["id"]]["status"] == "candidate"
    assert by_worker[task["id"]]["id"] != by_worker[child["id"]]["id"]


@pytest.mark.asyncio
async def test_native_security_runner_uses_reference_only_validator_with_local_provider(system):
    from hive.models import Decision
    from hive.provider import ModelResult
    from hive.security_workbench.worker import SecurityRunner

    app, actor, _, _, project, _ = system
    runtime, service = app.state.runtime, app.state.runtime.security_workbench
    provider = app.state.store.create(
        "providers",
        {
            "name": "Offline fixture decisions",
            "model": "fixture",
            "base_url": "http://127.0.0.1:1",
            "api_key": runtime.vault.seal(""),
            "max_output_tokens": 256,
            "timeout_seconds": 5,
            "enabled": True,
        },
        actor,
    )
    service.update_project(
        actor, project["id"], {"version": project["version"], "provider_id": provider["id"]}, "model"
    )
    run = service.create_run(actor, project["id"], {"execution": "hive"}, "native-offline")
    evidence = supplied(system, run=run)
    calls = []

    class LocalProvider:
        async def decide(self, provider, key, system_prompt, context):
            calls.append(context)
            assert all(tool["name"].startswith("security.") for tool in context["tools"])
            assert payment()["secret"] not in json.dumps(context)
            if context.get("verification_input"):
                decision = Decision(
                    action="complete",
                    summary="Offline fixture independent review",
                    output={"passed": True, "issues": []},
                )
            elif not context["recent_operations"]:
                source = context["security_blackboard"]["verification_sources"][0]
                decision = Decision(
                    action="tool",
                    summary="Validate supplied offline reference",
                    tool="security.verification.execute",
                    arguments={
                        "check_id": source["check_id"],
                        "evidence_id": source["evidence_id"],
                        "asset_id": source["asset_ids"][0],
                    },
                )
            else:
                decision = Decision(
                    action="complete",
                    summary="Offline sample receipt available",
                    output={"report": "Supplied offline controls only."},
                    evidence=[context["recent_operations"][0]["id"]],
                )
            return ModelResult(decision, 20, {"fixture": True})

    runtime.provider = LocalProvider()
    runner = SecurityRunner(service)
    run, task = runner.claim(actor, run["id"])
    try:
        await asyncio.wait_for(runner.execute(actor, run, task), timeout=30)
        # The offline receipt does not fill the unrelated source-check coverage.
        assert service.get_run(actor, run["id"])["status"] == "completed_with_errors"
        results = VerificationService(service).list_results(actor, project["id"])
        assert len(results) == 1 and results[0]["evidence_ids"] == [evidence["id"]]
        assert results[0]["status"] == "verified_control"
        assert len(calls) >= 3
    finally:
        for activity in runner.native.values():
            activity.cancel()
        await asyncio.gather(*runner.native.values(), return_exceptions=True)
