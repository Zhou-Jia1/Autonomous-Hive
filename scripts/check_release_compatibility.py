"""Read-only deployment compatibility gate; credentials stay in the environment."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path

WORK_ITEMS_CAPABILITY = "enterprise-work-items-v1"
WORK_ITEMS_TABLES = {
    "enterprise_work_items", "enterprise_work_schedules", "enterprise_work_notifications",
    "enterprise_work_commands", "enterprise_work_outbox", "enterprise_work_cursors",
}
WORK_VIEWS_CAPABILITY = "enterprise-work-views-v1"
WORK_VIEWS_TABLES = {
    "enterprise_work_view_preferences", "enterprise_work_view_priorities", "enterprise_work_view_commands",
    "enterprise_work_view_query_sessions", "enterprise_work_view_query_rows",
}
WORKFORCE_PRIVACY_CAPABILITY = "enterprise-workforce-privacy-v1"
WORKFORCE_PRIVACY_TABLES = {
    "enterprise_workforce_employees", "enterprise_workforce_bindings", "enterprise_workforce_evidence_grants",
    "enterprise_workforce_verification_receipts", "enterprise_workforce_summary_registry",
    "enterprise_workforce_availability_grants", "enterprise_workforce_commands", "enterprise_workforce_audits",
}


def workforce_privacy_document(kind, document):
    if not isinstance(document, dict):
        return False
    return "workforce_privacy_origin" in document or (
        kind in {"enterprise_records", "enterprise_record_revisions", "enterprise_processes"}
        and document.get("object_key") == "workforce_leave_summary"
    )


def sql_format_capabilities(connection, table_names, capability):
    """Recognize durable SQL formats without importing application services.

    Empty/partial tables still introduce a format. Only the SQLite main database
    or current PostgreSQL schema counts; quoted prose is never a version marker.
    """
    names = ",".join("'" + name + "'" for name in sorted(table_names))
    if isinstance(connection, sqlite3.Connection):
        rows = connection.execute("SELECT name FROM main.sqlite_master WHERE type='table' AND name IN (" + names + ")")
    else:
        rows = connection.execute("SELECT table_name FROM information_schema.tables "
            "WHERE table_schema=current_schema() AND table_type='BASE TABLE' AND table_name IN (" + names + ")")
    return {capability} if any(rows) else set()


def work_items_database_capabilities(connection):
    return sql_format_capabilities(connection, WORK_ITEMS_TABLES, WORK_ITEMS_CAPABILITY)


def work_views_database_capabilities(connection):
    return sql_format_capabilities(connection, WORK_VIEWS_TABLES, WORK_VIEWS_CAPABILITY)


def workforce_privacy_database_capabilities(connection):
    return sql_format_capabilities(connection, WORKFORCE_PRIVACY_TABLES, WORKFORCE_PRIVACY_CAPABILITY)


FACT_CAPABILITIES = {
    "enterprise-materials-v1": {"enterprise_record_materials"},
    "enterprise-revenue-v1": {
        "enterprise_delivery_acceptances", "enterprise_receivable_recognitions", "enterprise_collection_receipts",
        "enterprise_collection_matches", "enterprise_revenue_reversals", "enterprise_revenue_commands",
        "enterprise_collection_sources",
    },
    "enterprise-fulfillment-v1": {
        "enterprise_fulfillment_plans", "enterprise_fulfillment_reminders", "enterprise_fulfillment_commands",
    },
    "enterprise-project-cost-v1": {
        "enterprise_project_baselines", "enterprise_project_cost_heads", "enterprise_project_cost_entries",
        "enterprise_project_cost_reversals", "enterprise_project_cost_commands", "enterprise_project_cost_sources",
        "enterprise_project_purchase_assignments",
    },
    "enterprise-reconciliation-v1": {
        "enterprise_reconciliation_cases", "enterprise_reconciliation_commands", "enterprise_reconciliation_watches",
    },
    "enterprise-project-execution-v1": {
        "enterprise_project_execution_plans", "enterprise_project_execution_work_items", "enterprise_project_execution_heads",
        "enterprise_member_capacity_calendars", "enterprise_member_daily_capacities", "enterprise_project_execution_reservations",
        "enterprise_member_capacity_changes", "enterprise_project_execution_work_events",
        "enterprise_project_execution_commands", "enterprise_project_issues", "enterprise_project_change_applications",
        "enterprise_project_closeouts", "enterprise_project_closeout_handoffs", "enterprise_project_governance_commands",
    },
    "enterprise-project-review-v1": {
        "enterprise_project_review_applications", "enterprise_project_review_acknowledgements",
        "enterprise_project_review_links", "enterprise_project_review_commands",
    },
    "enterprise-procurement-operations-v1": {
        "enterprise_procurement_operation_commands", "enterprise_procurement_heads",
        "enterprise_procurement_changes", "enterprise_procurement_returns",
        "enterprise_procurement_cost_adjustments", "enterprise_procurement_adjustment_reversals",
    },
    "enterprise-procurement-sourcing-v1": {
        "enterprise_purchase_order_issues", "enterprise_purchase_order_heads",
        "enterprise_purchase_order_mappings", "enterprise_procurement_sourcing_commands",
    },
    "enterprise-procurement-planning-v1": {
        "enterprise_procurement_allocation_plans", "enterprise_procurement_lots",
        "enterprise_procurement_allocations", "enterprise_procurement_allocation_releases",
        "enterprise_procurement_allocation_heads", "enterprise_procurement_coverage_adoptions",
        "enterprise_procurement_planning_commands", "enterprise_procurement_lot_order_issues",
        "enterprise_procurement_lot_order_heads", "enterprise_procurement_lot_order_closures",
        "enterprise_procurement_receipt_batches", "enterprise_procurement_receipt_preparations",
        "enterprise_procurement_receipt_bindings", "enterprise_procurement_receipt_posts",
    },
}

PROCUREMENT_OPERATION_SOURCES = {"purchase_return", "purchase_change", "purchase_cost_adjustment"}
PROCUREMENT_COMMAND_POINTER_CAPABILITY = "enterprise-procurement-command-pointers-v1"
PROCUREMENT_SOURCING_SOURCES = {"supplier_quote", "purchase_order_source"}
PROCUREMENT_SOURCING_CAPABILITY = "enterprise-procurement-sourcing-v1"
PROCUREMENT_PLANNING_SOURCES = {"procurement_allocation_plan", "procurement_lot_order_source"}
PROCUREMENT_PLANNING_CAPABILITY = "enterprise-procurement-planning-v1"
PROCUREMENT_SETTLEMENT_CAPABILITY = 'enterprise-procurement-settlement-v1'
PROCUREMENT_SETTLEMENT_SOURCES = {
    'buyer_finance_profile', 'supplier_finance_profile', 'supplier_account_change',
    'purchase_invoice_source', 'purchase_invoice_match_source', 'purchase_legacy_receipt_link',
    'purchase_economic_coverage_source', 'order_invoice_capacity_change_source',
    'payable_payment_plan_source', 'purchase_payment_request_source', 'purchase_payment_evidence_source',
    'purchase_settlement_match_source', 'purchase_settlement_correction_source',
    'payment_identity_correction_source', 'purchase_advance_source',
}
FACT_CAPABILITIES[PROCUREMENT_SETTLEMENT_CAPABILITY] = {
    'enterprise_finance_buyer_entities', 'enterprise_supplier_finance_profiles', 'enterprise_supplier_account_secrets',
    'enterprise_supplier_account_activations', 'enterprise_supplier_account_heads',
    'enterprise_purchase_invoice_registrations', 'enterprise_purchase_invoice_identity_heads',
    'enterprise_purchase_invoice_duplicate_candidates', 'enterprise_purchase_invoice_match_batches',
    'enterprise_purchase_invoice_matches', 'enterprise_purchase_invoice_match_reversals',
    'enterprise_purchase_order_economic_lines', 'enterprise_purchase_invoice_capacity_events',
    'enterprise_purchase_invoice_capacity_heads', 'enterprise_purchase_invoice_capacity_uses',
    'enterprise_purchase_legacy_receipt_links', 'enterprise_purchase_invoice_coverage_transfers',
    'enterprise_payable_recognitions', 'enterprise_payable_adjustments',
    'enterprise_purchase_economic_cost_coverages', 'enterprise_purchase_economic_coverage_releases',
    'enterprise_purchase_economic_coverage_restores', 'enterprise_payable_schedules', 'enterprise_payable_schedule_heads',
    'enterprise_payable_payment_requests', 'enterprise_payable_payment_reservations',
    'enterprise_payable_payment_reservation_releases', 'enterprise_payable_payment_events',
    'enterprise_payable_payment_event_heads', 'enterprise_payable_payment_alias_heads',
    'enterprise_payable_payment_principal_bases', 'enterprise_payable_payment_case_watches',
    'enterprise_payable_payment_alias_bindings', 'enterprise_payable_payment_observations',
    'enterprise_payable_settlement_matches', 'enterprise_payable_settlement_reversals',
    'enterprise_payable_payment_identity_corrections', 'enterprise_payable_payment_intents',
    'enterprise_payable_execution_observations', 'enterprise_payable_advance_obligations',
    'enterprise_payable_advance_transfers', 'enterprise_procurement_settlement_cases',
    'enterprise_procurement_settlement_case_actions', 'enterprise_payable_accounting_observations',
    'enterprise_procurement_settlement_commands',
}

# Keep the original finance vocabulary closed. A release that understands core
# settlement v1 must not silently claim it can consume restored purpose balances.
PROCUREMENT_PURPOSE_CAPABILITY = 'enterprise-procurement-purpose-corrections-v1'
PROCUREMENT_PURPOSE_SOURCES = {'purchase_purpose_correction_source'}
PROCUREMENT_PURPOSE_PAYLOAD_TYPE = 'payment_purpose_correction_v1'
FACT_CAPABILITIES[PROCUREMENT_PURPOSE_CAPABILITY] = {
    'enterprise_payable_reservation_restores', 'enterprise_payable_advance_transfer_inverses',
    'enterprise_payable_purpose_correction_batches',
}


# Standalone startup vocabulary: do not load business services, model providers,
# or the target release's potentially older modules to recognize this protocol.
SUPPLIER_GOVERNANCE_CAPABILITY = 'enterprise-supplier-governance-v1'
SUPPLIER_GOVERNANCE_OPERATION_SOURCES = {
    'category_define': 'supplier_category_source',
    'scope_policy': 'supplier_governance_policy_source',
    'origin_mapping': 'supplier_origin_scope_source',
    'registration': 'supplier_registration_source',
    'identity_resolution': 'supplier_identity_resolution_source',
    'qualification': 'supplier_qualification_source',
    'qualification_withdrawal': 'supplier_qualification_withdrawal_source',
    'admission': 'supplier_admission_source',
    'capability': 'supplier_capability_source',
    'contact_change': 'supplier_contact_change_source',
    'performance': 'supplier_performance_source',
    'performance_review': 'supplier_performance_review_source',
    'risk': 'supplier_risk_source',
    'exit': 'supplier_exit_source',
    'exit_close': 'supplier_exit_closure_source',
}
SUPPLIER_GOVERNANCE_SOURCES = set(SUPPLIER_GOVERNANCE_OPERATION_SOURCES.values())
FACT_CAPABILITIES[SUPPLIER_GOVERNANCE_CAPABILITY] = {
    'enterprise_supplier_categories', 'enterprise_supplier_governance_policies',
    'enterprise_supplier_origin_scopes', 'enterprise_supplier_registrations',
    'enterprise_supplier_legal_entities', 'enterprise_supplier_identity_heads',
    'enterprise_supplier_identity_candidates', 'enterprise_supplier_identity_resolutions',
    'enterprise_supplier_entity_links', 'enterprise_supplier_qualifications',
    'enterprise_supplier_qualification_withdrawals', 'enterprise_supplier_admissions',
    'enterprise_supplier_capabilities', 'enterprise_supplier_contacts',
    'enterprise_supplier_performances', 'enterprise_supplier_performance_reviews',
    'enterprise_supplier_risk_events', 'enterprise_supplier_exit_decisions',
    'enterprise_supplier_exit_closures', 'enterprise_supplier_governance_cases',
    'enterprise_supplier_governance_case_actions', 'enterprise_supplier_governance_commands',
}

# A separate runtime protocol. Never expand the older supplier/finance sets to
# make an old release appear to understand task delegation or protected history.
ENTERPRISE_TOOL_BRIDGE_CAPABILITY = 'enterprise-tool-bridge-v1'
FACT_CAPABILITIES[ENTERPRISE_TOOL_BRIDGE_CAPABILITY] = {
    'enterprise_task_delegations', 'enterprise_tool_intents', 'enterprise_tool_resource_bindings',
    'enterprise_tool_result_refs', 'enterprise_tool_review_watches', 'enterprise_proposal_mappings',
    'enterprise_tool_proposals',
}
ENTERPRISE_TOOL_TASK_TAGS = frozenset({
    'enterprise_protection_protocol', 'enterprise_delegation_id', 'enterprise_root_task_id',
})
ENTERPRISE_TOOL_SOURCE_KINDS = frozenset({
    'enterprise_records', 'enterprise_record_revisions', 'enterprise_record_materials',
})

# These are additive contracts. A bridge release predating actual process
# adoption or successful private learning must not consume the newer state.
PROPOSAL_RUNTIME_CAPABILITY = "enterprise-proposal-runtime-v1"
PROPOSAL_HANDOVER_CAPABILITY = "enterprise-proposal-handover-acceptance-v1"
PROPOSAL_MEMORY_CAPABILITY = "enterprise-proposal-success-memory-v1"
FACT_CAPABILITIES[PROPOSAL_RUNTIME_CAPABILITY] = {"enterprise_proposal_adoptions"}
FACT_CAPABILITIES[PROPOSAL_HANDOVER_CAPABILITY] = {"enterprise_proposal_handover_acceptances"}
FACT_CAPABILITIES[PROPOSAL_MEMORY_CAPABILITY] = set()
PROPOSAL_TASK_SLOTS = frozenset({"enterprise_proposal_plan", "enterprise_proposal_plan_digest",
    "enterprise_proposal_prepare_protocol", "enterprise_proposal_request_fingerprint",
    "enterprise_proposal_state", "enterprise_proposal_control_epoch", "enterprise_proposal_id",
    "enterprise_proposal_adoption_id", "enterprise_proposal_decision_protocol"})
PROPOSAL_DECISION_SLOTS = frozenset({"proposal_pin_digest", "proposal_phase", "proposal_operation_key", "proposal_control_epoch"})
PROPOSAL_HANDOVER_POINTER = "enterprise_proposal_handover_acceptance_id"


def proposal_document_capabilities(kind, document):
    """Version fencing by reserved storage slots; this does not validate facts."""
    if not isinstance(document, dict):
        return set()
    required = set()
    if (kind in {"enterprise_proposal_adoptions", "enterprise_tool_proposals"}
            or PROPOSAL_TASK_SLOTS.intersection(document)
            or (kind == "enterprise_processes" and {"prepared_ai_tasks", "proposal_adoption_ids"}.intersection(document))):
        required.add(PROPOSAL_RUNTIME_CAPABILITY)
    if (kind == "enterprise_processes" and "prepared_resume_epoch" in document
            or kind == "decisions" and PROPOSAL_DECISION_SLOTS.intersection(document)):
        required.add(PROPOSAL_RUNTIME_CAPABILITY)
    if (kind == "enterprise_processes" and isinstance(document.get("results"), dict)
            and any(isinstance(result, dict) and "business_outcome" in result for result in document["results"].values())):
        required.add(PROPOSAL_RUNTIME_CAPABILITY)
    if kind == "enterprise_proposal_handover_acceptances" or PROPOSAL_HANDOVER_POINTER in document:
        required.update({PROPOSAL_RUNTIME_CAPABILITY, PROPOSAL_HANDOVER_CAPABILITY})
    if kind == "memories" and {"success_protocol", "success_basis"}.intersection(document):
        required.update({PROPOSAL_RUNTIME_CAPABILITY, PROPOSAL_MEMORY_CAPABILITY})
    return required


def proposal_event_capabilities(event_type):
    if not isinstance(event_type, str) or not event_type.startswith("enterprise.proposal."):
        return set()
    required = {PROPOSAL_RUNTIME_CAPABILITY}
    if event_type == "enterprise.proposal.handover.accepted":
        required.add(PROPOSAL_HANDOVER_CAPABILITY)
    return required


def enterprise_tool_bridge_document(kind, document):
    """Recognize reserved server slots, not business validity or user prose.

    Presence is intentional: a corrupt/unknown protected authority must not
    silently become an ordinary legacy task or source after a downgrade.
    """
    if not isinstance(document, dict):
        return False
    if ENTERPRISE_TOOL_TASK_TAGS.intersection(document):
        return True
    if kind in ENTERPRISE_TOOL_SOURCE_KINDS and (
            'bridge_origin_required' in document or 'execution_origin' in document):
        return True
    if kind == 'enterprise_processes' and any(field in document for field in (
            'record_bridge_origin_required', 'record_execution_origin', 'execution_origin')):
        return True
    receipt = document.get('receipt') if kind == 'operations' else None
    return isinstance(receipt, dict) and 'enterprise_reference' in receipt


def enterprise_tool_bridge_event(payload):
    """Only the actual events.payload server slot; nested notes never qualify."""
    return isinstance(payload, dict) and '_enterprise_task_protection' in payload


# Required/optional DTO fields are deliberately closed. Tests compare these to
# the real discriminated DTO definitions; this is a structural startup fence,
# never proof that referenced facts exist, are approved, or may be executed.
SUPPLIER_GOVERNANCE_REQUEST_FIELDS = {
    'category_define': ('organization_unit_id code label rule_version', 'previous_category_id'),
    'scope_policy': ('organization_unit_id category_id region policy_version enabled enforcement allowed_grades valid_from valid_until reviewer_user_ids',
                     'buyer_id legacy_strategy required_qualification_types previous_policy_id'),
    'origin_mapping': ('purchase_id policy_id', 'previous_mapping_id'),
    'registration': ('supplier_id jurisdiction identity_value legal_name submitted_date responsible_user_id',
                     'identity_scheme aliases submitter_kind'),
    'identity_resolution': ('candidate_id decision reviewer_user_ids review_basis', ''),
    'qualification': ('supplier_id policy_ids qualification_type rule_version certificate_reference declared_issuer information_date valid_from valid_until reviewer_user_ids',
                      'previous_qualification_id'),
    'qualification_withdrawal': ('qualification_id withdrawal_date reviewer_user_ids', ''),
    'admission': ('supplier_id policy_id decision grade rule_version reviewer_user_ids review_basis review_due valid_from valid_until',
                  'qualification_ids limits previous_admission_id'),
    'capability': ('supplier_id policy_ids capacity capacity_unit period_start period_end delivery_regions information_date declared_by reviewer_user_ids valid_from valid_until',
                   'previous_capability_id'),
    'contact_change': ('supplier_id purpose name channel_type channel visibility reviewer_user_ids valid_from valid_until', 'previous_contact_id'),
    'performance': ('supplier_id order_kind issue_id evaluation_date dimension score opinion reviewer_user_ids', 'order_line_id rule_version'),
    'performance_review': ('performance_id review_type opinion dimension reviewer_user_ids', 'score previous_review_id'),
    'risk': ('supplier_id policy_id decision category evidence_date description reviewer_user_ids valid_from valid_until', 'previous_risk_id restoration_basis'),
    'exit': ('supplier_id policy_ids exit_date handling_owner_id handling_due reviewer_user_ids', 'obligations_strategy'),
    'exit_close': ('exit_id reviewer_user_ids closure_basis', ''),
}


def required_capabilities(rows):
    for row in rows:
        state = json.loads(row[0])
        # Invalid state must not be silently treated as an enabled account by old code.
        if state.get("enabled") is not True:
            return {"member-states-v1"}
    return set()


def review_source(document):
    """Only declared type slots in enterprise source snapshots carry meaning.

    Source approval may be the first durable review artifact. An old runtime
    cannot validate that reserved source type even before an application is
    applied. Inspect bounded source containers, not arbitrary user text.
    """
    if not isinstance(document, dict):
        return False
    if any(document.get(key) == "project_review" for key in ("key", "schema_key", "object_key")):
        return True
    return any(review_source(document.get(key)) for key in
               ("schema_snapshot", "definition_snapshot", "context", "snapshot", "record"))


def review_revision(document):
    values = document.get("values")
    if not isinstance(values, dict):
        return False
    proposal = values.get("proposal")
    if isinstance(proposal, str):
        try:
            proposal = json.loads(proposal)
        except (ValueError, TypeError):
            return False
    return (values.get("mode") in {"reopen", "replace_closeout"}
            and isinstance(proposal, dict)
            and all(isinstance(values.get(key), str) and values[key].strip()
                    for key in ("project_id", "from_closeout_id", "reviewed_fingerprint", "reason")))


def procurement_operations_source(document):
    """Read reserved source types only from bounded schema/approval slots."""
    if not isinstance(document, dict):
        return False
    if any(document.get(key) in PROCUREMENT_OPERATION_SOURCES
           for key in ("key", "schema_key", "object_key")
           if isinstance(document.get(key), str)):
        return True
    return any(procurement_operations_source(document.get(key)) for key in
               ("schema_snapshot", "definition_snapshot", "context", "record"))


def procurement_operations_protocol(values):
    """Recognize complete generated protocols after current type metadata is lost.

    Record revisions persist values, while completed processes retain a frozen
    snapshot. Do not recurse through arbitrary values or human descriptions.
    """
    if not isinstance(values, dict):
        return False
    def text_fields(*keys):
        return all(isinstance(values.get(key), str) and values[key].strip() for key in keys)
    if not text_fields("purchase_id", "request_digest", "reason"):
        return False
    returned = (text_fields("receipt_id", "posting_id", "quantity", "unit", "responsible_user_id")
                and type(values.get("responsible_identity_version")) is int)
    changed = (values.get("change_type") in ("amend", "terminate")
               and text_fields("quantity", "budget", "currency", "unit"))
    adjusted = text_fields("return_id", "cost_entry_id", "amount", "currency", "source_system", "source_reference")
    return returned or changed or adjusted


def procurement_sourcing_source(document):
    """Declared source/schema slots only, never user prose or arbitrary metadata."""
    if not isinstance(document, dict):
        return False
    if any(document.get(key) in PROCUREMENT_SOURCING_SOURCES
           for key in ("key", "schema_key", "object_key")
           if isinstance(document.get(key), str)):
        return True
    return any(procurement_sourcing_source(document.get(key)) for key in
               ("schema_snapshot", "definition_snapshot", "context", "record"))


def procurement_sourcing_protocol(values):
    """Complete typed protocols retained by orphaned revisions and approvals."""
    if not isinstance(values, dict):
        return False
    def text_fields(*keys):
        return all(isinstance(values.get(key), str) and values[key].strip() for key in keys)
    if not text_fields("purchase_id", "supplier_id", "quantity", "unit", "currency", "net_amount",
                       "tax_amount", "freight_amount", "total_amount", "tax_terms", "delivery_date",
                       "delivery_terms", "payment_terms"):
        return False
    if text_fields("valid_from", "valid_until", "material_id"):
        return True
    if not text_fields("selected_quote_id", "request_digest", "selection_reason", "comparison_snapshot"):
        return False
    try:
        snapshot = json.loads(values["comparison_snapshot"])
    except (TypeError, ValueError):
        return False
    return (isinstance(snapshot, dict) and type(snapshot.get("format_version")) is int
            and snapshot["format_version"] == 1 and isinstance(snapshot.get("quotes"), list)
            and bool(snapshot["quotes"]) and isinstance(snapshot.get("effective_purchase"), dict)
            and isinstance(snapshot.get("funding_snapshot"), dict))


def procurement_planning_source(document):
    if not isinstance(document, dict):
        return False
    if any(document.get(key) in PROCUREMENT_PLANNING_SOURCES
           for key in ("key", "schema_key", "object_key") if isinstance(document.get(key), str)):
        return True
    return any(procurement_planning_source(document.get(key)) for key in
               ("schema_snapshot", "definition_snapshot", "context", "record"))


def procurement_planning_protocol(values):
    """Recognize full generated source data in orphaned approval/history slots."""
    if not isinstance(values, dict) or not isinstance(values.get("request_digest"), str) or not values["request_digest"].strip():
        return False
    for field in ("proposal", "order_data"):
        encoded = values.get(field)
        if not isinstance(encoded, str):
            continue
        try:
            payload = json.loads(encoded)
        except (TypeError, ValueError):
            continue
        if (not isinstance(payload, dict) or type(payload.get("format_version")) is not int
                or payload["format_version"] != 1 or not isinstance(payload.get("origin_ids"), list)
                or not payload["origin_ids"] or any(not isinstance(item, str) or not item for item in payload["origin_ids"])):
            continue
        if field == "proposal":
            request = payload.get("request")
            if (isinstance(values.get("reason"), str) and values["reason"].strip()
                    and isinstance(request, dict) and isinstance(request.get("origins"), list) and request["origins"]
                    and isinstance(request.get("lines"), list) and isinstance(payload.get("origins"), list)
                    and payload["origins"]):
                return True
        elif (isinstance(values.get("lot_id"), str) and values["lot_id"] == payload.get("lot_id")
              and isinstance(values.get("selection_reason"), str) and values["selection_reason"].strip()
              and isinstance(payload.get("lines"), list) and payload["lines"]
              and isinstance(payload.get("order_id"), str) and payload["order_id"]):
            return True
    return False


def procurement_settlement_source(document):
    if not isinstance(document, dict): return False
    if any(document.get(key) in PROCUREMENT_SETTLEMENT_SOURCES for key in ('key', 'schema_key', 'object_key')
           if isinstance(document.get(key), str)):
        return True
    return any(procurement_settlement_source(document.get(key))
               for key in ('schema_snapshot', 'definition_snapshot', 'context', 'record'))


def procurement_settlement_protocol(values):
    if (not isinstance(values, dict) or not isinstance(values.get('request_digest'), str)
            or not values['request_digest'].strip() or not isinstance(values.get('reason'), str)
            or not values['reason'].strip() or not isinstance(values.get('finance_data'), str)):
        return False
    try: payload = json.loads(values['finance_data'])
    except (TypeError, ValueError): return False
    return (isinstance(payload, dict) and type(payload.get('format_version')) is int
            and payload['format_version'] == 1 and payload.get('protocol') == 'procurement_settlement_v1'
            and isinstance(payload.get('record_ids'), list) and isinstance(payload.get('fact_refs'), list)
            and bool(payload['record_ids'] or payload['fact_refs']) and isinstance(payload.get('data'), dict)
            and bool(payload['data']))


def procurement_purpose_source(document):
    """Reserved source identity in bounded current/history/approval slots."""
    if not isinstance(document, dict):
        return False
    if any(document.get(key) in PROCUREMENT_PURPOSE_SOURCES
           for key in ('key', 'schema_key', 'object_key') if isinstance(document.get(key), str)):
        return True
    return any(procurement_purpose_source(document.get(key)) for key in
               ('schema_snapshot', 'definition_snapshot', 'context', 'record', 'snapshot'))


def procurement_purpose_protocol(values):
    """Full typed source schema after its current object identity is removed.

    Do not infer new runtime semantics from a protocol marker in user prose.
    This startup fence recognizes persisted source structure, not financial
    validity or authorization to execute a correction.
    """
    if not procurement_settlement_protocol(values):
        return False
    payload = json.loads(values['finance_data'])
    if set(payload) != {'format_version', 'protocol', 'record_ids', 'fact_refs', 'data'}:
        return False
    records, facts, data = payload['record_ids'], payload['fact_refs'], payload['data']
    if (any(not isinstance(value, str) or not value for value in records)
            or len(set(records)) != len(records)
            or any(not isinstance(value, dict) or set(value) != {'kind', 'id'}
                   or not isinstance(value['kind'], str) or not value['kind'].startswith('enterprise_')
                   or not isinstance(value['id'], str) or not value['id'] for value in facts)):
        return False
    return (data.get('payload_type') == PROCUREMENT_PURPOSE_PAYLOAD_TYPE
            and isinstance(data.get('expected_state_digest'), str) and bool(data['expected_state_digest'].strip())
            and isinstance(data.get('targets'), list) and bool(data['targets'])
            and all(isinstance(target, dict) and isinstance(target.get('operation'), str) and target['operation'] in {
                'request_settlement_reverse', 'paid_advance_transfer_inverse', 'unpaid_advance_transfer_inverse',
            } for target in data['targets']))


def supplier_governance_source(document):
    """Reserved identities in bounded current, migrated and approval slots."""
    if not isinstance(document, dict):
        return False
    if any(isinstance(document.get(key), str) and document[key] in SUPPLIER_GOVERNANCE_SOURCES
           for key in ('key', 'schema_key', 'object_key')):
        return True
    return any(supplier_governance_source(document.get(key)) for key in
               ('schema_snapshot', 'definition_snapshot', 'context', 'record', 'snapshot'))


def _supplier_request_operation(request):
    if not isinstance(request, dict) or set(request) != {
        'anchor_id', 'version', 'scope', 'reason', 'idempotency_key', 'data', 'extra_values',
    }:
        return None
    if (request['scope'] not in ('private', 'team') or not isinstance(request['extra_values'], dict)
            or any(not isinstance(request[key], str) or not request[key].strip()
                   for key in ('reason', 'idempotency_key'))):
        return None
    anchor, version = request['anchor_id'], request['version']
    if not (anchor is None and version is None or isinstance(anchor, str) and bool(anchor.strip())
            and type(version) is int and version >= 1):
        return None
    data = request['data']
    if not isinstance(data, dict) or not isinstance(data.get('operation'), str):
        return None
    operation = data['operation']
    fields = SUPPLIER_GOVERNANCE_REQUEST_FIELDS.get(operation)
    if fields is None:
        return None
    required, optional = set(fields[0].split()), set(fields[1].split())
    if not required <= set(data) or set(data) - (required | optional | {'operation'}):
        return None
    list_fields = {'allowed_grades', 'required_qualification_types', 'reviewer_user_ids', 'policy_ids',
                   'aliases', 'qualification_ids', 'delivery_regions'}
    for key, value in data.items():
        if value is None and key in optional:
            continue
        if key == 'enabled':
            if type(value) is not bool:
                return None
        elif key in list_fields:
            if (not isinstance(value, list) or key in required and not value
                    or any(not isinstance(item, str) or not item.strip() for item in value)
                    or key != 'aliases' and len(set(value)) != len(value)):
                return None
        elif key == 'limits':
            if (not isinstance(value, list) or any(not isinstance(item, dict)
                    or set(item) != {'operation', 'currency', 'maximum_amount'}
                    or any(not isinstance(v, str) or not v.strip() for v in item.values()) for item in value)):
                return None
        elif not isinstance(value, str) or not value.strip():
            return None
    return operation


def supplier_governance_protocol(values):
    """Recognize complete generated structure, not prose or business authority."""
    if (not isinstance(values, dict) or any(not isinstance(values.get(key), str)
            or not values[key].strip() for key in ('supplier_data', 'reason', 'request_digest'))):
        return False
    try:
        payload = json.loads(values['supplier_data'])
    except (TypeError, ValueError):
        return False
    if (not isinstance(payload, dict) or set(payload) != {'format_version', 'protocol', 'record_ids', 'fact_refs', 'data'}
            or type(payload['format_version']) is not int or payload['format_version'] != 1
            or payload['protocol'] != 'supplier_governance_v1'):
        return False
    records, facts, data = payload['record_ids'], payload['fact_refs'], payload['data']
    if (not isinstance(records, list) or not isinstance(facts, list) or not (records or facts)
            or any(not isinstance(item, str) or not item.strip() for item in records)
            or len(set(records)) != len(records)
            or any(not isinstance(item, dict) or set(item) != {'kind', 'id'}
                   or not isinstance(item['kind'], str) or not item['kind'].startswith('enterprise_')
                   or not isinstance(item['id'], str) or not item['id'].strip() for item in facts)
            or not isinstance(data, dict) or set(data) != {'payload_type', 'request', 'display'}
            or not isinstance(data['display'], dict)):
        return False
    operation = _supplier_request_operation(data['request'])
    return bool(operation and data['payload_type'] == operation + '_v1'
                and operation in SUPPLIER_GOVERNANCE_OPERATION_SOURCES
                and data['request']['reason'] == values['reason'])


def supplier_governance_history(document):
    """Inspect only reserved historical value/snapshot containers after migration."""
    if not isinstance(document, dict):
        return False
    if supplier_governance_protocol(document.get('values')) or supplier_governance_protocol(document.get('snapshot')):
        return True
    return any(supplier_governance_history(document.get(key)) for key in
               ('schema_snapshot', 'definition_snapshot', 'context', 'record', 'snapshot'))


def _supplier_basis_identifier(value):
    return (isinstance(value, str) and 1 <= len(value) <= 160
            and not any(character.isspace() for character in value))


def supplier_issue_basis(value, supplier_id, purchase_ids):
    """Standalone mirror of the typed issue-basis shape, not authority proof."""
    if (not isinstance(value, dict) or set(value) != {
            'format_version', 'protocol', 'supplier_id', 'scopes', 'origin_mappings',
        } or type(value['format_version']) is not int or value['format_version'] != 1
            or value['protocol'] != 'supplier_governance_issue_basis_v1'
            or not _supplier_basis_identifier(value['supplier_id']) or value['supplier_id'] != supplier_id
            or not isinstance(purchase_ids, (list, set)) or not purchase_ids
            or any(not _supplier_basis_identifier(identifier) for identifier in purchase_ids)):
        return False
    scopes, origins = value['scopes'], value['origin_mappings']
    if (not isinstance(scopes, list) or len(scopes) > 1000
            or not isinstance(origins, list) or not 1 <= len(origins) <= 1000):
        return False
    fields = {'scope_key', 'policy_id', 'admission_id'}
    if any(not isinstance(scope, dict) or set(scope) != fields
           or any(not _supplier_basis_identifier(item) for item in scope.values()) for scope in scopes):
        return False
    if len({scope['scope_key'] for scope in scopes}) != len(scopes):
        return False
    actual, seen = set(), set()
    for origin in origins:
        if (not isinstance(origin, dict) or set(origin) != fields | {'purchase_id', 'mapping_id'}
                or not _supplier_basis_identifier(origin['purchase_id']) or origin['purchase_id'] in seen):
            return False
        seen.add(origin['purchase_id'])
        authority = [origin[key] for key in ('mapping_id', 'scope_key', 'policy_id', 'admission_id')]
        if all(item is None for item in authority):
            continue
        if any(not _supplier_basis_identifier(item) for item in authority):
            return False
        actual.add(tuple(origin[key] for key in ('scope_key', 'policy_id', 'admission_id')))
    declared = {tuple(scope[key] for key in ('scope_key', 'policy_id', 'admission_id')) for scope in scopes}
    return seen == set(purchase_ids) and declared == actual


def supplier_issue_carrier(document, kind):
    """New fields in old L/M fact kinds require SUP without expanding old vocab."""
    if not isinstance(document, dict):
        return False
    if kind == 'enterprise_purchase_order_issues':
        purchases = [document.get('purchase_id')]
    elif kind == 'enterprise_procurement_lot_order_issues':
        lines = document.get('lines')
        if not isinstance(lines, list) or not lines or any(not isinstance(line, dict) for line in lines):
            return False
        purchases = [line.get('purchase_id') for line in lines]
    else:
        return False
    return supplier_issue_basis(document.get('supplier_governance_basis'), document.get('supplier_id'), purchases)


def supplier_issue_source_marker(document):
    """Only the server metadata slot, never a values/prose lookalike, is a lock."""
    if not isinstance(document, dict) or not isinstance(document.get('domain_locks'), dict):
        return False
    marker = document['domain_locks'].get('supplier_governance_issue_basis')
    return (isinstance(marker, dict) and set(marker) == {'required', 'issue_id', 'basis_digest'}
            and marker['required'] is True and _supplier_basis_identifier(marker['issue_id'])
            and isinstance(marker['basis_digest'], str)
            and re.fullmatch('[0-9a-f]{64}', marker['basis_digest']) is not None)


def database_capabilities(connection):
    required_work_items = work_items_database_capabilities(connection)
    required_work_views = work_views_database_capabilities(connection)
    required_workforce = workforce_privacy_database_capabilities(connection)
    required = required_capabilities(connection.execute("SELECT data FROM documents WHERE kind='member_states'"))
    # Domain facts survive reversals and corrections. Presence of even one fact
    # requires code that understands its immutable references and ACL projection.
    # These literals come only from the fixed gate vocabulary, never database or
    # manifest input. Literal SQL also works with both raw database drivers.
    known_kinds = ",".join("'" + kind + "'" for kind in sorted(set().union(*FACT_CAPABILITIES.values())))
    kinds = {row[0] for row in connection.execute(
        "SELECT DISTINCT kind FROM documents WHERE kind IN (" + known_kinds + ")")}
    required.update(capability for capability, facts in FACT_CAPABILITIES.items() if kinds & facts)
    # Any task-derived kind can carry storage-owned protection tags. Do not use
    # a static role/kind whitelist or traverse values, tool arguments or prose.
    for row in connection.execute("SELECT kind,data FROM documents"):
        document = json.loads(row[1])
        if workforce_privacy_document(row[0], document):
            required.add(WORKFORCE_PRIVACY_CAPABILITY)
        if enterprise_tool_bridge_document(row[0], document):
            required.add(ENTERPRISE_TOOL_BRIDGE_CAPABILITY)
        required.update(proposal_document_capabilities(row[0], document))
    required.update(required_work_items)
    required.update(required_work_views)
    required.update(required_workforce)
    for row in connection.execute("SELECT DISTINCT event_type FROM events"):
        if isinstance(row[0], str) and row[0].startswith("enterprise.work_item."):
            required.add(WORK_ITEMS_CAPABILITY)
        required.update(proposal_event_capabilities(row[0]))
    # Protected events survive deleted task/delegation documents. Their exact
    # top-level server marker still requires the current read-authorization code.
    if ENTERPRISE_TOOL_BRIDGE_CAPABILITY not in required:
        for row in connection.execute("SELECT payload FROM events"):
            if enterprise_tool_bridge_event(json.loads(row[0])):
                required.add(ENTERPRISE_TOOL_BRIDGE_CAPABILITY)
                break
    for row in connection.execute("SELECT kind,data FROM documents WHERE kind IN ("
            "'enterprise_purchase_order_issues','enterprise_procurement_lot_order_issues')"):
        if supplier_issue_carrier(json.loads(row[1]), row[0]):
            required.add(SUPPLIER_GOVERNANCE_CAPABILITY)
    for row in connection.execute("SELECT data FROM documents WHERE kind='enterprise_records'"):
        if supplier_issue_source_marker(json.loads(row[0])):
            required.add(SUPPLIER_GOVERNANCE_CAPABILITY)
    # Pointer commands cannot be replayed by the original procurement release.
    # Source revisions and process snapshots are user/source values, not command
    # persistence slots. A nested/prose marker there carries no runtime meaning.
    for row in connection.execute("SELECT data FROM documents WHERE kind='enterprise_procurement_operation_commands'"):
        command = json.loads(row[0])
        if type(command.get("format_version")) is int and command["format_version"] == 2:
            required.add(PROCUREMENT_COMMAND_POINTER_CAPABILITY)
            break
    source_kinds = ("'enterprise_schemas','enterprise_schema_versions','enterprise_records',"
                    "'enterprise_record_revisions','enterprise_processes'")
    for row in connection.execute("SELECT data FROM documents WHERE kind IN (" + source_kinds + ")"):
        document = json.loads(row[0])
        if review_source(document):
            required.add("enterprise-project-review-v1")
        if procurement_operations_source(document):
            required.add("enterprise-procurement-operations-v1")
        if procurement_sourcing_source(document):
            required.add(PROCUREMENT_SOURCING_CAPABILITY)
        if procurement_planning_source(document):
            required.add(PROCUREMENT_PLANNING_CAPABILITY)
        if procurement_settlement_source(document):
            required.add(PROCUREMENT_SETTLEMENT_CAPABILITY)
        if procurement_purpose_source(document):
            required.add(PROCUREMENT_PURPOSE_CAPABILITY)
        if supplier_governance_source(document) or supplier_governance_history(document):
            required.add(SUPPLIER_GOVERNANCE_CAPABILITY)
        # A current orphaned record is as durable as a revision or completed
        # process. Only the exact new typed protocol warrants both capabilities.
        if procurement_purpose_protocol(document.get('values')):
            required.update({PROCUREMENT_SETTLEMENT_CAPABILITY, PROCUREMENT_PURPOSE_CAPABILITY})
    for row in connection.execute("SELECT data FROM documents WHERE kind='enterprise_record_revisions'"):
        document = json.loads(row[0])
        if review_revision(document):
            required.add("enterprise-project-review-v1")
        if procurement_operations_protocol(document.get("values")):
            required.add("enterprise-procurement-operations-v1")
        if procurement_sourcing_protocol(document.get("values")):
            required.add(PROCUREMENT_SOURCING_CAPABILITY)
        if procurement_planning_protocol(document.get("values")):
            required.add(PROCUREMENT_PLANNING_CAPABILITY)
        if procurement_settlement_protocol(document.get('values')):
            required.add(PROCUREMENT_SETTLEMENT_CAPABILITY)
        if procurement_purpose_protocol(document.get('values')):
            required.add(PROCUREMENT_PURPOSE_CAPABILITY)
    for row in connection.execute("SELECT data FROM documents WHERE kind='enterprise_processes'"):
        snapshot = json.loads(row[0]).get("snapshot")
        if procurement_operations_protocol(snapshot):
            required.add("enterprise-procurement-operations-v1")
        if procurement_sourcing_protocol(snapshot):
            required.add(PROCUREMENT_SOURCING_CAPABILITY)
        if procurement_planning_protocol(snapshot):
            required.add(PROCUREMENT_PLANNING_CAPABILITY)
        if procurement_settlement_protocol(snapshot):
            required.add(PROCUREMENT_SETTLEMENT_CAPABILITY)
        if procurement_purpose_protocol(snapshot):
            required.add(PROCUREMENT_PURPOSE_CAPABILITY)
    # Project funding reuses procurement's reservation ledger. Released funding
    # and absorbed purchases retain their structure and still fence old code.
    for row in connection.execute("SELECT data FROM documents WHERE kind='enterprise_budget_reservations'"):
        reservation = json.loads(row[0])
        if (reservation.get("source_kind") in {"project_allocation", "project_purchase"}
                or reservation.get("parent_project_id") is not None):
            required.add("enterprise-project-cost-v1")
            break
    for row in connection.execute("SELECT data FROM documents WHERE kind IN ("
            "'enterprise_schemas','enterprise_schema_versions','enterprise_records','enterprise_processes')"):
        document = json.loads(row[0])
        fields = document.get("fields", document.get("schema_snapshot", []))
        if isinstance(fields, dict):
            fields = fields.get("fields", [])
        if isinstance(fields, list) and any(isinstance(field, dict) and field.get("type") == "decimal" for field in fields):
            required.add("enterprise-decimal-v1")
            break
    return required


def capability_list(value):
    if (not isinstance(value, list)
            or any(not isinstance(item, str) or not item or item != item.strip() for item in value)
            or len(value) != len(set(value))):
        raise ValueError("运行能力清单须为无重复的非空名称字符串数组。")
    return set(value)


def declared_capabilities(manifest_path):
    manifest_path = Path(manifest_path).resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("发布能力清单须为JSON对象。")  # noqa: TRY004 - gate errors are user-facing validation failures
    declared = capability_list(manifest.get("capabilities", []))
    relative = "hive/runtime_contract.json"
    source = manifest_path.parent / relative
    files = manifest.get("files", {})
    if not isinstance(files, dict):
        raise ValueError("运行能力声明缺少固定发布摘要证明。")  # noqa: TRY004 - same validation boundary
    if declared or relative in files or source.exists():
        expected = files.get(relative)
        if (not source.is_file() or not source.resolve().is_relative_to(manifest_path.parent)
                or not isinstance(expected, str) or hashlib.sha256(source.read_bytes()).hexdigest() != expected):
            raise ValueError("运行能力声明缺少固定发布摘要证明。")
        contract = json.loads(source.read_text(encoding="utf-8"))
        if not isinstance(contract, dict) or "capabilities" not in contract:
            raise ValueError("运行能力清单须显式声明capabilities数组。")
        if declared != capability_list(contract["capabilities"]):
            raise ValueError("发布清单与运行能力声明不一致。")
    return declared


def check_compatibility(manifest_path, data_dir, database_url=None):
    declared = declared_capabilities(manifest_path)
    if database_url:
        import psycopg

        with psycopg.connect(database_url) as connection:
            connection.execute("SET TRANSACTION READ ONLY")
            required = database_capabilities(connection)
    else:
        database = Path(data_dir).resolve() / "hive.db"
        with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as connection:
            required = database_capabilities(connection)
    missing = required - declared
    if missing:
        raise ValueError("目标版本不能处理现有数据库状态，缺少能力：" + ", ".join(sorted(missing)) + "；拒绝回滚以免绕过账号或业务事实保护。")
    return {"compatible": True, "required_capabilities": sorted(required), "declared_capabilities": sorted(declared)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--data-dir", required=True)
    arguments = parser.parse_args()
    try:
        result = check_compatibility(arguments.manifest, arguments.data_dir, os.environ.get("HIVE_DATABASE_URL"))
    except Exception as error:  # noqa: BLE001 - never print connection URLs or driver exception details
        raise SystemExit(str(error) if isinstance(error, ValueError) else "无法只读核验数据库与目标发布的兼容性。") from None
    print(json.dumps(result))
