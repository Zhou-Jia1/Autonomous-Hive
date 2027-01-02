"""Prove exact split value and physical attribution independently from GL settings."""
from decimal import Decimal, localcontext
from random import Random

from hive.platform_v1.lot_cost import Piece
from test_platform_business_purchasing import GR
from test_platform_fulfillment import fulfillment_company, incoming, order
from test_platform_receivables import deliver


def test_cent_conservation_even_at_low_decimal_precision():
    rng = Random(291)
    for _ in range(200):
        count = rng.randint(2, 40)
        qty = Decimal(count) / 10000
        total = rng.randint(1, 10 ** 22)
        pieces = [Piece("r", "l", Decimal(i) / 10000, Decimal(i + 1) / 10000, qty) for i in range(count)]
        with localcontext() as math:
            math.prec = 6
            assert sum(p.value(total) for p in pieces) == total
            assert all(p.value(total) >= 0 for p in pieces)


def exercise_lot(co):
    first = incoming(co, "L", "2")
    second = incoming(co, "L", "3")
    deliver(co, order(co, ("1", "5")))
    bad = co.action("warehouse", GR, first, "reverse", reason="不能借用同批次新到货", confirm=True, status=409)
    assert bad["error"]["code"] == "RECEIPT_CONSUMED"
    assert co.stock("L")[0]["available"] == "4"
    good = co.action("warehouse", GR, second, "reverse", reason="撤销未用收货", confirm=True)
    assert good["state"] == "reversed" and co.stock("L")[0]["available"] == "1"


def test_same_lot_distinct_origins(tmp_path):
    with fulfillment_company(tmp_path) as co:
        exercise_lot(co)

