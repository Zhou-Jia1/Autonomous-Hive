import json

import pytest

from hive.models import Decision, TaskCreate
from hive.runtime import Runtime
from hive.store import ConflictError


def setup(environment):
    store, user, vault, grant, _provider = environment
    runtime = Runtime(store, vault, store.data_dir)
    root = runtime.create_task(
        user, TaskCreate(title="Research", goal="Deliver a supported report", grant_id=grant["id"])
    )
    return runtime, store, user, root


@pytest.mark.asyncio
async def test_progress_survives_turns_and_is_not_just_the_recent_tool_window(environment):
    runtime, store, user, root = setup(environment)
    await runtime.apply(
        user,
        runtime.claim(user, root["id"]),
        Decision.model_validate(
            {
                "action": "wait",
                "summary": "Preserve researched facts",
                "wake_after_seconds": 1,
                "progress": {
                    "summary": "One source checked",
                    "findings": [{"statement": "Dataset only includes five years", "evidence": []}],
                    "open_questions": ["Find older coverage"],
                    "next_step": "Read another source",
                },
            }
        ),
    )
    current = store.get("tasks", root["id"], user)
    assert (
        runtime.context(user, current)["progress"]["findings"][0]["statement"]
        == "Dataset only includes five years"
    )
    assert runtime.context(user, current)["last_action_summary"] == "Preserve researched facts"
    reads = []
    for start, end in [(0, 10), (20, 30), (0, 10)]:
        reads.append(
            {
                "id": str(start) + str(end),
                "name": "artifacts.read",
                "status": "completed",
                "arguments": {"id": "source"},
                "receipt": {
                    "summary": json.dumps({"offset": start, "next_offset": end, "total_characters": 30})
                },
            }
        )
    coverage = runtime.evidence_reads(reads)[0]
    assert coverage["next_unread_offset"] == 10 and not coverage["fully_read"]


@pytest.mark.asyncio
async def test_repeated_immutable_page_requests_trigger_parent_review_not_more_reads(
    environment, monkeypatch
):
    runtime, store, user, root = setup(environment)
    child = runtime.create_task(
        user,
        TaskCreate(title="Narrow research", goal="Read unavailable original", grant_id=root["grant_id"]),
        parent_id=root["id"],
        root_id=root["id"],
        parent_goal_version=1,
    )
    store.update("tasks", root["id"], user, {"status": "waiting_children"})
    for _ in range(3):
        store.create(
            "operations",
            {
                "name": "artifacts.read",
                "arguments": {"id": "same-archive", "offset": 0, "limit": 10000},
                "status": "completed",
                "replay_safe": True,
            },
            user,
            task_id=child["id"],
        )

    async def forbidden(*args, **kwargs):
        pytest.fail("A redundant read should trigger replanning before issuing another tool call")

    monkeypatch.setattr(runtime.tools, "execute", forbidden)
    await runtime.apply(
        user,
        runtime.claim(user, child["id"]),
        Decision(
            action="tool",
            summary="Read same page again",
            tool="artifacts.read",
            arguments={"id": "same-archive", "limit": 8000},
        ),
    )
    current = store.get("tasks", child["id"], user)
    assert current["status"] == "awaiting_parent" and current["parent_review"]
    runtime.maintenance()
    parent = store.get("tasks", root["id"], user)
    assert parent["status"] == "queued"
    assert runtime.context(user, parent)["children"][0]["parent_review"]


@pytest.mark.asyncio
async def test_parent_can_revise_its_internal_child_without_changing_user_goal_or_permissions(environment):
    runtime, store, user, root = setup(environment)
    child = runtime.create_task(
        user,
        TaskCreate(title="Child", goal="Overly narrow plan", grant_id=root["grant_id"]),
        parent_id=root["id"],
        root_id=root["id"],
        parent_goal_version=1,
    )
    grandchild = runtime.create_task(
        user,
        TaskCreate(title="Old derived work", goal="Old plan"),
        parent_id=child["id"],
        root_id=root["id"],
        parent_goal_version=1,
    )
    await runtime.apply(
        user,
        runtime.claim(user, root["id"]),
        Decision.model_validate(
            {
                "action": "revise",
                "summary": "Use available evidence and document gaps",
                "child_task_id": child["id"],
                "revised_goal": "Extract verified facts from available official reprints, explicitly list unverified original-source gaps",
            }
        ),
    )
    changed = store.get("tasks", child["id"], user)
    assert changed["goal_version"] == 2 and changed["status"] == "queued"
    assert changed["grant_id"] == child["grant_id"]
    assert store.get("tasks", root["id"], user)["goal"] == root["goal"]
    assert store.get("tasks", grandchild["id"], user)["status"] == "cancelled"
    other = runtime.create_task(user, TaskCreate(title="Other", goal="Another universe"))
    with pytest.raises(ConflictError):
        store.revise_child_goal(user, root["id"], 999, other["id"], "Cannot change another root", "Invalid")


@pytest.mark.asyncio
async def test_evidence_text_projection_and_search_avoid_reading_json_wrappers(environment):
    runtime, store, user, root = setup(environment)
    op = store.create("operations", {"name": "web.read", "status": "completed"}, user, task_id=root["id"])
    receipt = runtime.tools.archive(
        root,
        op["id"],
        {
            "url": "https://example.com/report",
            "content": "Unrelated heading\n\nM2 balance is reported here.\n\nLoan balance is here.",
            "links": [],
            "retrieved_at": "access time",
        },
    )
    store.update("operations", op["id"], user, {"receipt": receipt})
    page = await runtime.tools.execute(
        user, root, "artifacts.read", {"id": op["id"], "view": "text", "terms": ["M2"]}, "targeted-read"
    )
    result = json.loads(runtime.tools.read_receipt(root, page))
    assert "M2 balance" in result["content"] and '"retrieved_at"' not in result["content"]
    assert "Loan balance" not in result["content"]
    assert result["source_id"] == op["id"] and result["matches"]
    assert len(page["summary"].encode()) <= 2800


@pytest.mark.asyncio
async def test_archived_evidence_search_reuses_cancelled_branch_sources_without_new_network(
    environment, monkeypatch
):
    runtime, store, user, root = setup(environment)
    child = runtime.create_task(
        user, TaskCreate(title="Old branch", goal="Old plan"), root_id=root["id"], parent_id=root["id"]
    )
    source = store.create(
        "operations", {"name": "web.read", "status": "completed"}, user, task_id=child["id"]
    )
    receipt = runtime.tools.archive(
        child,
        source["id"],
        {"url": "https://example.com/2018", "title": "2018 report", "content": "2018 M2 source evidence"},
    )
    store.update("operations", source["id"], user, {"receipt": receipt})
    store.update("tasks", child["id"], user, {"status": "cancelled"})

    async def forbidden(*args, **kwargs):
        pytest.fail("Searching archives must not issue any network requests")

    monkeypatch.setattr(runtime.tools, "request", forbidden)
    result = await runtime.tools.execute(
        user, root, "evidence.search", {"query": "2018 M2"}, "archive-search"
    )
    body = json.loads(runtime.tools.read_receipt(root, result))
    assert body["results"][0]["source_id"] == source["id"]
    assert "2018 M2" in body["results"][0]["excerpt"]


@pytest.mark.asyncio
async def test_replayed_parent_revision_does_not_reset_a_child_twice(environment, monkeypatch):
    runtime, store, user, root = setup(environment)
    child = runtime.create_task(
        user,
        TaskCreate(title="Child", goal="Old"),
        root_id=root["id"],
        parent_id=root["id"],
        parent_goal_version=1,
    )
    task = runtime.claim(user, root["id"])
    decision = Decision(
        action="revise",
        summary="Adapt",
        child_task_id=child["id"],
        revised_goal="New method using prior evidence",
    )
    commit = runtime.commit
    monkeypatch.setattr(
        runtime,
        "commit",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("Crash after child revision")),
    )
    with pytest.raises(RuntimeError):
        await runtime.apply(user, task, decision)
    monkeypatch.setattr(runtime, "commit", commit)
    await runtime.apply(user, task, decision)
    assert store.get("tasks", child["id"], user)["goal_version"] == 2


def test_replanning_records_replacement_without_relabelling_user_cancellation(environment):
    runtime, store, user, root = setup(environment)
    parent = runtime.create_task(
        user,
        TaskCreate(title="Data", goal="Verify data"),
        root_id=root["id"],
        parent_id=root["id"],
        parent_goal_version=1,
    )
    old = runtime.create_task(
        user,
        TaskCreate(title="Old branch", goal="Old method"),
        root_id=root["id"],
        parent_id=parent["id"],
        parent_goal_version=1,
    )
    cancelled = runtime.create_task(
        user,
        TaskCreate(title="User stopped", goal="Do work"),
        root_id=root["id"],
        parent_id=parent["id"],
        parent_goal_version=1,
    )
    runtime.control(user, cancelled["id"], "cancel")
    task = runtime.claim(user, root["id"])
    updated = store.revise_child_goal(
        user,
        root["id"],
        task["lease_epoch"],
        parent["id"],
        "New method",
        "Reuse evidence",
        revision_key="replace-plan",
    )
    replaced = store.get("tasks", old["id"], user)
    stopped = store.get("tasks", cancelled["id"], user)
    assert replaced["status"] == "cancelled" and replaced["cancellation_kind"] == "replanned"
    assert replaced["superseded_by"]["task_id"] == parent["id"]
    assert replaced["superseded_by"]["goal_version"] == updated["goal_version"]
    assert replaced["cancellation_reason"] == "Reuse evidence"
    assert stopped["cancellation_kind"] == "user" and not stopped.get("superseded_by")
    repair = store.get("task_repairs", replaced["superseded_by"]["repair_id"], user)
    assert repair["superseded_task_ids"] == [old["id"]]


@pytest.mark.asyncio
async def test_older_extracted_findings_remain_queryable_after_checkpoint_replacement(environment):
    runtime, store, user, root = setup(environment)
    for index in range(40):
        store.create(
            "decisions",
            {
                "goal_version": 1,
                "step": index,
                "status": "recorded",
                "decision": {
                    "action": "wait",
                    "summary": "Research",
                    "progress": {
                        "findings": [{"statement": f"Extracted year {1980 + index}", "evidence": []}]
                    },
                },
            },
            user,
            task_id=root["id"],
        )
    store.update("tasks", root["id"], user, {"progress": {"summary": "Latest only", "findings": []}})
    context = runtime.context(user, store.get("tasks", root["id"], user))
    assert context["progress_history"]["findings_count"] == 40
    recent = context["progress_history"]["recent_findings"]
    assert recent[0]["statement"] == "Extracted year 2019"
    assert len(json.dumps(recent, ensure_ascii=False).encode()) <= 6000
    receipt = await runtime.tools.execute(
        user, root, "artifacts.read", {"id": root["id"], "view": "progress", "terms": ["1980"]}, "old-finding"
    )
    page = json.loads(receipt["summary"])
    assert "Extracted year 1980" in page["content"]
    assert "decision_id" in page["content"] and "not_verified" in page["content"]
    store.append_feedback(user, root["id"], "New goal generation")
    current = runtime.context(user, store.get("tasks", root["id"], user))
    assert current["progress_history"]["findings_count"] == 0
