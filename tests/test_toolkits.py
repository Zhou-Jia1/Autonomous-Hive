import io
import json
import sqlite3
import zipfile

import pytest

from hive.models import TaskCreate
from hive.runtime import Runtime
from hive.tools import ToolError


def setup_tools(environment):
    store, user, vault, grant, provider = environment
    tools = Runtime(store, vault, store.data_dir).tools
    task = Runtime(store, vault, store.data_dir).create_task(
        user,
        TaskCreate(
            title="Toolkit", goal="Process local data", grant_id=grant["id"], provider_id=provider["id"]
        ),
    )
    return tools, store, user, task, grant


async def call(tools, user, task, name, arguments, key):
    receipt = await tools.execute(user, task, name, arguments, key)
    return json.loads(tools.read_receipt(task, receipt))


@pytest.mark.asyncio
@pytest.mark.parametrize("extension", ["csv", "xlsx"])
async def test_tables_roundtrip_and_real_sql_aggregation(environment, extension):
    tools, _, user, task, _ = setup_tools(environment)
    path = f"sales.{extension}"
    await call(
        tools,
        user,
        task,
        "table.write",
        {"path": path, "columns": ["team", "amount"], "rows": [["甲", 10], ["甲", 20], ["乙", 5]]},
        "write",
    )
    page = await call(tools, user, task, "table.read", {"path": path, "offset": 1, "limit": 1}, "read")
    assert page["total_rows"] == 3 and page["rows"][0][0] == "甲"
    result = await call(
        tools,
        user,
        task,
        "table.query",
        {
            "path": path,
            "sql": "SELECT team, SUM(amount) AS total FROM data GROUP BY team ORDER BY total DESC",
        },
        "analyze",
    )
    assert result["rows"] == [["甲", 30], ["乙", 5]]
    with pytest.raises(ValueError, match="Read-only"):
        await call(tools, user, task, "table.query", {"path": path, "sql": "DROP TABLE data"}, "drop")


@pytest.mark.asyncio
@pytest.mark.parametrize("extension", ["pdf", "docx"])
async def test_real_document_creation_and_readback(environment, extension):
    tools, _, user, task, _ = setup_tools(environment)
    path = f"report.{extension}"
    await call(
        tools,
        user,
        task,
        "document.create",
        {
            "path": path,
            "title": "蜂巢报告",
            "sections": [{"heading": "验证结果", "text": "Evidence verified. 中文内容。"}],
        },
        "create",
    )
    result = await call(tools, user, task, "document.read", {"path": path}, "read")
    assert "Evidence verified" in result["text"] and "中文内容" in result["text"]


@pytest.mark.asyncio
async def test_patch_search_and_archive_roundtrip_with_boundary_checks(environment):
    tools, _, user, task, _ = setup_tools(environment)
    await call(
        tools,
        user,
        task,
        "files.write",
        {"path": "notes/source.txt", "content": "First\nEvidence\n"},
        "write",
    )
    await call(
        tools,
        user,
        task,
        "files.patch",
        {"path": "notes/source.txt", "old": "Evidence", "new": "Verified evidence"},
        "patch",
    )
    matches = await call(tools, user, task, "files.search", {"query": "verified"}, "search")
    assert matches["matches"][0]["line"] == 2
    with pytest.raises(ValueError, match="observed 0"):
        await call(
            tools,
            user,
            task,
            "files.patch",
            {"path": "notes/source.txt", "old": "missing", "new": "bad"},
            "stale",
        )
    await call(tools, user, task, "archive.pack", {"path": "archive.zip", "paths": ["notes"]}, "pack")
    await call(
        tools, user, task, "archive.unpack", {"path": "archive.zip", "destination": "restored"}, "unpack"
    )
    assert tools.scoped_path(task, "restored/notes/source.txt").read_text() == "First\nVerified evidence\n"
    with pytest.raises(ValueError, match="protected"):
        await call(
            tools,
            user,
            task,
            "files.copy",
            {"source": "notes/source.txt", "destination": ".receipts/fake.json"},
            "tamper",
        )
    with pytest.raises(ToolError, match="workspace"):
        await call(tools, user, task, "document.read", {"path": "../../private.pdf"}, "escape")


@pytest.mark.asyncio
@pytest.mark.parametrize("member", ["../escape.txt", "C:/escape.txt", ".receipts/tamper.txt"])
async def test_zip_member_validation_precedes_extraction(environment, member):
    tools, _, user, task, _ = setup_tools(environment)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("good.txt", "must not be extracted")
        archive.writestr(member, "invalid")
    tools.scoped_path(task, "bad.zip").write_bytes(output.getvalue())
    with pytest.raises(ValueError):
        await call(
            tools, user, task, "archive.unpack", {"path": "bad.zip", "destination": "out"}, "bad-archive"
        )
    assert not tools.scoped_path(task, "out/good.txt").exists()


@pytest.mark.asyncio
async def test_database_query_is_readonly_parameterized_and_bounded(environment):
    tools, _, user, task, _ = setup_tools(environment)
    with sqlite3.connect(tools.scoped_path(task, "data.sqlite")) as connection:
        connection.execute("CREATE TABLE items (name TEXT)")
        connection.executemany("INSERT INTO items VALUES (?)", [("one",), ("two",)])
    result = await call(
        tools,
        user,
        task,
        "database.query",
        {"path": "data.sqlite", "sql": "SELECT name FROM items WHERE name != ?", "parameters": ["two"]},
        "query",
    )
    assert result["rows"] == [["one"]]
    for index, sql in enumerate(
        [
            "DELETE FROM items",
            "ATTACH DATABASE ':memory:' AS other",
            "PRAGMA database_list",
            "SELECT load_extension('bad')",
        ]
    ):
        with pytest.raises(ValueError, match="Read-only"):
            await call(
                tools, user, task, "database.query", {"path": "data.sqlite", "sql": sql}, f"deny-{index}"
            )


@pytest.mark.asyncio
async def test_discovery_only_mounts_authorized_tools_and_preserves_grant_boundary(environment):
    tools, store, user, task, grant = setup_tools(environment)
    store.update(
        "grants", grant["id"], user, {"tools": ["capabilities.search", "table.read", "document.read"]}
    )
    result = await call(tools, user, task, "capabilities.search", {"query": "excel"}, "discover")
    assert "table.read" in result["mounted"] and "table.write" not in result["mounted"]
    current = store.get("tasks", task["id"], user)
    assert "table.read" in current["discovered_tools"]
    with pytest.raises(ToolError, match="Authorization"):
        await call(
            tools,
            user,
            current,
            "table.write",
            {"path": "bad.csv", "columns": ["x"], "rows": []},
            "deny-write",
        )
