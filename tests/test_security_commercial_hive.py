"""Commercial assurance and reviewed knowledge use the existing native tool ledger."""

import asyncio

from test_security_hive import start
from test_security_hive import system as _system

from hive.security_workbench.assurance import AssuranceService
from hive.security_workbench.knowledge import KnowledgeService
from hive.security_workbench.tools import model_context

system = _system


def test_native_worker_retrieves_published_knowledge_and_goal_index(system):
    app, actor, _, _, project, _ = system
    runner, run, task = start(system)
    service = runner.service
    proof = service.record_evidence(actor, project["id"], {"content": "private original marker"}, "proof")
    knowledge = KnowledgeService(service)
    draft = knowledge.propose(
        actor,
        project["id"],
        {
            "name": "源码只读复核",
            "domain": "web",
            "summary": "只从实际归档形成结论",
            "entries": [{"title": "检查证据", "summary": "明确候选边界", "evidence_ids": [proof["id"]]}],
        },
        "draft",
    )
    AssuranceService(service).create_goal(
        actor,
        project["id"],
        {"title": "需要证据", "criteria": [{"id": "e", "kind": "evidence_present"}]},
        "goal",
    )
    assert model_context(service, actor, task)["knowledge_index"] == []
    for decision in ["approve", "publish"]:
        draft = knowledge.review(
            actor,
            draft["id"],
            {
                "version": draft["version"],
                "decision": decision,
                "reason": "人工核对",
                "human_confirmed": True,
            },
            decision,
        )
    context = model_context(service, actor, task)
    assert context["goal_index"] and context["knowledge_index"]
    assert "private original marker" not in str(context)
    with service.repo.trusted():
        result = asyncio.run(
            app.state.runtime.tools.execute(
                actor, task, "security.knowledge.search", {"query": "web"}, "search"
            )
        )
    assert "检查证据" in str(result) and "private original marker" not in str(result)
    with service.repo.trusted():
        assurance = asyncio.run(
            app.state.runtime.tools.execute(actor, task, "security.assurance.read", {}, "goals")
        )
    assert "需要证据" in str(assurance)
    runner.finish(actor, run, "completed")
    assert service.get_run(actor, run["id"])["status"] == "blocked"
