"""REST control plane for the colony (roster, regulation limits, comb inspection)."""

from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel, Field

from hive.colony import CASTES, LIMITS, entropy_of_labour, reputation, specialization
from hive.comb import public_cell
from hive.mission_replay import MAX_CURSOR, MAX_PAGE, mission_replay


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

    def agent_view(agent,user,*,projected=False):
        if not projected:
            from hive.enterprise.tool_read_access import safe_agent_projection
            with store._read_snapshot() as connection:
                agent = safe_agent_projection(store,connection,user,agent)
        return {
            "id": agent["id"],
            "handle": agent["handle"],
            "name": agent["name"],
            "caste": agent["caste"],
            "state": agent.get("state"),
            "detail": agent.get("detail"),
            "paused": agent.get("paused", False),
            "retired": agent.get("retired", False),
            "reputation": 0.0 if agent.get("projection_restricted") else round(reputation(agent), 3),
            "thresholds": agent.get("thresholds"),
            "specialisation": [] if agent.get("projection_restricted") else specialization(agent),
            "stats": agent.get("stats"),
            "load": agent.get("load", 0.0),
            "projection_restricted": agent.get("projection_restricted",False),
        }

    @app.get("/api/colony")
    def colony_overview(user=Depends(principal)):
        with store.actor_scope(user):
            roster = colony.ensure(user.tenant_id, user.user_id)
            settings = colony.settings(user.tenant_id) or {}
            from hive.enterprise.tool_read_access import safe_agent_projection
            with store._read_snapshot() as connection:
                projected = [safe_agent_projection(store,connection,user,agent) for agent in roster]
            return {
                "agents": [agent_view(agent,user,projected=True) for agent in projected],
                "regulation": settings.get("regulation", True),
                "limits": settings.get("limits") or {caste: list(bounds) for caste, bounds in LIMITS.items()},
                "division_of_labour": entropy_of_labour([agent for agent in projected
                    if not agent.get("projection_restricted",False)]),
                "castes": list(CASTES),
            }

    @app.post("/api/colony/agents")
    def colony_spawn(body: Spawn, user=Depends(principal)):
        admin(user)
        with store.actor_scope(user, admin=True):
            colony.ensure(user.tenant_id, user.user_id)
            return agent_view(colony.spawn(user.tenant_id, body.caste, reason="operator"),user)

    @app.post("/api/colony/agents/{agent_id}/{action}")
    def colony_agent_action(agent_id: str, action: str, user=Depends(principal)):
        admin(user)
        with store.actor_scope(user, admin=True):
            if action == "retire":
                return agent_view(colony.retire(user.tenant_id, agent_id, reason="operator"),user)
            if action in {"pause", "resume"}:
                return agent_view(colony.set_paused(user.tenant_id, agent_id, action == "pause"),user)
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

    @app.get("/api/tasks/{task_id}/replay")
    def replay(task_id: str, user=Depends(principal), after: int = Query(0, ge=0, le=MAX_CURSOR),
               through: int | None = Query(None, ge=0, le=MAX_CURSOR),
               snapshot: str | None = Query(None, pattern="^[0-9a-f]{64}$"),
               limit: int = Query(60, ge=1, le=MAX_PAGE)):
        with store.actor_scope(user):
            return mission_replay(store, user, task_id, after=after, through=through, snapshot=snapshot, limit=limit)

    @app.get("/api/tasks/{task_id}/comb")
    def comb(task_id: str, user=Depends(principal)):
        with store.actor_scope(user):
            snapshot = engine.snapshot(user, task_id)
            snapshot["cells"] = [public_cell(cell) | {"attention": cell.get("attention")} for cell in snapshot["cells"]]
            return snapshot
