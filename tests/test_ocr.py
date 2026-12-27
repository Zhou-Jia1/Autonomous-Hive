import json

import pytest

from hive.models import TaskCreate
from hive.runtime import Runtime


@pytest.mark.asyncio
async def test_image_ocr_archives_public_source_and_text_with_coordinates(environment, monkeypatch):
    store, user, vault, grant, _provider = environment
    runtime = Runtime(store, vault, store.data_dir)
    task = runtime.create_task(
        user, TaskCreate(title="Image", goal="Read official table", grant_id=grant["id"])
    )

    async def fetch(grant, url, method, body, operation_key, **options):
        assert options["public_read"] is True and options["raw"] is True
        assert method == "GET" and body is None
        return {
            "url": url,
            "content_type": "image/png",
            "content_bytes": b"\x89PNG\r\n\x1a\n" + b"test pixels",
        }

    async def recognize(path, language):
        assert path.read_bytes().startswith(b"\x89PNG")
        return {
            "engine": "windows-ocr",
            "language": language,
            "text": "2014 1.00",
            "lines": [
                {
                    "text": "2014 1.00",
                    "words": [{"text": "2014", "x": 10, "y": 20, "width": 30, "height": 12}],
                }
            ],
        }

    monkeypatch.setattr(runtime.tools, "request", fetch)
    monkeypatch.setattr("hive.ocr.recognize", recognize)
    receipt = await runtime.tools.execute(
        user, task, "image.ocr", {"url": "https://example.com/table.png"}, "ocr"
    )
    result = json.loads(runtime.tools.read_receipt(task, receipt))
    assert result["text"] == "2014 1.00" and result["source_url"] == "https://example.com/table.png"
    assert result["lines"][0]["words"][0]["x"] == 10
    assert result["sha256"] and runtime.tools.scoped_path(task, result["path"]).is_file()
    assert store.get("operations", receipt["operation_id"], user)["replay_safe"] is True
    assert len(receipt["summary"].encode()) <= 3000
    assert "2014" in receipt["summary"]
    assert runtime.tools.scoped_path(task, result["text_path"]).read_text(encoding="utf-8") == result["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments", [{"path": "../other-task/table.png"}, {"url": "http://127.0.0.1/private.png"}]
)
async def test_ocr_cannot_escape_workspace_or_fetch_private_source(environment, monkeypatch, arguments):
    store, user, vault, grant, _provider = environment
    runtime = Runtime(store, vault, store.data_dir)
    task = runtime.create_task(user, TaskCreate(title="Image", goal="Read", grant_id=grant["id"]))

    async def forbidden(*args, **kwargs):
        pytest.fail("Invalid source must not reach network or OCR backend")

    monkeypatch.setattr(runtime.tools, "request", forbidden)
    monkeypatch.setattr("hive.ocr.recognize", forbidden)
    receipt = await runtime.tools.execute(user, task, "image.ocr", arguments, "bad-source")
    assert store.get("operations", receipt["operation_id"], user)["status"] == "failed"
    assert json.loads(runtime.tools.read_receipt(task, receipt))["ok"] is False
