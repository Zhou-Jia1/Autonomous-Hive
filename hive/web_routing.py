"""Opt-in retrieval through authorized MCP services, with attributable fallback."""

import asyncio
import base64
import binascii
import ipaddress
import re
from urllib.parse import parse_qs, urlsplit

import httpx
from jsonschema import ValidationError, validate

from hive.mcp_client import MCPError, tool_allowed
from hive.web import SearchUnavailable, WebResearch, now


def public_url(value):
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError("Search results contain no valid public URL.")
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.hostname.lower() == "localhost"
        or parsed.hostname.lower().endswith((".localhost", ".local", ".internal"))
    ):
        raise ValueError("Search requires a public HTTP(S) URL without credentials.")
    _ = parsed.port
    try:
        address = ipaddress.ip_address(parsed.hostname)
    except ValueError:
        pass
    else:
        if not address.is_global:
            raise ValueError("Public search cannot read private network addresses.")
    return parsed


def canonical_url(value):
    parsed = public_url(value)
    parameters = parse_qs(parsed.query)
    if parsed.hostname in {"www.bing.com", "bing.com"} and parsed.path.startswith("/ck/"):
        encoded = parameters.get("u", [""])[0]
        if encoded.startswith("a1"):
            try:
                value = base64.urlsafe_b64decode(encoded[2:] + "=" * (-len(encoded[2:]) % 4)).decode("utf-8")
            except (ValueError, binascii.Error):
                raise ValueError("Search redirect has no valid public target") from None
    elif parsed.hostname in {"www.google.com", "google.com"} and parsed.path == "/url":
        value = parameters.get("q", parameters.get("url", [value]))[0]
    elif parsed.hostname in {"duckduckgo.com", "www.duckduckgo.com"} and parsed.path.startswith("/l/"):
        value = parameters.get("uddg", [value])[0]
    public_url(value)
    return value.split("#", 1)[0]


def search_result(data, arguments):
    if not isinstance(data, dict) or data.get("ok") is False or not isinstance(data.get("results"), list):
        raise ValueError("The search provider returned an invalid results list.")
    results, seen = [], set()
    topical_query = re.sub(r"site:\S+", "", arguments["query"], flags=re.IGNORECASE)
    features = set(re.findall(r"[\u4e00-\u9fff]|[a-z0-9]{2,}", topical_query.casefold())) - {
        "www",
        "com",
        "gov",
        "cn",
        "org",
        "site",
        "and",
        "or",
        "the",
        "of",
        "for",
        "to",
        "in",
    }
    for item in data["results"][:100]:
        if not isinstance(item, dict):
            continue
        try:
            url = canonical_url(item.get("url"))
            parsed = public_url(url)
        except ValueError:
            continue
        domains = [d.lower() for d in arguments.get("domains", [])]
        if url in seen or (
            domains and not any(parsed.hostname == d or parsed.hostname.endswith("." + d) for d in domains)
        ):
            continue
        title, snippet = item.get("title", ""), item.get("snippet", "")
        if not isinstance(title, str) or not isinstance(snippet, str) or not title.strip():
            continue
        topic = (title + " " + snippet + " " + url).casefold()
        if features and sum(feature in topic for feature in features) < min(2, len(features)):
            continue
        seen.add(url)
        results.append(
            {
                "url": url,
                "title": title[:500],
                "snippet": snippet[:2000],
                **({"indexed_at": str(item["indexed_at"])[:100]} if item.get("indexed_at") else {}),
                **(
                    {"engines": [str(e)[:80] for e in item["engines"][:10]]}
                    if isinstance(item.get("engines"), list)
                    else {}
                ),
            }
        )
        if len(results) >= arguments.get("max_results", 5):
            break
    if not results:
        raise ValueError("The search provider returned no valid results in the domain scope.")
    return {
        "query": arguments["query"],
        "engine": str(data.get("engine", "mcp"))[:150],
        "retrieved_at": now(),
        "results": results,
        "attempts": compact_attempts(data.get("attempts", [])),
        "note": "Search snippets and indexed_at are discovery metadata. Read original sources to verify facts and publication dates.",
    }


def compact_attempts(attempts):
    if not isinstance(attempts, list):
        return []
    return [
        {
            key: str(value)[:150]
            for key, value in attempt.items()
            if key in {"engine", "provider", "status", "error", "server_id", "tool"}
        }
        for attempt in attempts[:12]
        if isinstance(attempt, dict)
    ]


def page_result(data, arguments):
    if not isinstance(data, dict) or data.get("ok") is False:
        raise ValueError("The reading service returned no structured content.")
    public_url(data.get("url"))
    text = data.get("content")
    if not isinstance(text, str) or not text.strip() or len(text) > 200000:
        raise ValueError("The extracted content is empty or exceeds 200,000 characters.")
    offset, limit = arguments.get("offset", 0), arguments.get("limit", 8000)
    return {
        "url": data["url"],
        "title": str(data.get("title", data["url"]))[:500],
        "content": text[offset : offset + limit],
        "offset": offset,
        "total_characters": len(text),
        "published_at": str(data["published_at"])[:100] if data.get("published_at") else None,
        "modified_at": str(data["modified_at"])[:100] if data.get("modified_at") else None,
        "retrieved_at": now(),
        "links": [],
        "engine": str(data.get("engine", "mcp"))[:150],
        "attempts": compact_attempts(data.get("attempts", [])),
        "date_note": "Publication dates are publisher metadata; access time is not a publication date.",
    }


class WebRouter:
    def __init__(self, tools):
        self.tools = tools

    def candidates(self, principal, task, grant, role):
        definitions = self.tools.mcp.definitions(principal, task)
        selected = []
        for server in self.tools.store.query("mcp_servers", principal, filters={"enabled": True}, limit=1000):
            mapping = server.get("retrieval") or {}
            tool = mapping.get(role + "_tool")
            if not tool:
                continue
            definition = next(
                (d for d in definitions if d["mcp_server_id"] == server["id"] and d["mcp_tool_name"] == tool),
                None,
            )
            if definition is None or not tool_allowed(definition["name"], grant.get("tools", [])):
                continue
            try:
                self.tools.mcp.validate_call(principal, task, grant, definition)
            except MCPError:
                continue
            selected.append((mapping.get("priority", 100), server["id"], definition))
        return [item[2] for item in sorted(selected, key=lambda item: item[:2])]

    async def call(self, principal, task, grant, name, arguments, operation_key):
        role = "search" if name == "web.search" else "read"
        if role == "search" and (
            not arguments["query"].strip()
            or any(not re.fullmatch(r"[a-zA-Z0-9.-]+", domain) for domain in arguments.get("domains", []))
        ):
            raise ValueError("Enter a search query and use a bare domain for any domain filter.")
        candidates = self.candidates(principal, task, grant, role)
        if role == "read" and candidates:
            parsed = public_url(arguments["url"])
            await self.tools.checked_ip(
                parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)
            )
        attempts = []
        # Reserve time for the legacy transport instead of spending the entire grant on one service.
        budget = min(65, grant.get("tool_timeout_seconds", 120) * 0.65)
        deadline = asyncio.get_running_loop().time() + budget
        for definition in candidates:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            provenance = {"server_id": definition["mcp_server_id"], "tool": definition["name"]}
            try:
                # MCP readers return the full body. Native web.read owns pagination.
                forwarded = arguments if role == "search" else {"url": arguments["url"]}
                validate(forwarded, definition["input_schema"])
                response = await asyncio.wait_for(
                    self.tools.mcp.call(
                        principal, task, grant, definition, forwarded, self.tools.workspace(task)
                    ),
                    timeout=remaining,
                )
                data = response.get("structuredContent")
                if isinstance(data, dict) and data.get("ok") is False:
                    attempts.extend(compact_attempts(data.get("attempts", [])))
                if definition.get("output_schema"):
                    validate(data, definition["output_schema"])
                # Readers return the full body; pagination is always enforced here.
                result = search_result(data, arguments) if role == "search" else page_result(data, arguments)
                if role == "read":
                    parsed = public_url(result["url"])
                    await self.tools.checked_ip(
                        parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)
                    )
                result["provider"] = provenance
                result["attempts"] = compact_attempts(
                    [
                        *attempts,
                        *result.get("attempts", []),
                        {
                            **provenance,
                            "status": "ok",
                        },
                    ]
                )
                return result
            except (MCPError, ValidationError, ValueError, TimeoutError, httpx.HTTPError, OSError) as error:
                attempts.append({**provenance, "status": "unavailable", "error": type(error).__name__})
        legacy = WebResearch(self.tools.request)
        try:
            result = await getattr(legacy, role)(grant, arguments, operation_key)
            result["attempts"] = compact_attempts([*attempts, *result.get("attempts", [])])
            return result
        except SearchUnavailable as error:
            raise SearchUnavailable(str(error), compact_attempts([*attempts, *error.attempts])) from error
