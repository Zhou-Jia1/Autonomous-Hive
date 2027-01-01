"""Blackboard continuation on the same task, independent of node placement."""
from __future__ import annotations

import hashlib
import json

from hive.store import AccessError


def current_handoff(task):
    packet = task.get("specialist_handoff")
    if packet and (packet["goal_version"], packet["policy_version"]) == (
        task.get("goal_version", 1), task.get("policy_version", 1)
    ):
        return packet
    return None


def handoff_changes(runtime, principal, task, decision):
    """Transfer a bounded work product. Never route raw history or identity tokens."""
    spec = decision.handoff
    tools = sorted(set(spec.tools))
    current = task.get("tool_scope")
    if current is not None and not set(tools).issubset(current):
        raise AccessError("A specialist cannot expand the current tool scope")
    if tools and not set(tools).issubset(d["name"] for d in runtime.tools.available(principal, task)):
        raise AccessError("A specialist can only inherit available, authorized tools")
    evidence, _ = runtime.completion_evidence(principal, task, decision.evidence)
    digest = hashlib.sha256(json.dumps([task.get("goal_version", 1), task.get("policy_version", 1),
                       spec.specialty.casefold(), " ".join(spec.next_step.casefold().split()),
                       sorted(set(evidence))], ensure_ascii=False).encode()).hexdigest()
    trail = task.get("handoff_fingerprints", [])
    if digest in trail:
        raise ValueError("Repeated specialist handoff without new evidence. Resolve the open question or request help.")
    packet = {
        "specialty": spec.specialty, "next_step": spec.next_step,
        "summary": decision.summary, "evidence": evidence, "tools": tools,
        "goal_version": task.get("goal_version", 1), "policy_version": task.get("policy_version", 1),
        "step": task["step"], "from_lease": task["lease_epoch"],
    }
    # The ordinary lease-fenced commit publishes the packet, releases the old
    # worker and changes scope atomically. Any eligible host may claim it.
    return {"specialist_handoff": packet, "tool_scope": tools,
            "handoff_fingerprints": [*trail, digest]}
