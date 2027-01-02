import hashlib
import io
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from hive.api import create_app
from hive.auth import Auth
from hive.enterprise.materials import MATERIALS, RecordMaterials
from hive.enterprise.permissions import AccessPolicy
from hive.enterprise.records import RECORDS, RecordService
from hive.store import AccessError, ConflictError, NotFoundError


@pytest.fixture
def documents(environment):
    store, owner, *_ = environment
    auth = Auth(store)
    member, _ = auth.register("material-member@test.local", "material test password", "成员", invite_token=auth.invite(owner))
    service = RecordService(store)
    service.publish_schema(owner, {"key": "delivery_case", "name": "业务资料", "fields": [
        {"key": "name", "label": "名称", "required": True}, {"key": "secret", "label": "受限信息"}]})
    record = service.create(member, {"object_key": "delivery_case", "title": "测试交付", "scope": "team",
                                     "values": {"name": "成果", "secret": "受限"}})
    return store, owner, member, service, record, RecordMaterials(store)


def upload(case, *, key="first", payload=b"immutable deliverable", name="成果.txt", version=None, user=None):
    _, _, person, _, record, materials = case
    return materials.upload(user or person, record["id"], version or record["version"], key, name, io.BytesIO(payload))


def test_real_file_upload_is_versioned_hashed_and_downloadable_without_internal_pointers(documents):
    store, _, user, records, record, materials = documents
    result = upload(documents)
    material = result["material"]
    assert material["bytes"] == 21 and material["sha256"] == hashlib.sha256(b"immutable deliverable").hexdigest()
    assert result["record"]["version"] == record["version"] + 1 and result["record"]["has_materials"]
    assert "material_ids" not in result["record"]
    assert not {"file_id", "upload_fingerprint", "idempotency_key"} & set(material)
    assert materials.list(user, record["id"]) == [material]
    assert materials.verify(user, material["id"])["record_id"] == record["id"]
    _, path = materials.download(user, material["id"])
    assert path.read_bytes() == b"immutable deliverable"
    assert records.history(user, record["id"])[-1]["action"] == "material_added"
    assert len(store.list(MATERIALS, user)) == 1


def test_upload_response_loss_can_reconcile_after_approval_without_new_blob_or_version(documents):
    store, _, user, _, record, materials = documents
    first = upload(documents)
    approved = store.update(RECORDS, record["id"], user, {"status": "approved", "domain_locks": {"revenue_acceptance": "internal-id"}})
    status = materials.upload_status(user, record["id"], "first")
    assert status["found"] and status["material"] == first["material"] and status["record_version"] == approved["version"]
    second = upload(documents)
    assert second["replayed"] and second["material"] == first["material"]
    assert store.get(RECORDS, record["id"], user)["version"] == approved["version"]
    assert len(list(materials.directory.rglob("*.txt"))) == 1


def test_same_key_with_different_file_never_overwrites_winner(documents):
    _, _, user, _, _, materials = documents
    material = upload(documents)["material"]
    with pytest.raises(ConflictError):
        upload(documents, payload=b"replacement must not overwrite")
    assert materials.download(user, material["id"])[1].read_bytes() == b"immutable deliverable"
    assert len(list(materials.directory.rglob("*.txt"))) == 1


def test_stale_new_request_rolls_back_blob_and_metadata(documents):
    store, _, user, _, record, materials = documents
    upload(documents)
    with pytest.raises(ConflictError):
        upload(documents, key="stale-second")
    assert len(store.list(MATERIALS, user)) == 1 and len(list(materials.directory.rglob("*.txt"))) == 1
    assert not materials.upload_status(user, record["id"], "stale-second")["found"]


def test_concurrent_identical_uploads_converge_to_one_file(documents):
    _, _, user, _, record, materials = documents
    with ThreadPoolExecutor(max_workers=2) as pool:
        one, two = list(pool.map(lambda _: upload(documents), range(2)))
    assert one["material"]["id"] == two["material"]["id"] and {one["replayed"], two["replayed"]} == {False, True}
    assert len(materials.list(user, record["id"])) == 1 and len(list(materials.directory.rglob("*.txt"))) == 1


@pytest.mark.parametrize("name", ["../outside.txt", "nested/file.txt", "CON", "bad\rname.txt"])
def test_material_path_and_filename_cannot_escape_record(documents, name):
    with pytest.raises(ValueError):
        upload(documents, name=name)


def test_private_and_partial_field_audiences_cannot_read_business_files(documents):
    store, owner, user, records, _, materials = documents
    private = records.create(user, {"object_key": "delivery_case", "title": "私有资料", "values": {"name": "私有"}})
    material = materials.upload(user, private["id"], private["version"], "private", "私有.txt", io.BytesIO(b"private"))["material"]
    with pytest.raises(AccessError):
        materials.download(owner, material["id"])
    shared = upload(documents)["material"]
    AccessPolicy(store).save(owner, "delivery_case", {"version": 0, "fields": {"secret": {"read": [{"type": "admin"}]}}})
    with pytest.raises(AccessError):
        materials.list(user, documents[4]["id"])
    with pytest.raises(AccessError):
        materials.download(user, shared["id"])
    outsider, _ = Auth(store).register("material-outsider@test.local", "material test password", "外部")
    with pytest.raises(NotFoundError):
        materials.verify(outsider, shared["id"])


def test_original_file_tampering_is_rejected_before_acceptance_or_download(documents):
    _, _, user, _, _, materials = documents
    material = upload(documents)["material"]
    _, path = materials.download(user, material["id"])
    path.write_bytes(b"tampered original")
    with pytest.raises(ConflictError, match="校验"):
        materials.verify(user, material["id"])


def test_material_upload_requires_record_update_action_in_addition_to_domain(documents):
    store, owner, user, _, record, materials = documents
    AccessPolicy(store).save(owner, "delivery_case", {"version": 0, "actions": {"update": []}})
    with pytest.raises(AccessError):
        upload(documents)
    assert store.list(MATERIALS, user) == []
    assert store.get(RECORDS, record["id"], user)["version"] == record["version"]
    assert list(materials.directory.rglob("*.txt")) == []


def test_identity_revoked_after_stream_before_commit_leaves_no_material(documents):
    store, owner, user, _, record, materials = documents

    class StopsAfterRead(io.BytesIO):
        def read(self, *args):
            data = super().read(*args)
            if not data:
                Auth(store).set_member_status(owner, user.user_id, {"enabled": False, "version": 0, "reason": "上传时停用测试"})
            return data

    with pytest.raises(AccessError):
        materials.upload(user, record["id"], record["version"], "stop", "late.txt", StopsAfterRead(b"late"))
    assert store.system_query(MATERIALS, owner.tenant_id) == []
    assert list(materials.directory.rglob("*.txt")) == []


def test_history_failure_rolls_back_file_and_record_together(documents, monkeypatch):
    store, _, user, _, record, materials = documents

    def failed(*_):
        raise RuntimeError("injected audit failure")

    monkeypatch.setattr(materials.records, "_revision", failed)
    with pytest.raises(RuntimeError):
        upload(documents)
    assert store.get(RECORDS, record["id"], user)["version"] == record["version"]
    assert store.list(MATERIALS, user) == [] and list(materials.directory.rglob("*.txt")) == []


def test_http_material_upload_download_and_status_use_real_files(tmp_path):
    app = create_app(tmp_path, run_workers=False)
    with TestClient(app) as client:
        client.post("/api/auth/register", json={"email": "http-files@test.local", "password": "material test password", "name": "管理员"})
        client.post("/api/enterprise/schemas", json={"key": "files_case", "name": "业务资料", "fields": [{"key": "name", "label": "名称"}]})
        record = client.post("/api/enterprise/records", json={"object_key": "files_case", "title": "交付成果", "values": {"name": "文档"}}).json()
        response = client.post(f'/api/enterprise/records/{record["id"]}/materials', data={"version": record["version"], "idempotency_key": "http-upload"}, files={"file": ("成果.txt", b"actual uploaded bytes", "text/plain")})
        assert response.status_code == 200, response.text
        material = response.json()["material"]
        status = client.get("/api/enterprise/material-upload-status", params={"record_id": record["id"], "idempotency_key": "http-upload"})
        assert status.json()["found"] and status.json()["material"]["id"] == material["id"]
        downloaded = client.get(f'/api/enterprise/materials/{material["id"]}/download')
        assert downloaded.status_code == 200 and downloaded.content == b"actual uploaded bytes"
        assert "attachment" in downloaded.headers["Content-Disposition"]
