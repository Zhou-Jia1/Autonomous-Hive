"""The comb: a shared, typed blackboard where the colony solves a mission together.

Agents never message each other directly about content. They read and write cells:

    question   - something the mission needs to know (the root question is the mission goal)
    finding    - an evidence-backed answer to a question (cites operation receipts)
    candidate  - a complete proposed deliverable, built from findings
    critique   - an independent review of one candidate version (support / refute)

Coordination emerges from the comb itself (stigmergy):

* Every cell carries *pheromone*: attention that evaporates exponentially unless
  reinforced. Agents choose foci in proportion to pheromone x need.
* Recruitment: a supporting critique raises a candidate's pheromone, drawing more
  reviewers and refiners to it (the waggle dance).
* Cross-inhibition: supporting one candidate damps its competitors (stop signals,
  Seeley et al. 2012), which breaks ties and lets the colony converge.
* Quorum: the colony commits to a candidate once enough *independent* reviewers
  support it with clear weighted agreement and no open critical objection
  (honeybee nest-site selection). Urgency lowers the quorum near the step budget.
"""

from __future__ import annotations

import math
import time

CELLS = "cells"
QUESTION, FINDING, CANDIDATE, CRITIQUE = "question", "finding", "candidate", "critique"
TYPES = (QUESTION, FINDING, CANDIDATE, CRITIQUE)

EVAPORATION_SECONDS = 900.0
PHEROMONE_FLOOR, PHEROMONE_CAP = 0.05, 8.0
SEVERITY = {"minor": 0.35, "major": 1.0, "critical": 2.0}
MAX_SUBQUESTIONS = 8

# Review lenses rotate across a candidate's reviewers so they are not redundant copies.
LENSES = [
    (
        "evidence",
        (
            "Check that every substantive claim in the candidate is supported by cited receipts or findings. "
            "Open receipts when needed. Unsupported or mis-cited claims are grounds to refute."
        ),
    ),
    ("acceptance", "Check the output schema and each acceptance criterion one by one. List every unmet criterion."),
    (
        "adversarial",
        (
            "Try to break the candidate: look for errors, contradictions, outdated or one-sided information, "
            "and important aspects of the goal it ignores."
        ),
    ),
    (
        "consistency",
        (
            "Check internal consistency, numbers, units and arithmetic, and that the result actually answers "
            "the original goal rather than a nearby question."
        ),
    ),
]


# ----------------------------------------------------------------------
# Pheromone
# ----------------------------------------------------------------------


def strength(cell: dict, now: float | None = None) -> float:
    now = time.time() if now is None else now
    tau = float(cell.get("pheromone", 1.0))
    age = max(0.0, now - float(cell.get("pheromone_t", now)))
    return tau * math.exp(-age / EVAPORATION_SECONDS)


def deposit(cell: dict, amount: float, now: float | None = None) -> dict:
    """Changes that add (or, if negative, remove) pheromone on a cell."""
    now = time.time() if now is None else now
    value = min(PHEROMONE_CAP, max(PHEROMONE_FLOOR, strength(cell, now) + amount))
    return {"pheromone": round(value, 5), "pheromone_t": now}


# ----------------------------------------------------------------------
# Quorum
# ----------------------------------------------------------------------


def quorum_for(mission: dict) -> int:
    """Independent supporters required to commit.

    Explicit ``quorum`` wins; otherwise 3 when acceptance criteria exist, else 2.
    Under budget pressure (>=80 % of the step budget used) the colony accepts one less,
    trading accuracy for speed the way scouting bees do under time pressure.
    """
    base = mission.get("quorum") or (3 if mission.get("acceptance") else 2)
    used = mission.get("total_steps_used", 0) / max(1, mission.get("max_steps", 60))
    if used >= 0.8 and base > 1:
        base -= 1
    return max(1, int(base))


def tally(candidate: dict, critiques: list[dict], weights: dict[str, float]) -> dict:
    """Weighted, independence-checked tally of one candidate version's reviews."""
    author = candidate.get("author_id")
    supporters, refuters = {}, {}
    critical = False
    issues = []
    for critique in critiques:
        reviewer = critique.get("author_id")
        if not reviewer or reviewer == author:
            continue  # self-review never counts
        weight = weights.get(reviewer, 0.5)
        if critique.get("stance") == "support":
            supporters[reviewer] = max(supporters.get(reviewer, 0.0), weight)
            refuters.pop(reviewer, None)
        else:
            severity = SEVERITY.get(critique.get("severity", "major"), 1.0)
            refuters[reviewer] = max(refuters.get(reviewer, 0.0), weight * severity)
            supporters.pop(reviewer, None)
            critical = critical or critique.get("severity") == "critical"
            issues.extend(critique.get("issues", [])[:5])
    return {
        "supporters": sorted(supporters),
        "refuters": sorted(refuters),
        "support": round(sum(supporters.values()), 4),
        "refute": round(sum(refuters.values()), 4),
        "critical": critical and bool(refuters),
        "reviews": len(supporters) + len(refuters),
        "issues": list(dict.fromkeys(issues))[:12],
    }


def verdict(result: dict, quorum: int) -> str:
    """commit | refuted | pending."""
    if (
        len(result["supporters"]) >= quorum
        and result["support"] >= 2 * result["refute"]
        and not result["critical"]
    ):
        return "commit"
    if result["refute"] >= 0.75 * quorum and result["refute"] > 2 * result["support"]:
        return "refuted"
    return "pending"


# ----------------------------------------------------------------------
# A read-only, indexed view of one mission's comb
# ----------------------------------------------------------------------


class View:
    def __init__(self, cells: list[dict], now: float | None = None):
        self.now = time.time() if now is None else now
        self.cells = cells
        self.by_id = {cell["id"]: cell for cell in cells}
        self.questions = [cell for cell in cells if cell.get("type") == QUESTION]
        self.findings = [cell for cell in cells if cell.get("type") == FINDING and cell.get("status") != "retracted"]
        self.candidates = [cell for cell in cells if cell.get("type") == CANDIDATE]
        self.critiques = [cell for cell in cells if cell.get("type") == CRITIQUE]
        self.findings_by_question: dict[str, list[dict]] = {}
        for finding in self.findings:
            self.findings_by_question.setdefault(finding.get("question_id"), []).append(finding)
        self.critiques_by_candidate: dict[str, list[dict]] = {}
        for critique in self.critiques:
            self.critiques_by_candidate.setdefault(critique.get("candidate_id"), []).append(critique)

    @property
    def root(self) -> dict | None:
        return next((cell for cell in self.questions if not cell.get("parent_id")), None)

    def subquestions(self) -> list[dict]:
        return [cell for cell in self.questions if cell.get("parent_id")]

    def open_candidates(self) -> list[dict]:
        return [cell for cell in self.candidates if cell.get("status") == "open"]

    def committed(self) -> dict | None:
        return next((cell for cell in self.candidates if cell.get("status") == "committed"), None)

    def coverage(self) -> float:
        questions = self.subquestions() or self.questions
        if not questions:
            return 0.0
        answered = sum(1 for question in questions if self.findings_by_question.get(question["id"]))
        return answered / len(questions)

    def tally(self, candidate: dict, weights: dict[str, float]) -> dict:
        return tally(candidate, self.critiques_by_candidate.get(candidate["id"], []), weights)

    def offers(self, mission: dict, weights: dict[str, float], inflight: dict | None = None) -> list[dict]:
        """The mission's stimulus field: every piece of work the comb currently asks for.

        Each offer: work, focus_id, need (stimulus), plus hints used by allocation:
        ``author_id`` (excluded from reviewing its own candidate), ``prefer_id`` (affinity),
        ``kind`` (question kind, used to bias scouts vs foragers) and ``lens``.
        """
        inflight = inflight or {}
        busy = lambda work, focus: inflight.get((mission["id"], work, focus), 0)
        offers = []
        if self.committed():
            return offers
        quorum = quorum_for(mission)
        root = self.root
        subs = self.subquestions()

        # decompose: shape the problem into answerable questions
        if root and len(subs) < MAX_SUBQUESTIONS:
            need = 1.6 if not subs else 0.45 / len(subs)
            need /= 1 + busy("decompose", root["id"])
            if need > 0.05 and not busy("decompose", root["id"]):
                offers.append({"work": "decompose", "focus_id": root["id"], "need": need, "capacity": 1})

        # investigate: open questions, weighted by attention and how unanswered they are.
        # Once candidates exist the colony shifts from exploring to exploiting what it knows.
        exploiting = bool(self.open_candidates())
        for question in self.questions:
            if question.get("status") not in {"open", "answered"}:
                continue
            found = len(self.findings_by_question.get(question["id"], []))
            if found >= 3 or busy("investigate", question["id"]):
                continue
            need = strength(question, self.now) / (1 + found)
            if found:
                need *= 0.5
            if exploiting:
                need *= 0.35
            if question is root and subs:
                need *= 0.3
            if need > 0.08:
                offers.append(
                    {
                        "work": "investigate",
                        "focus_id": question["id"],
                        "need": need,
                        "kind": question.get("nature", "research"),
                        "capacity": 1,
                    }
                )

        # propose: once there is something to build on and nothing is under review. Up to two
        # builders may propose independently (diverse alternatives); contested work is refined,
        # never re-submitted around its reviewers.
        if self.findings and not self.open_candidates():
            open_count = len(self.open_candidates())
            coverage = self.coverage()
            need = (0.35 + 1.25 * coverage) / (1 + open_count + busy("propose", None))
            if open_count == 0 and coverage >= 0.5:
                need *= 1.5
            superseded = {cell.get("derived_from") for cell in self.candidates if cell.get("derived_from")}
            repairable = [
                cell for cell in self.candidates if cell.get("status") == "refuted" and cell["id"] not in superseded
            ]
            if repairable:
                # prefer repairing contested work over starting afresh
                need *= 0.4 if any(busy("refine", cell["id"]) for cell in repairable) else 0.7
            capacity = (2 if open_count == 0 else 1) - busy("propose", None)
            if capacity > 0:
                offers.append({"work": "propose", "focus_id": None, "need": need, "capacity": capacity})

        # evaluate (open candidates) and refine (contested or refuted, not yet superseded)
        superseded = {cell.get("derived_from") for cell in self.candidates if cell.get("derived_from")}
        for candidate in self.candidates:
            if candidate.get("status") not in {"open", "refuted"} or candidate["id"] in superseded:
                continue
            result = self.tally(candidate, weights)
            reviews = result["reviews"]
            missing = max(0, quorum + 1 - reviews - busy("evaluate", candidate["id"]))
            if missing and candidate.get("status") == "open":
                offers.append(
                    {
                        "work": "evaluate",
                        "focus_id": candidate["id"],
                        "need": (0.6 + strength(candidate, self.now)) * missing / quorum,
                        "author_id": candidate.get("author_id"),
                        "reviewed_by": [critique.get("author_id") for critique in self.critiques_by_candidate.get(candidate["id"], [])],
                        "lens": LENSES[reviews % len(LENSES)][0],
                        "capacity": missing,
                    }
                )
            if not busy("refine", candidate["id"]) and (
                candidate.get("status") == "refuted"
                or (result["refute"] > 0 and (result["refute"] >= result["support"] or result["critical"]))
            ):
                offers.append(
                    {
                        "work": "refine",
                        "focus_id": candidate["id"],
                        "need": (0.5 + result["refute"]) / (1 + busy("refine", candidate["id"])),
                        "prefer_id": candidate.get("author_id"),
                        "capacity": 1,
                    }
                )
        return offers

    def digest(self, weights: dict[str, float], limit_findings: int = 18) -> dict:
        """Compact, attention-ordered summary of the comb for an agent's perception."""

        def short(text, size):
            text = str(text or "")
            return text if len(text) <= size else text[: size - 1] + "…"

        questions = sorted(self.questions, key=lambda cell: -strength(cell, self.now))[:12]
        findings = sorted(self.findings, key=lambda cell: -strength(cell, self.now))[:limit_findings]
        candidates = sorted(self.candidates, key=lambda cell: (cell.get("status") != "open", -strength(cell, self.now)))[:6]
        return {
            "questions": [
                {
                    "id": cell["id"],
                    "text": short(cell.get("text"), 300),
                    "kind": cell.get("nature"),
                    "status": cell.get("status"),
                    "is_root": not cell.get("parent_id"),
                    "findings": len(self.findings_by_question.get(cell["id"], [])),
                    "attention": round(strength(cell, self.now), 2),
                }
                for cell in questions
            ],
            "findings": [
                {
                    "id": cell["id"],
                    "question_id": cell.get("question_id"),
                    "claim": short(cell.get("text"), 400),
                    "confidence": cell.get("confidence"),
                    "evidence": cell.get("evidence", [])[:6],
                    "citations": cell.get("citations", [])[:4],
                    "by": cell.get("author_handle"),
                }
                for cell in findings
            ],
            "candidates": [
                {
                    "id": cell["id"],
                    "revision": cell.get("revision", 1),
                    "status": cell.get("status"),
                    "summary": short(cell.get("text"), 400),
                    "by": cell.get("author_handle"),
                    "review": {
                        key: value
                        for key, value in self.tally(cell, weights).items()
                        if key in {"reviews", "support", "refute", "critical", "issues"}
                    },
                }
                for cell in candidates
            ],
        }

    def neighbourhood(self, focus_id: str | None) -> list[dict]:
        """Cells directly linked to the focus, with full content (bounded)."""
        if not focus_id or focus_id not in self.by_id:
            return []
        focus = self.by_id[focus_id]
        related = []
        if focus.get("type") == QUESTION:
            related += self.findings_by_question.get(focus_id, [])
            related += [cell for cell in self.questions if cell.get("parent_id") == focus_id]
        elif focus.get("type") == CANDIDATE:
            related += self.critiques_by_candidate.get(focus_id, [])
            related += [self.by_id[item] for item in focus.get("builds_on", []) if item in self.by_id]
            if focus.get("derived_from") in self.by_id:
                related.append(self.by_id[focus["derived_from"]])
        elif focus.get("type") == FINDING and focus.get("question_id") in self.by_id:
            related.append(self.by_id[focus["question_id"]])
        return [public_cell(cell) for cell in related[:24]]


def public_cell(cell: dict) -> dict:
    """The parts of a cell agents and clients may see (no internal bookkeeping)."""
    keep = (
        "id",
        "type",
        "text",
        "nature",
        "status",
        "parent_id",
        "question_id",
        "candidate_id",
        "derived_from",
        "builds_on",
        "evidence",
        "citations",
        "confidence",
        "stance",
        "severity",
        "issues",
        "lens",
        "revision",
        "output",
        "author_handle",
        "author_caste",
        "created_at",
    )
    return {key: cell.get(key) for key in keep if cell.get(key) is not None}
