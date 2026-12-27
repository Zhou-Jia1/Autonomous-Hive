"""The colony: persistent agents and emergent division of labour.

Agents are long-lived members of a tenant's colony. Nobody assigns them work.
Each agent carries a response threshold per *kind of work*; work on the comb
emits stimulus, and an agent engages with probability

    P(engage) = s^2 / (s^2 + theta^2)                (Bonabeau, Theraulaz & Deneubourg 1996)

Performing a kind of work lowers the agent's threshold for it and slowly raises
the others (Theraulaz, Bonabeau & Deneubourg 1998), so specialists emerge from
experience rather than from a fixed role table. Castes only set the starting
thresholds. Reputation is a Beta(alpha, beta) posterior over how often the
agent's contributions are confirmed by the rest of the colony.

Colony size self-regulates per caste: sustained unmet stimulus spawns agents,
sustained idleness retires the least reputable idle ones, within limits.
"""

from __future__ import annotations

import math
import random
import time

from hive.store import ConflictError, NotFoundError

CASTES = ("orchestrator", "scout", "forager", "builder", "guard", "keeper")
WORK = ("decompose", "investigate", "propose", "evaluate", "refine")

PREFIX = {
    "orchestrator": "orc",
    "scout": "sct",
    "forager": "frg",
    "builder": "bld",
    "guard": "grd",
    "keeper": "kpr",
}
DISPLAY = {
    "orchestrator": "Orchestrator",
    "scout": "Scout",
    "forager": "Forager",
    "builder": "Builder",
    "guard": "Guard",
    "keeper": "Keeper",
}

# Starting response thresholds (lower = more responsive). Castes are priors, not rules:
# every agent can do every kind of work once the stimulus is strong enough.
THRESHOLDS = {
    "orchestrator": {"decompose": 0.35, "investigate": 3.0, "propose": 1.4, "evaluate": 3.0, "refine": 2.4},
    "scout": {"decompose": 1.3, "investigate": 0.4, "propose": 2.6, "evaluate": 2.0, "refine": 3.0},
    "forager": {"decompose": 3.0, "investigate": 0.45, "propose": 3.0, "evaluate": 2.8, "refine": 3.0},
    "builder": {"decompose": 2.6, "investigate": 2.2, "propose": 0.4, "evaluate": 2.4, "refine": 0.4},
    "guard": {"decompose": 3.5, "investigate": 2.2, "propose": 3.4, "evaluate": 0.35, "refine": 3.4},
    "keeper": {"decompose": 2.6, "investigate": 0.9, "propose": 3.2, "evaluate": 2.6, "refine": 3.2},
}
THETA_MIN, THETA_MAX = 0.15, 6.0
LEARN, FORGET = 0.06, 0.012

DEFAULT_ROSTER = {"orchestrator": 1, "scout": 3, "forager": 2, "builder": 3, "guard": 3, "keeper": 1}
LIMITS = {
    "orchestrator": (1, 3),
    "scout": (1, 10),
    "forager": (1, 10),
    "builder": (1, 10),
    "guard": (2, 10),
    "keeper": (1, 4),
}

STATES = ("idle", "thinking", "acting", "waiting", "blocked", "paused", "offline")
TURN_LEASE_SECONDS = 300


def engagement(stimulus: float, threshold: float) -> float:
    """Response-threshold probability that an agent takes up work with this stimulus."""
    if stimulus <= 0:
        return 0.0
    s2 = stimulus * stimulus
    return s2 / (s2 + threshold * threshold)


def reinforce(thresholds: dict, performed: str) -> dict:
    """Specialise: the performed work gets easier to trigger, the rest drifts away."""
    updated = {}
    for work in WORK:
        theta = float(thresholds.get(work, 2.0))
        theta = theta - LEARN if work == performed else theta + FORGET
        updated[work] = round(min(THETA_MAX, max(THETA_MIN, theta)), 4)
    return updated


def reputation(agent: dict) -> float:
    rep = agent.get("reputation") or {}
    alpha, beta = float(rep.get("alpha", 2.0)), float(rep.get("beta", 1.0))
    return alpha / (alpha + beta)


def vote_weight(agent: dict | None) -> float:
    """A reviewer's voice in consensus: its reputation, bounded so newcomers still count."""
    if agent is None:
        return 0.5
    return max(0.25, min(1.0, reputation(agent)))


def specialization(agent: dict, top: int = 2) -> list[str]:
    thresholds = agent.get("thresholds") or {}
    return sorted(WORK, key=lambda work: thresholds.get(work, 9.0))[:top]


def busy(agent: dict, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    return bool(agent.get("turn_id")) and agent.get("lease_until", 0) > now


def available(agent: dict, now: float | None = None) -> bool:
    return not agent.get("paused") and not agent.get("retired") and not busy(agent, now)


class Colony:
    AGENTS = "agents"
    COLONIES = "colonies"

    def __init__(self, store, seed: int | None = None):
        self.store = store
        self.rng = random.Random(seed)
        self.pressure_streak: dict[tuple[str, str], int] = {}
        self.idle_streak: dict[tuple[str, str], int] = {}

    # ------------------------------------------------------------------
    # Roster
    # ------------------------------------------------------------------

    def settings(self, tenant_id: str) -> dict | None:
        found = self.store.system_query(self.COLONIES, tenant_id, limit=1)
        return found[0] if found else None

    def ensure(self, tenant_id: str, owner_id: str) -> list[dict]:
        """Bootstrap a tenant's colony on first use (idempotent across nodes)."""
        _colony, created = self.store.system_create_once(
            self.COLONIES,
            {
                "counters": {caste: 0 for caste in CASTES},
                "limits": {caste: list(bounds) for caste, bounds in LIMITS.items()},
                "regulation": True,
                "regulated_at": 0,
                "created": time.time(),
            },
            tenant_id,
            owner_id,
            "colony",
        )
        if created:
            for caste, count in DEFAULT_ROSTER.items():
                for _ in range(count):
                    self.spawn(tenant_id, caste, reason="founding")
        return self.roster(tenant_id)

    def roster(self, tenant_id: str, include_retired: bool = False) -> list[dict]:
        agents = self.store.system_query(self.AGENTS, tenant_id, limit=1000)
        if not include_retired:
            agents = [agent for agent in agents if not agent.get("retired")]
        return sorted(agents, key=lambda agent: (CASTES.index(agent["caste"]), agent["handle"]))

    def get(self, tenant_id: str, agent_id: str) -> dict:
        return self.store.system_get(self.AGENTS, agent_id, tenant_id)

    def by_handle(self, tenant_id: str, handle: str) -> dict:
        for agent in self.store.system_query(self.AGENTS, tenant_id, filters={"handle": handle}, limit=1):
            return agent
        raise NotFoundError("Unknown agent")

    def spawn(self, tenant_id: str, caste: str, reason: str = "operator") -> dict:
        if caste not in CASTES:
            raise ValueError("Unknown caste")
        colony = self.settings(tenant_id)
        if colony is None:
            raise NotFoundError("This team has no colony yet")
        living = [agent for agent in self.roster(tenant_id) if agent["caste"] == caste]
        maximum = (colony.get("limits") or {}).get(caste, LIMITS[caste])[1]
        if len(living) >= maximum:
            raise ConflictError(f"The {caste} caste is at its limit ({maximum})")
        allocated = {}

        def bump(current):
            counters = dict(current.get("counters") or {})
            counters[caste] = counters.get(caste, 0) + 1
            allocated["n"] = counters[caste]
            return {"counters": counters}

        self.store.system_mutate(self.COLONIES, colony["id"], tenant_id, bump)
        number = allocated["n"]
        now = time.time()
        agent = self.store.system_create(
            self.AGENTS,
            {
                "handle": f"{PREFIX[caste]}-{number:02d}",
                "name": f"{DISPLAY[caste]} {number:02d}" if caste != "orchestrator" or number > 1 else DISPLAY[caste],
                "caste": caste,
                "state": "idle",
                "detail": None,
                "mission_id": None,
                "work": None,
                "focus_id": None,
                "focus_ops": [],
                "turn_id": None,
                "lease_until": 0,
                "thresholds": dict(THRESHOLDS[caste]),
                "reputation": {"alpha": 2.0, "beta": 1.0},
                "stats": {"turns": 0, "tokens": 0, "done": 0, "failed": 0, "contributions": {}},
                "load": 0.0,
                "paused": False,
                "retired": False,
                "retire_pending": False,
                "joined_at": now,
                "last_active_at": now,
                "model": None,
            },
            tenant_id,
            colony["owner_id"],
        )
        self.store.system_emit(
            tenant_id,
            colony["owner_id"],
            "colony.agent.joined",
            {"agent_id": agent["id"], "handle": agent["handle"], "caste": caste, "reason": reason},
        )
        return agent

    def retire(self, tenant_id: str, agent_id: str, reason: str = "operator") -> dict:
        agent = self.get(tenant_id, agent_id)
        living = [item for item in self.roster(tenant_id) if item["caste"] == agent["caste"]]
        colony = self.settings(tenant_id) or {}
        minimum = (colony.get("limits") or {}).get(agent["caste"], LIMITS[agent["caste"]])[0]
        if len(living) <= minimum and not agent.get("retired"):
            raise ConflictError(f"The {agent['caste']} caste needs at least {minimum} agent(s)")

        def change(current):
            if current.get("retired"):
                return {}
            if busy(current):
                return {"retire_pending": True}
            return {"retired": True, "state": "offline", "retire_pending": False}

        updated = self.store.system_mutate(self.AGENTS, agent_id, tenant_id, change)
        if updated.get("retired"):
            self.store.system_emit(
                tenant_id,
                updated["owner_id"],
                "colony.agent.left",
                {"agent_id": agent_id, "handle": updated["handle"], "reason": reason},
            )
        return updated

    def set_paused(self, tenant_id: str, agent_id: str, paused: bool) -> dict:
        def change(current):
            if current.get("retired"):
                raise ConflictError("A retired agent cannot be paused or resumed")
            if bool(current.get("paused")) == paused:
                return {}
            return {
                "paused": paused,
                "state": "paused" if paused else ("idle" if not busy(current) else current["state"]),
            }

        return self.store.system_mutate(self.AGENTS, agent_id, tenant_id, change)

    # ------------------------------------------------------------------
    # Turns
    # ------------------------------------------------------------------

    def occupy(self, tenant_id, agent_id, turn_id, mission_id, work, focus_id, detail, now=None) -> dict:
        """Claim an agent for one turn. Fails if another node already owns it."""
        now = time.time() if now is None else now

        def change(current):
            if not available(current, now):
                raise ConflictError("Agent is busy, paused or retired")
            same_focus = current.get("mission_id") == mission_id and current.get("focus_id") == focus_id
            return {
                "turn_id": turn_id,
                "lease_until": now + TURN_LEASE_SECONDS,
                "state": "thinking",
                "detail": detail,
                "mission_id": mission_id,
                "work": work,
                "focus_id": focus_id,
                "focus_ops": current.get("focus_ops", []) if same_focus else [],
                "last_active_at": now,
            }

        return self.store.system_mutate(self.AGENTS, agent_id, tenant_id, change)

    def set_state(self, tenant_id, agent_id, turn_id, state, detail=None) -> dict:
        def change(current):
            if current.get("turn_id") != turn_id:
                return {}
            return {"state": state, "detail": detail}

        return self.store.system_mutate(self.AGENTS, agent_id, tenant_id, change)

    def release(
        self,
        tenant_id,
        agent_id,
        turn_id,
        *,
        work: str | None,
        contribution: str | None,
        tokens: int = 0,
        failed: bool = False,
        keep_focus: bool = False,
        focus_op: str | None = None,
        blocked: bool = False,
        model: str | None = None,
        now=None,
    ) -> dict:
        """End a turn: free the agent, learn from it and keep a short focus memory."""
        now = time.time() if now is None else now
        left = {}

        def change(current):
            if current.get("turn_id") != turn_id:
                return {}
            stats = dict(current.get("stats") or {})
            contributions = dict(stats.get("contributions") or {})
            if contribution:
                contributions[contribution] = contributions.get(contribution, 0) + 1
            work_counts = dict(stats.get("work") or {})
            if work and contribution and contribution not in {"rest", "tool"} and not failed:
                work_counts[work] = work_counts.get(work, 0) + 1
            stats.update(
                work=work_counts,
                turns=stats.get("turns", 0) + 1,
                tokens=stats.get("tokens", 0) + max(0, int(tokens or 0)),
                failed=stats.get("failed", 0) + int(failed),
                contributions=contributions,
            )
            thresholds = current.get("thresholds") or {}
            if work and not failed and contribution != "rest":
                thresholds = reinforce(thresholds, work)
            elif work and contribution == "rest":
                # Nothing useful found: this agent becomes a little less eager for that work.
                thresholds = {**thresholds, work: min(THETA_MAX, thresholds.get(work, 2.0) + 2 * FORGET)}
            focus_ops = list(current.get("focus_ops") or [])
            if focus_op:
                focus_ops = (focus_ops + [focus_op])[-8:]
            busy_for = max(0.0, now - current.get("last_active_at", now))
            load = 0.8 * float(current.get("load", 0.0)) + 0.2 * min(1.0, busy_for / 30.0)
            changes = {
                "turn_id": None,
                "lease_until": 0,
                "stats": stats,
                "thresholds": thresholds,
                "load": round(load, 4),
                "last_active_at": now,
                "focus_ops": focus_ops if keep_focus else [],
                "state": "blocked" if blocked else ("waiting" if keep_focus else "idle"),
                "detail": None if not keep_focus else current.get("detail"),
                **({"model": model} if model else {}),
            }
            if not keep_focus:
                changes.update(mission_id=None, work=None, focus_id=None)
            if current.get("paused"):
                changes["state"] = "paused"
            if current.get("retire_pending"):
                changes.update(retired=True, retire_pending=False, state="offline")
                left["handle"] = current["handle"]
            return changes

        updated = self.store.system_mutate(self.AGENTS, agent_id, tenant_id, change)
        if left:
            self.store.system_emit(
                tenant_id,
                updated["owner_id"],
                "colony.agent.left",
                {"agent_id": agent_id, "handle": left["handle"], "reason": "retired after its turn"},
            )
        return updated

    def reward(self, tenant_id: str, agent_id: str, confirmed: bool, amount: float = 1.0, done: int = 0) -> dict:
        """Update reputation from the colony's verdict on this agent's contribution."""

        def change(current):
            rep = dict(current.get("reputation") or {"alpha": 2.0, "beta": 1.0})
            key = "alpha" if confirmed else "beta"
            rep[key] = round(float(rep.get(key, 1.0)) + amount, 4)
            stats = dict(current.get("stats") or {})
            if done:
                stats["done"] = stats.get("done", 0) + done
            return {"reputation": rep, "stats": stats}

        try:
            return self.store.system_mutate(self.AGENTS, agent_id, tenant_id, change)
        except NotFoundError:
            return {}

    def clear_focus(self, tenant_id: str, agent_id: str) -> None:
        def change(current):
            if busy(current) or not current.get("focus_id"):
                return {}
            return {
                "mission_id": None,
                "work": None,
                "focus_id": None,
                "focus_ops": [],
                "state": "paused" if current.get("paused") else "idle",
                "detail": None,
            }

        self.store.system_mutate(self.AGENTS, agent_id, tenant_id, change)

    # ------------------------------------------------------------------
    # Brood regulation
    # ------------------------------------------------------------------

    def regulate(self, tenant_id: str, demand: dict[str, float], now: float | None = None) -> list[dict]:
        """Grow castes under sustained unmet demand; shrink them under sustained idleness.

        ``demand`` maps caste -> current stimulus attributable to that caste's specialities.
        Hysteresis (3 checks to grow, 60 checks to shrink) keeps the colony from oscillating.
        A short lease on the colony record prevents two runtime nodes regulating at once.
        """
        now = time.time() if now is None else now
        colony = self.settings(tenant_id)
        if colony is None or not colony.get("regulation", True):
            return []
        claimed = {}

        def lease(current):
            if current.get("regulated_at", 0) > now - 4:
                return {}
            claimed["ok"] = True
            return {"regulated_at": now}

        self.store.system_mutate(self.COLONIES, colony["id"], tenant_id, lease)
        if not claimed:
            return []
        changes = []
        roster = self.roster(tenant_id)
        limits = colony.get("limits") or {}
        for caste in CASTES:
            members = [agent for agent in roster if agent["caste"] == caste and not agent.get("paused")]
            low, high = limits.get(caste, LIMITS[caste])
            key = (tenant_id, caste)
            supply = max(1, len(members))
            pressure = demand.get(caste, 0.0) / supply
            working = sum(1 for agent in members if busy(agent, now))
            self.pressure_streak[key] = self.pressure_streak.get(key, 0) + 1 if pressure > 1.5 else 0
            self.idle_streak[key] = self.idle_streak.get(key, 0) + 1 if working == 0 and pressure < 0.2 else 0
            if self.pressure_streak[key] >= 3 and len(members) < high:
                try:
                    changes.append({"spawned": self.spawn(tenant_id, caste, reason="demand")})
                except ConflictError:
                    pass
                self.pressure_streak[key] = 0
            elif self.idle_streak[key] >= 60 and len(members) > low:
                idle = [agent for agent in members if not busy(agent, now)]
                if idle:
                    weakest = min(idle, key=lambda agent: (reputation(agent), -agent.get("joined_at", 0)))
                    try:
                        changes.append({"retired": self.retire(tenant_id, weakest["id"], reason="idle")})
                    except ConflictError:
                        pass
                self.idle_streak[key] = 0
        return changes

    # ------------------------------------------------------------------
    # Choosing work (stochastic response, deterministic under a seed)
    # ------------------------------------------------------------------

    def allocate(self, agents: list[dict], offers: list[dict], shape) -> list[tuple[dict, dict]]:
        """Match free agents to work for this tick.

        Every (agent, offer) pair gets a response probability from the agent's threshold.
        Pairs are visited best-fit first: an agent continuing its own focus, then the most
        responsive (specialist) pairs. A pair binds only if the agent's stochastic response
        fires and the offer still has capacity, so specialists take their speciality first and
        generalists step in only for work no specialist picked up. Over successive ticks this
        is the response-threshold model; within a tick it avoids random-order misallocation.
        """
        pairs = []
        for agent in agents:
            thresholds = agent.get("thresholds") or {}
            for offer in offers:
                shaped = shape(agent, offer)
                if shaped.get("excluded"):
                    continue
                theta = thresholds.get(shaped["work"], 2.0) * shaped.get("theta_scale", 1.0)
                probability = engagement(shaped["stimulus"], theta)
                if shaped.get("affinity"):
                    probability = max(probability, 0.95)
                pairs.append((bool(shaped.get("affinity")), probability, shaped["stimulus"], agent, offer))
        pairs.sort(key=lambda item: (not item[0], -item[1], -item[2], item[3]["handle"]))
        taken: set[str] = set()
        capacity = {id(offer): max(0, int(offer.get("capacity", 1))) for offer in offers}
        matched = []
        for _affinity, probability, _stimulus, agent, offer in pairs:
            if agent["id"] in taken or capacity[id(offer)] <= 0:
                continue
            if self.rng.random() >= probability:
                continue
            taken.add(agent["id"])
            capacity[id(offer)] -= 1
            matched.append((agent, offer))
        return matched

    def respond(self, agent: dict, offers: list[dict]) -> dict | None:
        """Pick one offer for an agent.

        Each offer: {"work", "stimulus", "affinity": bool, "excluded": bool, "theta_scale": float}.
        The agent first decides *whether* to respond to each offer (threshold draw), then takes
        the responded offer with the highest expected value. Affinity (continuing its own focus)
        makes an agent very likely to carry on, which keeps multi-step investigations coherent.
        """
        thresholds = agent.get("thresholds") or {}
        responded = []
        for offer in offers:
            if offer.get("excluded"):
                continue
            theta = thresholds.get(offer["work"], 2.0) * offer.get("theta_scale", 1.0)
            probability = engagement(offer["stimulus"], theta)
            if offer.get("affinity"):
                probability = max(probability, 0.95)
            if self.rng.random() < probability:
                responded.append((probability * offer["stimulus"] * (1.15 if offer.get("affinity") else 1.0), offer))
        if not responded:
            return None
        responded.sort(key=lambda item: item[0], reverse=True)
        return responded[0][1]


def entropy_of_labour(agents: list[dict]) -> float:
    """Division-of-labour index in [0, 1]: 1 = every agent fully specialised.

    Uses each agent's distribution of completed work over work kinds (Gorelick et al. 2004 style).
    """
    scores = []
    for agent in agents:
        counts = (agent.get("stats") or {}).get("work") or {}
        total = sum(counts.values())
        if total < 3:
            continue
        probabilities = [value / total for value in counts.values() if value]
        entropy = -sum(p * math.log(p) for p in probabilities)
        scores.append(1 - entropy / math.log(len(WORK)))
    return round(sum(scores) / len(scores), 3) if scores else 0.0
