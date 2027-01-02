"""Private, data-only advisory provenance and deterministic asset correlation.

This module never fetches sources, executes imported text, discovers components,
evaluates version ranges or confirms a vulnerability. Declared source URLs and
publication dates are untrusted user-supplied provenance, not attestation.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from hive.store import ConflictError

from .repository import ASSETS, rows, stable

IMPORTS = "security_intelligence_imports"
ADVISORIES = "security_intelligence_advisories"
HISTORY = "security_intelligence_history"
MATCHES = "security_intelligence_matches"
FORMAT_VERSION = "hive-security-intelligence/v1"
MATCHER_VERSION = "literal-component-version/v1"
SUPPORTED_ECOSYSTEMS = ("cargo", "go", "maven", "npm", "nuget", "pypi", "rubygems")
LIMITATIONS = [
    "仅处理所有者提交的结构化元数据，不联网获取、扫描、执行代码或导入利用载荷。",
    "来源地址、CVE/GHSA标识、发布时间及KEV/EPSS声明均来自用户快照，未验证来源真实性或实时状态。",
    "资产组件及版本由用户提供；URL、资产标签和自由文本不用于推断组件。",
    "仅按支持生态的相同组件名和版本原文关联；不求值版本区间、不推断未列版本安全。",
    "元数据关联不证明资产存在漏洞或已被利用，冲突来源仅生成待核查提示。",
]

IDENTIFIER = Annotated[str, StringConstraints(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_-]+$")]
ADVISORY_ID = Annotated[
    str,
    StringConstraints(
        pattern=r"^(?:CVE-[0-9]{4}-[0-9]{4,19}|GHSA-[23456789cfghjmpqrvwx]{4}-[23456789cfghjmpqrvwx]{4}-[23456789cfghjmpqrvwx]{4})$"
    ),
]
CWE = Annotated[str, StringConstraints(pattern=r"^CWE-[1-9][0-9]{0,6}$")]
VERSION = Annotated[str, StringConstraints(min_length=1, max_length=200)]


def _canonical(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _digest(value):
    return hashlib.sha256(_canonical(value)).hexdigest()


def _revision(metadata):
    candidates = [metadata.get("modified_at") or metadata["published_at"]]
    candidates.extend(metadata[name]["as_of"] for name in ("epss", "known_exploited") if metadata.get(name))
    return max(candidates, key=_timestamp)


def _advisory_identities(records):
    """Group only explicit advisory identifiers and aliases, without text inference."""
    parents = {}

    def root(identifier):
        parents.setdefault(identifier, identifier)
        while parents[identifier] != identifier:
            parents[identifier] = parents[parents[identifier]]
            identifier = parents[identifier]
        return identifier

    for metadata in records:
        for alias in metadata.get("aliases", []):
            first, second = sorted((root(metadata["advisory_id"]), root(alias)))
            parents[second] = first
        root(metadata["advisory_id"])
    members = {}
    for identifier in parents:
        members.setdefault(root(identifier), []).append(identifier)
    canonical = {
        identifier: min(identifiers) for identifiers in members.values() for identifier in identifiers
    }
    return canonical, {canonical[identifiers[0]]: sorted(identifiers) for identifiers in members.values()}


def _metric_regression(candidate, previous):
    # A later advisory or a different metric cannot turn an older EPSS/KEV
    # declaration into its replacement. Missing values remain unknown.
    return any(
        candidate.get(name)
        and previous.get(name)
        and _timestamp(candidate[name]["as_of"]) < _timestamp(previous[name]["as_of"])
        for name in ("epss", "known_exploited")
    )


def _timestamp(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})",
        value,
    ):
        raise ValueError("来源时间必须包含时分秒与明确时区。")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise ValueError("来源时间无效。") from error
    if parsed > datetime.now(UTC) + timedelta(minutes=5):
        raise ValueError("来源时间不能晚于当前时间。")
    return parsed


def _source_url(value):
    """URLs are references only; query values, userinfo and fragments may hide secrets."""
    try:
        parsed = urlsplit(value)
        valid = (
            parsed.scheme == "https"
            and parsed.hostname
            and parsed.port in (None, 443)
            and not parsed.username
            and not parsed.password
            and not parsed.query
            and not parsed.fragment
            and "?" not in value
            and "#" not in value
            and "\\" not in value
            and not any(character.isspace() or ord(character) < 32 for character in value)
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("来源须为不含用户信息、查询值或片段的HTTPS引用地址。")
    return value


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    @field_validator("*", mode="after")
    @classmethod
    def text(cls, value):
        if isinstance(value, str) and (
            not value.strip() or value != value.strip() or any(ord(character) < 32 for character in value)
        ):
            raise ValueError("情报字段须为无首尾空白或控制字符的非空元数据。")
        return value


class CVSS(Contract):
    score: float = Field(ge=0, le=10)
    version: Literal["2.0", "3.0", "3.1", "4.0"]


class SourcedMetric(Contract):
    as_of: str = Field(min_length=20, max_length=40)
    source_url: str = Field(min_length=10, max_length=2048)

    @field_validator("as_of")
    @classmethod
    def metric_time(cls, value):
        _timestamp(value)
        return value

    @field_validator("source_url")
    @classmethod
    def metric_url(cls, value):
        return _source_url(value)


class EPSS(SourcedMetric):
    score: float = Field(ge=0, le=1)


class KnownExploited(SourcedMetric):
    value: bool


class VersionRange(Contract):
    scheme: Literal["semver", "ecosystem", "git", "other"]
    expression: str = Field(min_length=1, max_length=500)


class Component(Contract):
    ecosystem: str = Field(min_length=1, max_length=80, pattern=r"^[a-z][a-z0-9_.-]*$")
    name: str = Field(min_length=1, max_length=300)


class Affected(Component):
    versions: list[VERSION] = Field(default_factory=list, max_length=100)
    ranges: list[VersionRange] = Field(default_factory=list, max_length=20)

    @field_validator("versions")
    @classmethod
    def exact_versions(cls, values):
        if len(set(values)) != len(values) or any(
            value != value.strip()
            or any(ord(character) < 32 for character in value)
            or any(character in value for character in "*<>=^~|, ")
            for value in values
        ):
            raise ValueError("精确版本必须为不重复的版本原文，区间请放入ranges。")
        return values


class Advisory(Contract):
    advisory_id: ADVISORY_ID
    aliases: list[ADVISORY_ID] = Field(default_factory=list, max_length=30)
    title: str = Field(min_length=1, max_length=300)
    cwes: list[CWE] = Field(default_factory=list, max_length=30)
    severity: Literal["unknown", "info", "low", "medium", "high", "critical"] = "unknown"
    published_at: str = Field(min_length=20, max_length=40)
    modified_at: str | None = Field(default=None, min_length=20, max_length=40)
    cvss: CVSS | None = None
    epss: EPSS | None = None
    known_exploited: KnownExploited | None = None
    affected: list[Affected] = Field(default_factory=list, max_length=50)

    @field_validator("published_at", "modified_at")
    @classmethod
    def publication_time(cls, value):
        if value is not None:
            _timestamp(value)
        return value

    @model_validator(mode="after")
    def coherent(self):
        if self.modified_at and _timestamp(self.modified_at) < _timestamp(self.published_at):
            raise ValueError("公告修改时间不能早于发布时间。")
        if len(set(self.aliases)) != len(self.aliases) or self.advisory_id in self.aliases:
            raise ValueError("公告别名不能重复自身或其他别名。")
        if len(set(self.cwes)) != len(self.cwes):
            raise ValueError("CWE引用不能重复。")
        if len({(item.ecosystem, item.name) for item in self.affected}) != len(self.affected):
            raise ValueError("同一公告的受影响组件不能重复。")
        return self


class ImportMetadata(Contract):
    project_version: int = Field(ge=1)
    source_type: Literal["nvd", "kev", "ghsa", "epss", "vendor", "manual"]
    source_url: str = Field(min_length=10, max_length=2048)
    source_published_at: str = Field(min_length=20, max_length=40)
    source_modified_at: str | None = Field(default=None, min_length=20, max_length=40)
    records: list[Advisory] = Field(min_length=1, max_length=100)

    @field_validator("source_url")
    @classmethod
    def reference_url(cls, value):
        return _source_url(value)

    @field_validator("source_published_at", "source_modified_at")
    @classmethod
    def publication_time(cls, value):
        if value is not None:
            _timestamp(value)
        return value

    @model_validator(mode="after")
    def coherent(self):
        source_time = _timestamp(self.source_modified_at or self.source_published_at)
        if source_time < _timestamp(self.source_published_at):
            raise ValueError("快照修改时间不能早于发布时间。")
        if len({item.advisory_id for item in self.records}) != len(self.records):
            raise ValueError("单个批次不能包含重复公告标识。")
        for item in self.records:
            if _timestamp(item.modified_at or item.published_at) > source_time:
                raise ValueError("快照时间不能早于其声明包含的公告版本。")
            for metric in (item.epss, item.known_exploited):
                if metric and _timestamp(metric.as_of) > source_time:
                    raise ValueError("快照时间不能早于其声明包含的指标时间。")
        return self


class Fingerprint(Component):
    version: VERSION | None = None

    @field_validator("version")
    @classmethod
    def exact_version(cls, value):
        if value is not None:
            Affected.exact_versions([value])
        return value


class AssetFingerprint(Contract):
    asset_id: IDENTIFIER
    components: list[Fingerprint] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def unique_components(self):
        if len({(item.ecosystem, item.name) for item in self.components}) != len(self.components):
            raise ValueError("同一资产不能提交互相覆盖的组件指纹。")
        return self


class MatchAssets(Contract):
    project_version: int = Field(ge=1)
    assets: list[AssetFingerprint] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def bounded_assets(self):
        if len({item.asset_id for item in self.assets}) != len(self.assets):
            raise ValueError("资产引用不能重复。")
        if sum(len(item.components) for item in self.assets) > 1000:
            raise ValueError("单批指纹最多包含1000个组件。")
        return self


def _validated(contract, body, limit):
    value = body.model_dump(mode="json", exclude_unset=True) if isinstance(body, BaseModel) else body
    data = contract.model_validate(value).model_dump(mode="json", exclude_unset=True)
    if len(_canonical(data)) > limit:
        raise ValueError("情报元数据批次超过大小上限。")
    return data


class IntelligenceService:
    def __init__(self, service):
        self.service, self.store, self.repo = service, service.store, service.repo

    def _resource(self, c, actor, kind, identifier, project_id):
        return self.service._resource(c, actor, kind, identifier, project_id)

    def _catalogue(self, c, actor, project_id):
        sources = rows(self.store, c, actor, ADVISORIES, project_id)
        # Aliases are explicitly supplied identifiers, never inferred from prose.
        # Stable union roots make feed/import order irrelevant to canonical IDs.
        canonical, members = _advisory_identities(source["metadata"] for source in sources)
        document_identities = {
            source["id"]: canonical[source["metadata"]["advisory_id"]] for source in sources
        }
        grouped = {}
        for source in sources:
            identifier = canonical[source["metadata"]["advisory_id"]]
            grouped.setdefault(
                identifier,
                {
                    "advisory_id": identifier,
                    "aliases": [alias for alias in members[identifier] if alias != identifier],
                    "sources": [],
                    "timeline": [],
                },
            )["sources"].append(source)
        for item in rows(self.store, c, actor, HISTORY, project_id):
            identifier = document_identities.get(item["advisory_document_id"]) or canonical.get(
                item["advisory_id"]
            )
            if identifier in grouped:
                grouped[identifier]["timeline"].append(item)
        for advisory in grouped.values():
            sources = advisory["sources"]
            # Different feed titles, identifiers and publication timestamps do
            # not by themselves dispute affected components or risk metadata.
            facts = []
            for source in sources:
                normalized = Advisory.model_validate(source["metadata"]).model_dump(mode="json")
                facts.append(
                    _digest(
                        {
                            key: normalized[key]
                            for key in ("cwes", "severity", "cvss", "epss", "known_exploited", "affected")
                        }
                    )
                )
            advisory["has_conflicts"] = len(set(facts)) > 1 or any(
                item["action"] == "conflict_same_timestamp"
                and any(
                    source["id"] == item["advisory_document_id"]
                    and _timestamp(item["revision_at"]) >= _timestamp(source["revision_at"])
                    for source in sources
                )
                for item in advisory["timeline"]
            )
            advisory["source_verified"] = False
            advisory["confirmed_vulnerable"] = False
        return [grouped[key] for key in sorted(grouped)]

    def catalogue(self, actor, project_id):
        with self.repo.read() as c:
            actor = self.store._read_actor(c, actor)
            project = self.service.project(actor, project_id, c=c)
            return {
                "project_id": project_id,
                "project_version": project["version"],
                "format_version": FORMAT_VERSION,
                "source_verified": False,
                "advisories": self._catalogue(c, actor, project_id),
                "limitations": list(LIMITATIONS),
            }

    def workspace(self, actor, project_id):
        with self.repo.read() as c:
            actor = self.store._read_actor(c, actor)
            project = self.service.project(actor, project_id, c=c)
            imports = rows(self.store, c, actor, IMPORTS, project_id)
            return {
                "project_id": project_id,
                "project_version": project["version"],
                "format_version": FORMAT_VERSION,
                "matcher_version": MATCHER_VERSION,
                "supported_ecosystems": list(SUPPORTED_ECOSYSTEMS),
                "source_verified": False,
                "advisories": self._catalogue(c, actor, project_id),
                "imports": imports,
                "history": rows(self.store, c, actor, HISTORY, project_id),
                "matches": rows(self.store, c, actor, MATCHES, project_id),
                "inventory": {
                    "import_count": len(imports),
                    "record_count": sum(len(item["receipts"]) for item in imports),
                    "by_source_type": {
                        kind: sum(item["source"]["source_type"] == kind for item in imports)
                        for kind in sorted({item["source"]["source_type"] for item in imports})
                    },
                },
                "limitations": list(LIMITATIONS),
            }

    def _mutation(self, c, actor, project_id, data, operation, key):
        actor = self.repo.admit(c, actor)
        self.repo.lock(c, actor, "project:" + project_id)
        project = self.service.project(actor, project_id, c=c, execute=True)
        command_id, replay = self.repo.command(c, actor, operation, project_id, data, key)
        if replay:
            return actor, command_id, self.service._replayed(c, actor, replay)
        if project["version"] != data["project_version"]:
            raise ConflictError("项目版本已变化，请刷新后提交情报操作。")
        return actor, command_id, None

    def import_metadata(self, actor, project_id, body, key):
        data = _validated(ImportMetadata, body, 2_000_000)
        with self.repo.transaction() as c:
            actor, command_id, replay = self._mutation(c, actor, project_id, data, "intelligence.import", key)
            if replay:
                return replay
            import_id = stable("intelligence.import", command_id)
            source = {
                name: data[name]
                for name in ("source_type", "source_url", "source_published_at", "source_modified_at")
                if name in data
            }
            source_key = stable(source["source_type"], source["source_url"])
            previous_imports = rows(self.store, c, actor, IMPORTS, project_id)
            source_version = 1 + sum(item["source_key"] == source_key for item in previous_imports)
            existing = {item["id"]: item for item in rows(self.store, c, actor, ADVISORIES, project_id)}
            canonical, _ = _advisory_identities(
                [item["metadata"] for item in existing.values()] + data["records"]
            )
            source_current = {
                item["id"]: item for item in existing.values() if item["source_key"] == source_key
            }
            identifiers = [
                stable(actor.tenant_id, actor.user_id, project_id, source_key, item["advisory_id"])
                for item in data["records"]
            ]
            if len(existing.keys() | set(identifiers)) > 5000:
                raise ValueError("项目最多保留5000条来源公告，请缩小导入范围。")
            receipts = []
            for metadata, identifier in zip(data["records"], identifiers, strict=True):
                old = existing.get(identifier)
                regressed_from = [
                    item
                    for item in source_current.values()
                    if canonical[item["metadata"]["advisory_id"]] == canonical[metadata["advisory_id"]]
                    and _metric_regression(metadata, item["metadata"])
                ]
                digest = _digest(metadata)
                revision_at = _revision(metadata)
                action = "created"
                if old:
                    old_time, new_time = _timestamp(old["revision_at"]), _timestamp(revision_at)
                    old_advisory_time = _timestamp(
                        old["metadata"].get("modified_at") or old["metadata"]["published_at"]
                    )
                    new_advisory_time = _timestamp(metadata.get("modified_at") or metadata["published_at"])
                    action = (
                        "duplicate"
                        if old["metadata_sha256"] == digest
                        else "ignored_older_source"
                        if new_time < old_time or new_advisory_time < old_advisory_time
                        else "conflict_same_timestamp"
                        if new_time == old_time
                        else "updated"
                    )
                if regressed_from:
                    action = "ignored_older_source"
                prior = old or (min(regressed_from, key=lambda item: item["id"]) if regressed_from else None)
                fields = {
                    "project_id": project_id,
                    "metadata": metadata,
                    "metadata_sha256": digest,
                    "source_key": source_key,
                    "source": source,
                    "source_version": source_version,
                    "revision_at": revision_at,
                    "import_id": import_id,
                    "source_verified": False,
                    "provenance": "user_supplied_snapshot",
                }
                if action == "created":
                    current = self.store._create(c, ADVISORIES, fields, actor, "private", None, identifier)
                elif action == "updated":
                    current = self.store._update(c, old, actor, fields, old["version"])
                else:
                    current = prior
                source_current[current["id"]] = current
                history = self.store._create(
                    c,
                    HISTORY,
                    {
                        **fields,
                        "immutable": True,
                        "advisory_id": metadata["advisory_id"],
                        "advisory_document_id": current["id"],
                        "action": action,
                        "published_at": metadata["published_at"],
                        "modified_at": metadata.get("modified_at"),
                        "prior_metadata_sha256": prior["metadata_sha256"] if prior else None,
                        "accepted_metadata_sha256": current["metadata_sha256"],
                        "advisory_version": current["version"],
                    },
                    actor,
                    "private",
                    None,
                )
                receipts.append(
                    {
                        "advisory_id": metadata["advisory_id"],
                        "advisory_document_id": current["id"],
                        "action": action,
                        "history_id": history["id"],
                        "version": current["version"],
                    }
                )
            snapshot = {**source, "records": data["records"]}
            result = self.store._create(
                c,
                IMPORTS,
                {
                    "project_id": project_id,
                    "project_version": data["project_version"],
                    "immutable": True,
                    "format_version": FORMAT_VERSION,
                    "source": source,
                    "source_key": source_key,
                    "source_version": source_version,
                    "snapshot": snapshot,
                    "content_sha256": _digest(snapshot),
                    "source_verified": False,
                    "provenance": "user_supplied_snapshot",
                    "receipts": receipts,
                },
                actor,
                "private",
                None,
                import_id,
            )
            self.repo.event(
                c,
                actor,
                project_id,
                "intelligence.imported",
                {
                    "import_id": result["id"],
                    "content_sha256": result["content_sha256"],
                    "source_version": source_version,
                    "record_count": len(receipts),
                },
            )
            return self.service._done(c, actor, command_id, data, result, project_id)

    @staticmethod
    def _correlate(fingerprint, advisory):
        components = [
            component
            for source in advisory["sources"]
            for component in source["metadata"].get("affected", [])
            if (component["ecosystem"], component["name"]) == (fingerprint["ecosystem"], fingerprint["name"])
        ]
        version = fingerprint.get("version")
        if fingerprint["ecosystem"] not in SUPPORTED_ECOSYSTEMS:
            return "unknown", "unsupported_ecosystem"
        if not version:
            return "unknown", "missing_component_version"
        if not components:
            return "unknown", "no_component_metadata"
        exact = any(version in component.get("versions", []) for component in components)
        ranges = any(component.get("ranges") for component in components)
        if advisory["has_conflicts"] and (exact or ranges):
            return "potential", "conflicting_source_metadata"
        if exact:
            return "metadata_match", "exact_component_and_version"
        if ranges:
            return "potential", "range_not_evaluated"
        return "unknown", "version_not_listed"

    def match_assets(self, actor, project_id, body, key):
        data = _validated(MatchAssets, body, 512_000)
        with self.repo.transaction() as c:
            actor, command_id, replay = self._mutation(c, actor, project_id, data, "intelligence.match", key)
            if replay:
                return replay
            for item in data["assets"]:
                self._resource(c, actor, ASSETS, item["asset_id"], project_id)
            catalogue = self._catalogue(c, actor, project_id)
            component_count = sum(len(item["components"]) for item in data["assets"])
            if component_count * max(1, len(catalogue)) > 20_000:
                raise ValueError("单批关联最多产生20000条结果，请缩小指纹或公告范围。")
            results = []
            for asset in data["assets"]:
                for fingerprint in asset["components"]:
                    candidates = catalogue or [{"advisory_id": None, "sources": [], "has_conflicts": False}]
                    for advisory in candidates:
                        status, reason = self._correlate(fingerprint, advisory)
                        results.append(
                            {
                                "asset_id": asset["asset_id"],
                                "component": fingerprint,
                                "advisory_id": advisory["advisory_id"],
                                "status": status,
                                "reason": reason,
                                "confirmed_vulnerable": False,
                                "fingerprint_provenance": "user_supplied_structured_metadata",
                                "source_verified": False,
                                "source_documents": [
                                    {
                                        "id": source["id"],
                                        "version": source["version"],
                                        "metadata_sha256": source["metadata_sha256"],
                                        "import_id": source["import_id"],
                                    }
                                    for source in advisory["sources"]
                                ],
                            }
                        )
            catalogue_snapshot = [
                {
                    "advisory_id": advisory["advisory_id"],
                    "has_conflicts": advisory["has_conflicts"],
                    "sources": [
                        {
                            "id": source["id"],
                            "version": source["version"],
                            "metadata_sha256": source["metadata_sha256"],
                        }
                        for source in advisory["sources"]
                    ],
                }
                for advisory in catalogue
            ]
            result = self.store._create(
                c,
                MATCHES,
                {
                    "project_id": project_id,
                    "project_version": data["project_version"],
                    "immutable": True,
                    "matcher_version": MATCHER_VERSION,
                    "fingerprints": data["assets"],
                    "fingerprints_sha256": _digest(data["assets"]),
                    "catalogue_sha256": _digest(catalogue_snapshot),
                    "catalogue_snapshot": catalogue_snapshot,
                    "results": results,
                    "source_verified": False,
                    "confirmed_vulnerable": False,
                    "limitations": list(LIMITATIONS),
                },
                actor,
                "private",
                None,
            )
            self.repo.event(
                c,
                actor,
                project_id,
                "intelligence.matched",
                {
                    "match_id": result["id"],
                    "result_count": len(results),
                    "catalogue_sha256": result["catalogue_sha256"],
                },
            )
            return self.service._done(c, actor, command_id, data, result, project_id)
