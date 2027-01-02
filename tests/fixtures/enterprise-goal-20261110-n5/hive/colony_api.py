"""REST control plane for the colony (roster, regulation limits, comb inspection)."""

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from hive.colony import CASTES, LIMITS, entropy_of_labour, reputation, specialization
from hive.comb import public_cell


class Spawn(BaseModel):
    caste: str


class ColonySettings(BaseModel):
    regulation: bool | None = None
    limits: dict[str, list[int]] | None = Field(default=None, description="caste -> [min, max]")


def install_colony_routes(app, store, runtime, principal):
    engine = runtime.colony_engine
    colony = engine.colony

    def admin(user):
        if user.role != "admin":
            raise HTTPException(403, "Only team administrators can change the colony")

    def agent_view(agent):
        return {
            "id": agent["id"],
            "handle": agent["handle"],
            "name": agent["name"],
            "caste": agent["caste"],
            "state": agent.get("state"),
            "detail": agent.get("detail"),
            "paused": agent.get("paused", False),
            "retired": agent.get("retired", False),
            "reputation": round(reputation(agent), 3),
            "thresholds": agent.get("thresholds"),
            "specialisation": specialization(agent),
            "stats": agent.get("stats"),
            "load": agent.get("load", 0.0),
        }

    @app.get("/api/colony")
    def colony_overview(user=Depends(principal)):
        with store.actor_scope(user):
            roster = colony.ensure(user.tenant_id, user.user_id)
            settings = colony.settings(user.tenant_id) or {}
            return {
                "agents": [agent_view(agent) for agent in roster],
                "regulation": settings.get("regulation", True),
                "limits": settings.get("limits") or {caste: list(bounds) for caste, bounds in LIMITS.items()},
                "division_of_labour": entropy_of_labour(roster),
                "castes": list(CASTES),
            }

    @app.post("/api/colony/agents")
    def colony_spawn(body: Spawn, user=Depends(principal)):
        admin(user)
        with store.actor_scope(user, admin=True):
            colony.ensure(user.tenant_id, user.user_id)
            return agent_view(colony.spawn(user.tenant_id, body.caste, reason="operator"))

    @app.post("/api/colony/agents/{agent_id}/{action}")
    def colony_agent_action(agent_id: str, action: str, user=Depends(principal)):
        admin(user)
        with store.actor_scope(user, admin=True):
            if action == "retire":
                return agent_view(colony.retire(user.tenant_id, agent_id, reason="operator"))
            if action in {"pause", "resume"}:
                return agent_view(colony.set_paused(user.tenant_id, agent_id, action == "pause"))
            raise ValueError("Agent actions are pause, resume and retire")

    @app.patch("/api/colony/settings")
    def colony_settings(body: ColonySettings, user=Depends(principal)):
        admin(user)
        with store.actor_scope(user, admin=True):
            colony.ensure(user.tenant_id, user.user_id)
            current = colony.settings(user.tenant_id)
            changes = {}
            if body.regulation is not None:
                changes["regulation"] = body.regulation
            if body.limits is not None:
                limits = dict(current.get("limits") or {})
                for caste, bounds in body.limits.items():
                    if caste not in CASTES or len(bounds) != 2 or not 0 <= bounds[0] <= bounds[1] <= 50:
                        raise ValueError("Limits must be [min, max] with 0 ≤ min ≤ max ≤ 50 for a known caste")
                    if caste in {"orchestrator", "guard"} and bounds[0] < 1:
                        raise ValueError("The colony needs at least one orchestrator and one guard")
                    limits[caste] = bounds
                changes["limits"] = limits
            store.system_mutate("colonies", current["id"], user.tenant_id, lambda _current: changes)
            return colony_overview(user)

    @app.get("/api/tasks/{task_id}/comb")
    def comb(task_id: str, user=Depends(principal)):
        with store.actor_scope(user):
            snapshot = engine.snapshot(user, task_id)
            snapshot["cells"] = [public_cell(cell) | {"attention": cell.get("attention")} for cell in snapshot["cells"]]
            return snapshot
