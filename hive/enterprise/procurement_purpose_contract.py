"""New purpose correction vocabulary; explicitly fenced from the N4 protocol."""

from hive.enterprise.procurement_finance_contract import PREFIX, PROTOCOL

CAPABILITY = 'enterprise-procurement-purpose-corrections-v1'
SOURCE_KEY = 'purchase_purpose_correction_source'
SOURCE_KEYS = {SOURCE_KEY}
ENDPOINT = PREFIX + '/purpose-corrections'
PAYLOAD_TYPE = 'payment_purpose_correction_v1'

RESERVATION_RESTORES = 'enterprise_payable_reservation_restores'
ADVANCE_TRANSFER_INVERSES = 'enterprise_payable_advance_transfer_inverses'
PURPOSE_CORRECTIONS = 'enterprise_payable_purpose_correction_batches'
FACT_KINDS = {RESERVATION_RESTORES, ADVANCE_TRANSFER_INVERSES, PURPOSE_CORRECTIONS}

OPERATIONS = {
    'request_settlement_reverse',
    'paid_advance_transfer_inverse',
    'unpaid_advance_transfer_inverse',
}

# The shared finance_data envelope keeps PROTOCOL. The distinct source identity,
# payload_type and mandatory new runtime capability fence the new semantics.
ENVELOPE_PROTOCOL = PROTOCOL
