"""Compact, provenance-preserving views of already archived evidence."""

import json
import re


def text_page(content, offset=0, limit=2000, **metadata):
    """Bound the complete JSON page, preserving character offsets and UTF-8 validity."""
    page = {
        **metadata,
        "content": "",
        "offset": offset,
        "next_offset": min(offset, len(content)),
        "total_characters": len(content),
    }
    if len(json.dumps(page, ensure_ascii=False).encode()) > 2800:
        raise ValueError("Page metadata exceeds the context envelope")
    low, high = 0, len(content[offset : offset + limit])
    while low < high:
        middle = (low + high + 1) // 2
        candidate = {
            **page,
            "content": content[offset : offset + middle],
            "next_offset": min(offset + middle, len(content)),
        }
        if len(json.dumps(candidate, ensure_ascii=False).encode()) <= 2800:
            low = middle
        else:
            high = middle - 1
    return {**page, "content": content[offset : offset + low], "next_offset": min(offset + low, len(content))}


def body(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {"content": value}
    if isinstance(value, dict) and isinstance(value.get("structuredContent"), dict):
        return value["structuredContent"]
    return value if isinstance(value, dict) else {"content": value}


def project(value, view="json", terms=None):
    if view == "json":
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False), []
    data = body(value)
    if view == "links":
        return json.dumps(data.get("links", []), ensure_ascii=False), []
    if view == "metadata":
        return json.dumps(
            {
                key: data.get(key)
                for key in (
                    "url",
                    "source_url",
                    "title",
                    "published_at",
                    "modified_at",
                    "retrieved_at",
                    "engine",
                    "ok",
                    "evidence_note",
                )
            },
            ensure_ascii=False,
        ), []
    text = data.get("text") or data.get("content")
    if not isinstance(text, str):
        text = json.dumps(data, ensure_ascii=False)
    if not terms:
        return text, []
    selected, matches, offset, projected = [], [], 0, 0
    for line in text.splitlines(keepends=True):
        if any(term.casefold() in line.casefold() for term in terms):
            selected.append(line)
            matches.append(
                {"source_start": offset, "source_end": offset + len(line), "selected_start": projected}
            )
            projected += len(line)
        offset += len(line)
    return "".join(selected), matches


def search_archives(tools, principal, task, query, max_results=5, source_task_id=None):
    root_id = task.get("root_id", task["id"])
    if source_task_id:
        source_task = tools.store.get("tasks", source_task_id, principal)
        if source_task.get("root_id", source_task["id"]) != root_id:
            raise ValueError("Evidence search must remain within the current root task")
    terms = tuple(dict.fromkeys(re.findall(r"[a-z0-9_.-]+|[\u4e00-\u9fff]{2,}", query.lower())))
    if not terms:
        raise ValueError("Provide a source title, year or evidence keyword")
    ranked, cursor, scanned, unusable, tasks = [], None, 0, 0, {}
    while True:
        page = tools.store.observe_universe(
            principal, root_id, kind="operations", cursor=cursor, limit=500, worker_id=source_task_id
        )
        for operation in page["records"]["operations"]:
            if (
                operation["status"] != "completed"
                or operation["name"] not in {"web.read", "image.ocr"}
                or not operation.get("receipt")
            ):
                continue
            if operation["task_id"] not in tasks:
                tasks[operation["task_id"]] = tools.store.get("tasks", operation["task_id"], principal)
            source_task = tasks[operation["task_id"]]
            try:
                data = body(tools.read_receipt(source_task, operation["receipt"]))
            except (OSError, ValueError, RuntimeError):
                unusable += 1
                continue
            if data.get("ok") is False:
                continue
            text, _ = project(data, "text")
            metadata = f"{data.get('title', '')} {data.get('url', data.get('source_url', ''))}".lower()
            score = sum(
                (5 if term in metadata else 1) for term in terms if term in metadata or term in text.lower()
            )
            scanned += 1
            if not score:
                continue
            excerpt, matches = project(data, "text", list(terms))
            ranked.append(
                (
                    score,
                    operation["created_at"],
                    {
                        "source_id": operation["id"],
                        "task_id": operation["task_id"],
                        "title": data.get(
                            "title",
                            "Archived image transcription"
                            if operation["name"] == "image.ocr"
                            else "Archived source",
                        ),
                        "url": data.get("url", data.get("source_url")),
                        "published_at": data.get("published_at"),
                        "excerpt": (excerpt or text)[:650],
                        "matching_lines": len(matches),
                        "sha256": operation["receipt"]["sha256"],
                        "evidence_note": data.get("evidence_note"),
                    },
                )
            )
        cursor = page["pages"]["operations"]["next_cursor"]
        if not cursor:
            break
    ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
    results = [row[2] for row in ranked[:max_results]]
    while len(json.dumps(results, ensure_ascii=False).encode()) > 7000:
        results.pop()
    return {
        "query": query,
        "results": results,
        "archived_sources_scanned": scanned,
        "unusable_sources": unusable,
        "guidance": "These are existing source receipts, not new web requests. Cite source_id, retain source and date limitations, and save extracted findings in progress before pursuing gaps.",
    }
