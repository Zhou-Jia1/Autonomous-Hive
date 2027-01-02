"""Versioned fact/source vocabulary for procurement finance, separate from AR."""

PROTOCOL = 'procurement_settlement_v1'
CAPABILITY = 'enterprise-procurement-settlement-v1'
PREFIX = '/api/enterprise/procurement-settlement'

BUYERS = 'enterprise_finance_buyer_entities'
SUPPLIER_PROFILES = 'enterprise_supplier_finance_profiles'
FINANCE_SECRETS = 'enterprise_supplier_account_secrets'
ACCOUNTS = 'enterprise_supplier_account_activations'
ACCOUNT_HEADS = 'enterprise_supplier_account_heads'
INVOICES = 'enterprise_purchase_invoice_registrations'
INVOICE_IDENTITIES = 'enterprise_purchase_invoice_identity_heads'
INVOICE_CANDIDATES = 'enterprise_purchase_invoice_duplicate_candidates'
MATCH_BATCHES = 'enterprise_purchase_invoice_match_batches'
INVOICE_MATCHES = 'enterprise_purchase_invoice_matches'
MATCH_REVERSALS = 'enterprise_purchase_invoice_match_reversals'
ECONOMIC_LINES = 'enterprise_purchase_order_economic_lines'
CAPACITIES = 'enterprise_purchase_invoice_capacity_events'
CAPACITY_HEADS = 'enterprise_purchase_invoice_capacity_heads'
CAPACITY_USES = 'enterprise_purchase_invoice_capacity_uses'
LEGACY_LINKS = 'enterprise_purchase_legacy_receipt_links'
COVERAGE_TRANSFERS = 'enterprise_purchase_invoice_coverage_transfers'
PAYABLES = 'enterprise_payable_recognitions'
PAYABLE_ADJUSTMENTS = 'enterprise_payable_adjustments'
COVERAGES = 'enterprise_purchase_economic_cost_coverages'
COVERAGE_RELEASES = 'enterprise_purchase_economic_coverage_releases'
COVERAGE_RESTORES = 'enterprise_purchase_economic_coverage_restores'
SCHEDULES = 'enterprise_payable_schedules'
SCHEDULE_HEADS = 'enterprise_payable_schedule_heads'
PAYMENT_REQUESTS = 'enterprise_payable_payment_requests'
PAYMENT_RESERVATIONS = 'enterprise_payable_payment_reservations'
RESERVATION_RELEASES = 'enterprise_payable_payment_reservation_releases'
PAYMENT_EVENTS = 'enterprise_payable_payment_events'
PAYMENT_EVENT_HEADS = 'enterprise_payable_payment_event_heads'
PAYMENT_ALIAS_HEADS = 'enterprise_payable_payment_alias_heads'
PAYMENT_PRINCIPAL_BASES = 'enterprise_payable_payment_principal_bases'
PAYMENT_CASE_WATCHES = 'enterprise_payable_payment_case_watches'
PAYMENT_ALIASES = 'enterprise_payable_payment_alias_bindings'
PAYMENT_OBSERVATIONS = 'enterprise_payable_payment_observations'
PAYMENT_MATCHES = 'enterprise_payable_settlement_matches'
PAYMENT_MATCH_REVERSALS = 'enterprise_payable_settlement_reversals'
PAYMENT_IDENTITIES_CORRECTED = 'enterprise_payable_payment_identity_corrections'
PAYMENT_INTENTS = 'enterprise_payable_payment_intents'
INTENT_OBSERVATIONS = 'enterprise_payable_execution_observations'
ADVANCES = 'enterprise_payable_advance_obligations'
ADVANCE_TRANSFERS = 'enterprise_payable_advance_transfers'
CASES = 'enterprise_procurement_settlement_cases'
CASE_ACTIONS = 'enterprise_procurement_settlement_case_actions'
ACCOUNTING_OBSERVATIONS = 'enterprise_payable_accounting_observations'
COMMANDS = 'enterprise_procurement_settlement_commands'

SOURCE_KEYS = {
    'buyer_finance_profile', 'supplier_finance_profile', 'supplier_account_change',
    'purchase_invoice_source', 'purchase_invoice_match_source', 'purchase_legacy_receipt_link',
    'purchase_economic_coverage_source', 'order_invoice_capacity_change_source',
    'payable_payment_plan_source', 'purchase_payment_request_source',
    'purchase_payment_evidence_source', 'purchase_settlement_match_source',
    'purchase_settlement_correction_source', 'payment_identity_correction_source',
    'purchase_advance_source',
}

FACT_KINDS = {
    BUYERS, SUPPLIER_PROFILES, FINANCE_SECRETS, ACCOUNTS, ACCOUNT_HEADS,
    INVOICES, INVOICE_IDENTITIES, INVOICE_CANDIDATES, MATCH_BATCHES, INVOICE_MATCHES, MATCH_REVERSALS, ECONOMIC_LINES,
    CAPACITIES, CAPACITY_HEADS, CAPACITY_USES, LEGACY_LINKS, COVERAGE_TRANSFERS, PAYABLES, PAYABLE_ADJUSTMENTS,
    COVERAGES, COVERAGE_RELEASES, COVERAGE_RESTORES, SCHEDULES, SCHEDULE_HEADS,
    PAYMENT_REQUESTS, PAYMENT_RESERVATIONS, RESERVATION_RELEASES, PAYMENT_EVENTS,
    PAYMENT_EVENT_HEADS, PAYMENT_ALIAS_HEADS, PAYMENT_PRINCIPAL_BASES, PAYMENT_CASE_WATCHES,
    PAYMENT_ALIASES, PAYMENT_OBSERVATIONS, PAYMENT_MATCHES, PAYMENT_MATCH_REVERSALS,
    PAYMENT_IDENTITIES_CORRECTED, PAYMENT_INTENTS, INTENT_OBSERVATIONS,
    ADVANCES, ADVANCE_TRANSFERS, CASES, CASE_ACTIONS, ACCOUNTING_OBSERVATIONS, COMMANDS,
}

# Only committed domain facts discover financial dependencies from an origin.
# A private, unapplied proposal must never change the public origin's closure.
DISCOVERY_KINDS = {
    INVOICE_MATCHES, COVERAGE_TRANSFERS, PAYABLES, PAYABLE_ADJUSTMENTS, COVERAGES, COVERAGE_RELEASES,
    COVERAGE_RESTORES, PAYMENT_RESERVATIONS, PAYMENT_EVENTS, PAYMENT_MATCHES,
    PAYMENT_MATCH_REVERSALS, PAYMENT_INTENTS, ADVANCES, ADVANCE_TRANSFERS,
}
