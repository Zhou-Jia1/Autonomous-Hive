"""Amounts remain exact for any split including single-cent credits."""
from random import Random

from hive.platform_v1.finance import cents
from hive.platform_v1.finance_ledger import _money
from hive.platform_v1.return_allocations import credit_amounts


def test_credit_balances_compose_across_many_splits():
    rng = Random(817)
    for _ in range(400):
        total = rng.randint(1, 999999)
        tax = rng.randint(0, total)
        paid = rng.randint(0, total)
        opened, collected = total-paid, paid
        credited = allocated_tax = released = offset = 0
        while credited != total:
            amount = rng.randint(1, total-credited)
            invoice = {"total": _money(total), "tax": _money(tax), "paid_amount": _money(paid),
                       "open_amount": _money(opened), "credited_amount": _money(credited)}
            result = credit_amounts(invoice, amount)
            assert cents(result["net"], "net") + cents(result["tax"], "tax") == amount
            assert cents(result["offset"], "offset") + cents(result["released"], "released") == amount
            allocated_tax += cents(result["tax"], "tax")
            released += cents(result["released"], "released")
            offset += cents(result["offset"], "offset")
            paid, opened = collected - released, total - collected - offset
            credited += amount
        assert (allocated_tax, paid, opened, released, offset) == (tax, 0, 0, collected, total-collected)

