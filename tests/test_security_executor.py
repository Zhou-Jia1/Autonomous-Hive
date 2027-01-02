"""Deterministic checks: real loopback fixtures through explicit test transport only."""

from __future__ import annotations

import http.client
import importlib.util
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from hive.store import AccessError


@pytest.fixture
def implementation():
    assert importlib.util.find_spec("hive.security_workbench.executor"), "security executor is missing"
    from hive.security_workbench.executor import Executor, HTTPExchange, PinnedHTTPTransport

    return SimpleNamespace(Executor=Executor, HTTPExchange=HTTPExchange, Transport=PinnedHTTPTransport)


class Authority:
    def __init__(self):
        self.calls = []
        self.revoked = False
        self.project_row = {
            "id": "project",
            "targets": [{"url": "http://fixture.example/allowed", "path_prefix": "/allowed"}],
            "allowed_checks": [
                "http.configuration",
                "http.response",
                "source.static_candidates",
                "traffic.review",
            ],
            "rules": {"requests_per_second": 100, "timeout_seconds": 5, "max_response_bytes": 1024},
        }
        self.grant = {"domains": ["fixture.example"], "tools": ["security.*"]}
        self.runtime = SimpleNamespace(tools=SimpleNamespace(coding=None))

    def admit_execution(self, actor, run, asset, url=None, method="GET"):
        self.calls.append((url, method))
        if self.revoked:
            raise AccessError("revoked or stale generation")
        return {"project": self.project_row, "grant": self.grant, "run": run, "asset": asset}


@pytest.fixture
def authority():
    return Authority()


@pytest.fixture
def context():
    return (
        object(),
        {
            "id": "run",
            "project_id": "project",
            "generation": 1,
            "status": "running",
            "checks": ["http.configuration", "http.response", "source.static_candidates", "traffic.review"],
        },
        {
            "id": "asset",
            "project_id": "project",
            "asset_type": "url",
            "url": "http://fixture.example/allowed",
        },
    )


@pytest.fixture
def fixture_http():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            requests.append((self.command, self.path))
            self.send_response(302 if self.path.endswith("/redirect") else 200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Set-Cookie", "session=fixture-secret; Path=/")
            if self.path.endswith("/redirect"):
                self.send_header("Location", "http://outside.example/private")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(b"authorization=fixture-body-secret\n" + b"X" * 4000)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server, requests
    server.shutdown()
    server.server_close()
    thread.join(timeout=3)


def controlled_transport(implementation, fixture_http, after=None):
    """Test-only transport substitutes a loopback socket for a validated public IP."""
    server, _requests = fixture_http

    class Transport:
        def request(self, *, url, method, address, timeout, max_bytes):
            from urllib.parse import urlsplit

            assert address == "93.184.216.34"
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=timeout)
            try:
                conn.request(method, urlsplit(url).path)
                response = conn.getresponse()
                body = response.read(max_bytes + 1)
                result = implementation.HTTPExchange(
                    url=url,
                    method=method,
                    status=response.status,
                    headers=response.getheaders(),
                    body=body[:max_bytes],
                    truncated=len(body) > max_bytes,
                    peer_ip=address,
                )
                if after:
                    after()
                return result
            finally:
                conn.close()

    return Transport()


def test_real_http_configuration_is_info_and_captures_bounded_evidence(
    implementation,
    authority,
    context,
    fixture_http,
):
    executor = implementation.Executor(
        authority,
        transport=controlled_transport(implementation, fixture_http),
        resolver=lambda host, port: ["93.184.216.34"],
    )
    result = executor.execute(*context, "http.configuration")
    assert result["status"] == "observed"
    assert fixture_http[1] == [("GET", "/allowed")]
    assert result["metrics"]["response_bytes"] == 1024
    assert all(
        row["severity"] == "info" and row["classification"] == "observation" for row in result["observations"]
    )
    assert result["evidence"][0]["metadata"]["truncated"] is True
    assert len(authority.calls) >= 3


@pytest.mark.parametrize(
    "url",
    [
        "http://fixture.example.evil/allowed",
        "http://fixture.example:8080/allowed",
        "http://fixture.example/allowedness",
        "http://fixture.example/allowed/%2e%2e/private",
        "http://user:password@fixture.example/allowed",
        "http://127.0.0.1/allowed",
        "http://169.254.169.254/allowed",
        "file:///etc/passwd",
        "http://fixture.example/allowed\\private",
    ],
)
def test_scope_url_rejected_before_transport(implementation, authority, context, url):
    actor, run, asset = context
    asset = {**asset, "url": url}

    class NoRequests:
        def request(self, **kwargs):
            pytest.fail("out of scope transport called")

    result = implementation.Executor(
        authority, transport=NoRequests(), resolver=lambda host, port: ["93.184.216.34"]
    ).execute(actor, run, asset, "http.configuration")
    assert result["status"] == "blocked"


@pytest.mark.parametrize(
    "addresses", [["127.0.0.1"], ["93.184.216.34", "10.0.0.1"], ["::ffff:127.0.0.1"], ["169.254.169.254"], []]
)
def test_all_dns_answers_must_be_public(implementation, authority, context, addresses):
    result = implementation.Executor(authority, resolver=lambda host, port: addresses).execute(
        *context, "http.configuration"
    )
    assert result["status"] == "blocked"
    assert result["metrics"]["requests"] == 0


def test_grant_domains_intersect_project(implementation, authority, context):
    authority.grant["domains"] = ["different.example"]
    result = implementation.Executor(authority, resolver=lambda host, port: ["93.184.216.34"]).execute(
        *context, "http.configuration"
    )
    assert result["status"] == "blocked"


def test_scope_outside_redirect_is_not_followed(implementation, authority, context, fixture_http):
    actor, run, asset = context
    asset = {**asset, "url": "http://fixture.example/allowed/redirect"}
    result = implementation.Executor(
        authority,
        transport=controlled_transport(implementation, fixture_http),
        resolver=lambda host, port: ["93.184.216.34"],
    ).execute(actor, run, asset, "http.configuration")
    assert result["status"] == "blocked"
    assert fixture_http[1] == [("GET", "/allowed/redirect")]
    assert len(result["evidence"]) == 1


def test_revocation_after_first_request_stops_second_request(
    implementation, authority, context, fixture_http
):
    def revoke():
        authority.revoked = True

    result = implementation.Executor(
        authority,
        transport=controlled_transport(implementation, fixture_http, after=revoke),
        resolver=lambda host, port: ["93.184.216.34"],
    ).execute(*context, "http.response")
    assert result["status"] == "blocked"
    assert fixture_http[1] == [("HEAD", "/allowed")]


def test_production_transport_rejects_private_pinned_address(implementation):
    with pytest.raises(ValueError, match="public|公网"):
        implementation.Transport().request(
            url="http://fixture.example/allowed", method="GET", address="127.0.0.1", timeout=1, max_bytes=1024
        )


def test_readonly_method_allowlist_is_inside_transport(implementation):
    with pytest.raises(ValueError, match="method|方法"):
        implementation.Transport().request(
            url="http://fixture.example/allowed",
            method="POST",
            address="93.184.216.34",
            timeout=1,
            max_bytes=1024,
        )


def test_dns_lookup_obeys_check_deadline(implementation, authority, context):
    authority.project_row["rules"]["timeout_seconds"] = 0.05

    def resolver(host, port):
        time.sleep(0.5)
        return ["93.184.216.34"]

    started = time.monotonic()
    result = implementation.Executor(authority, resolver=resolver).execute(*context, "http.configuration")
    assert time.monotonic() - started < 0.3
    assert result["status"] == "failed"
    assert result["metrics"]["requests"] == 0


def test_source_candidates_do_not_expose_secret_or_execute_code(implementation, authority, context, tmp_path):
    from hive.coding.sources import digest_tree

    source_dir = tmp_path / "source"
    source_dir.mkdir()
    (source_dir / "app.py").write_text(
        'password = "candidate-secret-123"\neval(user_input)\nraise RuntimeError("never execute")\n',
        encoding="utf8",
    )
    source = {"id": "src", "source_subdirectory": ".", "status": "ready", **digest_tree(source_dir)}

    class Coding:
        def _owned(self, actor, kind, identifier):
            assert kind == "coding_sources" and identifier == "src"
            return source

        def source_directory(self, row):
            return source_dir

    authority.runtime.tools.coding = Coding()
    actor, run, asset = context
    asset = {**asset, "asset_type": "source", "source_id": "src"}
    result = implementation.Executor(authority).execute(actor, run, asset, "source.static_candidates")
    assert result["status"] == "observed"
    assert len(result["observations"]) >= 2
    assert all(row["classification"] == "candidate" for row in result["observations"])
    assert "candidate-secret-123" not in json.dumps(result)
    assert result["evidence"][0]["metadata"]["source_sha256"] == source["sha256"]


def test_missing_controlled_adapter_is_explicitly_unavailable(implementation, authority):
    from hive.security_workbench.tool_definitions import capabilities

    status = capabilities()
    for name in ("nuclei", "recon", "oob"):
        adapter = next(item for item in status["adapters"] if item["id"] == name)
        assert adapter["available"] is False
        assert adapter["reason"]
    assert status["checks"]


def test_unknown_check_and_wrong_asset_type_are_blocked(implementation, authority, context):
    actor, run, asset = context
    executor = implementation.Executor(authority)
    assert executor.execute(actor, run, asset, "nuclei.arbitrary")["status"] == "blocked"
    asset = {**asset, "asset_type": "source", "source_id": "src"}
    assert executor.execute(actor, run, asset, "http.configuration")["status"] == "blocked"


def test_rate_limit_is_enforced_between_readonly_requests(implementation, authority, context, fixture_http):
    authority.project_row["rules"]["requests_per_second"] = 5
    executor = implementation.Executor(
        authority,
        transport=controlled_transport(implementation, fixture_http),
        resolver=lambda host, port: ["93.184.216.34"],
    )
    started = time.monotonic()
    result = executor.execute(*context, "http.response")
    assert result["status"] == "observed"
    assert time.monotonic() - started >= 0.19
    assert fixture_http[1] == [("HEAD", "/allowed"), ("GET", "/allowed")]


def test_non_utf8_response_bytes_are_archived_exactly(implementation, authority, context):
    import base64

    class BinaryTransport:
        def request(self, **kwargs):
            return implementation.HTTPExchange(
                url=kwargs["url"],
                method=kwargs["method"],
                status=200,
                body=b"\xff\x00\x80",
                peer_ip=kwargs["address"],
            )

    result = implementation.Executor(
        authority, transport=BinaryTransport(), resolver=lambda host, port: ["93.184.216.34"]
    ).execute(*context, "http.configuration")
    body = json.loads(result["evidence"][0]["content"])["response"]["body"]
    assert body["encoding"] == "base64"
    assert base64.b64decode(body["data"]) == b"\xff\x00\x80"


def test_transport_keeps_host_and_tls_sni_while_connecting_only_pinned_ip(implementation, monkeypatch):
    from hive.security_workbench import executor as module

    connections, sni = [], []

    class Socket:
        def settimeout(self, timeout):
            assert 0 < timeout <= 2

        def connect(self, address):
            connections.append(address)

        def do_handshake(self):
            pass

    class Context:
        def wrap_socket(self, sock, *, server_hostname, do_handshake_on_connect):
            sni.append(server_hostname)
            assert do_handshake_on_connect is False
            return sock

    monkeypatch.setattr(module.socket, "socket", lambda *args: Socket())
    monkeypatch.setattr(module.ssl, "create_default_context", Context)
    connection = module._PinnedConnection("fixture.example", 443, "93.184.216.34", secure=True, timeout=2)
    connection.connect()
    assert connections == [("93.184.216.34", 443)]
    assert sni == ["fixture.example"]


def test_native_transport_stops_slow_stream_at_hard_deadline(implementation, monkeypatch):
    from hive.security_workbench import executor as module

    class SlowHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            for _ in range(50):
                try:
                    self.wfile.write(b"x")
                    self.wfile.flush()
                except OSError:
                    return
                time.sleep(0.025)

    server = ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    original = module._PinnedConnection

    class FixtureConnection(original):
        def connect(self):
            # Explicit test-only route. The production transport still validates the public pin.
            self.address, self.port = "127.0.0.1", server.server_port
            super().connect()

    monkeypatch.setattr(module, "_PinnedConnection", FixtureConnection)
    started = time.monotonic()
    try:
        with pytest.raises((TimeoutError, OSError)):
            implementation.Transport().request(
                url="http://fixture.example/allowed",
                method="GET",
                address="93.184.216.34",
                timeout=0.12,
                max_bytes=1024,
            )
        assert time.monotonic() - started < 0.4
    finally:
        server.shutdown()
        server.server_close()


def test_native_transport_records_exact_request_headers_and_response_bytes(
    implementation,
    fixture_http,
    monkeypatch,
):
    from hive.security_workbench import executor as module

    server, requests = fixture_http
    original = module._PinnedConnection

    class FixtureConnection(original):
        def connect(self):
            self.address, self.port = "127.0.0.1", server.server_port
            super().connect()

    monkeypatch.setattr(module, "_PinnedConnection", FixtureConnection)
    exchange = implementation.Transport().request(
        url="http://fixture.example/allowed", method="GET", address="93.184.216.34", timeout=2, max_bytes=256
    )
    assert requests == [("GET", "/allowed")]
    assert dict(exchange.request_headers)["Host"] == "fixture.example"
    assert dict(exchange.request_headers)["Accept-Encoding"] == "identity"
    assert exchange.reason == "OK" and exchange.version == 10
    assert exchange.truncated and len(exchange.body) == 256


def test_source_uses_current_domain_snapshot_reader(implementation, authority, context, tmp_path):
    from hive.coding.sources import digest_tree

    source_dir = tmp_path / "source"
    source_dir.mkdir()
    (source_dir / "file.py").write_text("eval(user_input)\n", encoding="utf8")
    source = {"id": "src", "status": "ready", "source_subdirectory": ".", **digest_tree(source_dir)}
    calls = []

    class Coding:
        def _owned(self, *args):
            pytest.fail("domain source reader must own source admission")

        def source_directory(self, row):
            return source_dir

    authority.runtime.tools.coding = Coding()

    def reader(actor, run, asset, *, deadline=None, cancel=None):
        calls.append(asset["source_id"])
        assert deadline is not None and callable(cancel)
        return {"source": source, "directory": source_dir, "sha256": source["sha256"]}

    authority.read_source_for_check = reader
    actor, run, asset = context
    result = implementation.Executor(authority).execute(
        actor, run, {**asset, "asset_type": "source", "source_id": "src"}, "source.static_candidates"
    )
    assert result["status"] == "observed"
    assert calls == ["src"]


def test_imported_traffic_review_never_replays_requests(implementation, authority, context):
    authority.read_traffic_for_check = lambda actor, run, asset: {
        "entries": [
            {
                "request": {"method": "POST", "url": "http://fixture.example/allowed"},
                "response": {"status": 503, "body": "[BODY OMITTED]"},
            }
        ]
    }
    actor, run, asset = context
    result = implementation.Executor(authority).execute(
        actor, run, {**asset, "asset_type": "traffic", "traffic_id": "traffic"}, "traffic.review"
    )
    assert result["status"] == "observed"
    assert result["metrics"]["requests"] == 0
    assert result["observations"][0]["severity"] == "info"
    assert result["evidence"][0]["metadata"]["replayed"] is False


def test_empty_imported_traffic_is_not_marked_tested(implementation, authority, context):
    authority.read_traffic_for_check = lambda actor, run, asset: {"entries": []}
    actor, run, asset = context
    result = implementation.Executor(authority).execute(
        actor, run, {**asset, "asset_type": "traffic", "traffic_id": "traffic"}, "traffic.review"
    )
    assert result["status"] == "skipped"


@pytest.mark.parametrize(
    "count,error_count,reviewed,expected",
    [
        (600, 0, 500, "skipped"),
        (500, 100, 100, "skipped"),
        (100, 100, 100, "observed"),
    ],
)
def test_traffic_review_reports_exact_unreviewed_tail(
    implementation,
    authority,
    context,
    count,
    error_count,
    reviewed,
    expected,
):
    entries = [{"response": {"status": 503 if index < error_count else 200}} for index in range(count)]
    authority.read_traffic_for_check = lambda actor, run, asset: {"entries": entries}
    actor, run, asset = context
    result = implementation.Executor(authority).execute(
        actor, run, {**asset, "asset_type": "traffic", "traffic_id": "traffic"}, "traffic.review"
    )
    assert result["status"] == expected
    metadata = result["evidence"][0]["metadata"]
    assert metadata["reviewed_entries"] == reviewed
    assert metadata["unreviewed_entries"] == count - reviewed
    assert metadata["truncated"] is (reviewed < count)
    assert len(result["observations"]) == min(error_count, 100)


def test_source_deadline_is_forwarded_into_prehash_not_only_checked_afterward(
    implementation,
    authority,
    context,
    tmp_path,
):
    from hive.coding.sources import digest_tree

    directory = tmp_path / "source"
    directory.mkdir()
    (directory / "app.py").write_text("eval(user_input)\n", encoding="utf8")
    source = {"id": "src", "status": "ready", "source_subdirectory": ".", **digest_tree(directory)}
    authority.runtime.tools.coding = SimpleNamespace(source_directory=lambda row: directory)
    authority.project_row["rules"]["timeout_seconds"] = 0.1
    received = []

    def reader(actor, run, asset, *, deadline=None, cancel=None):
        received.append((deadline, cancel))
        if deadline is None:
            time.sleep(0.35)
            return {"source": source, "directory": directory, "sha256": source["sha256"]}
        while time.monotonic() < deadline:
            cancel()
            time.sleep(max(0, min(0.01, deadline - time.monotonic())))
        raise TimeoutError("prehash deadline exceeded")

    authority.read_source_for_check = reader
    actor, run, asset = context
    started = time.monotonic()
    result = implementation.Executor(authority).execute(
        actor, run, {**asset, "asset_type": "source", "source_id": "src"}, "source.static_candidates"
    )
    assert result["status"] == "failed"
    assert time.monotonic() - started < 0.25
    assert received[0][0] is not None and callable(received[0][1])


def test_docker_cli_is_interrupted_by_remaining_deadline(monkeypatch):
    import subprocess

    from hive.security_workbench import lab as module

    passed_timeouts = []

    def delayed_cli(args, *, timeout, **kwargs):
        passed_timeouts.append(timeout)
        time.sleep(min(0.35, timeout))
        if timeout < 0.35:
            raise subprocess.TimeoutExpired(args, timeout)
        return subprocess.CompletedProcess(args, 0, "{}", "")

    monkeypatch.setattr(module.subprocess, "run", delayed_cli)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        module.DockerFixtureLab._command(["image", "inspect", "fixture"], deadline=started + 0.08)
    assert time.monotonic() - started < 0.2
    assert 0 < passed_timeouts[0] <= 0.081


def test_lab_all_active_phases_share_deadline_and_cleanup_stays_in_original_budget(monkeypatch):
    from hive.security_workbench import lab as module

    lab = module.DockerFixtureLab()
    absolute = time.monotonic() + 3
    calls = []
    container = "c" * 64

    def command(arguments, timeout=10, *, deadline=None, admit=None):
        assert deadline is not None and deadline <= absolute
        assert time.monotonic() < deadline
        calls.append((arguments[:3], deadline))
        if admit:
            admit()
        if arguments[0] == "create":
            return SimpleNamespace(returncode=0, stdout=container)
        if arguments[:2] == ["container", "inspect"]:
            state = {
                "Id": container,
                "Config": {"Labels": {"hive.security.lab": "v1", "hive.security.lab.owner": lab.owner}},
                "HostConfig": {"NetworkMode": "none", "ReadonlyRootfs": True},
                "State": {"ExitCode": 0},
                "Image": "fixture-image",
            }
            return SimpleNamespace(returncode=0, stdout=json.dumps([state]))
        return SimpleNamespace(returncode=0, stdout="")

    class Attached:
        returncode = 0

        def __init__(self, args, **kwargs):
            assert args == ["docker", "start", "--attach", container]

        def communicate(self, timeout):
            assert 0 < timeout <= absolute - time.monotonic()
            return json.dumps(
                {
                    "fixture": "hive-http-v1",
                    "exchanges": [{"response": {"body": ""}}, {"response": {"body": "fixture"}}],
                }
            ), ""

        def poll(self):
            return 0

    monkeypatch.setattr(lab, "_command", command)
    monkeypatch.setattr(module.subprocess, "Popen", Attached)
    report = lab.run_fixture(deadline=absolute)
    assert report["status"] == "observed"
    # Health, create, both ownership inspections and attach use one derived
    # execution deadline; cleanup spends only the reserved original budget.
    active = calls[:-2]
    assert len(active) == 4
    assert len({deadline for _, deadline in active}) == 1
    assert active[0][1] < absolute
    assert all(deadline == absolute for _, deadline in calls[-2:])


def test_check_must_be_selected_in_current_run(implementation, authority, context):
    actor, run, asset = context
    run = {**run, "checks": ["source.static_candidates"]}
    result = implementation.Executor(authority, resolver=lambda host, port: []).execute(
        actor, run, asset, "http.configuration"
    )
    assert result["status"] == "blocked"
    assert result["metrics"]["requests"] == 0


def test_executor_uses_current_canonical_asset_not_caller_url(
    implementation, authority, context, fixture_http
):
    actor, run, canonical = context
    original = authority.admit_execution

    def admit(actor, run, asset, url=None, method="GET"):
        return {**original(actor, run, asset, url=url, method=method), "asset": canonical}

    authority.admit_execution = admit
    forged = {**canonical, "url": "http://fixture.example/allowed/forged"}
    result = implementation.Executor(
        authority,
        transport=controlled_transport(implementation, fixture_http),
        resolver=lambda host, port: ["93.184.216.34"],
    ).execute(actor, run, forged, "http.configuration")
    assert result["status"] == "observed"
    assert fixture_http[1] == [("GET", "/allowed")]


@pytest.fixture
def real_domain(tmp_path):
    from hive.auth import Auth, SecretVault
    from hive.coding.service import CodingService
    from hive.security_workbench.service import SecurityService
    from hive.store import Store

    store = Store(tmp_path)
    actor, _ = Auth(store).register("executor@example.test", "correct horse battery", "Executor")
    grant = store.create(
        "grants",
        {"name": "Fixture", "tools": ["security.*", "coding.run"], "domains": ["fixture.example"]},
        actor,
    )
    vault = SecretVault(tmp_path)
    runtime = SimpleNamespace(
        store=store,
        vault=vault,
        data_dir=tmp_path,
        tools=SimpleNamespace(coding=CodingService(store, vault, tmp_path)),
    )
    return SecurityService(runtime), actor, grant


def test_real_domain_http_receipt_is_private_redacted_and_exact(implementation, real_domain, fixture_http):
    service, actor, grant = real_domain
    project = service.create_project(
        actor,
        {
            "name": "HTTP",
            "grant_id": grant["id"],
            "targets": [{"url": "http://fixture.example", "path_prefix": "/allowed"}],
            "allowed_checks": ["http.configuration"],
        },
        "http-project",
    )
    run = service.create_run(actor, project["id"], {}, "http-run")
    asset = service.list_assets(actor, project["id"])[0]
    result = implementation.Executor(
        service,
        transport=controlled_transport(implementation, fixture_http),
        resolver=lambda host, port: ["93.184.216.34"],
    ).execute(actor, run, asset, "http.configuration")
    assert result["status"] == "observed"
    receipt = service.record_check_result(
        actor,
        run["id"],
        asset["id"],
        "http.configuration",
        result,
        "http-result",
        generation=run["generation"],
    )
    workspace = service.workspace(actor, project["id"])
    assert "fixture-secret" not in json.dumps(workspace)
    assert workspace["coverage"]["summary"]["observed"] == 1
    assert all(
        item["classification"] == "observation" and item["severity"] == "info"
        for item in workspace["findings"]
    )
    raw = service.evidence_content(actor, receipt["evidence_ids"][0])
    assert "fixture-secret" in (raw.decode("utf8") if isinstance(raw, bytes) else str(raw))


def test_real_zip_source_candidates_are_bound_to_current_digest(implementation, real_domain):
    import io
    import zipfile

    service, actor, grant = real_domain
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w") as archive:
        archive.writestr("wrapped/app.py", 'password="not-a-real-credential"\neval(user_input)\n')
    source = service.runtime.tools.coding.upload(actor, content.getvalue(), "fixture.zip", grant["id"])
    project = service.create_project(
        actor,
        {
            "name": "Source",
            "grant_id": grant["id"],
            "environment": "source",
            "source_ids": [source["id"]],
            "allowed_checks": ["source.static_candidates"],
        },
        "source-project",
    )
    run = service.create_run(actor, project["id"], {}, "source-run")
    asset = service.list_assets(actor, project["id"])[0]
    executor = implementation.Executor(service)
    result = executor.execute(actor, run, asset, "source.static_candidates")
    assert result["status"] == "observed"
    assert all(item["classification"] == "candidate" for item in result["observations"])
    assert "not-a-real-credential" not in json.dumps(result)
    directory = service.runtime.tools.coding.source_directory(source) / source["source_subdirectory"]
    (directory / "app.py").write_text("eval(changed_input)\n", encoding="utf8")
    assert executor.execute(actor, run, asset, "source.static_candidates")["status"] == "blocked"


def test_real_source_prehash_stops_between_slow_file_chunks(implementation, real_domain, monkeypatch):
    import io
    import zipfile
    from pathlib import Path

    service, actor, grant = real_domain
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w") as archive:
        archive.writestr("wrapped/large.py", b"x" * (8 * 65536))
    source = service.runtime.tools.coding.upload(actor, content.getvalue(), "large.zip", grant["id"])
    project = service.create_project(
        actor,
        {
            "name": "Short source",
            "grant_id": grant["id"],
            "environment": "source",
            "source_ids": [source["id"]],
            "rules": {"timeout_seconds": 0.1},
            "allowed_checks": ["source.static_candidates"],
        },
        "short-source-project",
    )
    run = service.create_run(actor, project["id"], {}, "short-source-run")
    asset = service.list_assets(actor, project["id"])[0]
    selected = (
        service.runtime.tools.coding.source_directory(source) / source["source_subdirectory"] / "large.py"
    )
    original_open = Path.open
    reads, unbounded_reads = [], []

    class SlowReader:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            self.stream.__enter__()
            return self

        def __exit__(self, *args):
            return self.stream.__exit__(*args)

        def __getattr__(self, name):
            return getattr(self.stream, name)

        def read(self, size=-1):
            reads.append(size)
            time.sleep(0.025)
            return self.stream.read(size)

        def readinto(self, buffer):
            unbounded_reads.append(len(buffer))
            time.sleep(0.35)
            return self.stream.readinto(buffer)

    def slow_open(path, *args, **kwargs):
        stream = original_open(path, *args, **kwargs)
        return SlowReader(stream) if path == selected and args and args[0] == "rb" else stream

    monkeypatch.setattr(Path, "open", slow_open)
    started = time.monotonic()
    report = implementation.Executor(service).execute(actor, run, asset, "source.static_candidates")
    assert report["status"] == "failed"
    assert time.monotonic() - started < 0.25
    assert reads and all(size == 65536 for size in reads)
    assert not unbounded_reads


def test_real_imported_har_url_review_is_asset_bounded_without_replay(implementation, real_domain):
    service, actor, grant = real_domain
    project = service.create_project(
        actor,
        {
            "name": "Traffic",
            "grant_id": grant["id"],
            "targets": [{"url": "http://fixture.example", "path_prefix": "/allowed"}],
            "allowed_checks": ["traffic.review"],
        },
        "traffic-project",
    )
    asset = service.add_asset(actor, project["id"], {"url": "http://fixture.example/allowed"}, "url")
    entries = [
        {
            "request": {"method": "POST", "url": "http://fixture.example/allowed", "headers": []},
            "response": {"status": 200, "content": {"text": "private-body"}},
        },
        {
            "request": {"method": "POST", "url": "http://fixture.example/allowed/other", "headers": []},
            "response": {"status": 503, "content": {"text": "other-private-body"}},
        },
    ]
    service.import_traffic(actor, project["id"], {"har": {"log": {"entries": entries}}}, "har")
    run = service.create_run(actor, project["id"], {"assets": [asset["id"]]}, "traffic-run")
    result = implementation.Executor(service).execute(actor, run, asset, "traffic.review")
    assert result["status"] == "passed"
    assert result["metrics"]["requests"] == 0
    assert result["evidence"][0]["metadata"]["reviewed_entries"] == 1
    assert "private-body" not in json.dumps(result)


@pytest.mark.skipif(
    os.environ.get("HIVE_TEST_SECURITY_DOCKER") != "1", reason="explicit isolated Docker acceptance"
)
def test_real_network_none_docker_http_lab(tmp_path, real_domain, implementation):
    from hive.security_workbench.lab import DockerFixtureLab

    lab = DockerFixtureLab()
    assert lab.health()["available"]
    service, actor, grant = real_domain
    project = service.create_project(
        actor,
        {
            "name": "Isolated lab",
            "grant_id": grant["id"],
            "environment": "lab",
            "allowed_checks": ["lab.http_fixture"],
        },
        "lab-project",
    )
    run = service.create_run(actor, project["id"], {}, "lab-run")
    asset = service.list_assets(actor, project["id"])[0]
    report = implementation.Executor(service, lab=lab).execute(actor, run, asset, "lab.http_fixture")
    assert report["status"] == "observed"
    assert report["metrics"]["requests"] == 2
    assert report["isolation"]["network"] == "none"
    assert report["isolation"]["read_only"] is True
    assert report["isolation"]["labels_verified"] is True
    assert report["evidence"]
    receipt = service.record_check_result(
        actor, run["id"], asset["id"], "lab.http_fixture", report, "lab-result", generation=run["generation"]
    )
    assert len(receipt["evidence_ids"]) == 1
    assert service.coverage(actor, project["id"])["summary"]["observed"] == 1
    (tmp_path / "security-lab.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8"
    )


@pytest.mark.skipif(
    os.environ.get("HIVE_TEST_SECURITY_DOCKER") != "1", reason="explicit isolated Docker acceptance"
)
def test_real_docker_lab_point_one_second_budget_cannot_succeed(real_domain, implementation, tmp_path):
    from hive.security_workbench.lab import DockerFixtureLab

    lab = DockerFixtureLab()
    assert lab.health()["available"]
    service, actor, grant = real_domain
    project = service.create_project(
        actor,
        {
            "name": "Short lab",
            "grant_id": grant["id"],
            "environment": "lab",
            "allowed_checks": ["lab.http_fixture"],
            "rules": {"timeout_seconds": 0.1},
        },
        "short-lab",
    )
    run = service.create_run(actor, project["id"], {}, "short-lab-run")
    asset = service.list_assets(actor, project["id"])[0]
    started = time.monotonic()
    report = implementation.Executor(service, lab=lab).execute(actor, run, asset, "lab.http_fixture")
    elapsed = time.monotonic() - started
    assert report["status"] == "failed"
    assert elapsed < 0.4
    assert report["metrics"]["requests"] == 0
    (tmp_path / "short-lab.json").write_text(
        json.dumps({"result": report, "elapsed": elapsed}), encoding="utf8"
    )
