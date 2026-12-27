import base64
import json

import pytest
from pydantic import ValidationError

from hive.mcp_client import alias
from hive.models import MCPServerCreate
from hive.web import summary
from hive.web_routing import search_result
from tests.test_web_tools import tools_task


def source(runtime, user, **changes):
    data = MCPServerCreate(
        name="Local retrieval",
        url="http://127.0.0.1:8899/mcp",
        allow_private_network=True,
    ).model_dump(exclude={"headers", "env", "scope"})
    return runtime.store.create(
        "mcp_servers",
        {
            **data,
            "retrieval": {"search_tool": "search", "read_tool": "read_page", "priority": 10},
            "tools": [{"name": name, "input_schema": {"type": "object"}} for name in ("search", "read_page")],
            "encrypted_secrets": runtime.vault.seal(json.dumps({"headers": {}, "env": {}})),
            **changes,
        },
        user,
    )


def test_mcp_retrieval_mapping_is_a_validated_persistent_contract():
    config = MCPServerCreate(
        name="Search",
        url="http://127.0.0.1:8899/mcp",
        retrieval={"search_tool": "search", "read_tool": "read_page", "priority": 10},
    )
    assert config.model_dump()["retrieval"]["search_tool"] == "search"
    with pytest.raises(ValidationError):
        MCPServerCreate(name="Bad", url="http://localhost/mcp", retrieval={"priority": "wrong"})


def test_routed_results_include_official_subdomains_and_reject_irrelevant_or_private_sources():
    result = search_result(
        {
            "results": [
                {"title": "Random item", "url": "https://agency.gov/unrelated", "snippet": "Weather"},
                {
                    "title": "Current release",
                    "url": "https://www.agency.gov/release",
                    "snippet": "Verified publication",
                },
                {"title": "Current release", "url": "http://169.254.169.254/", "snippet": "Current release"},
            ]
        },
        {"query": "current release", "domains": ["agency.gov"]},
    )
    assert [r["url"] for r in result["results"]] == ["https://www.agency.gov/release"]


def test_browser_search_redirects_are_resolved_before_official_domain_filtering():
    target = "https://www.agency.gov/release"
    encoded = base64.urlsafe_b64encode(target.encode()).decode().rstrip("=")
    result = search_result(
        {
            "results": [
                {
                    "title": "Current release",
                    "url": "https://www.bing.com/ck/a?u=a1" + encoded,
                    "snippet": "Current release",
                }
            ]
        },
        {"query": "current release", "domains": ["agency.gov"]},
    )
    assert result["results"][0]["url"] == target


def test_provider_diagnostics_cannot_overflow_dehydrated_search_context():
    result = {
        "query": "官方政策",
        "engine": "searxng",
        "retrieved_at": "now",
        "results": [{"title": "结果" * 200, "url": "https://agency.gov/release", "snippet": "正文" * 500}],
        "attempts": [
            {"engine": "engine" * 100, "error": "错误" * 1000, "status": "unavailable"} for _ in range(12)
        ],
    }
    compact = summary(result)
    assert len(compact.encode()) <= 3000
    assert json.loads(compact)["results"]


@pytest.mark.asyncio
async def test_routed_reader_preserves_full_body_pagination_and_access_checks(environment, monkeypatch):
    runtime, user, task, grant = tools_task(environment)
    server = source(runtime, user)
    runtime.store.update(
        "grants",
        grant["id"],
        user,
        {
            "tools": [*grant["tools"], alias(server["id"], "read_page")],
            "allow_private_network": True,
        },
    )
    checked = []

    async def checked_ip(host, port, allow_private=False):
        assert allow_private is False
        checked.append(host)
        return "8.8.8.8"

    async def reader(principal, task, grant, definition, args, workspace):
        assert args == {"url": "https://agency.gov/source"}
        return {
            "structuredContent": {
                "url": args["url"],
                "title": "Source",
                "content": "abcdefghi",
                "published_at": "2026-11-01",
            }
        }

    monkeypatch.setattr(runtime.tools, "checked_ip", checked_ip)
    monkeypatch.setattr(runtime.tools.mcp, "call", reader)
    receipt = await runtime.tools.execute(
        user,
        task,
        "web.read",
        {
            "url": "https://agency.gov/source",
            "offset": 3,
            "limit": 3,
        },
        "read-routed",
    )
    page = json.loads(runtime.tools.read_receipt(task, receipt))
    assert page["content"] == "def" and page["total_characters"] == 9
    assert page["published_at"] == "2026-11-01"
    assert checked == ["agency.gov", "agency.gov"]


@pytest.mark.asyncio
async def test_builtin_search_routes_to_authorized_mcp_and_archives_provenance(environment, monkeypatch):
    runtime, user, task, grant = tools_task(environment)
    server = source(runtime, user)
    routed_name = alias(server["id"], "search")
    runtime.store.update(
        "grants",
        grant["id"],
        user,
        {
            "allow_private_network": True,
            "tools": [*grant["tools"], routed_name],
        },
    )
    calls = []

    async def call(principal, worker, authorization, definition, arguments, workspace):
        runtime.tools.mcp.validate_call(principal, worker, authorization, definition)
        calls.append(arguments)
        return {
            "structuredContent": {
                "query": arguments["query"],
                "engine": "searxng/duckduckgo",
                "retrieved_at": "now",
                "results": [
                    {"title": "Official", "url": "https://agency.gov/item", "snippet": "Release"},
                    {"title": "Duplicate", "url": "https://agency.gov/item", "snippet": "Repeated"},
                    {"title": "Other", "url": "https://other.gov/item", "snippet": "Other"},
                ],
                "attempts": [{"engine": "duckduckgo", "status": "ok"}],
            }
        }

    async def no_native(*args, **kwargs):
        pytest.fail("A successful configured service must not hit legacy HTML search")

    monkeypatch.setattr(runtime.tools.mcp, "call", call)
    monkeypatch.setattr(runtime.tools, "request", no_native)
    receipt = await runtime.tools.execute(
        user,
        task,
        "web.search",
        {
            "query": "Release",
            "domains": ["agency.gov"],
            "max_results": 5,
        },
        "routed",
    )
    result = json.loads(runtime.tools.read_receipt(task, receipt))
    assert len(result["results"]) == 1
    assert result["provider"]["server_id"] == server["id"]
    assert result["provider"]["tool"] == routed_name
    assert "duckduckgo" in json.loads(receipt["summary"])["engine"]
    assert len(calls) == 1
    assert (
        await runtime.tools.execute(
            user,
            task,
            "web.search",
            {
                "query": "Release",
                "domains": ["agency.gov"],
                "max_results": 5,
            },
            "routed",
        )
        == receipt
    )
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("restriction", ["no_alias", "no_private", "disabled", "ancestor"])
async def test_routing_cannot_bypass_mcp_permissions(environment, monkeypatch, restriction):
    runtime, user, task, grant = tools_task(environment)
    server = source(runtime, user, enabled=restriction != "disabled")
    runtime.store.update(
        "grants",
        grant["id"],
        user,
        {
            "tools": grant["tools"]
            if restriction == "no_alias"
            else [*grant["tools"], alias(server["id"], "search")],
            "allow_private_network": restriction != "no_private",
        },
    )
    if restriction == "ancestor":
        runtime.store.update("tasks", task["id"], user, {"mcp_server_ids": []})
        task = runtime.store.get("tasks", task["id"], user)

    async def forbidden(*args, **kwargs):
        pytest.fail("Restricted MCP must not be contacted")

    async def native(grant, url, method, body, key, **kwargs):
        return {
            "content_bytes": b"<rss><channel><item><title>Release</title><link>https://agency.gov/a</link></item></channel></rss>"
        }

    monkeypatch.setattr(runtime.tools.mcp, "call", forbidden)
    monkeypatch.setattr(runtime.tools, "request", native)
    receipt = await runtime.tools.execute(user, task, "web.search", {"query": "Release"}, "fallback")
    result = json.loads(runtime.tools.read_receipt(task, receipt))
    assert result["engine"] == "bing"


@pytest.mark.asyncio
async def test_bad_mcp_output_falls_back_with_a_diagnostic_not_false_evidence(environment, monkeypatch):
    runtime, user, task, grant = tools_task(environment)
    server = source(runtime, user)
    runtime.store.update(
        "grants",
        grant["id"],
        user,
        {
            "tools": [*grant["tools"], alias(server["id"], "search")],
            "allow_private_network": True,
        },
    )

    async def invalid(*args, **kwargs):
        return {"structuredContent": {"results": "Error: captcha page"}}

    async def native(grant, url, method, body, key, **kwargs):
        return {
            "content_bytes": b"<rss><channel><item><title>Release</title><link>https://agency.gov/a</link></item></channel></rss>"
        }

    monkeypatch.setattr(runtime.tools.mcp, "call", invalid)
    monkeypatch.setattr(runtime.tools, "request", native)
    receipt = await runtime.tools.execute(user, task, "web.search", {"query": "Release"}, "bad-provider")
    result = json.loads(runtime.tools.read_receipt(task, receipt))
    assert result["engine"] == "bing"
    assert result["attempts"][0]["status"] == "unavailable"
    assert result["attempts"][0]["server_id"] == server["id"]
