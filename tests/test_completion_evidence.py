import pytest

from hive.models import Decision, TaskCreate
from hive.runtime import Runtime


def setup_evidence(environment, foreign_root=False):
    store, user, vault, grant, provider = environment
    runtime = Runtime(store, vault, store.data_dir)
    task = runtime.create_task(
        user,
        TaskCreate(
            title="Evidence contract",
            goal="Use a verified source",
            grant_id=grant["id"],
            provider_id=provider["id"],
        ),
    )
    source = (
        runtime.create_task(user, TaskCreate(title="Other universe", goal="Keep evidence isolated"))
        if foreign_root
        else task
    )
    url = "https://agency.gov/release"
    receipt = runtime.tools.archive(
        source, "source-page", {"url": url, "title": "Official release", "content": "Source text"}
    )
    operation = store.create(
        "operations",
        {"name": "web.read", "arguments": {"url": url}, "status": "completed", "receipt": receipt},
        user,
        task_id=source["id"],
    )
    return runtime, store, user, task, operation, url


@pytest.mark.asyncio
async def test_redundant_url_is_resolved_only_against_explicit_successful_source_receipt(environment):
    runtime, store, user, task, operation, url = setup_evidence(environment)
    decision = Decision(
        action="complete", summary="Source checked", output={"citation": url}, evidence=[operation["id"], url]
    )
    await runtime.apply(user, runtime.claim(user, task["id"]), decision)
    artifact = store.list("artifacts", user, task_id=task["id"])[0]
    assert artifact["evidence"] == [operation["id"]]
    assert artifact["evidence_resolution"] == [{"source_url": url, "operation_id": operation["id"]}]
    assert store.get("tasks", task["id"], user)["status"] == "waiting_children"


@pytest.mark.asyncio
@pytest.mark.parametrize("only_url", [False, True])
async def test_a_url_without_a_matching_explicit_receipt_cannot_be_submitted_as_evidence(
    environment, only_url
):
    runtime, store, user, task, operation, url = setup_evidence(environment)
    evidence = [url] if only_url else [operation["id"], "https://agency.gov/unread"]
    decision = Decision(action="complete", summary="Unverified source", output={}, evidence=evidence)
    with pytest.raises(ValueError, match="URL.*receipt"):
        await runtime.apply(user, runtime.claim(user, task["id"]), decision)
    assert store.list("artifacts", user, task_id=task["id"]) == []


@pytest.mark.asyncio
async def test_completion_rejects_evidence_from_another_root_even_for_the_same_user(environment):
    runtime, store, user, task, operation, _ = setup_evidence(environment, foreign_root=True)
    decision = Decision(action="complete", summary="Foreign source", output={}, evidence=[operation["id"]])
    with pytest.raises(ValueError, match="different root"):
        await runtime.apply(user, runtime.claim(user, task["id"]), decision)
    assert store.list("artifacts", user, task_id=task["id"]) == []
