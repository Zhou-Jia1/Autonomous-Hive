"""Runtime graph projections and inspectable execution records, scoped to one universe."""

import hashlib
import json

from fastapi import Depends, Query

KINDS = {"tasks", "decisions", "operations", "artifacts", "memories"}


def decision_view(record):
    return {
        key: record.get(key)
        for key in (
            "id",
            "task_id",
            "step",
            "status",
            "created_at",
            "updated_at",
            "decision",
            "model",
            "provider_id",
            "tokens",
            "policy_version",
            "goal_version",
        )
    }


class Observatory:
    def __init__(self, store):
        self.store = store

    def snapshot(self, principal, task_id, *, kind=None, cursor=None, limit=100, worker_id=None):
        requested = self.store.get("tasks", task_id, principal)
        observed = self.store.observe_universe(
            principal,
            requested.get("root_id", requested["id"]),
            kind=kind,
            cursor=cursor,
            limit=limit,
            worker_id=worker_id,
        )
        root = observed["root"]
        records = {
            key: observed["records"].get(key, [])
            for key in ("tasks", "decisions", "operations", "artifacts", "genes")
        }
        workers_by_id = {root["id"]: root, **{worker["id"]: worker for worker in records["tasks"]}}
        for key in ("decisions", "operations", "artifacts", "genes"):
            for record in records[key]:
                if record.get("task_id") and record["task_id"] not in workers_by_id:
                    workers_by_id[record["task_id"]] = self.store.get("tasks", record["task_id"], principal)
        workers = list(workers_by_id.values())
        memory_ids = {
            memory_id for gene in records["genes"] for memory_id in gene.get("inherited_experience", [])
        }
        memories = []
        keys = sorted(memory_ids)
        for offset in range(0, len(keys), 200):
            memories.extend(
                self.store.query(
                    "memories", principal, filters={"id": ("in", keys[offset : offset + 200])}, limit=200
                )
            )
        nodes, edges = [], []
        operation_counts = {key: value.get("operations", 0) for key, value in observed["per_worker"].items()}
        decision_counts = {key: value.get("decisions", 0) for key, value in observed["per_worker"].items()}

        def node(kind, record, label, summary, status=None, **data):
            nodes.append(
                {
                    "id": f"{kind}:{record['id']}",
                    "kind": kind,
                    "record_id": record["id"],
                    "task_id": record["id"] if kind == "tasks" else record.get("task_id"),
                    "label": label[:160],
                    "summary": (summary or "")[:280],
                    "status": status or record.get("status", "recorded"),
                    "created_at": record["created_at"],
                    "updated_at": record["updated_at"],
                    **data,
                }
            )

        def edge(source, target, relation):
            edges.append(
                {
                    "id": f"{relation}:{source}:{target}",
                    "source": source,
                    "target": target,
                    "relation": relation,
                }
            )

        for worker in workers:
            node(
                "tasks",
                worker,
                worker["title"],
                worker.get("last_summary") or worker["goal"],
                is_root=worker["id"] == root["id"],
                mode=worker["mode"],
                stage="verifier"
                if worker.get("is_verifier")
                else "diagnostic"
                if worker.get("is_diagnostic")
                else "worker",
                goal=worker["goal"][:1000],
                steps=worker.get("step", 0),
                tokens=worker.get("tokens_used", 0),
                decision_count=decision_counts.get(worker["id"], 0),
                operation_count=operation_counts.get(worker["id"], 0),
                blocked_reason=worker.get("blocked_reason"),
                cancellation_kind=worker.get("cancellation_kind"),
                cancellation_reason=worker.get("cancellation_reason"),
                superseded_by=worker.get("superseded_by"),
            )
            if worker.get("parent_id"):
                edge(f"tasks:{worker['parent_id']}", f"tasks:{worker['id']}", "spawn")
            for dependency in worker.get("depends_on", []):
                sibling = next(
                    (
                        candidate
                        for candidate in workers
                        if candidate.get("parent_id") == worker.get("parent_id")
                        and candidate.get("workflow_step") == dependency
                        and candidate.get("parent_goal_version", 1) == worker.get("parent_goal_version", 1)
                    ),
                    None,
                )
                if sibling:
                    edge(f"tasks:{sibling['id']}", f"tasks:{worker['id']}", "dependency")
            if worker.get("verifies_artifact"):
                edge(f"artifacts:{worker['verifies_artifact']}", f"tasks:{worker['id']}", "verify")
        decision_keys = {}
        for record in records["decisions"]:
            decision = record["decision"]
            node(
                "decisions",
                record,
                decision.get("summary", "Decision"),
                decision.get("explanation", ""),
                action=decision["action"],
                step=record.get("step"),
                tokens=record.get("tokens", 0),
            )
            edge(f"tasks:{record['task_id']}", f"decisions:{record['id']}", "decision")
            decision_keys[hashlib.sha256(f"{record['task_id']}:{record['id']}".encode()).hexdigest()] = (
                record["id"]
            )
        for record in records["operations"]:
            node(
                "operations",
                record,
                record.get("mcp_tool_name") or record["name"],
                record.get("error") or record.get("receipt", {}).get("summary", ""),
            )
            decision_id = record.get("decision_id") or decision_keys.get(record.get("operation_key"))
            source = f"decisions:{decision_id}" if decision_id else f"tasks:{record['task_id']}"
            edge(source, f"operations:{record['id']}", "call")
        known_evidence = {
            record["id"]: f"{kind}:{record['id']}"
            for kind in ("operations", "artifacts")
            for record in records[kind]
        }
        for record in records["artifacts"]:
            node(
                "artifacts",
                record,
                record.get("summary") or "Structured artifact",
                json.dumps(record.get("output", {}), ensure_ascii=False)[:280],
                evidence_ids=record.get("evidence", []),
            )
            edge(f"tasks:{record['task_id']}", f"artifacts:{record['id']}", "produce")
            for evidence in record.get("evidence", []):
                if evidence in known_evidence:
                    edge(known_evidence[evidence], f"artifacts:{record['id']}", "evidence")
        for card in memories:
            node("memories", card, card.get("problem", "Inherited experience"), card.get("solution", ""))
            for gene in records["genes"]:
                if card["id"] in gene.get("inherited_experience", []):
                    edge(f"memories:{card['id']}", f"tasks:{gene['task_id']}", "inherit")
        # Delta pages can refer to nodes loaded on earlier pages. The viewer filters
        # edges against the union of loaded nodes, rather than losing those links here.
        unique = {item["id"]: item for item in edges}
        return {
            "root_task_id": root["id"],
            "title": root["title"],
            "nodes": nodes,
            "edges": list(unique.values()),
            "counts": observed["states"]["tasks"],
            "worker_count": observed["totals"]["tasks"],
            "totals": observed["totals"],
            "states": observed["states"],
            "pages": observed["pages"],
            "as_of": observed["as_of"],
            "truncated": False,
            "tokens_used": root.get("tokens_used", 0),
            "token_budget": root.get("token_budget", 0),
        }


def install_observability_routes(app, store, runtime, principal):
    observatory = Observatory(store)

    @app.get("/api/tasks/{task_id}/graph")
    def graph(
        task_id: str,
        kind: str | None = None,
        cursor: str | None = None,
        worker_id: str | None = None,
        limit: int = Query(100, ge=1, le=500),
        user=Depends(principal),
    ):
        return observatory.snapshot(user, task_id, kind=kind, cursor=cursor, worker_id=worker_id, limit=limit)

    @app.get("/api/observability/nodes/{kind}/{record_id}")
    def inspect_node(kind: str, record_id: str, user=Depends(principal)):
        if kind not in KINDS:
            raise ValueError("Unsupported node type.")
        record = store.get(kind, record_id, user)
        source_task = (
            record
            if kind == "tasks"
            else store.get("tasks", record["task_id"], user)
            if record.get("task_id")
            else None
        )
        if source_task:
            store.get("tasks", source_task.get("root_id", source_task["id"]), user)
        if kind == "decisions":
            return {"kind": kind, "record": decision_view(record)}
        if kind != "tasks":
            return {"kind": kind, "record": record}
        observed = store.observe_universe(
            user, source_task.get("root_id", source_task["id"]), worker_id=record_id
        )
        return {
            "kind": kind,
            "record": record,
            "decisions": [decision_view(item) for item in observed["records"]["decisions"]],
            "operations": observed["records"]["operations"],
            "artifacts": observed["records"]["artifacts"],
            "pages": observed["pages"],
            "totals": observed["totals"],
            "as_of": observed["as_of"],
        }

    @app.get("/api/observability/nodes/tasks/{task_id}/records/{kind}")
    def worker_records(
        task_id: str,
        kind: str,
        cursor: str | None = None,
        limit: int = Query(100, ge=1, le=500),
        user=Depends(principal),
    ):
        if kind not in {"decisions", "operations", "artifacts"}:
            raise ValueError("Unsupported worker history kind")
        task = store.get("tasks", task_id, user)
        page = store.observe_universe(
            user, task.get("root_id", task["id"]), kind=kind, cursor=cursor, limit=limit, worker_id=task_id
        )
        rows = page["records"][kind]
        return {
            "records": [decision_view(row) for row in rows] if kind == "decisions" else rows,
            "page": page["pages"][kind],
            "as_of": page["as_of"],
        }

    @app.get("/api/operations/{operation_id}/content")
    def operation_content(
        operation_id: str,
        offset: int = Query(0, ge=0),
        limit: int = Query(5000, ge=1, le=20000),
        user=Depends(principal),
    ):
        operation = store.get("operations", operation_id, user)
        task = store.get("tasks", operation["task_id"], user)
        store.get("tasks", task.get("root_id", task["id"]), user)
        if not operation.get("receipt"):
            raise ValueError("No receipt for this operation yet.")
        content = runtime.tools.read_receipt(task, operation["receipt"])
        value = content[offset : offset + limit]
        return {
            "content": value,
            "offset": offset,
            "next_offset": offset + len(value),
            "total_characters": len(content),
        }
