"""Immutable business-record files with parent ACL and upload reconciliation."""

from __future__ import annotations

import hashlib
import re
import uuid
from pathlib import Path
from typing import Annotated

from fastapi import Depends, File, Form, Query, UploadFile
from fastapi.responses import FileResponse

from hive.enterprise.records import RECORDS, RecordService, current_user, lock_key, stable_id
from hive.materials import filename, save_upload
from hive.store import AccessError, ConflictError, NotFoundError

MATERIALS = "enterprise_record_materials"
COLUMNS = "kind,id,tenant_id,owner_id,scope,task_id,data,version,created_at,updated_at"


class RecordMaterials:
    bridge_effects_protocol = "enterprise_tool_effects_v1"

    def __init__(self, store):
        self.store = store
        self.records = RecordService(store)
        self.directory = (Path(store.data_dir) / "enterprise-materials").resolve()

    @staticmethod
    def identifier(tenant_id, record_id, key):
        if not isinstance(key, str) or not key.strip() or len(key) > 160:
            raise ValueError("上传请求标识须为1至160个字符。")
        return stable_id(tenant_id, "enterprise-material", record_id, key)

    @staticmethod
    def public(material):
        return {key: material[key] for key in (
            "id", "record_id", "name", "sha256", "bytes", "scope", "owner_id", "version", "record_version", "created_at"
        )}

    def _raw(self, connection, tenant_id, material_id):
        row = connection.execute(
            f"SELECT {COLUMNS} FROM documents WHERE kind=? AND id=? AND tenant_id=?",
            (MATERIALS, material_id, tenant_id),
        ).fetchone()
        if row is None:
            raise NotFoundError("业务资料不存在。")
        return self.store._document(row)

    def _parent(self, connection, user, record_id, *, write=False):
        record = self.store._get(connection, RECORDS, record_id, user, write=write)
        self.records.policy.require(connection, user, record, "domain" if write else "read", full=True)
        if write:
            self.records.policy.require(connection, user, record, "update", full=True)
        return record

    def get_locked(self, connection, user, material_id):
        material = self._raw(connection, user.tenant_id, material_id)
        if not self.store._readable(material, user):
            raise AccessError("无权读取此业务资料。")
        record = self._parent(connection, user, material["record_id"])
        if material["scope"] != record["scope"] or (
            record["scope"] == "private" and material["owner_id"] != record["owner_id"]
        ):
            raise AccessError("资料与业务记录的可见范围不一致，请核对历史共享授权。")
        return material

    def _path(self, material):
        blob_id = material.get("file_id", "")
        if not isinstance(blob_id, str) or not re.fullmatch("[0-9a-f]{32}", blob_id):
            raise ConflictError("资料存储标识无效。")
        directory = (self.directory / material["tenant_id"] / material["record_id"] / blob_id).resolve()
        path = (directory / filename(material["name"])).resolve()
        if not directory.is_relative_to(self.directory) or not path.is_relative_to(directory) or not path.is_file():
            raise NotFoundError("业务资料文件不可用。")
        return path

    @staticmethod
    def _verify_bytes(material, path):
        digest, size = hashlib.sha256(), 0
        with path.open("rb") as source:
            while data := source.read(65536):
                digest.update(data)
                size += len(data)
        if size != material["bytes"] or digest.hexdigest() != material["sha256"]:
            raise ConflictError("业务资料内容校验失败，请核对原文件；不能把变更后的文件视为原成果。")

    def verify(self, user, material_id):
        with self.store._read_snapshot() as connection:
            material = self.get_locked(connection, user, material_id)
            record = self._parent(connection, user, material["record_id"])
            self.records._require_procurement_operation_refs(connection, user, record)
        self._verify_bytes(material, self._path(material))
        return material

    def download(self, user, material_id):
        material = self.verify(user, material_id)
        return self.public(material), self._path(material)

    def list(self, user, record_id):
        with self.store._read_snapshot() as connection:
            record = self._parent(connection, user, record_id)
            self.records._require_procurement_operation_refs(connection, user, record)
            rows = connection.execute(
                f"SELECT {COLUMNS} FROM documents WHERE kind=? AND tenant_id=? AND "
                + self.store._json_field("record_id") + "=? ORDER BY created_at,id",
                (MATERIALS, user.tenant_id, self.store._query_argument(record_id, True)),
            )
            result = []
            for row in rows:
                material = self.store._document(row)
                # The parent and original material audience both remain binding.
                if self.store._readable(material, user):
                    result.append(self.public(self.get_locked(connection, user, material["id"])))
            return result

    def upload_status(self, user, record_id, key):
        material_id = self.identifier(user.tenant_id, record_id, key)
        with self.store._read_snapshot() as connection:
            record = self._parent(connection, user, record_id)
            self.records._require_procurement_operation_refs(connection, user, record)
            try:
                material = self.get_locked(connection, user, material_id)
            except NotFoundError:
                material = None
            return {"found": material is not None, "material": self.public(material) if material else None,
                    "record_version": record["version"]}

    @staticmethod
    def _editable(record, version):
        if record["version"] != version:
            raise ConflictError("业务记录版本已变化，请刷新后再上传。")
        if record["status"] not in {"draft", "rejected"} or record.get("active_process_id") or record.get("domain_locks"):
            raise ConflictError("仅无活动流程和领域占用的草稿或驳回记录可新增资料，请在提交审批前上传。")

    def upload(self, user, record_id, version, key, name, stream):
        from hive.enterprise.tool_intents import admit_tool_effect, commit_tool_effect, tool_execution_origin
        from hive.enterprise.tool_read_access import authority_admission_guard

        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise ValueError("上传须指定当前业务版本。")
        material_id, name = self.identifier(user.tenant_id, record_id, key), filename(name)
        with self.store._read_snapshot() as connection:
            record = self._parent(connection, user, record_id, write=True)
            self.records._require_procurement_operation_refs(connection, user, record)
        blob_id = uuid.uuid4().hex
        path = (self.directory / user.tenant_id / record_id / blob_id / name).resolve()
        if not path.is_relative_to(self.directory):
            raise AccessError("业务资料路径越界。")
        metadata = save_upload(stream, path)
        committed, commit_attempted = False, False
        try:
            fingerprint = stable_id(record_id, version, name, metadata)
            with self.store._transaction() as connection:
                authority_admission_guard(self.store, connection, user.tenant_id)
                user = self.store._admit(connection, user)
                user = current_user(self.store, connection, user)
                user = admit_tool_effect(connection, self.store, user, action="materials.attach")
                lock_key(self.store, connection, material_id)
                record = self._parent(connection, user, record_id, write=True)
                self.records._require_procurement_operation_refs(connection, user, record)
                row = connection.execute(
                    f"SELECT {COLUMNS} FROM documents WHERE kind=? AND id=? AND tenant_id=?",
                    (MATERIALS, material_id, user.tenant_id),
                ).fetchone()
                if row:
                    material = self.get_locked(connection, user, material_id)
                    if material.get("upload_fingerprint") != fingerprint:
                        raise ConflictError("上传请求标识已用于不同的文件、名称或业务版本。")
                    commit_tool_effect(connection, self.store, user, action="materials.attach",
                        source_id=record_id, result_kind=MATERIALS, result_id=material["id"],
                        source_version=record["version"])
                    return {"material": self.public(material),
                            "record": self.records._present(self.records.policy.present(connection, user, record)),
                            "replayed": True}
                self._editable(record, version)
                execution_origin = tool_execution_origin(connection, self.store)
                material = self.store._create(connection, MATERIALS, {
                    "record_id": record_id, "name": name, "file_id": blob_id, **metadata,
                    "record_version": version + 1, "upload_fingerprint": fingerprint,
                    **({"execution_origin": execution_origin} if execution_origin is not None else {}),
                }, user, record["scope"], None, material_id)
                record = self.store._update(connection, record, user, {
                    "material_ids": [*record.get("material_ids", []), material_id],
                }, version)
                self.records._revision(connection, user, record, "material_added")
                commit_tool_effect(connection, self.store, user, action="materials.attach",
                    source_id=record_id, result_kind=MATERIALS, result_id=material["id"],
                    source_version=record["version"])
                result = {"material": self.public(material),
                          "record": self.records._present(self.records.policy.present(connection, user, record)),
                          "replayed": False}
                # Once the transaction body is complete, COMMIT or connection
                # cleanup can fail after persistence. Preserve the unique blob
                # until the original upload key resolves that uncertain outcome.
                commit_attempted = True
            committed = True
            return result
        finally:
            # Each attempt has its own blob directory. A failed/replayed attempt can
            # never overwrite or remove the immutable blob belonging to the winner.
            if not committed and not commit_attempted:
                path.unlink(missing_ok=True)


def install_record_material_routes(app, store, principal):
    service = RecordMaterials(store)

    @app.get("/api/enterprise/records/{record_id}/materials")
    def materials(record_id: str, user=Depends(principal)):
        return service.list(user, record_id)

    @app.post("/api/enterprise/records/{record_id}/materials")
    def upload(record_id: str, file: Annotated[UploadFile, File()], version: Annotated[int, Form(ge=1)],
               idempotency_key: Annotated[str, Form(min_length=1, max_length=160)], user=Depends(principal)):
        return service.upload(user, record_id, version, idempotency_key, file.filename, file.file)

    @app.get("/api/enterprise/material-upload-status")
    def status(record_id: str, idempotency_key: str = Query(min_length=1, max_length=160), user=Depends(principal)):
        return service.upload_status(user, record_id, idempotency_key)

    @app.get("/api/enterprise/materials/{material_id}/download")
    def download(material_id: str, user=Depends(principal)):
        material, path = service.download(user, material_id)
        return FileResponse(path, media_type="application/octet-stream", filename=material["name"])

    return service
