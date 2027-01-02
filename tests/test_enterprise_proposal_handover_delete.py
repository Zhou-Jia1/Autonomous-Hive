"""The actual owner cannot remove an authenticated append-only acceptance."""
import pytest
from test_enterprise_proposal_handover_acceptance import (  # noqa: F401
    config_case,
    decimal_case,
    decimal_pg_url,
    forbidden_model,
    one,
    path,
    preparation,
    prepare_case,
    prepared,
    request,
    stored,
    supplier_context,
    worker_case,
)
from test_enterprise_proposal_handover_acceptance import (
    handover_case as handover_fixture,
)

from hive.enterprise.proposal_handover_acceptance import ACCEPTANCES
from hive.store import AccessError

handover_case=handover_fixture


def deletion_evidence(c,identifier):
    with c.store._read_snapshot() as connection:
        events=[dict(row)for row in connection.execute(
            "SELECT * FROM events WHERE tenant_id=? AND source_kind=? AND source_id=? ORDER BY id",
            (c.user.tenant_id,ACCEPTANCES,identifier))]
        tombstones=[dict(row)for row in connection.execute(
            "SELECT * FROM document_tombstones WHERE tenant_id=? AND kind=? AND id=?",
            (c.user.tenant_id,ACCEPTANCES,identifier))]
    return {"row":stored(c,ACCEPTANCES,identifier),"events":events,"tombstones":tombstones}


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_case",["hybrid"],indirect=True)
async def test_actual_authenticated_acceptance_cannot_be_deleted_but_unrelated_owner_document_can(handover_case):
    c=handover_case
    response=c.client.post(path(c)+"/accept",json=request(c))
    assert response.status_code==200,response.text
    identifier=response.json()["acceptance_id"]
    original=deletion_evidence(c,identifier)
    with pytest.raises(AccessError):
        c.store.delete(ACCEPTANCES,identifier,c.user)
    assert deletion_evidence(c,identifier)==original
    assert c.client.get(path(c)).json()["accepted"]
    unrelated=c.store.create("handover_delete_unrelated",{"label":"本人普通非验收记录"},c.user,"private")
    deleted=c.store.delete(unrelated["kind"],unrelated["id"],c.user)
    assert deleted["id"]==unrelated["id"]
    with c.store._read_snapshot() as connection:
        assert connection.execute("SELECT id FROM documents WHERE kind=? AND id=? AND tenant_id=?",
            (unrelated["kind"],unrelated["id"],c.user.tenant_id)).fetchone() is None
    assert deletion_evidence(c,identifier)==original
