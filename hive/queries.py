"""Bounded document queries shared by local and production adapters."""

import base64
import json
import re
from collections import Counter, defaultdict
from datetime import UTC, datetime

COLUMNS = {"id", "tenant_id", "owner_id", "scope", "task_id", "created_at", "updated_at", "version"}
OPERATORS = {"eq": "=", "lt": "<", "lte": "<=", "gt": ">", "gte": ">="}
SPECIALIST_ENGINES = ("swarm", "assistant", "assistant_workspace", "assistant_media", "security")


class DocumentQueries:
    def observe_universe(self, principal, root_id, *, kind=None, cursor=None, limit=100, worker_id=None):
        """Exact ACL-aware totals and cursor pages from one durable read snapshot."""
        kinds = ("tasks", "decisions", "operations", "artifacts", "genes")
        if kind is not None and kind not in kinds:
            raise ValueError("Unsupported observation record kind")
        if not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("Observation page size must be 1–500")
        boundary = None
        at = datetime.now(UTC).isoformat()
        if cursor:
            try:
                if len(cursor) > 4000:
                    raise ValueError("Cursor too long")
                payload = json.loads(
                    base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
                )
                if any(
                    payload.get(key) != value
                    for key, value in {
                        "root": root_id,
                        "kind": kind,
                        "worker": worker_id,
                        "user": principal.user_id,
                    }.items()
                ):
                    raise ValueError("Cursor belongs to another observation")
                at = payload["at"]
                boundary = (payload["created_at"], payload["id"])
                if not all(isinstance(value, str) and len(value) <= 100 for value in (at, *boundary)):
                    raise ValueError("Invalid cursor fields")
                datetime.fromisoformat(at)
            except (ValueError, KeyError, TypeError, AttributeError) as error:
                raise ValueError("Invalid observation cursor") from error
        with self._read_snapshot() as connection:
            principal = self._read_actor(connection, principal)
            root = self._get(connection, "tasks", root_id, principal)
            if at < root["created_at"]:
                raise ValueError("Observation predates its root task")
            if worker_id:
                worker = self._get(connection, "tasks", worker_id, principal)
                if worker.get("root_id", worker["id"]) != root_id:
                    raise ValueError("Worker belongs to a different universe")
            visibility = {None: True}

            def parent_visible(task_id):
                path = set()
                current = task_id
                while current not in visibility:
                    if current in path:
                        visibility[current] = False
                        break
                    path.add(current)
                    parent = self._visibility(connection, "tasks", current, principal.tenant_id)
                    if parent is None or not self._readable(parent, principal):
                        visibility[current] = False
                        break
                    current = parent["task_id"]
                allowed = visibility[current]
                for visited in path:
                    visibility[visited] = allowed
                return allowed

            def predicate(record_kind):
                clauses = ["kind=?", "tenant_id=?", "(owner_id=? OR scope='team')", "created_at<=?"]
                values = [record_kind, principal.tenant_id, principal.user_id, at]
                root_expression = self._json_field("root_id")
                if record_kind == "tasks":
                    clauses.append(f"(id=? OR {root_expression}=?)")
                    values.extend([root_id, self._query_argument(root_id, True)])
                else:
                    clauses.append(
                        "task_id IN (SELECT id FROM documents WHERE kind='tasks' AND tenant_id=? AND (id=? OR "
                        + root_expression
                        + "=?))"
                    )
                    values.extend([principal.tenant_id, root_id, self._query_argument(root_id, True)])
                if worker_id:
                    clauses.append("id=?" if record_kind == "tasks" else "task_id=?")
                    values.append(worker_id)
                return " AND ".join(clauses), values

            totals, states, per_worker = {}, {}, defaultdict(Counter)
            for record_kind in kinds:
                where, values = predicate(record_kind)
                sql = f"SELECT * FROM documents WHERE {where}"
                grouped = Counter()
                from hive.enterprise.tool_read_access import document_readable
                for row in connection.execute(sql, values):
                    document = self._document(row)
                    if parent_visible(row["task_id"]) and document_readable(self, connection, principal, document):
                        grouped[document.get("status") or "recorded"] += 1
                        if row["task_id"]:
                            per_worker[row["task_id"]][record_kind] += 1
                totals[record_kind] = sum(grouped.values())
                states[record_kind] = dict(grouped)
            records, pages = {}, {}
            for record_kind in (kind,) if kind else kinds:
                where, values = predicate(record_kind)
                found, before = [], boundary
                while len(found) <= limit:
                    paging, arguments = "", list(values)
                    if before:
                        paging = " AND (created_at<? OR (created_at=? AND id<?))"
                        arguments.extend([before[0], before[0], before[1]])
                    batch = list(
                        connection.execute(
                            f"SELECT * FROM documents WHERE {where}{paging} ORDER BY created_at DESC,id DESC LIMIT ?",
                            [*arguments, limit + 1],
                        )
                    )
                    for row in batch:
                        document = self._document(row)
                        if parent_visible(row["task_id"]) and document_readable(self, connection, principal, document):
                            found.append(document)
                            if len(found) > limit:
                                break
                    if len(found) > limit or len(batch) < limit + 1:
                        break
                    before = (batch[-1]["created_at"], batch[-1]["id"])
                more = len(found) > limit
                rows = found[:limit]
                next_cursor = None
                if more:
                    payload = {
                        "root": root_id,
                        "kind": record_kind,
                        "worker": worker_id,
                        "user": principal.user_id,
                        "at": at,
                        "created_at": rows[-1]["created_at"],
                        "id": rows[-1]["id"],
                    }
                    next_cursor = (
                        base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode())
                        .decode()
                        .rstrip("=")
                    )
                records[record_kind] = rows
                pages[record_kind] = {
                    "next_cursor": next_cursor,
                    "has_more": more,
                    "loaded": len(rows),
                    "total": totals[record_kind],
                }
            return {
                "root": root,
                "as_of": at,
                "records": records,
                "pages": pages,
                "totals": totals,
                "states": states,
                "per_worker": {key: dict(value) for key, value in per_worker.items()},
            }

    @staticmethod
    def _json_field(field):
        return f"json_extract(data,'$.{field}')"

    @staticmethod
    def _query_argument(value, is_json=False):
        return value

    def _json_text_field(self, field):
        return self._json_field(field)

    def _active_owner_clause(self):
        member_id = self._json_text_field("user_id").replace("data", "identity_state.data", 1)
        enabled = self._json_field("enabled").replace("data", "identity_state.data", 1)
        return (
            "EXISTS (SELECT 1 FROM users identity_user WHERE identity_user.id=documents.owner_id "
            "AND identity_user.tenant_id=documents.tenant_id AND NOT EXISTS ("
            "SELECT 1 FROM documents identity_state WHERE identity_state.kind='member_states' "
            "AND identity_state.tenant_id=identity_user.tenant_id AND " + member_id + "=identity_user.id "
            "AND (" + enabled + " IS NULL OR " + enabled + "<>?)))"
        )

    def _json_number(self, field):
        return self._json_field(field)

    def search_memories(self, principal, features, limit=6, task=None):
        if not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("Memory result limit must be 1–100")
        features = sorted(set(features))[:256]
        if not features:
            return []
        score = (
            f"matched.overlap*1.0*(COALESCE({self._json_number('successes')},0)+1)"
            f"/(COALESCE({self._json_number('failures')},0)+1)"
        )
        sql = (
            "WITH matched AS (SELECT document_id,COUNT(*) AS overlap FROM memory_terms "
            "WHERE tenant_id=? AND term IN ("
            + ",".join("?" for _ in features)
            + ") GROUP BY document_id) SELECT documents.*,"
            + score
            + " AS relevance "
            "FROM matched JOIN documents ON documents.id=matched.document_id "
            "WHERE kind='memories' AND tenant_id=? AND (owner_id=? OR scope='team') AND "
            + self._json_field("status")
            + "=? ORDER BY relevance DESC,documents.id LIMIT ? OFFSET ?"
        )
        values = [
            principal.tenant_id,
            *features,
            principal.tenant_id,
            principal.user_id,
            self._query_argument("active", True),
        ]
        result, offset, batch_size = [], 0, max(64, limit)
        with self._read_snapshot() as connection:
            principal = self._read_actor(connection, principal)
            from hive.enterprise.tool_read_access import document_readable, memory_compatible
            from hive.experience import compatible as ordinary_memory_compatible
            from hive.security_workbench.integration import memory_compatible as security_memory_compatible
            while len(result) < limit:
                rows = list(connection.execute(sql, [*values, batch_size, offset]))
                for row in rows:
                    document = self._document(row)
                    if (self._parent_readable(connection, document, principal)
                            and memory_compatible(self, connection, principal, document, task)
                            and security_memory_compatible(self, connection, principal, document, task)
                            and ordinary_memory_compatible(self, connection, document, task, features)
                            and document_readable(self, connection, principal, document)):
                        result.append(document)
                        if len(result) == limit:
                            break
                if len(rows) < batch_size:
                    break
                offset += batch_size
        return result

    def query(
        self, kind, principal=None, filters=None, limit=200, offset=0, order_by=None, active_owners=False
    ):
        if not isinstance(limit, int) or not 1 <= limit <= 5000 or offset < 0:
            raise ValueError("Query limit must be 1–5000 and offset must be nonnegative")
        clauses, values = ["kind=?"], [kind]
        if active_owners:
            clauses.append(self._active_owner_clause())
            values.append(self._query_argument(True, True))
        if principal:
            clauses.extend(["tenant_id=?", "(owner_id=? OR scope='team')"])
            values.extend([principal.tenant_id, principal.user_id])
        for field, specification in (filters or {}).items():
            if not re.fullmatch(r"[a-z_][a-z0-9_]*", field):
                raise ValueError("Invalid query field")
            is_json = field not in COLUMNS
            expression = self._json_field(field) if is_json else field
            operator, value = specification if isinstance(specification, tuple) else ("eq", specification)
            if operator == "in":
                if not value:
                    return []
                clauses.append(expression + " IN (" + ",".join("?" for _ in value) + ")")
                values.extend(self._query_argument(item, is_json) for item in value)
            elif operator in OPERATORS:
                if value is None:
                    clauses.append(expression + " IS NULL")
                else:
                    clauses.append(expression + OPERATORS[operator] + "?")
                    values.append(self._query_argument(value, is_json))
            else:
                raise ValueError("Unsupported query operator")
        sql = "SELECT * FROM documents WHERE " + " AND ".join(clauses)
        ordering = []
        for field, direction in order_by or [("created_at", "asc"), ("id", "asc")]:
            if not re.fullmatch(r"[a-z_][a-z0-9_]*", field) or direction not in {"asc", "desc"}:
                raise ValueError("Invalid query order")
            expression = field if field in COLUMNS else self._json_field(field)
            ordering.append(expression + " " + direction)
        sql += " ORDER BY " + ",".join(ordering)
        with self._read_snapshot() as connection:
            principal = self._read_actor(connection, principal)
            if not principal:
                return [self._document(row) for row in connection.execute(sql+" LIMIT ? OFFSET ?", [*values,limit,offset])]
            from hive.enterprise.tool_read_access import document_readable
            results, skipped, scanned, batch_size = [], 0, 0, max(64, limit)
            while len(results) < limit:
                rows = list(connection.execute(sql+" LIMIT ? OFFSET ?", [*values,batch_size,scanned]))
                for row in rows:
                    item = self._document(row)
                    if (self._parent_readable(connection,item,principal)
                            and document_readable(self,connection,principal,item)):
                        if skipped < offset:
                            skipped += 1
                        else:
                            results.append(item)
                            if len(results) == limit:
                                break
                if len(rows) < batch_size:
                    break
                scanned += batch_size
            if kind == "agents":
                from hive.enterprise.tool_read_access import safe_agent_projection
                return [safe_agent_projection(self,connection,principal,item) for item in results]
            return results

    def ready_tasks(self, now, limit=1000, *, ordinary_only=False, worker_id=None, tasks_only=False,
                    cooling=()):
        if not 1 <= limit <= 5000:
            raise ValueError("Ready-task batch must be 1–5000")
        score = self._ready_priority()
        lane = ""
        parameters = []
        if ordinary_only:
            from hive.enterprise.proposal_worker import STATES

            # Apply routing BEFORE the fair window and LIMIT. Otherwise a backlog
            # owned by a separate consumer can hide every runnable ordinary job.
            field = self._json_text_field
            parameters = [*SPECIALIST_ENGINES, *sorted(STATES)]
            lane = f"""
              AND COALESCE({field("execution_engine")},'') NOT IN ({','.join('?' for _ in SPECIALIST_ENGINES)})
              AND COALESCE({field("security_project_id")},'')=''
              AND (COALESCE({field("mode")},'')<>'colony' OR
                   (COALESCE({field("enterprise_proposal_plan")},'') NOT IN ('','[]','{{}}','false','0')
                    AND COALESCE({field("parent_id")},'')=''
                    AND {field("enterprise_proposal_state")} IN ({','.join('?' for _ in STATES)})))"""
            if cooling:
                # One JSON argument avoids a growing parameter list at large tenant counts.
                ids = ("SELECT jsonb_array_elements_text(?::jsonb)" if hasattr(self, "pool")
                       else "SELECT value FROM json_each(?)")
                lane += f"""
                  AND (COALESCE({field('provider_id')},'') NOT IN ({ids})
                       OR (COALESCE({field('enterprise_proposal_plan')},'') NOT IN ('','[]','{{}}','false','0')
                           AND COALESCE({field('parent_id')},'')=''
                           AND {field('enterprise_proposal_state')} IN ({','.join('?' for _ in STATES)})))"""
                parameters.extend([json.dumps(list(cooling)), *sorted(STATES)])
        if worker_id is not None:
            lane += f"""
              AND (COALESCE({self._json_text_field('handoff_to')},'') IN ('',?)
                   OR COALESCE({self._json_number('handoff_until')},0)<=?)"""
            parameters.extend((worker_id, now))
        if tasks_only:
            lane += f" AND COALESCE({self._json_text_field('mode')},'')<>'colony'"
            lane += f" AND COALESCE({self._json_text_field('pending_mode')},'')<>'colony'"
            for name in ("enterprise_root_task_id", "enterprise_protection_protocol",
                         "enterprise_delegation_id", "enterprise_proposal_plan"):
                lane += f" AND {self._json_text_field(name)} IS NULL"
        query = f"""SELECT * FROM (
            SELECT documents.*,{score} AS ready_score,
              row_number() OVER (PARTITION BY tenant_id,owner_id ORDER BY {score} DESC,id) AS fair_rank
            FROM documents WHERE kind='tasks' AND {self._active_owner_clause()}
              AND {self._json_field("status")} IN (?,?)
              AND {self._json_field("next_run_at")}<=? AND {self._json_field("lease_until")}<=?
              {lane}
        ) ready ORDER BY fair_rank,ready_score DESC,id LIMIT ?"""
        values = [self._query_argument(value, True) for value in (True, "queued", "running", now, now)]
        values.extend(parameters)
        values.append(limit)
        with self._connect() as connection:
            return [
                {**self._document(row), "fair_rank": row["fair_rank"]}
                for row in connection.execute(query, values)
            ]

    @staticmethod
    def _ready_priority():
        return "COALESCE(json_extract(data,'$.priority'),0)-COALESCE(json_extract(data,'$.last_scheduled_at'),unixepoch(created_at))/60.0"

    def counts(self, kind, principal):
        states = {}
        from hive.enterprise.tool_read_access import document_readable
        with self._read_snapshot() as connection:
            principal = self._read_actor(connection, principal)
            for row in connection.execute("SELECT * FROM documents WHERE kind=? AND tenant_id=? "
                                          "AND (owner_id=? OR scope='team')", (kind,principal.tenant_id,principal.user_id)):
                document = self._document(row)
                if (self._parent_readable(connection,document,principal)
                        and document_readable(self,connection,principal,document)):
                    state = document.get("status", "unknown")
                    states[state] = states.get(state, 0) + 1
        return states
