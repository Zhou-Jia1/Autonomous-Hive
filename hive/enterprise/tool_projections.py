"""Bound, typed current business views; no raw envelopes or guessed lineage."""

from hive.enterprise.procurement_allocation_effects import ORDER_ISSUES
from hive.enterprise.procurement_sourcing import ISSUES
from hive.enterprise.supplier_governance import SupplierGovernanceService
from hive.enterprise.supplier_governance_contract import (
    ADMISSIONS,
    APPLY_ACTION,
    CAPABILITIES,
    CASES,
    CATEGORIES,
    COMMANDS,
    CONTACTS,
    ENTITIES,
    ENTITY_LINKS,
    EXIT_CLOSURES,
    EXITS,
    IDENTITY_CANDIDATES,
    IDENTITY_HEADS,
    IDENTITY_RESOLUTIONS,
    NEW_OPERATIONS,
    ORIGIN_SCOPES,
    PERFORMANCE_REVIEWS,
    PERFORMANCES,
    POLICIES,
    QUALIFICATION_WITHDRAWALS,
    QUALIFICATIONS,
    REGISTRATIONS,
    RISKS,
    SOURCE_KEYS,
)
from hive.enterprise.supplier_risk import SupplierRiskService
from hive.enterprise.supplier_state import current
from hive.enterprise.tool_delegations import EnterpriseDelegationService
from hive.enterprise.tool_intents import EnterpriseToolIntents, resources_from_refs, source_resources
from hive.enterprise.tool_read_access import require_task_read
from hive.identity import active_principal
from hive.store import AccessError, ConflictError, NotFoundError

COMMON = (
    "id",
    "source_id",
    "version",
    "operation",
    "recorded_at",
    "status",
    "status_label",
    "current",
    "effective",
    "expired",
    "not_yet_valid",
    "withdrawn",
    "information_period_expired",
)
FIELDS = {
    "category_define": ("organization_unit_id", "code", "label", "rule_version", "previous_category_id"),
    "scope_policy": (
        "organization_unit_id",
        "category_id",
        "region",
        "buyer_id",
        "policy_version",
        "enabled",
        "enforcement",
        "legacy_strategy",
        "required_qualification_types",
        "allowed_grades",
        "valid_from",
        "valid_until",
        "previous_policy_id",
        "scope_key",
    ),
    "origin_mapping": ("purchase_id", "policy_id", "previous_mapping_id", "scope_key"),
    "registration": (
        "supplier_id",
        "jurisdiction",
        "identity_scheme",
        "legal_name",
        "aliases",
        "submitted_date",
        "submitter_kind",
        "responsible_user_id",
        "identity_verification",
        "official_verification",
    ),
    "identity_resolution": ("supplier_id", "candidate_id", "decision", "review_basis", "entity_id"),
    "qualification": (
        "supplier_id",
        "policy_ids",
        "qualification_type",
        "rule_version",
        "certificate_reference",
        "declared_issuer",
        "information_date",
        "previous_qualification_id",
        "valid_from",
        "valid_until",
    ),
    "qualification_withdrawal": ("supplier_id", "qualification_id", "withdrawal_date", "policy_ids"),
    "admission": (
        "supplier_id",
        "policy_id",
        "decision",
        "grade",
        "rule_version",
        "qualification_ids",
        "review_basis",
        "review_due",
        "previous_admission_id",
        "limits",
        "valid_from",
        "valid_until",
        "scope_key",
    ),
    "capability": (
        "supplier_id",
        "policy_ids",
        "capacity",
        "capacity_unit",
        "period_start",
        "period_end",
        "delivery_regions",
        "information_date",
        "declared_by",
        "previous_capability_id",
        "valid_from",
        "valid_until",
    ),
    "contact_change": (
        "supplier_id",
        "purpose",
        "name",
        "channel_type",
        "channel",
        "visibility",
        "previous_contact_id",
        "valid_from",
        "valid_until",
    ),
    "performance": (
        "supplier_id",
        "order_kind",
        "issue_id",
        "order_line_id",
        "evaluation_date",
        "rule_version",
        "dimension",
        "score",
        "opinion",
    ),
    "performance_review": (
        "supplier_id",
        "performance_id",
        "review_type",
        "opinion",
        "dimension",
        "score",
        "previous_review_id",
    ),
    "risk": (
        "supplier_id",
        "policy_id",
        "decision",
        "category",
        "evidence_date",
        "description",
        "previous_risk_id",
        "restoration_basis",
        "valid_from",
        "valid_until",
        "scope_key",
    ),
    "exit": (
        "supplier_id",
        "policy_ids",
        "exit_date",
        "handling_owner_id",
        "handling_due",
        "obligations_strategy",
        "scope_keys",
    ),
    "exit_close": ("supplier_id", "exit_id", "closure_basis", "scope_keys"),
}
TABLES = {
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


def selected(row, names):
    return {name: row[name] for name in names if name in row}


def unavailable(scopes=(), statement="当前不能完整核对所选治理范围的实际未结依据。"):
    return {
        "authority_complete": False,
        "locally_closed": False,
        "scope_keys": sorted(scopes),
        "items": [],
        "local_financial_balances": [],
        "statement": statement,
        "bank_status": "not_connected",
        "external_accounting_status": "not_connected",
    }


class EnterpriseToolProjection:
    def __init__(self, store, supplier=None):
        self.store = store
        self.supplier = supplier or SupplierGovernanceService(store)
        self.base = self.supplier.base
        self.state = self.supplier.state
        self.intents = EnterpriseToolIntents(store)

    def _current(self, c, user, snapshot):
        if not isinstance(snapshot, dict) or not snapshot.get("root_task_id"):
            raise AccessError("此投影没有实际受保护任务。")
        user = active_principal(self.store, c, user)
        actual = require_task_read(self.store, c, user, snapshot["root_task_id"])
        if (
            actual is None
            or actual["delegation_id"] != snapshot.get("delegation_id")
            or actual["delegation"]["authority_epoch"] != snapshot["delegation"]["authority_epoch"]
        ):
            raise AccessError("当前委托已经变化，请重新核验。")
        return user, actual

    @staticmethod
    def _bindings(snapshot):
        return snapshot["delegation"]["resource_bindings"]

    def _within(self, resources, snapshot, extra_scopes=()):
        bindings = self._bindings(snapshot)
        return all(
            not set(resources[key]) - set(bindings[key]) for key in ("supplier_ids", "purchase_ids")
        ) and not (set(resources["scope_keys"]) - set(bindings["scope_keys"]) - set(extra_scopes))

    def _allowed(self, c, user, snapshot, *, records=(), facts=(), extra_scopes=()):
        resources = resources_from_refs(self.base, c, user, records, facts)
        if not self._within(resources, snapshot, extra_scopes):
            raise AccessError("实际业务完整闭包不在所选供应商、原需求或治理范围内。")
        return resources

    def _fact_allowed(self, c, user, snapshot, kind, row, extra_scopes=()):
        try:
            self._allowed(c, user, snapshot, facts=[(kind, row["id"])], extra_scopes=extra_scopes)
            return True
        except (AccessError, NotFoundError, ConflictError, ValueError):
            return False

    def _bound_source(self, c, user, snapshot, source_id):
        delegation = snapshot["delegation"]
        if source_id not in delegation["resource_bindings"]["source_ids"]:
            service = EnterpriseDelegationService(
                self.store, derived_source_validator=self.intents.validate_derived_source
            )
            service._derived_source(c, user, delegation, source_id)
        source = self.base.record(c, user, source_id)
        resources = source_resources(self.base, c, user, source)
        if not self._within(resources, snapshot):
            raise AccessError("来源完整闭包已超出委托范围。")
        return source

    def _private_contact(self, c, user, snapshot, row):
        if row.get("scope") != "private" and row.get("visibility") != "private":
            return True
        try:
            self._bound_source(c, user, snapshot, row["source_id"])
            return True
        except (AccessError, NotFoundError, ConflictError):
            return False

    def _policy_candidate(self, c, user, snapshot, row):
        bindings = self._bindings(snapshot)
        if row.get("scope_key") in bindings["scope_keys"]:
            return self._fact_allowed(c, user, snapshot, POLICIES, row)
        delegation = snapshot["delegation"]
        if (
            "scope_policy" not in bindings["unit_root_operations"]
            or "scope_policy" not in delegation["supplier_operations"]
            or row.get("organization_unit_id") not in bindings["unit_ids"]
        ):
            return False
        return self._fact_allowed(c, user, snapshot, POLICIES, row, [row["scope_key"]])

    def _policy(self, c, user, row, snapshot):
        actual = self.state.policy(c, user, row["id"])
        head = self.state.current_policy(c, user, actual)
        binding = self._bindings(snapshot)
        can_revise = bool(
            head
            and head["id"] == row["id"]
            and row["scope_key"] in binding["scope_keys"]
            and row["organization_unit_id"] in binding["unit_ids"]
            and "scope_policy" in binding["unit_root_operations"]
            and "scope_policy" in snapshot["delegation"]["supplier_operations"]
            and "enterprise.supplier.source.create" in snapshot["delegation"]["tool_names"]
        )
        return {
            **self._fact(c, user, None, POLICIES, actual),
            "current": bool(head and head["id"] == row["id"]),
            "label": " · ".join(
                str(actual.get("display", {}).get(key, "")) for key in ("organization", "category", "region")
            ),
            "actions": {"create_revision_proposal": can_revise},
            "reasons": {}
            if can_revise
            else {
                "create_revision_proposal": "可读配置不等于可修改；修改当前规则须同时明确绑定该范围、单位及scope_policy操作，仍须新来源与人工审批。"
            },
        }

    def _candidate(self, c, user, snapshot, row):
        if not self._fact_allowed(c, user, snapshot, IDENTITY_CANDIDATES, row):
            return None
        heads = self.base.rows(c, user, IDENTITY_HEADS, "identity_digest", row["identity_digest"])
        if len(heads) != 1:
            return None
        try:
            entity = self.state.basis(c, user, ENTITIES, heads[0]["entity_id"])
            self._allowed(
                c,
                user,
                snapshot,
                records=[row["supplier_id"], entity["primary_supplier_id"]],
                facts=[(ENTITIES, entity["id"])],
            )
            existing = self.state.supplier(c, user, entity["primary_supplier_id"])
        except (AccessError, NotFoundError, ConflictError):
            return None
        return {
            **selected(row, COMMON + ("supplier_id", "registration_id", "message")),
            "existing_supplier_id": existing["id"],
            "existing_supplier_name": existing["title"],
            "external_verified": False,
        }

    def _fact(self, c, user, snapshot, kind, row):
        if kind == IDENTITY_CANDIDATES:
            return self._candidate(c, user, snapshot, row)
        operation = row.get("operation")
        if kind == ENTITY_LINKS:
            entity = self.state.basis(c, user, ENTITIES, row["entity_id"])
            return {
                **selected(row, COMMON + ("supplier_id", "entity_id", "registration_id", "decision")),
                "legal_name": entity["legal_name"],
                "external_verified": False,
            }
        if kind == CASES:
            from hive.enterprise.supplier_governance_maintenance import SupplierGovernanceMaintenance

            actual = SupplierGovernanceMaintenance(self.store, self.base.materials).case_state(c, user, row)
            return selected(
                actual,
                COMMON + ("condition", "reason", "current_reason", "active_condition", "responsible_user_id"),
            )
        result = selected(row, COMMON + FIELDS.get(operation, ()))
        if operation == "registration" and row.get("candidate_id") and snapshot:
            candidate = self.base.raw(c, user, IDENTITY_CANDIDATES, row["candidate_id"])
            if self._candidate(c, user, snapshot, candidate):
                result["candidate_id"] = candidate["id"]
        if operation == "admission" and isinstance(row.get("limits"), list):
            result["limits"] = [
                selected(item, ("operation", "currency", "maximum_amount")) for item in row["limits"]
            ]
        if operation == "performance":
            result["metrics"] = self._metrics(row.get("metrics", {}))
        if operation in {"performance", "performance_review"} and isinstance(
            row.get("subjective_assessment"), dict
        ):
            result["subjective_assessment"] = selected(
                row["subjective_assessment"], ("dimension", "score", "opinion")
            )
        return result

    @staticmethod
    def _metrics(metrics):
        scalar = (
            "supplier_id",
            "order_id",
            "issue_id",
            "order_kind",
            "order_line_id",
            "purchase_id",
            "ordered_quantity",
            "unit",
            "currency",
            "original_delivery_date",
            "evaluated_delivery_date",
            "gross_accepted_quantity",
            "rejected_quantity",
            "confirmed_return_quantity",
            "net_accepted_quantity",
            "on_time_accepted_quantity",
            "gross_on_time_accepted_quantity",
            "formally_revised_on_time_quantity",
            "remaining_quantity",
            "remaining_quantity_is_upper_bound",
            "net_accepted_quantity_is_lower_bound",
            "on_time_order_ratio",
            "rejection_inspection_ratio",
            "return_accepted_ratio",
            "as_of",
            "rule_version",
            "business_timezone",
        )
        result = selected(metrics, scalar)
        result["coverage"] = selected(metrics.get("coverage", {}), ("status", "basis", "meaning"))
        result["denominators"] = selected(
            metrics.get("denominators", {}),
            ("on_time_order_ratio", "rejection_inspection_ratio", "return_accepted_ratio"),
        )
        result["events"] = [
            selected(row, ("receipt_id", "received_date", "accepted_quantity", "rejected_quantity"))
            for row in metrics.get("events", [])
        ]
        result["delivery_requirements"] = [
            selected(row, ("issue_id", "delivery_date", "ordered_quantity", "recorded_at"))
            for row in metrics.get("delivery_requirements", [])
        ]
        return result

    def _obligations(self, c, user, snapshot, supplier_id, scopes):
        scopes = set(scopes)
        if not scopes:
            return unavailable(statement="未选择明确治理范围，未将空范围解释为整个供应商或零未结。")
        if scopes - set(self._bindings(snapshot)["scope_keys"]):
            raise AccessError("退出范围未被完整绑定。")
        value = SupplierRiskService(self.state).obligations(
            c, user, supplier_id, sorted(scopes), allow_pending=True
        )
        if not value["authority_complete"]:
            return unavailable(scopes)
        try:
            self._allowed(c, user, snapshot, records=value["_record_ids"], facts=value["_fact_refs"])
        except (AccessError, NotFoundError, ConflictError):
            return unavailable(scopes)
        return {
            "authority_complete": True,
            "locally_closed": value["locally_closed"],
            "scope_keys": sorted(scopes),
            "items": [
                selected(
                    row,
                    (
                        "type",
                        "source_id",
                        "label",
                        "amount",
                        "quantity",
                        "unit",
                        "currency",
                        "status",
                        "issue_id",
                        "order_line_id",
                        "purchase_id",
                        "payable_id",
                        "advance_id",
                        "request_id",
                        "payment_event_id",
                        "performance_id",
                        "basis",
                        "scope_status",
                    ),
                )
                for row in value["items"]
            ],
            "local_financial_balances": [
                selected(
                    row,
                    (
                        "payable_id",
                        "debt_amount",
                        "credit_amount",
                        "currency",
                        "open_amount",
                        "settled_amount",
                        "reserved_amount",
                    ),
                )
                for row in value["local_financial_balances"]
            ],
            "bank_status": "not_connected",
            "external_accounting_status": "not_connected",
        }

    def _summary(self, c, user, supplier_id, snapshot):
        if supplier_id not in self._bindings(snapshot)["supplier_ids"]:
            raise AccessError("未选择此供应商。")
        supplier = self.state.supplier(c, user, supplier_id)
        self._allowed(c, user, snapshot, records=[supplier_id])
        result = {
            "supplier": selected(supplier, ("id", "title", "version", "status")),
            "visibility_basis": "currently_authorized_complete_bound_closures",
        }
        for name, kind in {**TABLES, "cases": CASES}.items():
            result[name] = []
            for row in self.base.rows(c, user, kind, "supplier_id", supplier_id):
                if not self._fact_allowed(c, user, snapshot, kind, row):
                    continue
                if kind == CONTACTS and not self._private_contact(c, user, snapshot, row):
                    continue
                try:
                    actual = (
                        {**row, **self.supplier._summary_fact(c, user, kind, row, supplier_id)}
                        if kind not in {CASES, EXITS}
                        else row
                    )
                    shown = self._fact(c, user, snapshot, kind, actual)
                    if shown is None:
                        continue
                    if kind == EXITS:
                        shown["current_obligations"] = self._obligations(
                            c, user, snapshot, supplier_id, row["scope_keys"]
                        )
                        closures = self.base.rows(c, user, EXIT_CLOSURES, "exit_id", row["id"])
                        allowed = [
                            value
                            for value in closures
                            if self._fact_allowed(c, user, snapshot, EXIT_CLOSURES, value)
                        ]
                        shown["closures"] = [
                            self._fact(c, user, snapshot, EXIT_CLOSURES, value) for value in allowed
                        ]
                        if not shown["current_obligations"]["authority_complete"] or len(allowed) != len(
                            closures
                        ):
                            shown["status"] = "exit_authority_unavailable"
                            shown["status_label"] = "当前不能完整核对本范围未结或正式退出闭合依据。"
                        else:
                            shown["status"] = (
                                "exited_closed_local" if allowed else "exited_pending_obligations"
                            )
                    result[name].append(shown)
                except (AccessError, NotFoundError, ConflictError):
                    continue
        result["obligations"] = self._obligations(
            c, user, snapshot, supplier_id, self._bindings(snapshot)["scope_keys"]
        )
        return result

    def summary(self, user, supplier_id, snapshot):
        with self.store._read_snapshot() as c:
            user, snapshot = self._current(c, user, snapshot)
            return self._summary(c, user, supplier_id, snapshot)

    def options(self, user, selector, snapshot):
        from hive.enterprise.organisation import UNITS
        from hive.enterprise.procurement_finance_contract import BUYERS

        with self.store._read_snapshot() as c:
            user, snapshot = self._current(c, user, snapshot)
            binding = self._bindings(snapshot)
            delegation = snapshot["delegation"]
            supplier_ids = set(binding["supplier_ids"])
            if selector.get("supplier_id"):
                if selector["supplier_id"] not in supplier_ids:
                    raise AccessError("未选择此供应商。")
                supplier_ids = {selector["supplier_id"]}
            result = {
                "suppliers": [],
                "organizations": [],
                "categories": [],
                "policies": [],
                "reviewers": [],
                "purchases": [],
                "buyers": [],
                "orders": [],
                "origin_mappings": [],
                "cases": [],
                "operations": list(delegation["supplier_operations"]),
                "capacity_units": [],
                "selected_supplier": None,
            }
            for supplier_id in sorted(supplier_ids):
                row = self.state.supplier(c, user, supplier_id)
                self._allowed(c, user, snapshot, records=[supplier_id])
                result["suppliers"].append(selected(row, ("id", "title", "version", "status")))
            for identifier in binding["purchase_ids"]:
                row = self.base.record(c, user, identifier)
                self._allowed(c, user, snapshot, records=[identifier])
                result["purchases"].append(
                    {
                        **selected(row, ("id", "title", "version", "status")),
                        **selected(row["values"], ("unit", "delivery_date")),
                    }
                )
            for identifier in binding["unit_ids"]:
                row = self.base.raw(c, user, UNITS, identifier)
                result["organizations"].append(selected(row, ("id", "name", "code", "type")))
            for row in self.base.rows(c, user, POLICIES):
                if self._policy_candidate(c, user, snapshot, row):
                    result["policies"].append(self._policy(c, user, row, snapshot))
            category_ids = {row["category_id"] for row in result["policies"]}
            category_root = bool(
                set(binding["unit_root_operations"])
                & set(delegation["supplier_operations"])
                & {"category_define", "scope_policy"}
            )
            for row in self.base.rows(c, user, CATEGORIES):
                if row["id"] not in category_ids and not (
                    category_root and row["organization_unit_id"] in binding["unit_ids"]
                ):
                    continue
                if self._fact_allowed(c, user, snapshot, CATEGORIES, row):
                    actual = self.state.category(c, user, row["id"])
                    head = current(
                        self.state.events(c, user, CATEGORIES, "category_key", row["category_key"]),
                        "previous_category_id",
                    )
                    result["categories"].append(
                        {
                            **self._fact(c, user, snapshot, CATEGORIES, actual),
                            "current": head["id"] == row["id"],
                        }
                    )
            for identifier in (delegation.get("review_binding") or {}).get("reviewer_user_ids", []):
                principal = self.store.principal(identifier)
                principal = active_principal(self.store, c, principal)
                result["reviewers"].append({"id": principal.user_id, "name": principal.name})
            if "scope_policy" in set(binding["unit_root_operations"]) & set(
                delegation["supplier_operations"]
            ):
                for row in self.base.rows(c, user, BUYERS):
                    if self._fact_allowed(c, user, snapshot, BUYERS, row):
                        result["buyers"].append(
                            {"id": row["id"], "source_id": row["source_id"], "label": row["legal_name"]}
                        )
            for purchase_id in binding["purchase_ids"]:
                rows = self.base.rows(c, user, ORIGIN_SCOPES, "purchase_id", purchase_id)
                head = current(rows, "previous_mapping_id")
                if head and self._fact_allowed(c, user, snapshot, ORIGIN_SCOPES, head):
                    result["origin_mappings"].append(
                        {**self._fact(c, user, snapshot, ORIGIN_SCOPES, head), "current": True}
                    )
            for kind, order_kind in [(ISSUES, "legacy"), (ORDER_ISSUES, "allocated")]:
                for row in self.base.rows(c, user, kind):
                    if row["supplier_id"] not in supplier_ids:
                        continue
                    if not self._fact_allowed(c, user, snapshot, kind, row):
                        continue
                    resources = self._allowed(c, user, snapshot, facts=[(kind, row["id"])])
                    basis = self.state.authorize_issue_basis(c, user, row)
                    attribution = (
                        "first_formal_legacy"
                        if basis is None
                        else ("frozen_named" if basis["scopes"] else "frozen_ungoverned")
                    )
                    lines = row.get("lines") or [row]
                    result["orders"].append(
                        {
                            "order_kind": order_kind,
                            "issue_id": row["id"],
                            "order_id": row["order_id"],
                            "source_id": row["source_id"],
                            "supplier_id": row["supplier_id"],
                            "label": row["order_number"],
                            "revision": row["revision"],
                            "scope_keys": resources["scope_keys"],
                            "scope_attribution": attribution,
                            "lines": [
                                {
                                    **selected(
                                        line,
                                        (
                                            "purchase_id",
                                            "quantity",
                                            "unit",
                                            "delivery_date",
                                            "total_amount",
                                            "currency",
                                        ),
                                    ),
                                    "id": line["id"] if order_kind == "allocated" else None,
                                    "label": self.base.record(c, user, line["purchase_id"])["title"],
                                }
                                for line in lines
                            ],
                        }
                    )
            result["capacity_units"] = sorted(
                {line["unit"] for row in result["orders"] for line in row["lines"]}
            )
            for supplier_id in sorted(supplier_ids):
                value = self._summary(c, user, supplier_id, snapshot)
                result["cases"].extend(value["cases"])
                if selector.get("supplier_id") == supplier_id:
                    result["selected_supplier"] = value
            return result

    def source(self, user, source_id, snapshot):
        with self.store._read_snapshot() as c:
            user, snapshot = self._current(c, user, snapshot)
            source = self._bound_source(c, user, snapshot, source_id)
            if source["object_key"] not in SOURCE_KEYS:
                raise AccessError("不是受支持的治理来源。")
            payload = self.base.payload(source["object_key"], source["values"]["supplier_data"])
            data = payload["data"]["request"]["data"]
            operation = data["operation"]
            if operation not in snapshot["delegation"]["supplier_operations"]:
                raise AccessError("未选择此治理操作。")
            resources = source_resources(self.base, c, user, source)
            if resources["unit_ids"] and (
                set(resources["unit_ids"]) - set(self._bindings(snapshot)["unit_ids"])
                or operation not in self._bindings(snapshot)["unit_root_operations"]
            ):
                raise AccessError("单位根来源未取得对应具体操作授权。")
            actions = self.supplier.source_actions(c, user, source)
            if "enterprise.supplier.source.apply" not in snapshot["delegation"]["tool_names"]:
                actions = {
                    "actions": {APPLY_ACTION: False},
                    "reasons": {APPLY_ACTION: "当前工具委托未包含独立应用操作。"},
                }
            applied = []
            for command in self.base.rows(c, user, COMMANDS, "source_id", source_id):
                if command["action"] != APPLY_ACTION:
                    continue
                self.base.validate_replay(c, user, command)
                row = self.base.raw(c, user, command["result_kind"], command["result_id"])
                self._allowed(c, user, snapshot, facts=[(command["result_kind"], row["id"])])
                value = self._fact(c, user, snapshot, command["result_kind"], row)
                if value is not None:
                    applied.append({"result_kind": command["result_kind"], "result": value})
            public_data = selected(data, FIELDS[operation] + ("identity_value", "reviewer_user_ids"))
            if operation == "admission":
                public_data["limits"] = [
                    selected(value, ("operation", "currency", "maximum_amount"))
                    for value in data.get("limits", [])
                ]
            return {
                **selected(
                    source,
                    (
                        "id",
                        "version",
                        "title",
                        "status",
                        "material_ids",
                        "active_process_id",
                        "last_process_id",
                    ),
                ),
                "operation": operation,
                "data": public_data,
                "reason": source["values"].get("reason"),
                **actions,
                "applied_results": applied,
                "external_verification": "not_connected",
            }

    def eligibility(self, user, selector, snapshot):
        if selector.get("operation") not in NEW_OPERATIONS:
            raise ValueError("须选择实际支持的新增业务操作。")
        denied = {
            "eligible": False,
            "status": "authority_unavailable",
            "scopes": [],
            "origin_mappings": [],
            "issue_basis": None,
            "reasons": [
                {"code": "authority_unavailable", "message": "当前不能完整核对所选新增业务的实际治理范围。"}
            ],
        }
        try:
            with self.store._read_snapshot() as c:
                user, snapshot = self._current(c, user, snapshot)
                self._allowed(c, user, snapshot, records=[selector["supplier_id"], selector["purchase_id"]])
                mapping = self.state.mapping(c, user, selector["purchase_id"])
                if mapping is None:
                    # Unmapped is not an authorization to read tenant-wide
                    # all_new_commitments policies from other task scopes.
                    # Historical checked frozen-null candidates are separate.
                    return denied
                if mapping:
                    self._allowed(c, user, snapshot, facts=[(ORIGIN_SCOPES, mapping["id"])])
                result = self.supplier.eligibility_service.evaluate(
                    c, user, selector["supplier_id"], [selector["purchase_id"]], selector["operation"]
                )
                # The formal read and both mapping/basis closure checks share
                # one database snapshot; no cached or caller-supplied grade.
                if mapping:
                    self._allowed(c, user, snapshot, facts=[(ORIGIN_SCOPES, mapping["id"])])
                named = {
                    row["scope_key"] for row in result.get("scopes", []) if row.get("scope_key") is not None
                }
                for row in result.get("scopes", []):
                    refs = [(POLICIES, row["policy_id"])]
                    if row.get("admission_id"):
                        refs.append((ADMISSIONS, row["admission_id"]))
                    self._allowed(c, user, snapshot, records=row.get("purchase_ids", []), facts=refs)
                basis = result.get("issue_basis")
                if basis:
                    named.update(row["scope_key"] for row in basis["scopes"])
                    for row in basis["origin_mappings"]:
                        if row["mapping_id"] is not None:
                            self._allowed(
                                c,
                                user,
                                snapshot,
                                facts=[
                                    (ORIGIN_SCOPES, row["mapping_id"]),
                                    (POLICIES, row["policy_id"]),
                                    (ADMISSIONS, row["admission_id"]),
                                ],
                            )
                if named - set(self._bindings(snapshot)["scope_keys"]):
                    return denied
            return {
                **selected(result, ("eligible", "status", "as_of")),
                "reasons": [selected(row, ("code", "message")) for row in result.get("reasons", [])],
                "scopes": [
                    {
                        **selected(
                            row,
                            (
                                "scope_key",
                                "policy_id",
                                "policy_version",
                                "purchase_ids",
                                "status",
                                "admission_id",
                                "grade",
                            ),
                        ),
                        "origin_mappings": [
                            selected(value, ("purchase_id", "mapping_id"))
                            for value in row.get("origin_mappings", [])
                        ],
                    }
                    for row in result.get("scopes", [])
                ],
                "origin_mappings": [
                    selected(row, ("purchase_id", "mapping_id", "scope_key", "policy_id", "admission_id"))
                    for row in result.get("origin_mappings", [])
                ],
                "issue_basis": basis,
            }
        except (AccessError, NotFoundError, ConflictError):
            return denied
