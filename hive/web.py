"""Public, credential-free search and source reading over the checked HTTP transport."""

import asyncio
import json
import re
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup


class SearchUnavailable(ValueError):
    def __init__(self, message, attempts):
        super().__init__(message)
        self.attempts = attempts


def now():
    return datetime.now(UTC).isoformat()


def host_matches(host, domain):
    """Match a network authorization; a wildcard grants descendants only."""
    host, domain = host.lower().rstrip("."), domain.lower().strip().rstrip(".")
    return (
        domain == "*"
        or host == domain
        or (domain.startswith("*.") and host.endswith(domain[1:]))
    )


def failure(error, name, arguments):
    status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None
    timeout = isinstance(error, (TimeoutError, httpx.TimeoutException))
    code = f"http_{status}" if status else ("timeout" if timeout else "retrieval_error")
    message = (
        f"Source returned HTTP {status}."
        if status
        else str(error)[:600]
        if isinstance(error, ValueError)
        else f"Public request failed: {type(error).__name__}."
    )
    return {
        "ok": False,
        "status": "unavailable",
        **({"url": arguments["url"]} if "url" in arguments else {"query": arguments.get("query", "")}),
        "error": {
            "code": code,
            "message": message,
            "status_code": status,
            "retryable": timeout or status == 429 or bool(status and status >= 500),
        },
        "guidance": (
            "No verifiable content was retrieved. Do not cite this result as evidence. Try another query, search provider or official source. "
            "Avoid repeating an identical request after access denial, a missing page or an empty response. Back off on rate limits or timeouts."
        ),
        "retrieved_at": now(),
        "tool": name,
        **({"attempts": error.attempts} if isinstance(error, SearchUnavailable) else {}),
    }


def extract_page(content, url, content_type="text/html"):
    if "pdf" in content_type or content.startswith(b"%PDF"):
        raise ValueError("This source is a PDF. Find its HTML publication page or use authorized download and document tools.")
    if not any(kind in content_type for kind in ("html", "text/", "json", "xml")):
        raise ValueError("This URL returned no readable text.")
    soup = BeautifulSoup(content, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else url
    publication, modification = None, None
    for meta in soup.find_all("meta"):
        key = str(meta.get("property") or meta.get("name") or meta.get("itemprop") or "").lower()
        if key in {
            "article:published_time",
            "datepublished",
            "date",
            "dc.date.issued",
            "citation_publication_date",
            "firstpublishedtime",
            "pubdate",
            "publishdate",
        }:
            publication = publication or meta.get("content")
        if key in {"article:modified_time", "datemodified", "last-modified", "lastmodifiedtime"}:
            modification = modification or meta.get("content")
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            pending = [json.loads(tag.get_text())]
        except (ValueError, RecursionError):
            continue
        visited = 0
        while pending and visited < 1000:
            value = pending.pop()
            visited += 1
            if isinstance(value, dict):
                publication = publication or value.get("datePublished")
                modification = modification or value.get("dateModified")
                pending.extend(value.values())
            elif isinstance(value, list):
                pending.extend(value)
    main = (
        soup.select_one('#UCAP-CONTENT, [itemprop="articleBody"], .TRS_Editor')
        or soup.select_one("main, article, [role=main], #content, #main-content, #main")
        or soup.body
        or soup
    )
    links = []
    for anchor in main.find_all("a", href=True):
        target = urljoin(url, anchor["href"])
        if urlsplit(target).scheme in {"http", "https"} and len(links) < 80:
            label = anchor.get_text(" ", strip=True)
            if label:
                links.append({"title": label[:160], "url": target[:2048]})
    # Publisher forms can wrap an entire article; remove controls, not article ancestors.
    for tag in main.find_all(
        [
            "script",
            "style",
            "nav",
            "footer",
            "header",
            "noscript",
            "svg",
            "input",
            "button",
            "select",
            "textarea",
        ]
    ):
        tag.decompose()
    text = re.sub(r"\n{3,}", "\n\n", main.get_text("\n", strip=True))
    if not text.strip():
        raise ValueError("The page returned no extractable text. It may require sign-in or JavaScript.")
    return {
        "url": url,
        "title": title[:500],
        "content": text[:200000],
        "published_at": str(publication)[:100] if publication else None,
        "modified_at": str(modification)[:100] if modification else None,
        "retrieved_at": now(),
        "links": links,
        "date_note": "published_at is publisher-supplied metadata; retrieved_at is access time. Missing publication dates are unknown.",
    }


class WebResearch:
    def __init__(self, request):
        self.request = request

    async def fetch(self, grant, url, operation_key):
        return await self.request(grant, url, "GET", None, operation_key, public_read=True, raw=True)

    async def search(self, grant, arguments, operation_key):
        query = arguments["query"].strip()
        if not query:
            raise ValueError("Enter a search query.")
        domains = [domain.lower().strip().removeprefix("*.") for domain in arguments.get("domains", [])]
        if any(not re.fullmatch(r"[a-z0-9.-]+", domain) for domain in domains):
            raise ValueError("Use a bare domain such as federalreserve.gov for the search filter.")
        search_query = query + (
            " (" + " OR ".join("site:" + domain for domain in domains) + ")" if domains else ""
        )
        count = arguments.get("max_results", 5)
        topical_query = re.sub(r"site:\S+", "", query, flags=re.IGNORECASE)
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
        labels = {part for domain in domains for part in domain.split(".")} - {
            "www",
            "com",
            "gov",
            "cn",
            "org",
            "net",
        }
        shortened = re.sub(
            r"[a-zA-Z0-9]+",
            lambda match: (
                ""
                if len(match[0]) > 2 and any(match[0].casefold() in label for label in labels)
                else match[0]
            ),
            query,
        )
        shortened = " ".join(shortened.split())
        backends = [("bing", search_query)]
        if domains and shortened and shortened != query:
            site = " OR ".join("site:" + domain for domain in domains)
            backends.append(("bing", (site if len(domains) == 1 else f"({site})") + " " + shortened))
        backends.extend([("sogou", search_query), ("google", search_query)])
        results, failures, attempts, engine = [], [], [], "bing"
        for backend, effective_query in backends:
            try:
                if backend == "bing":
                    url = "https://www.bing.com/search?" + urlencode({"format": "rss", "q": effective_query})
                    response = await asyncio.wait_for(self.fetch(grant, url, operation_key), 20)
                    document = ET.fromstring(response["content_bytes"])
                    candidates = [
                        {
                            "title": item.findtext("title") or "",
                            "url": item.findtext("link") or "",
                            "snippet": item.findtext("description") or "",
                            "indexed_at": item.findtext("pubDate"),
                        }
                        for item in document.findall(".//item")
                    ]
                elif backend == "sogou":
                    url = "https://www.sogou.com/web?" + urlencode({"query": effective_query})
                    response = await asyncio.wait_for(self.fetch(grant, url, operation_key), 20)
                    soup = BeautifulSoup(response["content_bytes"], "html.parser")
                    candidates = []
                    for heading in soup.select("h3"):
                        block = heading.find_parent(class_=re.compile(r"(?:^|\s)(?:vrwrap|rb)(?:\s|$)"))
                        if block is None:
                            continue
                        source = block.select_one("[data-url]")
                        target = source.get("data-url", "") if source else ""
                        if not target:
                            source = block.select_one('a.citeLinkClass[href^="http"]')
                            target = source.get("href", "") if source else ""
                        if not target:
                            continue
                        excerpt = block.select_one('[id^="cacheresult_summary"], .ft, .str_info')
                        candidates.append(
                            {
                                "title": heading.get_text(" ", strip=True),
                                "url": target,
                                "snippet": excerpt.get_text(" ", strip=True) if excerpt else "",
                                "indexed_at": None,
                            }
                        )
                else:
                    url = "https://www.google.com/search?" + urlencode({"q": search_query, "num": 10})
                    response = await asyncio.wait_for(self.fetch(grant, url, operation_key), 20)
                    soup = BeautifulSoup(response["content_bytes"], "html.parser")
                    candidates = []
                    for anchor in soup.find_all("a", href=True):
                        heading = anchor.find(["h3"])
                        target = anchor["href"]
                        if target.startswith("/url?"):
                            parameters = parse_qs(urlsplit(target).query)
                            target = (parameters.get("q") or parameters.get("url") or [""])[0]
                        if heading:
                            candidates.append(
                                {
                                    "title": heading.get_text(" ", strip=True),
                                    "url": target,
                                    "snippet": anchor.parent.get_text(" ", strip=True)[:600],
                                    "indexed_at": None,
                                }
                            )
                for candidate in candidates:
                    target = urlsplit(candidate["url"])
                    host = target.hostname or ""
                    if target.scheme not in {"http", "https"} or not host or target.username is not None:
                        continue
                    if domains and not any(
                        host == domain or host.endswith("." + domain) for domain in domains
                    ):
                        continue
                    if any(existing["url"] == candidate["url"] for existing in results):
                        continue
                    candidate["snippet"] = BeautifulSoup(candidate["snippet"], "html.parser").get_text(
                        " ", strip=True
                    )[:600]
                    topic = (
                        candidate["title"] + " " + candidate["snippet"] + " " + candidate["url"]
                    ).casefold()
                    if features and sum(feature in topic for feature in features) < min(2, len(features)):
                        continue
                    results.append(candidate)
                    if len(results) >= count:
                        break
                outcome = "ok" if results else "no_matching_results"
                if not candidates and backend != "bing":
                    text = soup.get_text(" ", strip=True).casefold()
                    if any(
                        marker in text
                        for marker in ("验证码", "captcha", "confirm this search", "unusual traffic")
                    ):
                        outcome = "challenge_required"
                    elif (
                        "javascript" in text
                        or soup.title
                        and soup.title.get_text(strip=True) == "Google Search"
                    ):
                        outcome = "javascript_required"
                attempts.append(
                    {
                        "engine": backend,
                        "status": outcome,
                        "candidates": len(candidates),
                        "query": effective_query[:200],
                    }
                )
                if results:
                    engine = backend
                    break
            except (httpx.HTTPError, RuntimeError, ValueError, OSError, ET.ParseError) as error:
                status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None
                detail = f"HTTP {status}" if status else type(error).__name__
                failures.append(f"{backend}: {detail}")
                attempts.append({"engine": backend, "status": "unavailable", "error": detail})
        if not results:
            raise SearchUnavailable(
                "No usable public results. Try a more specific query or use web.read with a known official URL."
                + " Provider status: "
                + "; ".join(f"{item['engine']}: {item.get('error', item['status'])}" for item in attempts),
                attempts,
            )
        return {
            "query": query,
            "engine": engine,
            "retrieved_at": now(),
            "results": results[:count],
            "attempts": attempts,
            "note": "Search snippets and indexed_at are discovery metadata. Read original sources to verify facts and publication dates.",
        }

    async def read(self, grant, arguments, operation_key):
        response = await self.fetch(grant, arguments["url"], operation_key)
        page = extract_page(response["content_bytes"], response["url"], response["content_type"])
        full = page["content"]
        offset, limit = arguments.get("offset", 0), arguments.get("limit", 8000)
        return {
            **page,
            "content": full[offset : offset + limit],
            "offset": offset,
            "total_characters": len(full),
        }


def summary(result):
    if result.get("ok") is False:
        compact = {**result, "error": {**result["error"], "message": result["error"]["message"][:240]}}
        for key, limit in (("url", 600), ("query", 200), ("guidance", 200)):
            if key in compact:
                compact[key] = compact[key][:limit]
        compact["attempts"] = [
            {key: value for key, value in attempt.items() if key != "query"}
            for attempt in result.get("attempts", [])
        ]
    elif "results" in result:
        compact = {
            "query": result["query"][:120],
            "engine": result["engine"],
            "retrieved_at": result["retrieved_at"],
            "attempts": result.get("attempts", []),
            "results": [
                {**item, "title": item["title"][:120], "snippet": item["snippet"][:160]}
                for item in result["results"]
            ],
        }
        compact["total_results"] = len(result["results"])
    else:
        compact = {
            key: result[key]
            for key in (
                "url",
                "title",
                "published_at",
                "modified_at",
                "retrieved_at",
                "offset",
                "total_characters",
            )
        }
        compact["content_excerpt"] = result["content"][:900]
    if result.get("provider"):
        compact["provider"] = result["provider"]
    if result.get("engine"):
        compact["engine"] = str(result["engine"])[:150]
    attempts = result.get("attempts", [])
    compact["attempt_count"] = len(attempts)
    compact["attempts"] = [
        {
            key: str(value)[:100]
            for key, value in attempt.items()
            if key in {"engine", "provider", "status", "error", "server_id", "tool", "candidates"}
        }
        for attempt in attempts[-4:]
        if isinstance(attempt, dict)
    ]
    for item in compact.get("results", []):
        if len(item["url"]) > 600:
            item["url"], item["url_truncated"] = item["url"][:600], True
        item.pop("engines", None)
    if len(compact.get("url", "")) > 600:
        compact["url"], compact["url_truncated"] = compact["url"][:600], True
    while len(json.dumps(compact, ensure_ascii=False).encode()) > 3000:
        if compact["attempts"]:
            compact["attempts"].pop(0)
        elif len(compact.get("results", [])) > 1:
            compact["results"].pop()
        elif compact.get("content_excerpt"):
            compact["content_excerpt"] = compact["content_excerpt"][: len(compact["content_excerpt"]) // 2]
        elif compact.get("results") and compact["results"][0].get("snippet"):
            item = compact["results"][0]
            item["snippet"] = item["snippet"][: len(item["snippet"]) // 2]
        else:
            # Full, exact data stays in the archived receipt, including unusually long URLs.
            compact = {"dehydrated": True, "guidance": "Read the archived receipt with artifacts.read."}
            break
    return json.dumps(compact, ensure_ascii=False)
