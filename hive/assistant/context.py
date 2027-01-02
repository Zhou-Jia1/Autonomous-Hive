"""Bound model input without losing the durable transcript or tool receipts."""

from __future__ import annotations

import base64
import hashlib
import io
import json

from hive.materials import save_upload


def dehydrate(service, principal, task, turn, messages, round_number, *, tools=()):
    raw = json.dumps(messages, ensure_ascii=False, separators=(",", ":")).encode()
    tool_bytes = len(json.dumps(tools, ensure_ascii=False, separators=(",", ":")).encode())
    message_budget = 1024 * 1024 - tool_bytes - 8192
    if len(messages) <= 160 and len(raw) <= min(650000, message_budget):
        return messages
    service.authorize_run(principal, turn, task=task)
    name = (
        "context/"
        + turn["id"]
        + "-"
        + str(round_number)
        + "-"
        + hashlib.sha256(raw).hexdigest()[:16]
        + ".json"
    )
    target = service.runtime.tools.scoped_path(task, name)
    if not target.exists():
        save_upload(io.BytesIO(raw), target, maximum=16 * 1024 * 1024)
    # Recent screen observations have priority over older inline pictures. Keep
    # every omitted byte in an owner-scoped file and retain the explicit text.
    # This budget includes tool schemas, rather than counting images separately.
    messages = json.loads(raw)
    for message in messages:
        blocks = message.get("content")
        if not isinstance(blocks, list):
            continue
        for index, block in enumerate(blocks):
            if block.get("type") != "image":
                continue
            if (
                len(json.dumps(messages, ensure_ascii=False, separators=(",", ":")).encode())
                <= message_budget
            ):
                break
            image = base64.b64decode(block["data"], validate=True)
            extension = {
                "image/png": ".png",
                "image/jpeg": ".jpg",
                "image/webp": ".webp",
                "image/gif": ".gif",
            }[block["media_type"]]
            image_name = "context/images/" + hashlib.sha256(image).hexdigest() + extension
            image_target = service.runtime.tools.scoped_path(task, image_name)
            if not image_target.exists():
                save_upload(io.BytesIO(image), image_target, maximum=512 * 1024)
            blocks[index] = {
                "type": "text",
                "text": "较早参考图片已归档到 "
                + image_name
                + "，本次窗口省略其像素。可在授权内读取原文件，不得猜测其内容。",
            }
    # An assistant tool request and all of its results form one indivisible
    # protocol group. Dropping only the request would create invalid model input.
    groups = []
    for message in messages[1:]:
        if message["role"] == "tool" and groups:
            groups[-1].append(message)
        else:
            groups.append([message])

    def explicit_request(message):
        content = message.get("content")
        if isinstance(content, list):
            content = next((block.get("text", "") for block in content if block.get("type") == "text"), "")
        return message["role"] == "user" and content == turn["content"]

    request_index = next(
        (index for index in range(len(groups) - 1, -1, -1) if explicit_request(groups[index][0])), None
    )
    latest_user = (
        groups[request_index] if request_index is not None else [{"role": "user", "content": turn["content"]}]
    )
    selected, size = [], len(json.dumps(messages[0], ensure_ascii=False).encode())
    if latest_user:
        size += len(json.dumps(latest_user, ensure_ascii=False).encode())
    candidates = groups[request_index + 1 :] if request_index is not None else groups
    for group in reversed(candidates):
        length = len(json.dumps(group, ensure_ascii=False).encode())
        if selected and (size + length > 580000 or sum(map(len, selected)) > 70):
            break
        selected.append(group)
        size += length
    selected.reverse()
    # Keep the current explicit request even when many tools followed it.
    if latest_user:
        selected.insert(0, latest_user)
    system = {
        **messages[0],
        "content": messages[0]["content"]
        + (
            "\n较早模型输入已从当前窗口脱水归档到任务文件 "
            + name
            + "。此处只保留当前请求和最近完整工具回合；可在授权内用 files.read 查询归档，不能猜测被省略内容。"
        ),
    }
    return [system, *(message for group in selected for message in group)]
