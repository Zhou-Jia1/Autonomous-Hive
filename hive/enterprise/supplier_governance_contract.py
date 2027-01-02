"""Closed, independent source/fact vocabulary for local supplier governance."""

CAPABILITY = "enterprise-supplier-governance-v1"
PROTOCOL = "supplier_governance_v1"
PREFIX = "/api/enterprise/supplier-governance"
APP_KEY = "supplier_governance"
DATA_FIELD = "supplier_data"
ORDER_BASIS_FIELD = "supplier_governance_basis"
ORDER_BASIS_PROTOCOL = "supplier_governance_issue_basis_v1"
ORDER_BASIS_LOCK = "supplier_governance_issue_basis"

CATEGORIES = "enterprise_supplier_categories"
POLICIES = "enterprise_supplier_governance_policies"
ORIGIN_SCOPES = "enterprise_supplier_origin_scopes"
REGISTRATIONS = "enterprise_supplier_registrations"
ENTITIES = "enterprise_supplier_legal_entities"
IDENTITY_HEADS = "enterprise_supplier_identity_heads"
IDENTITY_CANDIDATES = "enterprise_supplier_identity_candidates"
IDENTITY_RESOLUTIONS = "enterprise_supplier_identity_resolutions"
ENTITY_LINKS = "enterprise_supplier_entity_links"
QUALIFICATIONS = "enterprise_supplier_qualifications"
QUALIFICATION_WITHDRAWALS = "enterprise_supplier_qualification_withdrawals"
ADMISSIONS = "enterprise_supplier_admissions"
CAPABILITIES = "enterprise_supplier_capabilities"
CONTACTS = "enterprise_supplier_contacts"
PERFORMANCES = "enterprise_supplier_performances"
PERFORMANCE_REVIEWS = "enterprise_supplier_performance_reviews"
RISKS = "enterprise_supplier_risk_events"
EXITS = "enterprise_supplier_exit_decisions"
EXIT_CLOSURES = "enterprise_supplier_exit_closures"
CASES = "enterprise_supplier_governance_cases"
CASE_ACTIONS = "enterprise_supplier_governance_case_actions"
COMMANDS = "enterprise_supplier_governance_commands"

OPERATION_SOURCE = {
    "category_define": "supplier_category_source",
    "scope_policy": "supplier_governance_policy_source",
    "origin_mapping": "supplier_origin_scope_source",
    "registration": "supplier_registration_source",
    "identity_resolution": "supplier_identity_resolution_source",
    "qualification": "supplier_qualification_source",
    "qualification_withdrawal": "supplier_qualification_withdrawal_source",
    "admission": "supplier_admission_source",
    "capability": "supplier_capability_source",
    "contact_change": "supplier_contact_change_source",
    "performance": "supplier_performance_source",
    "performance_review": "supplier_performance_review_source",
    "risk": "supplier_risk_source",
    "exit": "supplier_exit_source",
    "exit_close": "supplier_exit_closure_source",
}
SOURCE_KEYS = frozenset(OPERATION_SOURCE.values())
PAYLOAD_TYPES = {key: operation + "_v1" for operation, key in OPERATION_SOURCE.items()}
FACT_KINDS = frozenset(
    {
        CATEGORIES,
        POLICIES,
        ORIGIN_SCOPES,
        REGISTRATIONS,
        ENTITIES,
        IDENTITY_HEADS,
        IDENTITY_CANDIDATES,
        IDENTITY_RESOLUTIONS,
        ENTITY_LINKS,
        QUALIFICATIONS,
        QUALIFICATION_WITHDRAWALS,
        ADMISSIONS,
        CAPABILITIES,
        CONTACTS,
        PERFORMANCES,
        PERFORMANCE_REVIEWS,
        RISKS,
        EXITS,
        EXIT_CLOSURES,
        CASES,
        CASE_ACTIONS,
        COMMANDS,
    }
)
DISCOVERY_KINDS = FACT_KINDS - {COMMANDS, CASES, CASE_ACTIONS, IDENTITY_HEADS}
CREATE_ACTION = "supplier_governance_create"
APPLY_ACTION = "supplier_governance_apply"
NEW_OPERATIONS = frozenset(
    {
        "quote_create",
        "quote_edit",
        "quote_submit",
        "order_create",
        "order_issue",
        "order_increase",
        "supplier_change",
    }
)
BOUNDARY = {
    "identity": "manual_rule_v1",
    "official_registry": "not_connected",
    "external_supplier_login": "not_connected",
    "qualification_registry": "not_connected",
    "bank_verification": "not_connected",
    "account_authority": "procurement_finance_profiles",
}


def source_schema(key):
    """Normal app installer input; installing it grants no business admission."""
    if key not in SOURCE_KEYS:
        raise ValueError("未知供应商治理来源。")
    return {
        "key": key,
        "name": SOURCE_LABELS[key],
        "fields": [
            {
                "key": DATA_FIELD,
                "label": "固定供应商治理依据",
                "type": "text",
                "required": True,
                "max_length": 100000,
            },
            {"key": "reason", "label": "办理依据", "type": "text", "required": True},
            {"key": "request_digest", "label": "原请求摘要", "type": "string", "required": True},
        ],
    }


SOURCE_LABELS = dict(
    zip(
        OPERATION_SOURCE.values(),
        (
            "供应品类定义",
            "供应商治理启用与范围规则",
            "原采购需求范围映射",
            "供应商注册与身份资料",
            "供应商身份冲突裁决",
            "供应商逐证资质",
            "供应商资质撤回",
            "供应商准入与复审",
            "供应商能力资料",
            "供应商联系人变更",
            "供应商订单履约评价",
            "供应商评价异议与复核",
            "供应商风险暂停与恢复",
            "供应商退出决定",
            "供应商退出未结事项闭合",
        ),
        strict=True,
    )
)
