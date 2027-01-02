"""Actual model-origin tools cannot write before independent publication."""
from datetime import date

import pytest
from test_enterprise_proposal_adoption import adoption_case as adoption_fixture
from test_enterprise_proposal_adoption import started
from test_enterprise_proposal_config import config_case  # noqa: F401
from test_enterprise_proposal_tasks import (  # noqa: F401
    decimal_case,
    decimal_pg_url,
    forbidden_model,
    prepare_case,
    supplier_context,
)
from test_runtime import ScriptedProvider

from hive.enterprise.proposal_mapping import assemble

adoption_case = adoption_fixture


@pytest.mark.asyncio
@pytest.mark.parametrize("effect", [False, True], ids=["read-preview", "deny-create"])
async def test_model_phase_uses_real_tool_admission_and_never_creates_formal_source(adoption_case, effect):
    c = adoption_case
    runtime = c.app.state.runtime
    c.store.update("providers", c.prep_provider["id"], c.user, {"api_key": runtime.vault.seal("")})
    started(c)
    c.processes.tick()
    task = c.store.get("tasks", c.prepared["task"]["id"], c.user)
    assembly = assemble(c.mapping["spec"], {"legal": "内部声明", "day": date.today().isoformat()},
        schema_digest=c.mapping["output_schema_digest"], reviewer_user_ids=[c.user.user_id])
    assert assembly.request is not None
    args = {"request": assembly.request.model_dump()}
    if effect:
        args["intent_id"] = "model-cannot-create-before-publication"
    tool = "enterprise.supplier.source.create" if effect else "enterprise.supplier.source.preview"
    runtime.provider = ScriptedProvider([{"action": "tool", "summary": "真实来源工具阶段准入核验", "tool": tool,
                                          "arguments": args}])
    with c.store._read_snapshot() as connection:
        before = connection.execute("SELECT COUNT(*) AS n FROM documents WHERE tenant_id=? AND kind='enterprise_records'",
            (c.user.tenant_id,)).fetchone()["n"]
    await runtime.execute_turn(c.user, runtime.claim(c.user, task["id"]))
    operations = c.store.list("operations", c.user, task["id"])
    if effect:
        # An explicit phase denial is known before entering the executor;
        # recording an unknown business effect would needlessly strand the task.
        assert operations == []
    else:
        assert len(operations) == 1 and operations[0]["status"] == "completed", {
            "task_error": c.store.get("tasks", task["id"], c.user).get("error")}
    names = {item["name"] for item in runtime.tools.catalogue(c.user, task)}
    assert "enterprise.supplier.source.preview" in names
    assert not names & {"enterprise.supplier.source.create", "enterprise.materials.attach", "enterprise.review.submit"}
    assert runtime.provider.calls == 1
    assert not c.store.list("enterprise_tool_intents", c.user)
    with c.store._read_snapshot() as connection:
        assert connection.execute("SELECT COUNT(*) AS n FROM documents WHERE tenant_id=? AND kind='enterprise_records'",
            (c.user.tenant_id,)).fetchone()["n"] == before
    assert not c.store.get("tasks", task["id"], c.user).get("verified_artifact")
