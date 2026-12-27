import asyncio
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from starlette.testclient import TestClient


@pytest.mark.asyncio
async def test_local_searxng_search_preserves_engine_failures_and_filters_duplicates():
    from hive.search_service import SearchService

    def handler(request):
        assert request.url.host == "127.0.0.1"
        assert request.url.params["format"] == "json"
        assert "site:agency.gov" in request.url.params["q"]
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "Release",
                        "url": "https://agency.gov/release",
                        "content": "Evidence",
                        "engines": ["duckduckgo"],
                    },
                    {"title": "Repeat", "url": "https://agency.gov/release#top", "content": "Repeat"},
                    {"title": "Wrong domain", "url": "https://agency.gov.evil.example/", "content": "Wrong"},
                ],
                "unresponsive_engines": [["google", "access denied"]],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = SearchService({"searxng": "http://127.0.0.1:8889"}, client=client)
        result = await service.search("Release", domains=["agency.gov"])
    assert len(result["results"]) == 1
    assert result["results"][0]["engines"] == ["duckduckgo"]
    assert any(a["engine"] == "google" and a["status"] == "unavailable" for a in result["attempts"])


@pytest.mark.asyncio
async def test_captcha_or_irrelevant_results_fall_back_to_local_browser():
    from hive.search_service import SearchService

    called = []

    def handler(request):
        called.append(request.url.port)
        if request.url.port == 8889:
            return httpx.Response(
                200, json={"results": [], "unresponsive_engines": [["duckduckgo", "CAPTCHA"]]}
            )
        assert request.url.port == 8897
        assert request.headers["authorization"] == "Bearer internal-test-key"
        return httpx.Response(
            200,
            json={
                "engine": "duckduckgo",
                "results": [
                    {"title": "Official", "url": "https://agency.gov/a", "snippet": "Release"},
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = SearchService(
            {"searxng": "http://127.0.0.1:8889", "fast": "http://127.0.0.1:8897"},
            secrets={"fast_key": "internal-test-key"},
            client=client,
        )
        result = await service.search("Release", domains=["agency.gov"])
    assert result["engine"] == "fast/duckduckgo"
    assert called == [8889, 8897]
    assert any(a.get("error") == "CAPTCHA" for a in result["attempts"])
    assert "internal-test-key" not in str(result)


@pytest.mark.asyncio
async def test_duckduckgo_probe_does_not_silently_test_a_different_engine():
    from hive.search_service import SearchService

    def handler(request):
        assert request.url.params["engines"] == "duckduckgo"
        return httpx.Response(200, json={"results": [], "unresponsive_engines": [["duckduckgo", "CAPTCHA"]]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = SearchService({"searxng": "http://127.0.0.1:8889"}, client=client)
        result = await service.probe("duckduckgo", "SearXNG documentation")
    assert result["ok"] is False
    assert result["attempts"][0]["error"] == "CAPTCHA"


@pytest.mark.asyncio
async def test_all_failed_sources_are_not_successful_evidence():
    from hive.search_service import SearchService

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(503, text="secret raw stack"))
    ) as client:
        service = SearchService({"searxng": "http://127.0.0.1:8889"}, client=client)
        result = await service.search("Release")
    assert result["ok"] is False and result["results"] == []
    assert result["attempts"][0]["error"] == "HTTP 503"
    assert "secret raw stack" not in str(result)


def test_self_hosted_service_does_not_silently_use_cloud_or_embedded_credentials():
    from hive.search_service import SearchService

    for url in [
        "https://api.firecrawl.dev",
        "http://key@127.0.0.1:3002",
        "http://127.0.0.1:3002/?key=secret",
    ]:
        with pytest.raises(ValueError):
            SearchService({"firecrawl": url})


def test_gateway_health_is_public_but_mcp_requires_private_bearer_token():
    from hive.search_service import SearchService, create_search_app

    token = "private-" + "x" * 40
    with TestClient(create_search_app(SearchService({}), token)) as client:
        assert client.get("/health").status_code == 200
        assert client.post("/mcp", json={}).status_code == 401
        assert client.post("/mcp", headers={"Authorization": "Bearer wrong"}, json={}).status_code == 401


@pytest.mark.asyncio
async def test_real_gateway_transport_returns_structured_content_and_schema():
    from hive.search_service import SearchService, create_search_app

    token = "private-" + "x" * 40
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": "Current release",
                            "url": "https://agency.gov/release",
                            "content": "Release",
                        }
                    ],
                },
            )
        )
    ) as client:
        app = create_search_app(SearchService({"searxng": "http://127.0.0.1:8889"}, client=client), token)
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", timeout_graceful_shutdown=1))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        deadline = time.monotonic() + 5
        while not server.started and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        assert server.started
        try:
            async with (
                httpx.AsyncClient(
                    headers={"Authorization": "Bearer " + token}, trust_env=False
                ) as http_client,
                streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=http_client) as (
                    read,
                    write,
                    _,
                ),
                ClientSession(read, write) as session,
            ):
                await session.initialize()
                definitions = await session.list_tools()
                tool = next(t for t in definitions.tools if t.name == "search")
                assert tool.outputSchema is not None
                result = await session.call_tool("search", {"query": "Current release"})
                assert not result.isError
                assert result.structuredContent["results"][0]["url"] == "https://agency.gov/release"
        finally:
            server.should_exit = True
            await asyncio.to_thread(thread.join, 6)
            listener.close()


@pytest.mark.asyncio
async def test_public_reader_rejects_private_targets_before_contacting_any_backend():
    from hive.search_service import SearchService

    def forbidden(request):
        pytest.fail("Private page targets must not reach Firecrawl")

    async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden)) as client:
        service = SearchService({"firecrawl": "http://127.0.0.1:3002"}, client=client)
        with pytest.raises(ValueError):
            await service.read_page("http://127.0.0.1/admin")
