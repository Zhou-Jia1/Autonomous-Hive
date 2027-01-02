"""Pure complete-candidate equations; real ledger cases are tested separately."""
from decimal import Decimal as D

import pytest

from hive.enterprise.procurement_financial_floor import evaluate_components
from hive.store import ConflictError


def candidate(cost, debt, coverage, cap='200'):
    scope = ('purchase', 'allocation')
    return evaluate_components({'cost': {'scope': scope, 'amount': D(cost), 'currency': 'CNY'}},
        {('payable', 'net'): {'scope': scope, 'amount': D(debt), 'currency': 'CNY'}},
        [{'cost_entry_id': 'cost', 'payable_id': 'payable', 'debt_component_id': 'net', 'amount': D(coverage)}],
        [], {scope: D(cap)})[scope]


@pytest.mark.parametrize('cost,debt,coverage,total', [
    ('200', '200', '200', '200'), ('150', '200', '150', '200'),
    ('200', '150', '150', '200'), ('0', '200', '0', '200'),
    ('150', '150', '150', '150'),
])
def test_only_explicit_component_coverage_removes_economic_overlap(cost, debt, coverage, total):
    assert candidate(cost, debt, coverage)['F'] == D(total)


@pytest.mark.parametrize('cost,debt,coverage', [('150', '200', '200'), ('200', '150', '200'), ('200', '200', '0')])
def test_stale_coverage_and_uncovered_double_exposure_are_rejected(cost, debt, coverage):
    with pytest.raises(ConflictError):
        candidate(cost, debt, coverage)


def test_two_debt_components_cannot_each_cover_the_whole_cost():
    scope = ('p', None)
    with pytest.raises(ConflictError, match='净成本'):
        evaluate_components({'c': {'scope': scope, 'amount': D('100'), 'currency': 'CNY'}},
            {(name, 'net'): {'scope': scope, 'amount': D('100'), 'currency': 'CNY'} for name in ['a', 'b']},
            [{'cost_entry_id': 'c', 'payable_id': name, 'debt_component_id': 'net', 'amount': D('100')}
             for name in ['a', 'b']], [], {scope: D('200')})


def test_large_exact_cent_is_preserved_when_subtracting_overlap():
    amount = '9000000000000000000000000000000000000000000000000000.01'
    assert candidate(amount, amount, amount, amount)['F'] == D(amount)
