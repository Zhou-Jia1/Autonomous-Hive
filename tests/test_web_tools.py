import json
import socket

import httpx
import pytest

from hive.auth import Auth
from hive.models import GrantCreate, TaskCreate
from hive.runtime import Runtime
from hive.tools import ToolError
from hive.web import WebResearch, extract_page, host_matches


def tools_task(environment):
    store, user, vault, _, provider = environment
    grant = store.create("grants", GrantCreate(name="Research").model_dump(), user)
    runtime = Runtime(store, vault, store.data_dir)
    task = runtime.create_task(
        user,
        TaskCreate(
            title="Research",
            goal="Verify current official sources",
            grant_id=grant["id"],
            provider_id=provider["id"],
        ),
    )
    return runtime, user, task, grant


def test_new_authorizations_and_model_context_include_real_web_tools(environment):
    runtime, user, task, grant = tools_task(environment)
    context = runtime.context(user, task)
    names = {tool["name"] for tool in context["tools"]}
    assert {"web.search", "web.read"} <= names
    assert context["current_time_utc"].endswith("+00:00")
    runtime.store.update("grants", grant["id"], user, {"revoked": True})
    assert runtime.tools.catalogue(user, task) == []


@pytest.mark.asyncio
async def test_search_and_source_read_produce_replayable_dated_evidence(environment, monkeypatch):
    runtime, user, task, _ = tools_task(environment)
    calls = []

    async def request(grant, url, method, body, key, **options):
        calls.append(url)
        assert method == "GET" and body is None and options == {"public_read": True, "raw": True}
        if "bing.com" in url:
            content = b"<rss><channel><item><title>Official release</title><link>https://agency.gov/release</link><description>Current release</description><pubDate>search index date</pubDate></item><item><title>Other</title><link>https://elsewhere.example/</link></item></channel></rss>"
            content_type = "text/xml"
        else:
            content = b'<html><title>Official release</title><meta property="article:published_time" content="2026-11-01"><nav>Ignore this</nav><main>Verified body <a href="/data">Data</a></main></html>'
            content_type = "text/html"
        return {"url": url, "content_bytes": content, "content_type": content_type}

    monkeypatch.setattr(runtime.tools, "request", request)
    receipt = await runtime.tools.execute(
        user, task, "web.search", {"query": "current release", "domains": ["agency.gov"]}, "search-key"
    )
    result = json.loads(runtime.tools.read_receipt(task, receipt))
    assert len(result["results"]) == 1 and result["results"][0]["url"] == "https://agency.gov/release"
    assert "published_at" not in result["results"][0]
    source = await runtime.tools.execute(
        user, task, "web.read", {"url": result["results"][0]["url"]}, "read-key"
    )
    page = json.loads(runtime.tools.read_receipt(task, source))
    assert page["published_at"] == "2026-11-01" and page["retrieved_at"] != page["published_at"]
    assert "Verified body" in page["content"] and "Ignore this" not in page["content"]
    assert json.loads(source["summary"])["url"] == "https://agency.gov/release"
    assert await runtime.tools.execute(user, task, "web.read", {"url": page["url"]}, "read-key") == source
    assert len(calls) == 2
    assert all(
        operation["replay_safe"] for operation in runtime.store.list("operations", user, task_id=task["id"])
    )


def test_source_metadata_and_missing_dates_are_not_inferred():
    page = extract_page(
        b'<html><script type="application/ld+json">{"@type":"Article","datePublished":"2026-10-12"}</script><main>Actual text</main></html>',
        "https://agency.gov/page",
    )
    assert page["published_at"] == "2026-10-12"
    assert extract_page(b"<main>Undated body</main>", "https://agency.gov/page")["published_at"] is None


def install_transport(monkeypatch, handler):
    original = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        "hive.tools.httpx.AsyncClient", lambda **options: original(transport=transport, **options)
    )


@pytest.mark.asyncio
async def test_public_web_revalidates_redirect_and_never_uses_private_network(environment, monkeypatch):
    runtime, _, _, _ = tools_task(environment)
    calls = []

    def resolve(host, port, **kwargs):
        return [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                0,
                "",
                ("127.0.0.1" if host == "127.0.0.1" else "8.8.8.8", port),
            )
        ]

    def handle(request):
        calls.append(request)
        return httpx.Response(302, headers={"location": "http://127.0.0.1/secrets"})

    monkeypatch.setattr("hive.tools.socket.getaddrinfo", resolve)
    install_transport(monkeypatch, handle)
    with pytest.raises(ToolError, match="Private network"):
        await runtime.tools.request(
            {"allow_private_network": True},
            "https://public.example/",
            "GET",
            None,
            "redirect",
            public_read=True,
        )
    assert len(calls) == 1 and calls[0].url.host == "8.8.8.8"
    assert "authorization" not in calls[0].headers


@pytest.mark.asyncio
async def test_proxy_fake_dns_uses_confirmed_public_destination_not_fake_ip(environment, monkeypatch):
    runtime, _, _, _ = tools_task(environment)
    resolutions = []
    monkeypatch.setattr(
        "hive.tools.socket.getaddrinfo",
        lambda host, port, **options: [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("198.18.0.5", port))],
    )

    async def public_dns(host):
        resolutions.append(host)
        return ["8.8.8.8"]

    def handle(request):
        assert request.url.host == "8.8.8.8" and request.headers["Host"] == "agency.gov"
        return httpx.Response(200, text="<main>Public</main>", headers={"content-type": "text/html"})

    monkeypatch.setattr(runtime.tools, "public_dns", public_dns)
    install_transport(monkeypatch, handle)
    assert (await runtime.tools.request({}, "https://agency.gov/", "GET", None, "proxy", public_read=True))[
        "status"
    ] == 200
    with pytest.raises(ToolError, match="Private network"):
        await runtime.tools.request({}, "http://198.18.0.5/", "GET", None, "literal", public_read=True)
    assert resolutions == ["agency.gov"]


@pytest.mark.asyncio
async def test_public_dns_rejects_nonpublic_upstream_answer(environment, monkeypatch):
    runtime, _, _, _ = tools_task(environment)
    install_transport(
        monkeypatch, lambda request: httpx.Response(200, json={"Answer": [{"type": 1, "data": "127.0.0.1"}]})
    )
    with pytest.raises(ToolError, match="public destination"):
        await runtime.tools.public_dns("agency.gov")


def test_http_wildcards_and_ambiguous_domain_input():
    assert host_matches("www.agency.gov", "*")
    assert host_matches("api.agency.gov", "*.agency.gov")
    assert not host_matches("agency.gov.evil.example", "*.agency.gov")
    with pytest.raises(ValueError, match="not wildcards"):
        GrantCreate(name="Misleading", domains=["所有的"])


@pytest.mark.asyncio
async def test_empty_search_is_an_explicit_failure_not_fabricated_results():
    async def request(*args, **kwargs):
        return {"content_bytes": b"<rss><channel/></rss>"}

    with pytest.raises(ValueError, match="No usable public results"):
        await WebResearch(request).search({}, {"query": "unlikely query"}, "empty")


def test_shared_task_remains_visible_when_its_grant_is_private(tmp_path):
    from fastapi.testclient import TestClient

    from hive.api import create_app

    app = create_app(tmp_path, run_workers=False)
    auth = Auth(app.state.store)
    alice, _ = auth.register("alice@example.com", "a long test password", "Alice")
    _bob, token = auth.register(
        "bob@example.com", "a long test password", "Bob", invite_token=auth.invite(alice)
    )
    grant = app.state.store.create("grants", GrantCreate(name="Private grant").model_dump(), alice)
    task = app.state.runtime.create_task(
        alice, TaskCreate(title="Shared", goal="Shared task", scope="team", grant_id=grant["id"])
    )
    with TestClient(app) as client:
        response = client.get(f"/api/tasks/{task['id']}", headers={"Authorization": "Bearer " + token})
        assert response.status_code == 200 and response.json()["available_tools"] is None


def test_article_inside_publisher_form_retains_body_and_publisher_dates():
    page = extract_page(
        b'<html><meta name="firstpublishedtime" content="2015-03-31-08:00:00">'
        b'<meta name="lastmodifiedtime" content="2015-04-01-09:00:00">'
        b'<body><nav>Navigation only</nav><form><div id="UCAP-CONTENT">'
        b"<p>The actual regulation contains the verified article text.</p>"
        b'</div><input value="Print"></form></body></html>',
        "https://agency.gov/regulation",
    )
    assert "verified article text" in page["content"]
    assert "Navigation only" not in page["content"]
    assert page["published_at"] == "2015-03-31-08:00:00"
    assert page["modified_at"] == "2015-04-01-09:00:00"


@pytest.mark.asyncio
async def test_search_uses_verified_source_urls_when_primary_results_are_irrelevant():
    calls = []

    async def request(grant, url, *args, **kwargs):
        calls.append(url)
        if "bing.com" in url:
            return {
                "content_bytes": b"<rss><channel><item><title>Unrelated celebrity</title>"
                b"<link>https://unrelated.example/person</link></item></channel></rss>"
            }
        if "sogou.com" in url:
            return {
                "content_bytes": b'<div class="vrwrap"><h3><a href="/link?opaque">Deposit insurance regulation</a></h3>'
                b'<div id="cacheresult_summary_1">Deposit insurance coverage</div>'
                b'<div data-url="https://agency.gov/deposit-insurance"></div></div>'
            }
        return {"content_bytes": b"<html><title>Google Search</title>Please enable JavaScript</html>"}

    result = await WebResearch(request).search(
        {}, {"query": "deposit insurance regulation", "domains": ["agency.gov"]}, "fallback"
    )
    assert result["engine"] == "sogou"
    assert result["results"][0]["url"] == "https://agency.gov/deposit-insurance"
    assert result["attempts"][0]["status"] == "no_matching_results"
    assert len(calls) <= 3


@pytest.mark.asyncio
async def test_search_does_not_accept_zero_topic_overlap_as_success():
    async def request(grant, url, *args, **kwargs):
        if "bing.com" in url:
            return {
                "content_bytes": b"<rss><channel><item><title>Unrelated celebrity</title>"
                b"<link>https://unrelated.example/person</link></item></channel></rss>"
            }
        return {"content_bytes": b"<html><title>Search</title>No results</html>"}

    with pytest.raises(ValueError, match="No usable public results"):
        await WebResearch(request).search({}, {"query": "deposit insurance regulation"}, "unrelated")


@pytest.mark.asyncio
async def test_domain_search_can_shorten_redundant_organization_words():
    from urllib.parse import parse_qs, urlsplit

    async def request(grant, url, *args, **kwargs):
        query = parse_qs(urlsplit(url).query).get("q", [""])[0]
        if query == "site:federalreserve.gov monetary policy":
            return {
                "content_bytes": b"<rss><channel><item><title>Federal Reserve monetary policy</title>"
                b"<link>https://www.federalreserve.gov/monetarypolicy.htm</link></item></channel></rss>"
            }
        if "bing.com" in url:
            return {
                "content_bytes": b"<rss><channel><item><title>Federal Pizza</title>"
                b"<link>https://pizza.example/</link></item></channel></rss>"
            }
        return {"content_bytes": b"<html>No search results</html>"}

    result = await WebResearch(request).search(
        {}, {"query": "Federal Reserve monetary policy", "domains": ["federalreserve.gov"]}, "scoped-query"
    )
    assert result["results"][0]["url"] == "https://www.federalreserve.gov/monetarypolicy.htm"


@pytest.mark.asyncio
async def test_public_read_denial_is_a_failed_receipt_that_can_be_replayed(environment, monkeypatch):
    runtime, user, task, _grant = tools_task(environment)
    calls = []

    async def denied(*args, **kwargs):
        calls.append(1)
        response = httpx.Response(403, request=httpx.Request("GET", "https://8.8.8.8/source"))
        response.raise_for_status()

    monkeypatch.setattr(runtime.tools, "request", denied)
    receipt = await runtime.tools.execute(
        user, task, "web.read", {"url": "https://agency.gov/source"}, "source-denied"
    )
    result = json.loads(runtime.tools.read_receipt(task, receipt))
    assert result["ok"] is False and result["url"] == "https://agency.gov/source"
    assert result["error"]["status_code"] == 403 and not result["error"]["retryable"]
    operation = runtime.store.list("operations", user, task_id=task["id"])[0]
    assert operation["status"] == "failed" and operation["receipt"] == receipt
    assert (
        await runtime.tools.execute(
            user, task, "web.read", {"url": "https://agency.gov/source"}, "source-denied"
        )
        == receipt
    )
    assert len(calls) == 1
