import json

import pytest

from hive.models import TaskCreate
from hive.runtime import Runtime
from hive.tools import ToolError


def make_tools(environment):
    store, user, vault, grant, provider = environment
    runtime = Runtime(store, vault, store.data_dir)
    task = runtime.create_task(
        user,
        TaskCreate(title="Files", goal="Work with files", grant_id=grant["id"], provider_id=provider["id"]),
    )
    return runtime.tools, store, user, task, grant


@pytest.mark.asyncio
async def test_tool_receipts_are_dehydrated_persistent_and_reused(environment):
    tools, store, user, task, _ = make_tools(environment)
    receipt = await tools.execute(
        user, task, "files.write", {"path": "report.txt", "content": "hello"}, "op-1"
    )
    assert tools.scoped_path(task, "report.txt").read_text() == "hello"
    assert tools.scoped_path(task, receipt["pointer"]).is_file()
    again = await tools.execute(user, task, "files.write", {"path": "report.txt", "content": "hello"}, "op-1")
    assert again == receipt
    assert len(store.list("operations", user, task_id=task["id"])) == 1


@pytest.mark.asyncio
async def test_evidence_pages_expose_complete_text_and_continuation_in_model_summary(environment):
    tools, store, user, task, _ = make_tools(environment)
    output = {"article": '已核验正文\\"\n' * 500}
    artifact = store.create("artifacts", {"output": output}, user, task_id=task["id"])
    expected = json.dumps(output, ensure_ascii=False)
    recovered, offset = "", 0
    for number in range(30):
        receipt = await tools.execute(
            user,
            task,
            "artifacts.read",
            {"id": artifact["id"], "offset": offset, "limit": 10000},
            f"page-{number}",
        )
        assert len(receipt["summary"].encode()) <= 3000
        page = json.loads(receipt["summary"])
        assert page["offset"] == offset and page["total_characters"] == len(expected)
        recovered += page["content"]
        if page["next_offset"] == len(expected):
            break
        assert page["next_offset"] > offset
        offset = page["next_offset"]
    assert recovered == expected


@pytest.mark.asyncio
async def test_workspace_report_can_be_read_to_end_without_truncated_json(environment):
    import hashlib

    tools, _store, user, task, _ = make_tools(environment)
    text = '报告：已核验正文\\"\n' * 600
    tools.scoped_path(task, "report.md").write_text(text, encoding="utf-8")
    recovered, offset = "", 0
    for index in range(50):
        receipt = await tools.execute(
            user,
            task,
            "files.read",
            {"path": "report.md", "offset": offset, "limit": 10000},
            f"report-page-{index}",
        )
        assert len(receipt["summary"].encode()) <= 2800
        page = json.loads(receipt["summary"])
        assert page["offset"] == offset and page["total_characters"] == len(text)
        assert (
            page["source_sha256"]
            == hashlib.sha256(tools.scoped_path(task, "report.md").read_bytes()).hexdigest()
        )
        recovered += page["content"]
        if page["next_offset"] == len(text):
            break
        assert page["next_offset"] > offset
        offset = page["next_offset"]
    assert recovered == text


@pytest.mark.asyncio
async def test_paths_and_revocations_are_enforced(environment):
    tools, store, user, task, grant = make_tools(environment)
    with pytest.raises(ToolError, match="workspace"):
        await tools.execute(user, task, "files.read", {"path": "../../vault.key"}, "bad-path")
    store.update("grants", grant["id"], user, {"revoked": True})
    with pytest.raises(ToolError, match="revoked"):
        await tools.execute(user, task, "files.list", {}, "revoked")


@pytest.mark.asyncio
async def test_private_network_and_unapproved_host_rejected(environment):
    tools, _, _, _, grant = make_tools(environment)
    with pytest.raises(ToolError, match="outside"):
        await tools.request(grant, "https://other.example.com/", "GET", None, "host")
    grant["domains"] = ["127.0.0.1"]
    with pytest.raises(ToolError, match="Private network"):
        await tools.request(grant, "http://127.0.0.1/", "GET", None, "private")


@pytest.mark.asyncio
async def test_archives_are_outside_workspace_and_evidence_checks_hash(environment):
    tools, store, user, task, _ = make_tools(environment)
    receipt = await tools.execute(
        user, task, "files.write", {"path": "result.txt", "content": "real"}, "original"
    )
    archived = tools.scoped_path(task, receipt["pointer"])
    assert not archived.is_relative_to(tools.workspace(task))
    with pytest.raises(ToolError, match="protected"):
        await tools.execute(
            user, task, "files.write", {"path": receipt["pointer"], "content": "forged"}, "tamper"
        )
    archived.write_text('{"forged":true}', encoding="utf-8")
    operation = store.list("operations", user, task_id=task["id"])[0]
    with pytest.raises(ToolError, match="integrity"):
        await tools.execute(user, task, "artifacts.read", {"id": operation["id"]}, "read-forgery")


def test_credentials_require_explicit_grant_scope(environment):
    tools, store, user, _task, grant = make_tools(environment)
    vault = environment[2]
    credential = store.create(
        "credentials",
        {"name": "Secret", "encrypted_headers": vault.seal('{"Authorization":"Bearer protected"}')},
        user,
    )
    with pytest.raises(ToolError, match="outside"):
        tools.credential_headers(user, grant, credential["id"])
    grant["credential_ids"] = [credential["id"]]
    assert tools.credential_headers(user, grant, credential["id"])["Authorization"] == "Bearer protected"


@pytest.mark.asyncio
async def test_large_http_download_streams_to_workspace_with_small_receipt(environment):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(6 * 1024 * 1024))
            self.end_headers()
            try:
                for _ in range(96):
                    self.wfile.write(b"x" * 65536)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    tools, store, user, task, grant = make_tools(environment)
    store.update("grants", grant["id"], user, {"domains": ["127.0.0.1"], "allow_private_network": True})
    try:
        receipt = await tools.execute(
            user,
            task,
            "http.download",
            {"url": f"http://127.0.0.1:{server.server_port}/data", "path": "data/source.bin"},
            "large-download",
        )
        assert tools.scoped_path(task, "data/source.bin").stat().st_size == 6 * 1024 * 1024
        assert receipt["bytes"] < 1000
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.mark.asyncio
async def test_output_overflow_cleans_up_cli_when_executor_daemon_hangs(environment, monkeypatch):
    import asyncio
    import sys

    tools, _, _, task, _ = make_tools(environment)
    create_process = asyncio.create_subprocess_exec
    processes = []

    async def replace_docker(*arguments, **options):
        if arguments[1] == "run":
            code = "import sys,time;sys.stdout.buffer.write(b'x'*1100000);sys.stdout.flush();time.sleep(30)"
        else:
            code = "import time;time.sleep(30)"
        process = await create_process(sys.executable, "-u", "-c", code, **options)
        processes.append(process)
        return process

    monkeypatch.setattr("hive.tools.shutil.which", lambda command: "docker")
    monkeypatch.setattr("hive.tools.asyncio.create_subprocess_exec", replace_docker)
    with pytest.raises(ToolError, match="output exceeded"):
        await asyncio.wait_for(tools.run_container(task, ["python", "-V"]), timeout=12)
    assert len(processes) == 2
    assert all(process.returncode is not None for process in processes)
