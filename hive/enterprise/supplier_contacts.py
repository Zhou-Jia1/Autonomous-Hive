"""Purpose-bound formal contact versions; financial account authority stays in N."""

import re

from hive.enterprise.records import stable_id
from hive.enterprise.supplier_governance_contract import CONTACTS
from hive.enterprise.supplier_identity import audience, prepared
from hive.enterprise.supplier_state import current
from hive.store import AccessError


class SupplierContactService:
    def __init__(self, state):
        self.state = state
        self.base = state.base

    def prepare(self, c, user, data, scope):
        supplier = self.state.supplier(c, user, data.supplier_id)
        audience(scope, [supplier], private_contact=True)
        if scope != data.visibility:
            raise AccessError("联系人个人资料须使用明确一致的实际可见范围。")
        if scope == "private" and user.user_id != supplier["owner_id"]:
            raise AccessError("私有联系人须由实际供应商责任人本人保存，不能扩散个人渠道。")
        if data.channel_type == "email" and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", data.channel):
            raise ValueError("请填写明确邮件渠道。")
        if data.channel_type == "phone" and not re.fullmatch(r"[+0-9() .-]{3,100}", data.channel):
            raise ValueError("请填写明确电话渠道；不能提交账户资料。")
        contact_key = stable_id(
            supplier["id"], data.purpose, scope, user.user_id if scope == "private" else None
        )
        rows = self.state.events(c, user, CONTACTS, "contact_key", contact_key)
        head = current(rows, "previous_contact_id")
        self.state.require_predecessor(head, data.previous_contact_id, "联系人")
        return prepared(
            [supplier["id"]],
            [(CONTACTS, head["id"])] if head else [],
            [supplier["id"]],
            {
                "supplier_name": supplier["values"].get("company_name", supplier["title"]),
                "purpose": data.purpose,
                "name": data.name,
                "channel_type": data.channel_type,
                "financial_effect": "联系人变更不修改法定身份或收款账户",
            },
            {"contact_key": contact_key},
        )

    def apply(self, c, user, source, data, ready, material):
        result = self.base.fact(
            c,
            user,
            CONTACTS,
            stable_id(source["id"], "contact"),
            source,
            {
                **data.model_dump(),
                **ready["computed"],
                "actual_reviewers": data.reviewer_user_ids,
                "display": ready["display"],
                "account_authority": "procurement_finance_profiles",
            },
            ready["record_ids"],
            ready["fact_refs"],
            material,
        )
        return CONTACTS, result
