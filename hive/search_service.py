"""Local-only retrieval gateway: SearXNG, browser search and Firecrawl over MCP.

Run separately from task workers. Backends are explicit loopback services; this
module never sends requests to Tavily or a hosted Firecrawl endpoint.
"""

import argparse
import asyncio
import hmac
import ipaddress
import json
import re
import socket
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from mcp.server.fastmcp import FastMCP
from starlette.responses import JSONResponse
from starlette.routing import Route

from hive.auth import SecretVault
from hive.web import now
from hive.web_routing import compact_attempts, public_url, search_result


class SearchService:
    def __init__(self, endpoints, secrets=None, client=None):
        self.endpoints, self.secrets, self.client = endpoints, secrets or {}, client
        for name, url in endpoints.items():
            parsed = urlsplit(url)
            if name not in {"searxng", "fast", "mrkrsl", "firecrawl"}:
                raise ValueError("Unknown retrieval backend")
            if (
                parsed.scheme != "http"
                or parsed.hostname not in {"127.0.0.1", "::1", "localhost"}
                or parsed.username is not None
                or parsed.password is not None
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError("Self-hosted retrieval endpoints must be plain loopback HTTP URLs")
            _ = parsed.port

    @asynccontextmanager
    async def connection(self):
        if self.client:
            yield self.client
        else:
            async with httpx.AsyncClient(timeout=25, trust_env=False, follow_redirects=False) as client:
                yield client

    async def request(self, backend, path, *, method="GET", timeout=15, **kwargs):
        headers = {}
        key = self.secrets.get(backend + "_key")
        if key:
            headers["Authorization"] = "Bearer " + key
        async with (
            self.connection() as client,
            client.stream(
                method, self.endpoints[backend].rstrip("/") + path, headers=headers, timeout=timeout, **kwargs
            ) as response,
        ):
            response.raise_for_status()
            content = bytearray()
            async for chunk in response.aiter_bytes():
                content.extend(chunk)
                if len(content) > 5_000_000:
                    raise ValueError("Retrieval response exceeds 5 MB")
            return json.loads(content)

    async def backend_search(self, backend, query, count, *, engine=None):
        if backend == "searxng":
            params = {
                "q": query,
                "format": "json",
                "language": "zh-CN" if re.search(r"[\u4e00-\u9fff]", query) else "en",
            }
            if engine:
                params["engines"] = engine
            raw = await self.request(backend, "/search", params=params)
            attempts = [
                {"engine": str(pair[0])[:80], "status": "unavailable", "error": str(pair[1])[:120]}
                for pair in raw.get("unresponsive_engines", [])
                if isinstance(pair, list) and len(pair) > 1
            ]
            return {
                "engine": "searxng",
                "results": [
                    {
                        "url": item.get("url"),
                        "title": item.get("title"),
                        "snippet": item.get("content", ""),
                        "engines": item.get("engines", []),
                        **({"indexed_at": item["publishedDate"]} if item.get("publishedDate") else {}),
                    }
                    for item in raw.get("results", [])
                    if isinstance(item, dict)
                ],
                "attempts": attempts,
            }
        if backend == "fast":
            raw = await self.request(
                backend,
                "/search",
                method="POST",
                timeout=24,
                json={
                    "query": query[:500],
                    "engine": engine or "duckduckgo",
                    "depth": 1,
                    "format": "json",
                    "max_results": min(count * 2, 20),
                    "timeout": 22,
                },
            )
            return {**raw, "engine": "fast/" + str(raw.get("engine", "unknown"))}
        if backend == "mrkrsl":
            raw = await self.request(
                backend,
                "/search",
                method="POST",
                timeout=24,
                json={"query": query, "max_results": min(count * 2, 20)},
            )
            return {**raw, "engine": "mrkrsl/" + str(raw.get("engine", "unknown"))}
        raise ValueError("Backend does not implement search")

    async def search(self, query, max_results=5, domains=None):
        query, domains = query.strip(), domains or []
        if not query or len(query) > 2000 or not 1 <= max_results <= 10:
            raise ValueError("Invalid search query or result count")
        if any(not re.fullmatch(r"[a-zA-Z0-9.-]+", d) for d in domains) or len(domains) > 10:
            raise ValueError("Domains must be plain host names")
        scoped = query + (" (" + " OR ".join("site:" + d for d in domains) + ")" if domains else "")
        arguments = {"query": query, "max_results": max_results, "domains": domains}
        attempts = []
        for backend in ("searxng", "fast", "mrkrsl"):
            if backend not in self.endpoints:
                continue
            started = time.monotonic()
            try:
                raw = await self.backend_search(backend, scoped, max_results)
                attempts.extend(compact_attempts(raw.get("attempts", [])))
                result = search_result(raw, arguments)
                return {
                    **result,
                    "ok": True,
                    "attempts": compact_attempts(
                        [
                            *attempts,
                            {"provider": backend, "status": "ok"},
                        ]
                    ),
                    "elapsed_ms": round((time.monotonic() - started) * 1000),
                }
            except (httpx.HTTPError, ValueError, TimeoutError, OSError) as error:
                attempts.append(
                    {"provider": backend, "status": "unavailable", "error": self.error_code(error)}
                )
        return {
            "ok": False,
            "query": query,
            "results": [],
            "retrieved_at": now(),
            "attempts": compact_attempts(attempts),
            "error": "No configured source returned usable results",
        }

    @staticmethod
    def error_code(error):
        return (
            f"HTTP {error.response.status_code}"
            if isinstance(error, httpx.HTTPStatusError)
            else type(error).__name__
        )

    async def probe(self, engine, query="SearXNG documentation"):
        if engine not in {"duckduckgo", "bing", "google", "brave", "sogou", "baidu"}:
            raise ValueError("Unknown search engine")
        if "searxng" not in self.endpoints:
            return {"ok": False, "engine": engine, "error": "Local SearXNG is not configured"}
        raw = await self.backend_search("searxng", query[:500], 5, engine=engine)
        return {"ok": bool(raw["results"]), **raw, "requested_engine": engine, "retrieved_at": now()}

    async def read_page(self, url):
        parsed = public_url(url)
        resolved = await asyncio.to_thread(socket.getaddrinfo, parsed.hostname, parsed.port or 443)
        addresses = [item[4][0] for item in resolved]
        synthetic = ipaddress.ip_network("198.18.0.0/15")
        if addresses and all(ipaddress.ip_address(a) in synthetic for a in addresses):
            async with httpx.AsyncClient(timeout=8, trust_env=False) as dns_client:
                dns_response = await dns_client.get(
                    "https://dns.google/resolve", params={"name": parsed.hostname, "type": "A"}
                )
                dns_response.raise_for_status()
                addresses = [a["data"] for a in dns_response.json().get("Answer", []) if a.get("type") == 1]
        if not addresses or any(not ipaddress.ip_address(a).is_global for a in addresses):
            raise ValueError("Page target must resolve to public addresses")
        attempts = []
        for backend in ("firecrawl", "mrkrsl"):
            if backend not in self.endpoints:
                continue
            try:
                if backend == "firecrawl":
                    raw = await self.request(
                        backend,
                        "/v2/scrape",
                        method="POST",
                        timeout=24,
                        json={
                            "url": url,
                            "formats": ["markdown"],
                            "onlyMainContent": True,
                            "timeout": 20000,
                        },
                    )
                    data = raw.get("data", {})
                    metadata = data.get("metadata", {})
                    if not raw.get("success") or metadata.get("statusCode", 200) >= 400:
                        raise ValueError("Firecrawl did not return a successful source page")
                    body = {
                        "url": metadata.get("sourceURL", url),
                        "title": metadata.get("title", url),
                        "content": data.get("markdown", ""),
                        "published_at": metadata.get("publishedTime"),
                        "modified_at": metadata.get("modifiedTime"),
                    }
                else:
                    body = await self.request(backend, "/read", method="POST", timeout=24, json={"url": url})
                public_url(body.get("url"))
                if not isinstance(body.get("content"), str) or not body["content"].strip():
                    raise ValueError("Reader returned empty content")
                return {
                    **body,
                    "content": body["content"][:200000],
                    "engine": backend,
                    "ok": True,
                    "retrieved_at": now(),
                    "attempts": compact_attempts(attempts),
                }
            except (httpx.HTTPError, ValueError, TimeoutError, OSError) as error:
                attempts.append(
                    {"provider": backend, "status": "unavailable", "error": self.error_code(error)}
                )
        return {"ok": False, "url": url, "attempts": attempts, "error": "No reader returned verified content"}

    async def status(self):
        paths = {
            "searxng": "/config",
            "fast": "/health",
            "mrkrsl": "/health",
            "firecrawl": "/health/liveness",
        }

        async def check(name):
            try:
                data = await self.request(name, paths[name], timeout=3)
                return {
                    "provider": name,
                    "reachable": True,
                    "browser": data.get("browser"),
                    "note": "Health checks do not prove search engines accept this network",
                }
            except (httpx.HTTPError, ValueError, OSError) as error:
                return {"provider": name, "reachable": False, "error": self.error_code(error)}

        return {"providers": await asyncio.gather(*(check(n) for n in self.endpoints)), "checked_at": now()}


def create_search_app(service, token):
    if not token or len(token) < 32:
        raise ValueError("A private retrieval Bearer token of at least 32 characters is required")
    mcp = FastMCP("Hive local retrieval", json_response=True, stateless_http=True)

    @mcp.tool(structured_output=True)
    async def search(query: str, max_results: int = 5, domains: list[str] | None = None) -> dict[str, Any]:
        """Search SearXNG, then local browser fallbacks. Read source pages to verify dates and facts."""
        return await service.search(query, max_results, domains)

    @mcp.tool(structured_output=True)
    async def read_page(url: str) -> dict[str, Any]:
        """Return the full public page body, at most 200000 characters, for local pagination and archival."""
        return await service.read_page(url)

    @mcp.tool(structured_output=True)
    async def source_status() -> dict[str, Any]:
        """Check configured local services; this is not a search quality test."""
        return await service.status()

    @mcp.tool(structured_output=True)
    async def probe_engine(engine: str, query: str = "SearXNG documentation") -> dict[str, Any]:
        """Test one SearXNG engine explicitly, without falling back to a different engine."""
        return await service.probe(engine, query)

    app = mcp.streamable_http_app()
    app.routes.insert(0, Route("/health", lambda request: JSONResponse({"status": "ok"})))

    class PrivateService:
        async def __call__(self, scope, receive, send):
            if scope["type"] == "http" and scope["path"] != "/health":
                header = dict(scope["headers"]).get(b"authorization", b"")
                if not hmac.compare_digest(header, ("Bearer " + token).encode()):
                    await JSONResponse({"error": "Private retrieval authentication required"}, 401)(
                        scope, receive, send
                    )
                    return
            await app(scope, receive, send)

    return PrivateService()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    secrets = json.loads(SecretVault(config["data_dir"]).open(Path(config["secrets_file"]).read_text()))
    service = SearchService(config["endpoints"], secrets)
    import uvicorn

    uvicorn.run(
        create_search_app(service, secrets["gateway_key"]), host="127.0.0.1", port=config.get("port", 8899)
    )


if __name__ == "__main__":
    main()
