"""Bounded inline image input; never fetch model-supplied or user-supplied URLs."""

from __future__ import annotations

import base64
import binascii

IMAGE_LIMIT = 512 * 1024
MIMES = {"image/png", "image/jpeg", "image/webp", "image/gif"}


def image_type(raw):
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw[:6] in {b"GIF87a", b"GIF89a"}:
        return "image/gif"
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return "image/webp"
    raise ValueError("Image content is not a supported image")


def decode_image(data, mime, limit=IMAGE_LIMIT):
    if mime not in MIMES or not isinstance(data, str) or len(data) > (limit + 2) // 3 * 4:
        raise ValueError("Inline image type or size is invalid")
    try:
        raw = base64.b64decode(data, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("Inline image must contain valid base64") from None
    if not raw or len(raw) > limit or image_type(raw) != mime:
        raise ValueError("Inline image content does not match its type or size")
    return raw


def normalize_content(content, role):
    if isinstance(content, str) or content is None:
        return content
    if not isinstance(content, list) or len(content) > 64:
        raise ValueError("Message content blocks are invalid")
    blocks, images = [], 0
    for block in content:
        if not isinstance(block, dict):
            raise ValueError("Message content block is invalid")  # noqa: TRY004 - shared input validation contract
        kind = block.get("type")
        if kind in {"text", "input_text"} and isinstance(block.get("text"), str):
            blocks.append({"type": "text", "text": block["text"]})
            continue
        detail = block.get("detail", "auto")
        if kind == "image" and isinstance(block.get("source"), dict):
            source = block["source"]
            if source.get("type") != "base64":
                raise ValueError("Only inline image sources are accepted")
            mime, data = source.get("media_type"), source.get("data")
        elif kind == "image":
            mime, data = block.get("media_type"), block.get("data")
        elif kind in {"image_url", "input_image"}:
            source = block.get("image_url")
            if isinstance(source, dict):
                detail, source = source.get("detail", "auto"), source.get("url")
            if not isinstance(source, str) or not source.startswith("data:"):
                raise ValueError("Remote image URLs are not accepted")
            prefix, sep, data = source.partition(",")
            if not sep or not prefix.endswith(";base64"):
                raise ValueError("Image data URL must use base64")
            mime = prefix[5:-7]
        else:
            raise ValueError("Input modality is unsupported")
        images += 1
        if role != "user" or images > 8 or detail not in {"auto", "low", "high"}:
            raise ValueError("Image input role, count or detail is invalid")
        raw = decode_image(data, mime)
        blocks.append(
            {"type": "image", "media_type": mime, "data": base64.b64encode(raw).decode(), "detail": detail}
        )
    return blocks if images else "\n".join(block["text"] for block in blocks)


def protocol_content(content, protocol):
    if not isinstance(content, list):
        return content
    result = []
    for block in content:
        if block["type"] == "text":
            result.append(
                {"type": "input_text" if protocol == "openai-responses" else "text", "text": block["text"]}
            )
        elif protocol == "anthropic":
            result.append(
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": block["media_type"], "data": block["data"]},
                }
            )
        else:
            url = "data:" + block["media_type"] + ";base64," + block["data"]
            result.append(
                {"type": "input_image", "image_url": url, "detail": block["detail"]}
                if protocol == "openai-responses"
                else {"type": "image_url", "image_url": {"url": url, "detail": block["detail"]}}
            )
    return result
