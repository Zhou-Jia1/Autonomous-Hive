"""Local image transcription through the installed Windows OCR engine.

The helper receives one validated workspace path, never caller-supplied code.
It runs without a visible console and is killed on timeout or cancellation.
"""

import asyncio
import hashlib
import json
import os
import subprocess
import uuid
from pathlib import Path

from hive.web import now
from hive.web_routing import public_url


def archive_bytes(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() != raw:
            raise ValueError("Archived OCR source integrity check failed")
        return
    temporary = path.parent / (".pending-" + uuid.uuid4().hex)
    try:
        temporary.write_bytes(raw)
        try:
            os.link(temporary, path)
        except FileExistsError:
            if path.read_bytes() != raw:
                raise ValueError("Concurrent OCR archive integrity check failed") from None
    finally:
        temporary.unlink(missing_ok=True)


def executable():
    if os.name != "nt":
        return None
    path = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    return str(path) if path.is_file() else None


async def recognize(path, language="zh-Hans-CN"):
    command = executable()
    if command is None:
        raise ValueError(
            "This node needs the Windows OCR engine; use an OCR-capable authorized node or MCP service"
        )
    process = await asyncio.create_subprocess_exec(
        command,
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(Path(__file__).with_name("ocr_windows.ps1")),
        "-ImagePath",
        str(path),
        "-Language",
        language,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=45)
    except (TimeoutError, asyncio.CancelledError):
        if process.returncode is None:
            process.kill()
        await process.communicate()
        raise
    if process.returncode:
        raise ValueError("Local OCR failed: " + stderr.decode("utf-8", errors="replace")[:600])
    result = json.loads(stdout.decode("utf-8-sig"))
    if not isinstance(result, dict) or not isinstance(result.get("text"), str) or not result["text"].strip():
        raise ValueError("OCR returned no text; try a clearer source or another authorized reader")
    return {**result, "engine": "windows-ocr"}


async def read_image(tools, task, grant, arguments, operation_key):
    from hive.tools import long_path

    source_url = None
    if arguments.get("url"):
        public_url(arguments["url"])
        source = await tools.request(
            grant, arguments["url"], "GET", None, operation_key, public_read=True, raw=True
        )
        source_url = source["url"]
        raw = source["content_bytes"]
    else:
        path = tools.scoped_path(task, arguments["path"])
        if not path.is_file() or path.stat().st_size > 5_000_000:
            raise ValueError("OCR requires a workspace image of at most 5 MB")
        raw = await asyncio.to_thread(path.read_bytes)
    if len(raw) > 5_000_000 or not raw.startswith(
        (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF8", b"BM", b"II*\x00", b"MM\x00*")
    ):
        raise ValueError("OCR accepts PNG, JPEG, GIF, BMP or TIFF images up to 5 MB")
    digest = hashlib.sha256(raw).hexdigest()
    path = long_path(tools.data_dir / "receipts" / task["tenant_id"] / task["id"] / "images") / (digest + ".image")
    await asyncio.to_thread(archive_bytes, path, raw)
    result = await recognize(path, arguments.get("language", "zh-Hans-CN"))
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("Source image changed during OCR; this result cannot be used as evidence")
    text = result["text"].encode("utf-8")
    text_path = path.parent / (digest + "." + hashlib.sha256(text).hexdigest() + ".txt")
    await asyncio.to_thread(archive_bytes, text_path, text)
    return {
        **result,
        "source_url": source_url,
        "path": ".receipts/images/" + path.name,
        "text_path": ".receipts/images/" + text_path.name,
        "sha256": digest,
        "bytes": len(raw),
        "retrieved_at": now(),
        "evidence_note": "OCR is a machine transcription. Check values, units, row alignment and notes against the archived image or independent sources; do not infer missing cells.",
    }
