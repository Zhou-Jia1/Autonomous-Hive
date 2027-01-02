"""Private, evidence-anchored knowledge data with explicit owner publication.

These records never register tools, execute content, fetch URLs or alter classifier
rules. The review entry point belongs to authenticated human UI routes; it is not
registered as a worker/model tool. Private owner review is not independent SoD.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import time
import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from hive.store import AccessError, ConflictError, utc_now

from .repository import EVIDENCE, rows

PROPOSALS = "security_knowledge_proposals"
PACKS = "security_knowledge_packs"
HISTORY = "security_knowledge_history"
DOMAIN = Literal["windows", "ci", "cloud", "java_dotnet", "network", "web"]
IDENTIFIER = Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")]
TAXONOMY = (
    ("windows", "Windows 身份、配置与防护"),
    ("ci", "CI 与软件供应链治理"),
    ("cloud", "云身份与资源配置"),
    ("java_dotnet", "Java 与 .NET 应用防护"),
    ("network", "网络边界与传输保护"),
    ("web", "Web 与 API 防护"),
)
# Application-owned data rules. Knowledge proposals, archive contents and caller
# input cannot replace these weights or introduce a rule evaluator.
RULES_VERSION = "technical-domains-v1"
RULES = (
    ("windows.platform", "windows", ("windows", "active directory", "kerberos"), 20, 40),
    ("ci.platform", "ci", ("jenkins", "github actions", "gitlab ci", "ci/cd"), 20, 40),
    ("cloud.platform", "cloud", ("aws", "azure", "gcp", "kubernetes", "alibaba cloud"), 20, 40),
    ("java_dotnet.platform", "java_dotnet", ("java", ".net", "asp.net", "spring", "jvm"), 20, 40),
    ("network.protocol", "network", ("tls", "dns", "tcp", "bgp", "firewall"), 20, 40),
    ("web.interface", "web", ("http", "https", "graphql", "cors", "web api"), 20, 40),
)
SIGNAL_FIELDS = ("technology", "product", "platform", "protocol", "stack")


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    @field_validator("*", mode="after")
    @classmethod
    def plain_text(cls, value):
        if isinstance(value, str):
            if not value.strip() or any(
                ord(character) < 32 and character not in "\n\t\r" for character in value
            ):
                raise ValueError("知识字段必须是非空文本，且不能包含控制字符。")
            # Preserve signed string bytes; normalizing an imported value before
            # verification would hide otherwise detectable archive alterations.
            return value
        return value


class Entry(Contract):
    title: str = Field(min_length=1, max_length=300)
    summary: str = Field(min_length=1, max_length=4000)
    evidence_ids: list[IDENTIFIER] = Field(min_length=1, max_length=100)

    @field_validator("evidence_ids")
    @classmethod
    def unique_evidence(cls, value):
        if len(value) != len(set(value)):
            raise ValueError("证据引用不能重复。")
        return value


class Content(Contract):
    name: str = Field(min_length=1, max_length=200)
    domain: DOMAIN
    summary: str = Field(min_length=1, max_length=4000)
    entries: list[Entry] = Field(min_length=1, max_length=100)


class ProposalCreate(Content):
    pack_id: IDENTIFIER | None = None
    base_version: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def version_pair(self):
        if (self.pack_id is None) != (self.base_version is None):
            raise ValueError("更新知识包须同时指定包和当前版本。")
        return self


class Review(Contract):
    version: int = Field(ge=1)
    decision: Literal["approve", "reject", "publish", "revoke"]
    reason: str = Field(min_length=1, max_length=2000)
    human_confirmed: Literal[True]

    @field_validator("human_confirmed", mode="before")
    @classmethod
    def exact_confirmation(cls, value):
        if value is not True:
            raise ValueError("须由当前所有者明确确认人工审核。")
        return value


class Manifest(Contract):
    format: Literal["hive-security-knowledge/v1"]
    tenant_id: IDENTIFIER
    owner_id: IDENTIFIER
    project_id: IDENTIFIER
    source_pack_id: IDENTIFIER
    source_version: int = Field(ge=1)
    source_proposal_id: IDENTIFIER
    content_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    content: Content


class SignedArchive(Contract):
    algorithm: Literal["hmac-sha256"]
    key_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    manifest: Manifest
    signature: str = Field(pattern=r"^[a-f0-9]{64}$")


class Import(Contract):
    archive: SignedArchive


class Classification(Contract):
    evidence_ids: list[IDENTIFIER] = Field(min_length=1, max_length=100)

    @field_validator("evidence_ids")
    @classmethod
    def unique_evidence(cls, value):
        if len(value) != len(set(value)):
            raise ValueError("分类证据引用不能重复。")
        return value


def _validated(contract, body):
    value = body.model_dump(mode="json") if isinstance(body, BaseModel) else body
    return contract.model_validate(value).model_dump(mode="json")


def _canonical(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _digest(content):
    return hashlib.sha256(_canonical(content)).hexdigest()


class KnowledgeService:
    def __init__(self, service):
        self.service, self.store, self.repo = service, service.store, service.repo

    def _resource(self, c, actor, kind, identifier, project_id=None):
        return self.service._resource(c, actor, kind, identifier, project_id)

    def _evidence(self, c, actor, project_id, content):
        """Resolve current private project authority without expanding any evidence body."""
        evidence = {}
        for entry in content["entries"]:
            for identifier in entry["evidence_ids"]:
                if identifier not in evidence:
                    item = self._resource(c, actor, EVIDENCE, identifier, project_id)
                    evidence[identifier] = {"id": identifier, "sha256": item["sha256"]}
        return evidence

    def _history(self, c, actor, proposal, action, reason, pack=None):
        return self.store._create(
            c,
            HISTORY,
            {
                "project_id": proposal["project_id"],
                "proposal_id": proposal["id"],
                "proposal_version": proposal["version"],
                "pack_id": proposal["pack_id"],
                "pack_version": pack["version"] if pack else None,
                "action": action,
                "reason": reason,
                "reviewer_id": actor.user_id,
                "content": proposal["content"],
                "content_sha256": proposal["content_sha256"],
                "immutable": True,
            },
            actor,
            "private",
            None,
        )

    def workspace(self, actor, project_id):
        with self.repo.read() as c:
            actor = self.store._read_actor(c, actor)
            self.service.project(actor, project_id, c=c)
            return {
                "project_id": project_id,
                "taxonomy": [{"id": identifier, "name": name} for identifier, name in TAXONOMY],
                "review_policy": "explicit_private_owner_review",
                "rules_status": "fixed_versioned_metadata_rules",
                "classifier": {
                    "rules_version": RULES_VERSION,
                    "signal_fields": list(SIGNAL_FIELDS),
                    "knowledge_used": False,
                    "rules": [
                        {
                            "id": identifier,
                            "domain": domain,
                            "keywords": list(keywords),
                            "weight": weight,
                            "cap": cap,
                        }
                        for identifier, domain, keywords, weight, cap in RULES
                    ],
                },
                "proposals": rows(self.store, c, actor, PROPOSALS, project_id),
                "packs": rows(self.store, c, actor, PACKS, project_id),
                "history": rows(self.store, c, actor, HISTORY, project_id),
            }

    def _new_proposal(self, c, actor, project_id, data, origin=None):
        content = {name: data[name] for name in Content.model_fields}
        self._evidence(c, actor, project_id, content)
        if data.get("pack_id"):
            pack = self._resource(c, actor, PACKS, data["pack_id"], project_id)
            if pack["version"] != data["base_version"]:
                raise ConflictError("知识包版本已变化，请刷新后提出新版本。")
        return self.store._create(
            c,
            PROPOSALS,
            {
                "project_id": project_id,
                "status": "draft",
                "content": content,
                "content_sha256": _digest(content),
                "pack_id": data.get("pack_id") or uuid.uuid4().hex,
                "base_version": data.get("base_version"),
                "origin": origin or {"type": "owner_proposal"},
                "review_policy": "explicit_private_owner_review",
            },
            actor,
            "private",
            None,
        )

    def propose(self, actor, project_id, body, key):
        data = _validated(ProposalCreate, body)
        with self.repo.transaction() as c:
            actor = self.repo.admit(c, actor)
            self.service.project(actor, project_id, c=c)
            self.repo.lock(c, actor, "project:" + project_id)
            command_id, replay = self.repo.command(c, actor, "knowledge.propose", project_id, data, key)
            if replay:
                return self.service._replayed(c, actor, replay)
            proposal = self._new_proposal(c, actor, project_id, data)
            self._history(c, actor, proposal, "propose", "所有者提交数据型知识草稿。")
            self.repo.event(c, actor, project_id, "knowledge.proposed", {"proposal_id": proposal["id"]})
            return self.service._done(c, actor, command_id, data, proposal, project_id)

    def _publish(self, c, actor, proposal, decision):
        self._evidence(c, actor, proposal["project_id"], proposal["content"])
        self.repo.lock(c, actor, "knowledge.pack:" + proposal["pack_id"])
        fields = {
            "project_id": proposal["project_id"],
            "status": "published",
            "content": proposal["content"],
            "content_sha256": proposal["content_sha256"],
            "proposal_id": proposal["id"],
            "approval": proposal["approval"],
            "publication": decision,
        }
        if proposal["base_version"] is None:
            return self.store._create(c, PACKS, fields, actor, "private", None, proposal["pack_id"])
        pack = self._resource(c, actor, PACKS, proposal["pack_id"], proposal["project_id"])
        if pack["version"] != proposal["base_version"]:
            raise ConflictError("知识包已有新版本，本次提案不能覆盖。")
        return self.store._update(c, pack, actor, fields, proposal["base_version"])

    def review(self, actor, proposal_id, body, key):
        """Explicit current-owner UI decision; intentionally absent from worker tools."""
        data = _validated(Review, body)
        with self.repo.transaction() as c:
            actor = self.repo.admit(c, actor)
            proposal = self._resource(c, actor, PROPOSALS, proposal_id)
            project_id = proposal["project_id"]
            self.repo.lock(c, actor, "project:" + project_id)
            self.repo.lock(c, actor, "knowledge.proposal:" + proposal_id)
            command_id, replay = self.repo.command(c, actor, "knowledge.review", proposal_id, data, key)
            if replay:
                return self.service._replayed(c, actor, replay)
            proposal = self._resource(c, actor, PROPOSALS, proposal_id)
            if proposal["version"] != data["version"]:
                raise ConflictError("提案版本已变化，请刷新后审核。")
            action, status = data["decision"], proposal["status"]
            allowed = {
                "approve": {"draft"},
                "reject": {"draft", "approved"},
                "publish": {"approved"},
                "revoke": {"draft", "approved", "published"},
            }
            if status not in allowed[action]:
                raise ConflictError("当前提案状态不允许此审核决定。")
            decision = {
                "reviewer_id": actor.user_id,
                "reason": data["reason"],
                "reviewed_at": utc_now(),
                "human_confirmed": True,
            }
            pack, patch = None, {"last_review": decision}
            if action == "approve":
                self._evidence(c, actor, project_id, proposal["content"])
                patch.update(status="approved", approval=decision)
            elif action == "reject":
                patch.update(status="rejected")
            elif action == "publish":
                pack = self._publish(c, actor, proposal, decision)
                patch.update(status="published", published_pack_version=pack["version"], publication=decision)
            else:
                patch.update(status="revoked")
                if status == "published":
                    self.repo.lock(c, actor, "knowledge.pack:" + proposal["pack_id"])
                    current = self._resource(c, actor, PACKS, proposal["pack_id"], project_id)
                    # Revoking a superseded revision cannot revoke a newer publication.
                    if current["proposal_id"] == proposal_id:
                        pack = self.store._update(
                            c,
                            current,
                            actor,
                            {"status": "revoked", "revocation": decision},
                            current["version"],
                        )
            proposal = self.store._update(c, proposal, actor, patch, data["version"])
            self._history(c, actor, proposal, action, data["reason"], pack)
            self.repo.event(
                c,
                actor,
                project_id,
                "knowledge."
                + {
                    "approve": "approved",
                    "reject": "rejected",
                    "publish": "published",
                    "revoke": "revoked",
                }[action],
                {
                    "proposal_id": proposal_id,
                    "pack_id": proposal["pack_id"],
                    "proposal_version": proposal["version"],
                    "reviewer_id": actor.user_id,
                },
            )
            return self.service._done(c, actor, command_id, data, proposal, project_id)

    def _published(self, c, actor, pack):
        if pack["status"] != "published":
            raise ConflictError("仅当前已发布且未撤回的知识包可检索或导出。")
        proposal = self._resource(c, actor, PROPOSALS, pack["proposal_id"], pack["project_id"])
        if (
            proposal["status"] != "published"
            or proposal.get("published_pack_version") != pack["version"]
            or _digest(pack["content"]) != pack["content_sha256"]
            or proposal["content_sha256"] != pack["content_sha256"]
        ):
            raise ConflictError("知识包与已审核版本不一致。")
        return self._evidence(c, actor, pack["project_id"], pack["content"])

    def search(self, actor, project_id, query):
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 500:
            raise ValueError("检索词须为1至500字文本。")
        query = query.strip()
        with self.repo.read() as c:
            actor = self.store._read_actor(c, actor)
            self.service.project(actor, project_id, c=c)
            result = []
            terms = query.casefold().split()
            for pack in rows(self.store, c, actor, PACKS, project_id):
                if pack["status"] != "published":
                    continue
                evidence = self._published(c, actor, pack)
                content = pack["content"]
                for index, entry in enumerate(content["entries"]):
                    text = " ".join(
                        (
                            content["name"],
                            content["domain"],
                            content["summary"],
                            entry["title"],
                            entry["summary"],
                        )
                    ).casefold()
                    if not all(term in text for term in terms):
                        continue
                    result.append(
                        {
                            "pack_id": pack["id"],
                            "pack_version": pack["version"],
                            "entry_index": index,
                            "domain": content["domain"],
                            "title": entry["title"],
                            "summary": entry["summary"],
                            "verification_status": "reviewed_summary",
                            "evidence": [evidence[identifier] for identifier in entry["evidence_ids"]],
                            "provenance": {
                                "proposal_id": pack["proposal_id"],
                                "approval": pack["approval"],
                                "publication": pack["publication"],
                                "content_sha256": pack["content_sha256"],
                            },
                        }
                    )
            return {"project_id": project_id, "query": query, "results": result}

    def _signing_key(self, *, create=False):
        """Only local encrypted server key material establishes archive trust."""
        directory = self.service.data_dir / "security"
        path = directory / "knowledge-signing.sealed"
        if path.is_symlink() or (directory.exists() and directory.is_symlink()):
            raise AccessError("知识签名密钥路径无效。")
        if create:
            directory.mkdir(parents=True, exist_ok=True)
            try:
                descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
            else:
                with os.fdopen(descriptor, "w", encoding="ascii") as stream:
                    stream.write(self.service.vault.seal(secrets.token_hex(32)))
                    stream.flush()
                    os.fsync(stream.fileno())
        try:
            for attempt in range(20):
                sealed = path.read_text("ascii")
                if sealed:
                    break
                if attempt < 19:
                    time.sleep(0.05)
            secret = self.service.vault.open(sealed)
            key = bytes.fromhex(secret)
            if len(key) != 32:
                raise ValueError("Invalid signing key length")
            return key
        except (OSError, ValueError) as error:
            raise AccessError("本机可信知识签名密钥不可用。") from error

    def classify(self, actor, project_id, body):
        """Bounded technical-domain hints from allowlisted metadata, never verdicts."""
        data = _validated(Classification, body)
        with self.repo.read() as c:
            actor = self.store._read_actor(c, actor)
            self.service.project(actor, project_id, c=c)
            sources = []
            for identifier in data["evidence_ids"]:
                item = self._resource(c, actor, EVIDENCE, identifier, project_id)
                metadata = item.get("metadata") or {}
                values = []
                for name in SIGNAL_FIELDS:
                    value = metadata.get(name)
                    if isinstance(value, str):
                        values.append(value[:512])
                    elif isinstance(value, list):
                        values.extend(part[:512] for part in value[:20] if isinstance(part, str))
                sources.append((" ".join(values).casefold(), {"id": identifier, "sha256": item["sha256"]}))
            domains = {}
            for identifier, domain, keywords, weight, cap in RULES:
                pattern = "|".join(r"(?<!\w)" + re.escape(word) + r"(?!\w)" for word in keywords)
                matches = [anchor for text, anchor in sources if re.search(pattern, text)]
                if not matches:
                    continue
                candidate = domains.setdefault(
                    domain,
                    {
                        "domain": domain,
                        "verification_status": "unverified_metadata_candidate",
                        "score": 0,
                        "signals": [],
                    },
                )
                score = min(len(matches) * weight, cap)
                candidate["score"] = min(100, candidate["score"] + score)
                candidate["signals"].append(
                    {
                        "rule_id": identifier,
                        "score": score,
                        "weight": weight,
                        "cap": cap,
                        "evidence": matches,
                    }
                )
            candidates = sorted(domains.values(), key=lambda item: (-item["score"], item["domain"]))
            return {
                "project_id": project_id,
                "rules_version": RULES_VERSION,
                "status": "candidate" if candidates else "unknown",
                "knowledge_used": False,
                "score_meaning": "bounded_rule_weight_not_probability",
                "candidates": candidates,
            }

    def export_pack(self, actor, pack_id):
        with self.repo.read() as c:
            actor = self.store._read_actor(c, actor)
            pack = self._resource(c, actor, PACKS, pack_id)
            self._published(c, actor, pack)
            manifest = {
                "format": "hive-security-knowledge/v1",
                "tenant_id": actor.tenant_id,
                "owner_id": actor.user_id,
                "project_id": pack["project_id"],
                "source_pack_id": pack_id,
                "source_version": pack["version"],
                "source_proposal_id": pack["proposal_id"],
                "content_sha256": pack["content_sha256"],
                "content": pack["content"],
            }
            key = self._signing_key(create=True)
            unsigned = {
                "algorithm": "hmac-sha256",
                "key_id": hashlib.sha256(key).hexdigest()[:32],
                "manifest": manifest,
            }
            return {**unsigned, "signature": hmac.new(key, _canonical(unsigned), hashlib.sha256).hexdigest()}

    def import_pack(self, actor, project_id, body, key):
        data = _validated(Import, body)
        archive = data["archive"]
        unsigned = {name: archive[name] for name in ("algorithm", "key_id", "manifest")}
        with self.repo.transaction() as c:
            actor = self.repo.admit(c, actor)
            self.service.project(actor, project_id, c=c)
            self.repo.lock(c, actor, "project:" + project_id)
            command_id, replay = self.repo.command(c, actor, "knowledge.import", project_id, data, key)
            if replay:
                return self.service._replayed(c, actor, replay)
            signing_key = self._signing_key()
            expected = hmac.new(signing_key, _canonical(unsigned), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(
                archive["key_id"], hashlib.sha256(signing_key).hexdigest()[:32]
            ) or not hmac.compare_digest(archive["signature"], expected):
                raise AccessError("知识包签名无效或不属于本机可信签发方。")
            manifest = archive["manifest"]
            if (manifest["tenant_id"], manifest["owner_id"], manifest["project_id"]) != (
                actor.tenant_id,
                actor.user_id,
                project_id,
            ):
                raise AccessError("私有知识包不能跨所有者或项目继承。")
            pack = self._resource(c, actor, PACKS, manifest["source_pack_id"], project_id)
            self._published(c, actor, pack)
            if (
                pack["version"] != manifest["source_version"]
                or pack["proposal_id"] != manifest["source_proposal_id"]
                or pack["content_sha256"] != manifest["content_sha256"]
                or _digest(manifest["content"]) != manifest["content_sha256"]
            ):
                raise ConflictError("签名源版本已更新或撤回，请重新导出。")
            proposal = self._new_proposal(
                c,
                actor,
                project_id,
                manifest["content"],
                {
                    "type": "signed_import",
                    "source_pack_id": pack["id"],
                    "source_version": pack["version"],
                    "source_proposal_id": pack["proposal_id"],
                    "key_id": archive["key_id"],
                    "content_sha256": manifest["content_sha256"],
                },
            )
            self._history(c, actor, proposal, "import", "本机可信签名验证通过，导入为未审核草稿。")
            self.repo.event(
                c,
                actor,
                project_id,
                "knowledge.imported",
                {
                    "proposal_id": proposal["id"],
                    "source_pack_id": pack["id"],
                    "source_version": pack["version"],
                },
            )
            return self.service._done(c, actor, command_id, data, proposal, project_id)
