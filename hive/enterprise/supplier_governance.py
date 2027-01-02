"""Public typed supplier lifecycle commands and standalone read workspace."""

from fastapi import Depends, Query

from hive.enterprise.organisation import UNITS
from hive.enterprise.records import RECORDS, current_user, lock_key, stable_id
from hive.enterprise.revenue_base import ReadProjection
from hive.enterprise.supplier_admission import SupplierAdmissionService
from hive.enterprise.supplier_capabilities import SupplierCapabilityService
from hive.enterprise.supplier_contacts import SupplierContactService
from hive.enterprise.supplier_eligibility import SupplierEligibilityService
from hive.enterprise.supplier_governance_contract import (
    ADMISSIONS,
    APPLY_ACTION,
    BOUNDARY,
    CAPABILITIES,
    CATEGORIES,
    CONTACTS,
    CREATE_ACTION,
    ENTITY_LINKS,
    EXIT_CLOSURES,
    EXITS,
    IDENTITY_CANDIDATES,
    IDENTITY_RESOLUTIONS,
    OPERATION_SOURCE,
    PERFORMANCE_REVIEWS,
    PERFORMANCES,
    POLICIES,
    PREFIX,
    QUALIFICATION_WITHDRAWALS,
    QUALIFICATIONS,
    REGISTRATIONS,
    RISKS,
    SOURCE_KEYS,
)
from hive.enterprise.supplier_governance_models import (
    SupplierCaseAction,
    SupplierSourceApply,
    SupplierSourceCreate,
)
from hive.enterprise.supplier_identity import SupplierIdentityService, audience
from hive.enterprise.supplier_performance import SupplierPerformanceService
from hive.enterprise.supplier_qualifications import SupplierQualificationService
from hive.enterprise.supplier_risk import SupplierRiskService
from hive.enterprise.supplier_state import SupplierState, current, effective_current, on_day, today
from hive.store import AccessError, ConflictError, NotFoundError


class SupplierGovernanceService:
    bridge_effects_protocol = "enterprise_tool_effects_v1"

    def __init__(self, store, materials=None):
        self.store = store
        self.state = SupplierState(store, materials)
        self.base = self.state.base
        self.eligibility_service = SupplierEligibilityService(store, self.base.materials)

    def handler(self, operation):
        if operation in {"registration", "identity_resolution"}:
            return SupplierIdentityService(self.state)
        if operation in {"category_define", "scope_policy", "origin_mapping", "admission"}:
            return SupplierAdmissionService(self.state)
        if operation in {"qualification", "qualification_withdrawal"}:
            return SupplierQualificationService(self.state)
        if operation == "capability":
            return SupplierCapabilityService(self.state)
        if operation == "contact_change":
            return SupplierContactService(self.state)
        if operation in {"performance", "performance_review"}:
            return SupplierPerformanceService(self.state)
        return SupplierRiskService(self.state)

    def _prepare(self, c, user, body):
        ready = self.handler(body.data.operation).prepare(c, user, body.data, body.scope)
        if body.anchor_id:
            anchor = self.base.record(c, user, body.anchor_id)
            self.base.records.policy.require(ReadProjection(c), user, anchor, "domain", full=True)
            self.base.version(anchor, body.version)
            ready["record_ids"].add(anchor["id"])
        self.base.context(c, user, ready["record_ids"], ready["fact_refs"])
        return ready

    def _locks(self, c, user, body, ready):
        self.eligibility_service.lock_new_business(c, user, ready["supplier_ids"])
        digest = ready["computed"].get("identity_digest")
        if digest:
            lock_key(self.store, c, stable_id(user.tenant_id, "supplier-identity-lock", digest))
        ids = self.base.context(c, user, ready["record_ids"], ready["fact_refs"])
        writable = {body.anchor_id} if body.anchor_id else set()
        if getattr(body.data, "supplier_id", None):
            writable.add(body.data.supplier_id)
        if body.data.operation == "origin_mapping":
            writable.add(body.data.purchase_id)
        if body.data.operation == "identity_resolution":
            writable.add(ready["computed"]["candidate"]["supplier_id"])
        return self.base.lock(c, user, ids, writable)

    def preview(self, user, request):
        body = (
            request
            if isinstance(request, SupplierSourceCreate)
            else SupplierSourceCreate.model_validate(request)
        )
        with self.store._read_snapshot() as c:
            user = self.base.admit(c, user)
            ready = self._prepare(c, user, body)
            return {
                "operation": body.data.operation,
                "source_key": OPERATION_SOURCE[body.data.operation],
                "request": body.model_dump(),
                "display": ready["display"],
                "boundary": BOUNDARY,
            }

    def create(self, user, request):
        from hive.enterprise.tool_intents import commit_tool_effect

        body = (
            request
            if isinstance(request, SupplierSourceCreate)
            else SupplierSourceCreate.model_validate(request)
        )
        fingerprint = stable_id(body.model_dump())
        with self.store._transaction() as c:
            user = self.base.admit(c, user)
            command_id, command = self.base.command(c, user, CREATE_ACTION, body.idempotency_key)
            replay = self.base.replay(c, user, command, fingerprint, body.anchor_id)
            if replay:
                commit_tool_effect(c, self.store, user, action="source.create",
                    source_id=replay["record"]["id"], result_kind=replay["result_kind"],
                    result_id=replay["result"]["id"], source_version=replay["record"]["version"])
                return replay
            ready = self._prepare(c, user, body)
            self._locks(c, user, body, ready)
            ready = self._prepare(c, user, body)
            source = self.base.make_source(
                c, user, body, ready["record_ids"], ready["fact_refs"], command_id, ready["display"]
            )
            closed_ids = self.base.require_record_refs(c, user, source)
            audience(body.scope, [self.base.record(c, user, i) for i in closed_ids], private_contact=True)
            self.base.save_command(
                c,
                user,
                command_id,
                fingerprint,
                CREATE_ACTION,
                source,
                RECORDS,
                source["id"],
                ready["record_ids"],
                ready["fact_refs"],
                generated=True,
            )
            shown = self.base.present(c, user, source)
            commit_tool_effect(c, self.store, user, action="source.create", source_id=source["id"],
                result_kind=RECORDS, result_id=source["id"], source_version=source["version"])
            return {"record": shown, "result": shown, "result_kind": RECORDS, "replayed": False}

    def _approved_request(self, c, user, source):
        self.base.require_record_refs(c, user, source)
        self.base.approved(c, user, source)
        payload = self.base.payload(source["object_key"], source["values"]["supplier_data"])
        return SupplierSourceCreate.model_validate(payload["data"]["request"]), payload["data"]["display"]

    def apply(self, user, source_id, request):
        from hive.enterprise.tool_intents import commit_tool_effect

        body = (
            request
            if isinstance(request, SupplierSourceApply)
            else SupplierSourceApply.model_validate(request)
        )
        fingerprint = stable_id(source_id, body.model_dump())
        with self.store._transaction() as c:
            user = self.base.admit(c, user)
            command_id, command = self.base.command(c, user, APPLY_ACTION, body.idempotency_key)
            replay = self.base.replay(c, user, command, fingerprint, source_id)
            if replay:
                commit_tool_effect(c, self.store, user, action="source.apply", source_id=source_id,
                    result_kind=replay["result_kind"], result_id=replay["result"]["id"],
                    source_version=replay["record"]["version"])
                return replay
            source = self.base.record(c, user, source_id)
            if source["object_key"] not in SOURCE_KEYS:
                raise ValueError("请选择供应商治理的独立来源。")
            original, display = self._approved_request(c, user, source)
            # The selected anchor version belongs to generation, not the later
            # source apply; its actual current references/ACL remain binding.
            apply_request = original.model_copy(update={"anchor_id": None, "version": None})
            ready = self._prepare(c, user, apply_request)
            ready["record_ids"].add(source_id)
            if original.anchor_id:
                ready["record_ids"].add(original.anchor_id)
            self._locks(c, user, apply_request, ready)
            source = self.base.record(c, user, source_id, write=True)
            self.base.version(source, body.version)
            original, display = self._approved_request(c, user, source)
            if source.get("domain_locks", {}).get("supplier_governance"):
                raise ConflictError("此来源已应用，请恢复原命令回执；不能用新传输键重复生效。")
            ready = self._prepare(c, user, apply_request)
            if original.anchor_id:
                ready["record_ids"].add(original.anchor_id)
            if original.data.operation in {"performance", "exit", "exit_close"} and stable_id(
                ready["display"]
            ) != stable_id(display):
                raise ConflictError("实际履约或未结事项已变化，须生成新依据并重新人工评审。")
            material = self.base.verify_materials(c, user, source, body.material_id)
            kind, result = self.handler(original.data.operation).apply(
                c, user, source, original.data, ready, material
            )
            self.base.save_command(
                c,
                user,
                command_id,
                fingerprint,
                APPLY_ACTION,
                source,
                kind,
                result["id"],
                ready["record_ids"],
                [(kind, result["id"])],
                material=material,
            )
            self.base.context(c, user, fact_refs=[(kind, result["id"])])
            current_source = self.base.record(c, user, source_id)
            commit_tool_effect(c, self.store, user, action="source.apply", source_id=source_id,
                result_kind=kind, result_id=result["id"], source_version=current_source["version"])
            return {
                "record": self.base.present(c, user, source),
                "result": self.base.view(result),
                "result_kind": kind,
                "replayed": False,
            }

    def validate_replay(self, c, user, command):
        return self.base.validate_replay(c, user, command)

    def command_status(self, user, anchor, action, idempotency_key):
        with self.store._transaction() as c:
            user = self.base.admit(c, user)
            _, command = self.base.command(c, user, action, idempotency_key)
            if command is None:
                if anchor:
                    self.base.context(c, user, record_ids=[anchor])
                return {"found": False}
            return self.base.replay(c, user, command, anchor=anchor)

    def source_actions(self, c, user, source):
        if source.get("object_key") not in SOURCE_KEYS:
            return {"actions": {}, "reasons": {}}
        if source.get("domain_locks", {}).get("supplier_governance"):
            self.base.require_record_refs(c, user, source)
            self.base.approved(c, user, source)
            self.base.verify_materials(c, user, source)
            return {
                "actions": {APPLY_ACTION: False},
                "reasons": {APPLY_ACTION: "此来源已生效，请查看原回执。"},
            }
        try:
            self.base.record(c, user, source["id"], write=False)
            self.base.records.policy.require(ReadProjection(c), user, source, "domain", full=True)
            original, _ = self._approved_request(c, user, source)
            ready = self._prepare(c, user, original.model_copy(update={"anchor_id": None, "version": None}))
            if original.data.operation == "origin_mapping":
                SupplierAdmissionService(self.state).check_approval(c, user, source, original.data)
            if ready["computed"].get("private_proposal"):
                raise ConflictError("私有风险提案不能直接生效为公共合作限制，请另建正式团队评审依据。")
            self.base.verify_materials(c, user, source)
            return {"actions": {APPLY_ACTION: True}, "reasons": {}}
        except ConflictError as error:
            return {"actions": {APPLY_ACTION: False}, "reasons": {APPLY_ACTION: str(error)}}

    def _visible_records(self, c, user, key):
        result = []
        for row in self.base.rows(c, user, RECORDS, "object_key", key):
            try:
                self.base.context(c, user, record_ids=[row["id"]])
            except (AccessError, NotFoundError):
                continue
            result.append(self.base.present(c, user, row))
        return result

    def options(self, user, supplier_id=None):
        with self.store._read_snapshot() as c:
            user = self.base.admit(c, user)
            result = {
                "suppliers": self._visible_records(c, user, "supplier"),
                "organizations": [r for r in self.base.rows(c, user, UNITS) if r.get("active", True)],
                "categories": [],
                "policies": [],
                "reviewers": [],
                "buyers": [],
                "orders": [],
                "origin_mappings": [],
                "cases": [],
                "selected_supplier": None,
                "boundary": BOUNDARY,
                "operations": list(OPERATION_SOURCE),
            }
            for name, kind in (("categories", CATEGORIES), ("policies", POLICIES)):
                for row in self.base.rows(c, user, kind):
                    try:
                        self.base.context(c, user, fact_refs=[(kind, row["id"])])
                    except (AccessError, NotFoundError):
                        continue
                    previous = "previous_category_id" if kind == CATEGORIES else "previous_policy_id"
                    group = "category_key" if kind == CATEGORIES else "scope_key"
                    head = current(self.state.events(c, user, kind, group, row[group]), previous)
                    result[name].append(
                        {**self.base.view(row), "current": bool(head and head["id"] == row["id"])}
                    )
            for row in c.execute("SELECT id FROM users WHERE tenant_id=? ORDER BY id", (user.tenant_id,)):
                try:
                    principal = current_user(self.store, ReadProjection(c), self.store.principal(row["id"]))
                except AccessError:
                    continue
                result["reviewers"].append({"id": principal.user_id, "name": principal.name})
            result["purchases"] = self._visible_records(c, user, "purchase_request")
            units = {row["values"].get("unit") for row in result["purchases"] if row["values"].get("unit")}
            for purchase in result["purchases"]:
                mapping = self.state.mapping(c, user, purchase["id"])
                if mapping:
                    result["origin_mappings"].append(
                        {**self.base.view(mapping), "current": True, "label": purchase["title"]}
                    )
            from hive.enterprise.procurement_finance_contract import BUYERS

            for buyer in self.base.rows(c, user, BUYERS):
                try:
                    self.base.context(c, user, fact_refs=[(BUYERS, buyer["id"])])
                except (AccessError, NotFoundError):
                    continue
                result["buyers"].append(
                    {"id": buyer["id"], "label": buyer["legal_name"], "source_id": buyer["source_id"]}
                )
            from hive.enterprise.procurement_allocation_effects import ORDER_ISSUES
            from hive.enterprise.procurement_sourcing import ISSUES

            for kind, label in ((ISSUES, "legacy"), (ORDER_ISSUES, "allocated")):
                for issue in self.base.rows(c, user, kind):
                    if supplier_id and issue["supplier_id"] != supplier_id:
                        continue
                    try:
                        self.base.context(c, user, fact_refs=[(kind, issue["id"])])
                    except (AccessError, NotFoundError):
                        continue
                    lines = issue["lines"] if kind == ORDER_ISSUES else [issue]
                    selected = []
                    for index, line in enumerate(lines):
                        purchase = self.base.record(c, user, line["purchase_id"])
                        units.add(line["unit"])
                        selected.append(
                            {
                                "id": line["id"],
                                "label": purchase["title"]
                                + " · "
                                + str(index + 1)
                                + " · "
                                + line["delivery_date"],
                                **{
                                    key: line[key]
                                    for key in (
                                        "purchase_id",
                                        "quantity",
                                        "unit",
                                        "delivery_date",
                                        "total_amount",
                                        "currency",
                                    )
                                },
                            }
                        )
                    result["orders"].append(
                        {
                            "order_kind": label,
                            "issue_id": issue["id"],
                            "order_id": issue["order_id"],
                            "supplier_id": issue["supplier_id"],
                            "label": issue["order_number"] + " · " + str(issue["revision"]),
                            "source_id": issue["source_id"],
                            "lines": selected,
                        }
                    )
            result["capacity_units"] = sorted(units)
            if supplier_id:
                result["selected_supplier"] = self._summary(c, user, supplier_id)
                result["cases"] = result["selected_supplier"]["cases"]
            return result

    def _summary(self, c, user, supplier_id):
        supplier = self.state.supplier(c, user, supplier_id)
        result = {
            "supplier": self.base.present(c, user, supplier),
            "boundary": BOUNDARY,
            "legacy_status": "legacy_unreviewed",
            "as_of": today(),
        }
        tables = {
            "registrations": REGISTRATIONS,
            "identity_candidates": IDENTITY_CANDIDATES,
            "identity_resolutions": IDENTITY_RESOLUTIONS,
            "entity_links": ENTITY_LINKS,
            "qualifications": QUALIFICATIONS,
            "qualification_withdrawals": QUALIFICATION_WITHDRAWALS,
            "admissions": ADMISSIONS,
            "capabilities": CAPABILITIES,
            "contacts": CONTACTS,
            "performances": PERFORMANCES,
            "performance_reviews": PERFORMANCE_REVIEWS,
            "risks": RISKS,
            "exits": EXITS,
            "exit_closures": EXIT_CLOSURES,
        }
        for name, kind in tables.items():
            rows = []
            for row in self.base.rows(c, user, kind, "supplier_id", supplier_id):
                try:
                    shown = self._summary_fact(c, user, kind, row, supplier_id)
                except AccessError:
                    continue
                rows.append(shown)
            result[name] = rows
        from hive.enterprise.supplier_governance_contract import CASES
        from hive.enterprise.supplier_governance_maintenance import SupplierGovernanceMaintenance

        maintenance = SupplierGovernanceMaintenance(self.store, self.base.materials)
        result["cases"] = []
        for row in self.base.rows(c, user, CASES, "supplier_id", supplier_id):
            try:
                result["cases"].append(maintenance.case_state(c, user, row))
            except AccessError:
                continue
        risk = SupplierRiskService(self.state)
        obligations = risk.obligations(c, user, supplier_id, allow_pending=True)
        obligations.pop("_record_ids")
        obligations.pop("_fact_refs")
        result["visibility_basis"] = "currently_authorized_sources"
        result["obligations"] = obligations
        for exit_row in result["exits"]:
            scoped = risk.obligations(c, user, supplier_id, exit_row["scope_keys"], allow_pending=True)
            scoped.pop("_record_ids")
            scoped.pop("_fact_refs")
            exit_row["current_obligations"] = scoped
            if not scoped["authority_complete"]:
                exit_row["status"] = "exit_authority_unavailable"
                exit_row["status_label"] = "当前不能完整核对本范围未结依据"
            elif not scoped["locally_closed"]:
                exit_row["status"] = "exited_pending_obligations"
                exit_row["prior_local_closure_has_new_obligations"] = bool(exit_row["closures"])
        result["finance_profiles"] = self._finance_profiles(c, user, supplier_id)
        if result["entity_links"]:
            result["legacy_status"] = "identity_linked_not_automatically_admitted"
        return result

    def _summary_fact(self, c, user, kind, row, supplier_id):
        self.base.context(c, user, fact_refs=[(kind, row["id"])])
        shown = self.base.view(row)
        if kind == QUALIFICATIONS:
            shown.update(
                {
                    k: v
                    for k, v in self.state.qualification(c, user, row["id"]).items()
                    if k in {"current", "effective", "withdrawn", "expired", "not_yet_valid"}
                }
            )
        groups = {
            ADMISSIONS: ("scope_key", "previous_admission_id"),
            CAPABILITIES: ("profile_key", "previous_capability_id"),
            CONTACTS: ("contact_key", "previous_contact_id"),
            RISKS: ("scope_key", "previous_risk_id"),
            PERFORMANCE_REVIEWS: ("performance_id", "previous_review_id"),
        }
        if kind in groups:
            group, previous = groups[kind]
            lineage = [
                r for r in self.base.rows(c, user, kind, "supplier_id", supplier_id) if r[group] == row[group]
            ]
            head = current(lineage, previous)
            shown["current"] = bool(head and head["id"] == row["id"])
        if kind in {CAPABILITIES, CONTACTS}:
            period_active = kind != CAPABILITIES or row["period_start"] <= today() <= row["period_end"]
            effective = effective_current(lineage, previous, today())
            shown["effective"] = bool(
                effective and effective["id"] == row["id"] and on_day(row, today()) and period_active
            )
            shown["expired"] = (
                row["valid_until"] < today() or kind == CAPABILITIES and row["period_end"] < today()
            )
            shown["information_period_expired"] = kind == CAPABILITIES and row["period_end"] < today()
        if kind == IDENTITY_CANDIDATES:
            resolutions = self.state.events(c, user, IDENTITY_RESOLUTIONS, "candidate_id", row["id"])
            if resolutions:
                shown["status"] = (
                    "resolved_linked"
                    if resolutions[0]["decision"] == "link_existing"
                    else "resolved_rejected"
                )
                shown["resolution_id"] = resolutions[0]["id"]
        if kind == EXITS:
            closed = self.state.events(c, user, EXIT_CLOSURES, "exit_id", row["id"])
            shown["status"] = "exited_closed_local" if closed else "exited_pending_obligations"
            shown["closures"] = [self.base.view(r) for r in closed]
        return shown

    def _finance_profiles(self, c, user, supplier_id):
        from hive.enterprise.procurement_finance_contract import SUPPLIER_PROFILES

        profiles = []
        for row in self.base.rows(c, user, SUPPLIER_PROFILES, "supplier_id", supplier_id):
            try:
                profiles.append(self._finance_profile(c, user, row, supplier_id))
            except AccessError:
                continue
        return profiles

    def _finance_profile(self, c, user, row, supplier_id):
        from hive.enterprise.procurement_finance_contract import ACCOUNT_HEADS, ACCOUNTS, SUPPLIER_PROFILES
        from hive.enterprise.procurement_finance_profiles import ProcurementFinanceProfiles

        finance = ProcurementFinanceProfiles(self.store, self.base.materials)
        profile = finance.basis(c, user, SUPPLIER_PROFILES, row["id"])
        heads = finance.base.rows(c, user, ACCOUNT_HEADS, "supplier_profile_id", profile["id"])
        finance.base.context(c, user, fact_refs=[(ACCOUNT_HEADS, h["id"]) for h in heads])
        replaced = {h["previous_account_id"] for h in heads if h.get("previous_account_id")}
        current_heads = [h for h in heads if h["account_id"] not in replaced]
        if len(current_heads) > 1:
            raise ConflictError("财务账户当前版本不唯一，须沿N独立账户流程核对。")
        accounts = []
        for account in finance.base.rows(c, user, ACCOUNTS, "supplier_profile_id", profile["id"]):
            actual = finance.account_basis(c, user, account["id"], current=False)
            accounts.append(
                {
                    "id": actual["id"],
                    "source_id": actual["source_id"],
                    "mask": actual["mask"],
                    "currency": actual["currency"],
                    "current": bool(current_heads and current_heads[0]["account_id"] == actual["id"]),
                    "external_verified": False,
                }
            )
        return {
            "id": profile["id"],
            "supplier_id": supplier_id,
            "buyer_id": profile["buyer_id"],
            "source_id": profile["source_id"],
            "label": profile["legal_name"],
            "accounts": accounts,
            "account_authority": "procurement_finance_profiles",
            "bank_verification": "not_connected",
        }

    def source(self, user, source_id):
        with self.store._read_snapshot() as c:
            user = self.base.admit(c, user)
            source = self.base.record(c, user, source_id)
            if source["object_key"] not in SOURCE_KEYS:
                raise ValueError("请选择治理来源。")
            self.base.require_record_refs(c, user, source)
            actions = self.source_actions(c, user, source)
            results = []
            from hive.enterprise.supplier_governance_contract import COMMANDS

            for command in self.base.rows(c, user, COMMANDS, "source_id", source_id):
                if command["action"] == APPLY_ACTION:
                    self.base.validate_replay(c, user, command)
                    results.append(
                        {
                            "result_kind": command["result_kind"],
                            "result": self.base.view(
                                self.base.raw(c, user, command["result_kind"], command["result_id"])
                            ),
                        }
                    )
            return {
                "record": self.base.present(c, user, source),
                **actions,
                "boundary": BOUNDARY,
                "applied_results": results,
            }

    def summary(self, user, supplier_id):
        with self.store._read_snapshot() as c:
            user = self.base.admit(c, user)
            return self._summary(c, user, supplier_id)


def install_supplier_governance_routes(app, store, principal, materials=None):
    service = SupplierGovernanceService(store, materials)

    @app.get(PREFIX + "/options")
    def options(supplier_id: str | None = None, user=Depends(principal)):
        return service.options(user, supplier_id)

    @app.get(PREFIX + "/summary")
    def summary(supplier_id: str, user=Depends(principal)):
        return service.summary(user, supplier_id)

    @app.get(PREFIX + "/eligibility")
    def eligibility(supplier_id: str, purchase_id: str, operation: str, user=Depends(principal)):
        return service.eligibility_service.eligibility(user, supplier_id, [purchase_id], operation)

    @app.post(PREFIX + "/preview")
    def preview(body: SupplierSourceCreate, user=Depends(principal)):
        return service.preview(user, body)

    @app.post(PREFIX + "/sources")
    def create(body: SupplierSourceCreate, user=Depends(principal)):
        return service.create(user, body)

    @app.post(PREFIX + "/sources/{source_id}/apply")
    def apply(source_id: str, body: SupplierSourceApply, user=Depends(principal)):
        return service.apply(user, source_id, body)

    @app.get(PREFIX + "/sources/{source_id}")
    def source(source_id: str, user=Depends(principal)):
        return service.source(user, source_id)

    @app.post(PREFIX + "/cases/{case_id}/actions")
    def case_action(case_id: str, body: SupplierCaseAction, user=Depends(principal)):
        from hive.enterprise.supplier_governance_maintenance import SupplierGovernanceMaintenance

        return SupplierGovernanceMaintenance(store, service.base.materials).case_action(user, case_id, body)

    @app.get(PREFIX + "/command-status")
    def status(
        action: str,
        idempotency_key: str = Query(min_length=1, max_length=160),
        anchor: str | None = None,
        user=Depends(principal),
    ):
        return service.command_status(user, anchor, action, idempotency_key)

    return service
