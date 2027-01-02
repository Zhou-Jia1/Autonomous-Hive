"""Read actual local order, delivery, financial and dispute obligations."""

from decimal import Decimal

from hive.enterprise.procurement_allocation_effects import ORDER_CLOSES, ORDER_HEADS, ORDER_ISSUES, PLANS
from hive.enterprise.procurement_sourcing import HEADS, ISSUES
from hive.enterprise.records import stable_id
from hive.enterprise.supplier_governance_contract import (
    ORIGIN_SCOPES,
    PERFORMANCE_REVIEWS,
    PERFORMANCES,
    POLICIES,
)
from hive.enterprise.supplier_performance import SupplierPerformanceService
from hive.enterprise.supplier_state import current, effective_current, today
from hive.store import ConflictError


class ScopeMappingRequired(ConflictError):
    """A scoped closure cannot infer an old promise's organizational owner."""

    def __init__(self):
        super().__init__("存在尚未明确原治理范围的本地责任，须以真实来源完成核对。")


class SupplierObligations:
    def __init__(self, state):
        self.state = state
        self.base = state.base

    def calculate(self, c, user, supplier_id, scope_keys=None):
        """Caller admits the raw connection; every included fact is reauthorized.

        Immutable tenant metadata routes unrelated scopes before ACL expansion.
        Missing scope evidence stays unknown, never a zero or inferred split.
        """
        performance = SupplierPerformanceService(self.state)
        result = []
        refs = []
        records = {supplier_id}
        financial = []
        selected = None
        selected_buyers = None
        if scope_keys is not None:
            if isinstance(scope_keys, str):
                raise ConflictError("退出范围须逐项明确指定。")
            selected = set(scope_keys)
            if not selected or any(not isinstance(key, str) or not key for key in selected):
                raise ConflictError("退出范围须逐项明确指定。")
            buyers = set()
            for scope_key in sorted(selected):
                policy = effective_current(
                    self.base.rows(c, user, POLICIES, "scope_key", scope_key), "previous_policy_id", today()
                )
                if policy is None:
                    raise ScopeMappingRequired()
                self.state.basis(c, user, POLICIES, policy["id"])
                refs.append((POLICIES, policy["id"]))
                if policy.get("buyer_id"):
                    buyers.add(policy["buyer_id"])
                else:
                    buyers.add(None)
            if None not in buyers:
                selected_buyers = buyers

        membership = {}

        def belongs(order_kind, issue_id, purchase_id, line_id=None):
            if selected is None:
                return True
            key = order_kind, issue_id, purchase_id, line_id
            if key in membership:
                return membership[key]
            if order_kind not in {"legacy", "allocated"}:
                raise ScopeMappingRequired()
            kind = ISSUES if order_kind == "legacy" else ORDER_ISSUES
            issue = self.base.raw(c, user, kind, issue_id)
            if issue["supplier_id"] != supplier_id:
                raise ConflictError("原履约责任与实际供应商不一致。")
            if order_kind == "allocated":
                lines = [
                    line
                    for line in issue["lines"]
                    if line["purchase_id"] == purchase_id and (line_id is None or line["id"] == line_id)
                ]
                if not lines:
                    raise ConflictError("原履约责任缺少真实订单行。")
            elif issue["purchase_id"] != purchase_id:
                raise ConflictError("原履约责任与真实原需求不一致。")
            mapping = self.state.historical_mapping(c, user, purchase_id, issue)
            if mapping is None:
                raise ScopeMappingRequired()
            answer = mapping["scope_key"] in selected
            if answer:
                self.state.basis(c, user, ORIGIN_SCOPES, mapping["id"])
                refs.append((ORIGIN_SCOPES, mapping["id"]))
                historical = self.base.refs(mapping.get("historical_fact_refs", []))
                self.base.context(c, user, fact_refs=historical)
                refs.extend(historical)
            membership[key] = answer
            return answer

        for kind, head_kind, order_kind in (
            (ISSUES, HEADS, "legacy"),
            (ORDER_ISSUES, ORDER_HEADS, "allocated"),
        ):
            issues = self.base.rows(c, user, kind, "supplier_id", supplier_id)
            for issue in issues:
                heads = self.base.rows(
                    c,
                    user,
                    head_kind,
                    "purchase_id" if kind == ISSUES else "order_id",
                    issue["purchase_id"] if kind == ISSUES else issue["order_id"],
                )
                if len(heads) != 1:
                    raise ConflictError("实际订单缺少唯一当前版本，不能宣称义务已闭合。")
                if heads[0]["issue_id"] != issue["id"]:
                    continue
                lines = issue["lines"] if kind == ORDER_ISSUES else [None]
                lines = [
                    line
                    for line in lines
                    if belongs(
                        order_kind,
                        issue["id"],
                        line["purchase_id"] if line else issue["purchase_id"],
                        line["id"] if line else None,
                    )
                ]
                if not lines:
                    continue
                self.base.context(c, user, fact_refs=[(kind, issue["id"])])
                refs.append((kind, issue["id"]))
                closed = False
                if kind == ORDER_ISSUES:
                    closures = self.base.rows(c, user, ORDER_CLOSES, "order_id", issue["order_id"])
                    for closure in closures:
                        if closure["issue_id"] == issue["id"]:
                            from hive.enterprise.procurement_allocation_effects import AllocationEffects

                            effects = AllocationEffects(self.base.store, self.base.materials)
                            plans = effects.rows(c, user, PLANS, "source_id", closure["source_id"])
                            if len(plans) != 1:
                                raise ConflictError("订单关闭缺少实际批准分配计划。")
                            effects.check_plan(c, user, plans[0]["id"])
                            records.add(closure["source_id"])
                            closed = True
                for line in lines:
                    metrics = performance.metrics(
                        c, user, order_kind, issue["id"], line["id"] if line else None
                    )
                    records.update(metrics.pop("_record_ids"))
                    refs.extend(metrics.pop("_fact_refs"))
                    if Decimal(metrics["remaining_quantity"]) > 0 and not closed:
                        result.append(
                            {
                                "type": "open_order",
                                "issue_id": issue["id"],
                                "order_line_id": line["id"] if line else None,
                                "purchase_id": metrics["purchase_id"],
                                "amount": metrics["remaining_quantity"],
                                "unit": metrics["unit"],
                                "label": issue["order_number"],
                                "basis": "actual_net_bound_delivery",
                            }
                        )
        from hive.enterprise.procurement_finance_contract import (
            ADVANCES,
            INTENT_OBSERVATIONS,
            INVOICE_MATCHES,
            PAYABLES,
            PAYMENT_EVENTS,
            PAYMENT_REQUESTS,
            SUPPLIER_PROFILES,
        )

        profiles = self.base.rows(c, user, SUPPLIER_PROFILES, "supplier_id", supplier_id)
        if profiles:
            from hive.enterprise.procurement_payables import ProcurementPayableService

            service = ProcurementPayableService(self.base.store, self.base.materials)
            profile_ids = {p["id"] for p in profiles}
            payables = {
                row["id"]: row
                for row in self.base.rows(c, user, PAYABLES)
                if row["supplier_profile_id"] in profile_ids
            }
            advances = {
                row["id"]: row
                for row in self.base.rows(c, user, ADVANCES)
                if row["supplier_profile_id"] in profile_ids
            }
            requests = {
                row["id"]: row
                for row in self.base.rows(c, user, PAYMENT_REQUESTS)
                if row["supplier_profile_id"] in profile_ids
            }

            def payable_belongs(payable):
                if selected is None:
                    return True
                match = self.base.raw(c, user, INVOICE_MATCHES, payable["match_id"])
                order = match.get("order_ref")
                if not order or match["purchase_id"] != payable["purchase_id"]:
                    raise ScopeMappingRequired()
                return belongs(
                    order["kind"], order["issue_id"], payable["purchase_id"], order.get("order_line_id")
                )

            def advance_belongs(advance):
                return belongs(advance["order_kind"], advance["issue_id"], advance["purchase_id"])

            def request_belongs(request):
                if selected is None:
                    return True
                # A genuine coupled request remains whole, including its unknown
                # execution; no proportional amount is attributed to one scope.
                for line in request["lines"]:
                    payable = payables.get(line["payable_id"])
                    if payable is None:
                        raise ScopeMappingRequired()
                    if payable_belongs(payable):
                        return True
                if request.get("converted_advance_id"):
                    advance = advances.get(request["converted_advance_id"])
                    if advance is None:
                        raise ScopeMappingRequired()
                    return advance_belongs(advance)
                return False

            def unknown_execution(field, identifier):
                observations = service.base.rows(c, user, INTENT_OBSERVATIONS, field, identifier)
                service.base.context(
                    c, user, fact_refs=[(INTENT_OBSERVATIONS, r["id"]) for r in observations]
                )
                refs.extend((INTENT_OBSERVATIONS, r["id"]) for r in observations)
                if (
                    observations
                    and max(observations, key=lambda r: (r["recorded_at"], r["id"]))["state"]
                    == "outcome_unknown"
                ):
                    result.append(
                        {
                            "type": "unknown_execution",
                            field: identifier,
                            "label": "实际付款执行结果未知，不能以退出备注认定结清",
                        }
                    )

            for payable in payables.values():
                if payable["supplier_profile_id"] not in profile_ids:
                    continue
                if not payable_belongs(payable):
                    continue
                state = service.payable_state(c, user, payable["id"])
                financial.append(
                    {
                        "payable_id": payable["id"],
                        "currency": state["currency"],
                        **{
                            key: state[key]
                            for key in (
                                "debt_amount",
                                "settled_amount",
                                "reserved_amount",
                                "open_amount",
                                "credit_amount",
                            )
                        },
                    }
                )
                refs.append((PAYABLES, payable["id"]))
                records.add(state["purchase_id"])
                for key, kind_label in (
                    ("open_amount", "open_payable"),
                    ("reserved_amount", "payment_reservation"),
                    ("credit_amount", "supplier_credit"),
                ):
                    if Decimal(state[key]) > 0:
                        result.append(
                            {
                                "type": kind_label,
                                "payable_id": payable["id"],
                                "amount": state[key],
                                "currency": state["currency"],
                                "label": "本地实际未结财务事项",
                            }
                        )
            for advance in advances.values():
                if not advance_belongs(advance):
                    continue
                state = service.advance_state(c, user, advance["id"])
                refs.append((ADVANCES, advance["id"]))
                unknown_execution("advance_id", advance["id"])
                if Decimal(state["remaining_amount"]) > 0:
                    result.append(
                        {
                            "type": "untransferred_advance",
                            "advance_id": advance["id"],
                            "amount": state["remaining_amount"],
                            "currency": state["currency"],
                            "label": "实际未核转预付款义务",
                        }
                    )
            canonical_seen = set()
            for event in self.base.rows(c, user, PAYMENT_EVENTS):
                if event["supplier_profile_id"] not in profile_ids:
                    continue
                scope_status = "supplier_wide" if selected is None else "unassigned"
                if event.get("request_id"):
                    request = requests.get(event["request_id"])
                    if request is None:
                        raise ScopeMappingRequired()
                    if not request_belongs(request):
                        continue
                    scope_status = "actual_request"
                elif event.get("advance_id"):
                    advance = advances.get(event["advance_id"])
                    if advance is None:
                        raise ScopeMappingRequired()
                    if not advance_belongs(advance):
                        continue
                    scope_status = "actual_advance"
                elif selected_buyers is not None and event["buyer_id"] not in selected_buyers:
                    continue
                cash = service.identity.state(c, user, event["id"])
                canonical = cash.get("canonical_id", cash["id"])
                if canonical in canonical_seen:
                    continue
                canonical_seen.add(canonical)
                refs.append((PAYMENT_EVENTS, event["id"]))
                if Decimal(cash["available_amount"]) > 0:
                    result.append(
                        {
                            "type": "unallocated_supplier_cash",
                            "payment_event_id": canonical,
                            "amount": cash["available_amount"],
                            "currency": cash["currency"],
                            "scope_status": scope_status,
                            "label": "已有真实本地现金凭据尚未完成明确核对或退款",
                        }
                    )
            for request in requests.values():
                if not request_belongs(request):
                    continue
                service.base.context(c, user, fact_refs=[(PAYMENT_REQUESTS, request["id"])])
                unknown_execution("request_id", request["id"])
                refs.append((PAYMENT_REQUESTS, request["id"]))
        for evaluation in self.base.rows(c, user, PERFORMANCES, "supplier_id", supplier_id):
            issue_kind = ISSUES if evaluation["order_kind"] == "legacy" else ORDER_ISSUES
            issue = self.base.raw(c, user, issue_kind, evaluation["issue_id"])
            if evaluation["order_kind"] == "allocated":
                line = next(
                    (line for line in issue["lines"] if line["id"] == evaluation["order_line_id"]), None
                )
                if line is None:
                    raise ConflictError("履约评价缺少真实订单行。")
                purchase_id = line["purchase_id"]
            else:
                purchase_id = issue["purchase_id"]
            if not belongs(
                evaluation["order_kind"], issue["id"], purchase_id, evaluation.get("order_line_id")
            ):
                continue
            self.state.basis(c, user, PERFORMANCES, evaluation["id"])
            reviews = self.state.events(c, user, PERFORMANCE_REVIEWS, "performance_id", evaluation["id"])
            head = current(reviews, "previous_review_id")
            if head and head["review_type"] == "internal_objection":
                result.append(
                    {
                        "type": "open_performance_objection",
                        "performance_id": evaluation["id"],
                        "label": "实际履约评价异议待正式复核",
                    }
                )
                refs.extend([(PERFORMANCES, evaluation["id"]), (PERFORMANCE_REVIEWS, head["id"])])
        self.base.context(c, user, records, refs)
        public = {
            "authority_complete": True,
            "scope_keys": sorted(selected) if selected is not None else None,
            "items": result,
            "local_financial_balances": financial,
            "locally_closed": not result,
            "bank_status": "not_connected",
            "external_accounting_status": "not_connected",
            "statement": "未结清单按实际本地事实计算，不证明外部银行或会计结清。",
        }
        return {**public, "digest": stable_id(public), "_record_ids": records, "_fact_refs": refs}
