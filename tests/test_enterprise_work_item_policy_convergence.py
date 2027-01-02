"""Real authenticated policy replacement must converge its durable projection."""
import json
from datetime import UTC, datetime, timedelta

from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as postgres_fixture
from test_enterprise_work_items import work_case as work_fixture
from test_enterprise_work_items_hardening import (
    drain,
    item_for,
    owner_client,
    policy_body,
    transfer_to_owner,
)

from hive.enterprise.work_items import WorkItemService

decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture
work_case = work_fixture


def escalation_rows(c):
    with c.store._read_snapshot() as connection:
        return [dict(row) for row in connection.execute(
            "SELECT id,state,recipient_role FROM enterprise_work_items "
            "WHERE source='process' AND source_id=? AND recipient_role='escalation' ORDER BY id",
            (c.process["id"],))]


def test_same_target_policy_replacement_durably_closes_obsolete_escalation(work_case, tmp_path):
    c = work_case
    transferred = transfer_to_owner(c)
    assert transferred["status"] == "waiting_approval"
    source_before = c.processes.get(c.owner, c.process["id"])
    record_before = c.records.get(c.owner, c.record["id"])
    now = datetime.now(UTC)
    drain(c.service, now)
    with owner_client(c) as client:
        first = item_for(client, c.process["id"])
        response = client.post(f'/api/enterprise/work-items/{first["id"]}/schedule',
                               json=policy_body(first, now, escalation=[c.reviewer.user_id]))
        assert response.status_code == 200, response.text
    drain(c.service, now)
    old = item_for(c.client, c.process["id"])
    assert old["recipient_role"] == "escalation" and old["state"] == "open"
    with owner_client(c) as client:
        current = item_for(client, c.process["id"])
        replacement = policy_body(current, now, escalation=[c.reviewer.user_id])
        replacement["reason"] = "相同明确收件人，真实替换本站升级策略"
        response = client.post(f'/api/enterprise/work-items/{current["id"]}/schedule', json=replacement)
        assert response.status_code == 200, response.text
        replay = client.post(f'/api/enterprise/work-items/{current["id"]}/schedule', json=replacement)
        assert replay.status_code == 200 and replay.json()["replayed"] is True
    drain(WorkItemService(c.store), now + timedelta(seconds=1))
    public_old = c.client.get('/api/enterprise/work-items/' + old["id"])
    assert public_old.status_code == 200, public_old.text
    current = item_for(c.client, c.process["id"])
    assert current["id"] != old["id"] and current["recipient_role"] == "escalation"
    assert current["state"] == "open"
    assert current["schedule"]["schedule_version"] > old["schedule"]["schedule_version"]
    after_policy = escalation_rows(c)
    assert len(after_policy) == 2
    assert next(row for row in after_policy if row["id"] == current["id"])["state"] == "open"
    assert c.processes.get(c.owner, c.process["id"]) == source_before
    assert c.records.get(c.owner, c.record["id"]) == record_before
    assert source_before["assignee_ids"] == [c.owner.user_id]
    # Only the original authenticated owner can complete the real source. This
    # is deliberately distinct from superseding a reminder policy.
    with owner_client(c) as client:
        response = client.post(f'/api/enterprise/processes/{c.process["id"]}/actions', json={
            "version": source_before["version"], "action": "approve", "comment": "本人完成原业务审批"})
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "completed"
    drain(WorkItemService(c.store), now + timedelta(seconds=2))
    after_completion = escalation_rows(c)
    backend = "postgres" if hasattr(c.store, "pool") else "sqlite"
    evidence = {"backend": backend, "trigger": "authenticated transfer and same-target policy replacement",
                "old_id": old["id"], "new_id": current["id"],
                "old_public_state_after_policy": public_old.json()["state"],
                "sql_after_policy": after_policy, "sql_after_actual_source_completion": after_completion,
                "source_unchanged_by_policy": True, "same_key_replayed": True,
                "actual_source_completed_by_authenticated_owner": True}
    (tmp_path / f"policy-convergence-{backend}.json").write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    assert public_old.json()["state"] == "closed"
    assert len(after_completion) == 2 and all(row["state"] == "closed" for row in after_completion)
    assert next(row for row in after_policy if row["id"] == old["id"])["state"] == "closed", \
        "Superseded escalation stays durably open after restart/sweep despite a closed public view"
