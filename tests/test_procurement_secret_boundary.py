"""HTTP validation must not echo malformed plaintext bank payloads."""
import pytest
from fastapi.testclient import TestClient

from hive.api import create_app


@pytest.mark.parametrize('invalid', [['9312345678901234'], {'raw_account': '9312345678901234'}])
def test_invalid_secret_request_never_echoes_raw_account(tmp_path, invalid):
    with TestClient(create_app(tmp_path, run_workers=False)) as client:
        registered = client.post('/api/auth/register', json={'email': 'secret-boundary@test.example',
            'password': 'Actual isolated validation password', 'name': '账户边界核对'})
        assert registered.status_code == 200
        response = client.post('/api/enterprise/procurement-settlement/accounts/secrets', json={
            'buyer_id': 'typed-id', 'supplier_profile_id': 'typed-supplier', 'account_holder': '合成主体',
            'account_number': invalid, 'bank_name': '合成银行', 'currency': 'CNY', 'idempotency_key': 'original-secret-key'})
        assert response.status_code == 422
        assert '9312345678901234' not in response.text
        assert 'input' not in response.text


def test_other_validation_keeps_existing_contract(tmp_path):
    with TestClient(create_app(tmp_path, run_workers=False)) as client:
        response = client.post('/api/auth/register', json={'email': 'user@test.example', 'password': 'short'})
        assert response.status_code == 422 and response.json()['detail'][0]['loc'] == ['body', 'password']
