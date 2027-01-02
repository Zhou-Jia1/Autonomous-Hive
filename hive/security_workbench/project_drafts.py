"""Private project briefs and receipt for checks performed solely on the supplied text."""

from urllib.parse import urlsplit
from typing import Literal

from pydantic import Field, StrictInt

from hive.store import NotFoundError

from .contracts import Contract, Target


COLLECTION = "security.project_drafts"


class DraftFields(Contract):
    name: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=10000)
    environment: Literal["authorized_http", "lab", "source"] = "authorized_http"
    targets: list[Target] = Field(default_factory=list, max_length=200)


class DraftUpdate(DraftFields):
    version: StrictInt = Field(ge=1)


def review_input(data):
    targets = []
    for target in data["targets"]:
        value = target["url"].strip()
        url = value if "://" in value else "https://" + value
        try:
            parsed = urlsplit(url)
            host, port = parsed.hostname, parsed.port
        except ValueError as error:
            raise ValueError("目标的主机或端口格式无效。") from error
        if (not host or parsed.scheme not in {"http", "https"} or parsed.username is not None
                or parsed.password is not None or "\\" in url or any(ch.isspace() or ord(ch) < 32 for ch in url)):
            raise ValueError("请输入域名或不含登录凭据的 HTTP/HTTPS 地址。")
        notes = ["填写的是 HTTPS 地址。" if parsed.scheme == "https" else "填写的是明文 HTTP 地址。"]
        if port is not None:
            notes.append(f"指定端口为 {port}。")
        prefix = target.get("path_prefix") or parsed.path or "/"
        notes.append("路径范围为整站。" if prefix == "/" else "指定了路径范围：" + prefix)
        if target["include_subdomains"]:
            notes.append("已勾选包含子域名。")
        target["url"] = url
        targets.append({"host": host, "notes": notes})
    if not data["name"]:
        data["name"] = targets[0]["host"][:200] if targets else data["description"].strip()[:200]
    if not data["name"]:
        raise ValueError("请至少填写目标、项目名或测试要求。")
    return {"mode": "offline", "status": "completed" if targets else "empty",
            "network_requests": 0, "targets": targets}


def public_draft(document):
    return {**{key: document[key] for key in
               ("id", "created_at", "updated_at", "name", "description", "environment", "targets", "input_review")},
            "version": document["data_version"], "status": "draft"}


class ProjectDrafts:
    def __init__(self, security):
        self.store = security.store
        self.repo = security.repo
        self.documents = self.store._security_platform_repository

    def _owned(self, c, actor, identifier):
        document = self.documents.get(c, COLLECTION, actor.tenant_id, identifier, missing_ok=True)
        if not document or document["owner_id"] != actor.user_id:
            raise NotFoundError("未找到此项目草稿。")
        return document

    def list(self, actor):
        with self.repo.read() as c:
            actor = self.store._read_actor(c, actor)
            result = c.execute("SELECT * FROM platform_documents WHERE collection=? AND tenant_id=? "
                               "AND owner_id=? ORDER BY updated_at DESC,id", (COLLECTION, actor.tenant_id, actor.user_id))
            return [public_draft(self.documents._document(row)) for row in result]

    def save(self, actor, body, key, identifier=None):
        model = DraftUpdate if identifier is not None else DraftFields
        command = model.model_validate(body).model_dump(mode="json", exclude_unset=identifier is not None)
        if command.keys() == {"version"}:
            raise ValueError("请提供至少一个要修改的草稿字段。")
        with self.repo.transaction() as c:
            actor = self.store._admit(c, actor)
            current = self._owned(c, actor, identifier) if identifier is not None else {}
            command_id, replay = self.repo.command(c, actor, "draft.save", identifier or "", command, key)
            if replay:
                return public_draft(self._owned(c, actor, replay["id"]))
            # Revalidate nested target defaults on partial edits, and keep the replay fingerprint unmodified.
            fields = DraftFields.model_validate({
                k: command.get(k, current.get(k)) for k in DraftFields.model_fields
            }).model_dump(mode="json")
            fields["input_review"] = review_input(fields)
            if identifier is None:
                document = self.documents.insert(c, COLLECTION, actor.tenant_id, fields, owner_id=actor.user_id)
            else:
                document = self.documents.replace(c, COLLECTION, actor.tenant_id, identifier, fields,
                                                  expected_version=command["version"])
            self.repo.complete(c, actor, command_id, command, {"id": document["id"]}, None)
            return public_draft(document)
