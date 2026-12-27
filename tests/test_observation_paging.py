import json

import pytest
from fastapi.testclient import TestClient

from hive.api import create_app
from hive.auth import Auth
from hive.models import TaskCreate
from hive.observability import Observatory
from hive.runtime import Runtime


def setup(environment):
    store, user, vault, _grant, _provider = environment
    runtime = Runtime(store, vault, store.data_dir)
    root = runtime.create_task(user, TaskCreate(title="Universe", goal="Observe full execution"))
    return store, user, runtime, root


def add_operations(store, user, task, count):
    with store._transaction() as connection:
        for index in range(count):
            store._create(
                connection,
                "operations",
                {"name": "web.read", "status": "completed", "marker": index},
                user,
                "private",
                task["id"],
            )


def test_graph_total_is_not_the_rendered_batch_and_every_record_can_be_loaded(environment):
    store, user, _runtime, root = setup(environment)
    add_operations(store, user, root, 1511)
    observatory = Observatory(store)
    first = observatory.snapshot(user, root["id"])
    assert first["totals"]["operations"] == 1511
    assert 0 < len([n for n in first["nodes"] if n["kind"] == "operations"]) < 1511
    cursor = first["pages"]["operations"]["next_cursor"]
    ids = {n["record_id"] for n in first["nodes"] if n["kind"] == "operations"}
    while cursor:
        page = observatory.snapshot(user, root["id"], kind="operations", cursor=cursor)
        rows = [n for n in page["nodes"] if n["kind"] == "operations"]
        assert not ids.intersection(n["record_id"] for n in rows)
        ids.update(n["record_id"] for n in rows)
        cursor = page["pages"]["operations"]["next_cursor"]
    assert len(ids) == 1511


def test_paging_is_stable_while_new_events_arrive_and_is_bound_to_its_universe(environment):
    store, user, runtime, root = setup(environment)
    add_operations(store, user, root, 5)
    first = store.observe_universe(user, root["id"], kind="operations", limit=2)
    cursor = first["pages"]["operations"]["next_cursor"]
    new = store.create(
        "operations", {"name": "web.read", "status": "completed", "marker": "new"}, user, task_id=root["id"]
    )
    ids = {r["id"] for r in first["records"]["operations"]}
    while cursor:
        page = store.observe_universe(user, root["id"], kind="operations", cursor=cursor, limit=2)
        ids.update(r["id"] for r in page["records"]["operations"])
        cursor = page["pages"]["operations"]["next_cursor"]
    assert len(ids) == 5 and new["id"] not in ids
    other = runtime.create_task(user, TaskCreate(title="Other universe", goal="Separate"))
    with pytest.raises(ValueError):
        store.observe_universe(
            user, other["id"], kind="operations", cursor=first["pages"]["operations"]["next_cursor"]
        )


def test_counts_and_pages_keep_private_task_and_record_boundaries(environment):
    store, user, runtime, root = setup(environment)
    auth = Auth(store)
    peer, _ = auth.register(
        "observer@example.com", "a long test password", "Peer", invite_token=auth.invite(user)
    )
    store.update("tasks", root["id"], user, {"scope": "team"})
    shared = store.create(
        "operations", {"name": "web.read", "status": "completed"}, user, scope="team", task_id=root["id"]
    )
    store.create("operations", {"name": "private call", "status": "completed"}, user, task_id=root["id"])
    private_worker = runtime.create_task(
        user, TaskCreate(title="Private branch", goal="Private"), root_id=root["id"], parent_id=root["id"]
    )
    store.create(
        "operations",
        {"name": "hidden under private task", "status": "completed"},
        user,
        scope="team",
        task_id=private_worker["id"],
    )
    view = store.observe_universe(peer, root["id"])
    assert view["totals"]["operations"] == 1
    assert [r["id"] for r in view["records"]["operations"]] == [shared["id"]]
    assert "private call" not in json.dumps(view) and "hidden under private" not in json.dumps(view)


def test_worker_inspector_exposes_a_continuation_instead_of_a_hidden_200_limit(environment):
    store, user, _runtime, root = setup(environment)
    add_operations(store, user, root, 215)
    app = create_app(store.data_dir, run_workers=False)
    _, token = app.state.auth.login(user.email, "correct horse battery")
    headers = {"Authorization": "Bearer " + token}
    with TestClient(app) as client:
        detail = client.get(f"/api/observability/nodes/tasks/{root['id']}", headers=headers).json()
        assert detail["totals"]["operations"] == 215
        cursor = detail["pages"]["operations"]["next_cursor"]
        assert cursor
        page = client.get(
            f"/api/observability/nodes/tasks/{root['id']}/records/operations",
            params={"cursor": cursor},
            headers=headers,
        )
        assert page.status_code == 200
        assert page.json()["records"]
