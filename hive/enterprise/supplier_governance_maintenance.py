"""Owner-bound internal expiry/review work; it never grants business admission."""

import logging
import time
from collections import OrderedDict

from hive.enterprise.records import lock_key, stable_id
from hive.enterprise.revenue_base import COLUMNS
from hive.enterprise.supplier_eligibility import SupplierEligibilityService, risk_state
from hive.enterprise.supplier_governance_contract import (
    ADMISSIONS,
    CAPABILITIES,
    CASE_ACTIONS,
    CASES,
    EXIT_CLOSURES,
    EXITS,
    OPERATION_SOURCE,
    QUALIFICATIONS,
    RISKS,
    SOURCE_KEYS,
)
from hive.enterprise.supplier_governance_models import SupplierCaseAction
from hive.enterprise.supplier_risk import SupplierRiskService
from hive.enterprise.supplier_state import SupplierState, current, effective_current, on_day, today
from hive.store import AccessError, ConflictError, NotFoundError


class SupplierGovernanceMaintenance:
    def __init__(self, store, materials=None):
        self.store = store
        self.state = SupplierState(store, materials)
        self.base = self.state.base

    def conditions(self, c, user, fact):
        at = today()
        kind = fact["kind"]
        result = {}
        if kind == QUALIFICATIONS:
            status = self.state.qualification(c, user, fact["id"])
            if status["effective_version"] and not status["withdrawn"]:
                from datetime import date

                days = (date.fromisoformat(fact["valid_until"]) - date.fromisoformat(at)).days
                if days < 0:
                    result["qualification_expired"] = "实际逐证资料已过期，新增业务须按实时门槛处理。"
                elif days <= 30:
                    result["qualification_due"] = "实际逐证资料临近到期，请对照原件办理续证。"
        elif kind == ADMISSIONS:
            head = self.state.admission(c, user, fact["supplier_id"], fact["scope_key"], at)
            if head and head["id"] == fact["id"]:
                if fact["review_due"] <= at:
                    result["admission_review_due"] = "已到实际批准复审日，须重新人工评审。"
                if fact["valid_until"] < at:
                    result["admission_expired"] = "实际准入期限已过，后台待办不能代替批准。"
        elif kind == CAPABILITIES:
            rows = self.state.events(c, user, CAPABILITIES, "profile_key", fact["profile_key"])
            head = current(rows, "previous_capability_id")
            if head and head["id"] == fact["id"] and min(fact["valid_until"], fact["period_end"]) < at:
                family = self.base.rows(
                    c, user, CAPABILITIES, "series_key", fact.get("series_key", fact["profile_key"])
                )
                grouped = {}
                for candidate in family:
                    grouped.setdefault(candidate["profile_key"], []).append(candidate)
                replacement = False
                for versions in grouped.values():
                    active = effective_current(versions, "previous_capability_id", at)
                    if active and on_day(active, at) and active["period_start"] <= at <= active["period_end"]:
                        self.state.basis(c, user, CAPABILITIES, active["id"])
                        replacement = True
                if not replacement:
                    result["capacity_information_expired"] = "能力资料适用期已过，不能冒充当前产能。"
        elif kind == EXITS:
            closed = self.state.events(c, user, EXIT_CLOSURES, "exit_id", fact["id"])
            if fact["exit_date"] <= at:
                obligations = SupplierRiskService(self.state).obligations(
                    c, user, fact["supplier_id"], fact["scope_keys"], allow_pending=True
                )
                if not obligations["locally_closed"] or not closed:
                    result["exit_obligations_pending"] = (
                        "当前未结依据尚不能完整核对，请由负责人员沿实际来源接续；不能认定已闭合。"
                        if not obligations["authority_complete"]
                        else "仍有真实未结事项，请沿原责任路径处理。"
                        if not obligations["locally_closed"]
                        else "本地未结事项已无，请形成实际人工批准的闭合来源。"
                    )
        elif kind == RISKS:
            rows = [
                r
                for r in self.base.rows(c, user, RISKS, "supplier_id", fact["supplier_id"])
                if r["scope_key"] == fact["scope_key"]
            ]
            _, restriction = risk_state(rows, at)
            effective = effective_current(rows, "previous_risk_id", at)
            if effective:
                self.state.basis(c, user, RISKS, effective["id"])
            if (
                restriction
                and restriction["id"] == fact["id"]
                and restriction["decision"] == "suspend"
                and fact["valid_until"] <= at
            ):
                result["risk_restore_review_due"] = (
                    "暂停复审期限已到；须由实际评审人核对整改依据后正式恢复，后台不会自动放开。"
                )
        return result

    def case_state(self, c, user, case):
        self.base.context(c, user, fact_refs=[(CASES, case["id"])])
        source = self.base.record(c, user, case["source_id"])
        fact = self.state.basis(c, user, case["watched_kind"], case["watched_id"])
        conditions = self.conditions(c, user, fact)
        actions = self.state.events(c, user, CASE_ACTIONS, "case_id", case["id"])
        last = actions[-1] if actions else None
        active = case["condition"] in conditions
        responsible = source["owner_id"]
        allowed = user.user_id == responsible
        return {
            **self.base.view(case),
            "version": len(actions) + 1,
            "responsible_user_id": responsible,
            "status": "resolved"
            if not active
            else "acknowledged"
            if last and last["action"] == "acknowledge"
            else "open",
            "active_condition": active,
            "current_reason": conditions.get(case["condition"], ""),
            "actions": {"acknowledge": allowed and active, "resolve": allowed and not active},
            "actions_history": [self.base.view(a) for a in actions],
        }

    def maintain(self, user, source_ids=None):
        selected = set(source_ids) if source_ids is not None else None
        created = []
        with self.store._transaction() as c:
            user = self.base.admit(c, user)
            SupplierEligibilityService(self.store, self.base.materials).lock_new_business(c, user, [])
            sources = [
                r
                for r in self.base.rows(c, user, "enterprise_records")
                if r.get("object_key") in SOURCE_KEYS and (selected is None or r["id"] in selected)
            ]
            if selected is not None and selected - {r["id"] for r in sources}:
                raise NotFoundError("所选治理维护依据不可用。")
            for source in sorted(sources, key=lambda row: row["id"]):
                if source["owner_id"] != user.user_id:
                    if selected is not None:
                        raise AccessError("维护须由当前来源责任人本人接续，管理员不能代停用者或他人代跑。")
                    continue
                if not source.get("domain_locks", {}).get("supplier_governance"):
                    continue
                self.base.require_record_refs(c, user, source)
                self.base.record(c, user, source["id"], write=True)
                for kind in (QUALIFICATIONS, ADMISSIONS, CAPABILITIES, EXITS, RISKS):
                    for fact in self.base.rows(c, user, kind, "source_id", source["id"]):
                        self.base.context(c, user, fact_refs=[(kind, fact["id"])])
                        for condition, message in self.conditions(c, user, fact).items():
                            identifier = stable_id(
                                user.tenant_id, "supplier-governance-case", kind, fact["id"], condition
                            )
                            lock_key(self.store, c, identifier)
                            if self.base.rows(c, user, CASES, "case_key", identifier):
                                continue
                            material = self.base.verify_materials(c, user, source)
                            case = self.base.fact(
                                c,
                                user,
                                CASES,
                                identifier,
                                source,
                                {
                                    "case_key": identifier,
                                    "watched_kind": kind,
                                    "watched_id": fact["id"],
                                    "supplier_id": fact["supplier_id"],
                                    "condition": condition,
                                    "reason": message,
                                    "initial_responsible_user_id": source["owner_id"],
                                    "due_date": fact.get("review_due")
                                    or fact.get("valid_until")
                                    or fact.get("handling_due"),
                                    "automatic_business_change": False,
                                },
                                [fact["supplier_id"]],
                                [(kind, fact["id"])],
                                material,
                            )
                            created.append(self.base.view(case))
            return {"created": created, "new_case_count": len(created), "business_admissions_changed": False}

    def case_action(self, user, case_id, request):
        body = (
            request if isinstance(request, SupplierCaseAction) else SupplierCaseAction.model_validate(request)
        )
        action = "supplier_governance_case_action"
        fingerprint = stable_id(case_id, body.model_dump())
        with self.store._transaction() as c:
            user = self.base.admit(c, user)
            command_id, command = self.base.command(c, user, action, body.idempotency_key)
            replay = self.base.replay(c, user, command, fingerprint)
            if replay:
                return replay
            case = self.state.basis(c, user, CASES, case_id)
            SupplierEligibilityService(self.store, self.base.materials).lock_new_business(
                c, user, [case["supplier_id"]]
            )
            source = self.base.record(c, user, case["source_id"], write=True)
            lock_key(self.store, c, case_id)
            state = self.case_state(c, user, case)
            self.base.version(state, body.version)
            if not state["actions"][body.action]:
                raise AccessError("当前责任人或真实事项状态不允许此处理；备注不能消除实际条件。")
            material = self.base.verify_materials(c, user, source)
            result = self.base.fact(
                c,
                user,
                CASE_ACTIONS,
                stable_id(command_id, "action"),
                source,
                {
                    "case_id": case_id,
                    "action": body.action,
                    "reason": body.reason,
                    "supplier_id": case["supplier_id"],
                    "responsible_user_id": source["owner_id"],
                },
                [case["supplier_id"]],
                [(CASES, case_id)],
                material,
            )
            self.base.save_command(
                c,
                user,
                command_id,
                fingerprint,
                action,
                source,
                CASE_ACTIONS,
                result["id"],
                [case["supplier_id"]],
                [(CASE_ACTIONS, result["id"])],
                material=material,
            )
            return {
                "record": self.base.present(c, user, source),
                "result": self.base.view(result),
                "result_kind": CASE_ACTIONS,
                "replayed": False,
            }


class SupplierGovernanceWorker:
    """Discover source pages; each current owner acts only with fresh authority."""

    def __init__(self, store, materials=None):
        self.store = store
        self.service = SupplierGovernanceMaintenance(store, materials)
        self._cursor = None
        self._hints = OrderedDict()
        self._clock = time.monotonic
        self._next_scan_at = 0

    def _page(self, limit):
        watched = [
            OPERATION_SOURCE[operation]
            for operation in ("qualification", "admission", "capability", "exit", "risk")
        ]
        predicate = self.store._json_field("object_key")
        query = f"SELECT {COLUMNS} FROM documents WHERE kind=? AND {predicate} IN ({','.join('?' for _ in watched)})"
        arguments = ["enterprise_records", *[self.store._query_argument(key, True) for key in watched]]
        if self._cursor:
            query += " AND (created_at>? OR (created_at=? AND id>?))"
            arguments.extend((self._cursor[0], self._cursor[0], self._cursor[1]))
        arguments.append(limit)
        with self.store._read_snapshot() as connection:
            snapshots = list(connection.execute(query + " ORDER BY created_at,id LIMIT ?", arguments))
        if len(snapshots) == limit:
            self._cursor = (snapshots[-1]["created_at"], snapshots[-1]["id"])
        else:
            self._cursor = None
            self._next_scan_at = self._clock() + 30
        return snapshots

    def tick(self, limit=100, *, force=False):
        if type(limit) is not int or not 1 <= limit <= 5000:
            raise ValueError("供应商维护批量大小须为1至5000。")
        if type(force) is not bool:
            raise ValueError("强制巡检标识须为布尔值。")
        result = {
            "processed": 0,
            "sources_checked": 0,
            "new_case_count": 0,
            "errors": 0,
            "scanned": 0,
            "business_admissions_changed": False,
        }
        if not force and self._cursor is None and self._clock() < self._next_scan_at:
            return result
        snapshots = self._page(limit)
        result["scanned"] = len(snapshots)
        grouped = {}
        for row in snapshots:
            try:
                source = self.store._document(row)
                if not source.get("domain_locks", {}).get("supplier_governance"):
                    continue
                grouped.setdefault((source["tenant_id"], source["owner_id"]), []).append(
                    (source["id"], source["version"])
                )
            except Exception:
                result["errors"] += 1
                logging.getLogger(__name__).exception("Supplier maintenance discovery metadata is invalid")
        watermarks = {}
        with self.store._read_snapshot() as connection:
            for tenant_id, _ in grouped:
                if tenant_id not in watermarks:
                    mark = connection.execute(
                        "SELECT COUNT(*) AS event_count,MAX(id) AS event_id FROM events WHERE tenant_id=?",
                        (tenant_id,),
                    ).fetchone()
                    watermarks[tenant_id] = (mark["event_count"], mark["event_id"])
        for identity, selected in sorted(grouped.items()):
            key = (*identity, stable_id(sorted(selected)))
            signature = (watermarks[identity[0]], today())
            try:
                user = self.store.principal(identity[1])
                if user.tenant_id != identity[0]:
                    raise AccessError("供应商来源当前责任人不属于原团队。")
                with self.store._read_snapshot() as connection:
                    self.service.base.admit(connection, user)
                previous = self._hints.get(key)
                if (
                    not force
                    and previous
                    and previous[0] == signature
                    and 0 <= self._clock() - previous[1] < 30
                ):
                    self._hints.move_to_end(key)
                    continue
                maintained = self.service.maintain(user, [identifier for identifier, _ in sorted(selected)])
                result["processed"] += 1
                result["sources_checked"] += len(selected)
                result["new_case_count"] += maintained["new_case_count"]
                self._hints[key] = (signature, self._clock())
                self._hints.move_to_end(key)
                while len(self._hints) > 512:
                    self._hints.popitem(last=False)
            except (AccessError, NotFoundError, ConflictError, ValueError):
                self._hints.pop(key, None)
                result["errors"] += 1
            except Exception:
                self._hints.pop(key, None)
                result["errors"] += 1
                logging.getLogger(__name__).exception("Supplier maintenance failed for a current owner")
        return result
