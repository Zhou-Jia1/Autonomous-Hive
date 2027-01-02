"""Deterministic scope and current authorization. This module performs no networking."""

import ipaddress
import posixpath
import re
import time
from dataclasses import asdict
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from hive.store import AccessError
from hive.web import host_matches

from .repository import owned, stable


class TargetDomainNotAuthorized(AccessError):
    platform_code = "SECURITY_TARGET_DOMAIN_NOT_GRANTED"


def normalize_url(value):
    if not isinstance(value, str) or not value or len(value) > 4096 or any(ord(c) < 33 for c in value):
        raise ValueError("目标必须是明确的HTTP或HTTPS URL。")
    parts = urlsplit(value)
    if (
        parts.scheme.lower() not in {"http", "https"}
        or not parts.hostname
        or parts.username
        or parts.password
    ):
        raise ValueError("只允许不含账号凭据的HTTP/HTTPS目标。")
    host = parts.hostname.rstrip(".").lower().encode("idna").decode("ascii")
    if (
        "*" in host
        or host in {"localhost", "localhost.localdomain"}
        or host.endswith((".localhost", ".local", ".internal"))
    ):
        raise AccessError("不能授权全网通配或内部主机。")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", host) or "." not in host:
            raise ValueError("目标主机名无效。")
        if host.isdecimal() or any(not label for label in host.split(".")):
            raise ValueError("目标主机名无效。")
    else:
        if not address.is_global:
            raise AccessError("未经核验的非公网地址不属于安全执行范围。")
        host = f"[{host}]" if address.version == 6 else host
    port = parts.port
    if port and port != (443 if parts.scheme.lower() == "https" else 80):
        host += f":{port}"
    path = normalize_path(parts.path or "/")
    return urlunsplit((parts.scheme.lower(), host, path, parts.query, ""))


def normalize_path(path):
    if not isinstance(path, str) or not path.startswith("/") or "\\" in path:
        raise ValueError("范围路径必须从/开始。")
    decoded = path
    for _ in range(4):
        changed = unquote(decoded)
        if changed == decoded:
            break
        decoded = changed
    if (
        "%" in decoded
        or "\\" in decoded
        or any(ord(c) < 32 for c in decoded)
        or "?" in decoded
        or "#" in decoded
    ):
        raise ValueError("范围路径包含歧义编码。")
    normalized = posixpath.normpath(decoded)
    if normalized.startswith("//"):
        normalized = "/" + normalized.lstrip("/")
    return quote(normalized, safe="/!$&'()*+,;=:@-._~")


def domain_allowed(host, domains):
    return any(host_matches(host, str(domain)) for domain in domains or [])


def normalize_targets(targets, domains):
    if not targets:
        raise ValueError("HTTP项目必须包含明确的非空目标范围。")
    result = []
    for target in targets:
        target = target.model_dump() if hasattr(target, "model_dump") else dict(target)
        url = normalize_url(target["url"])
        parsed = urlsplit(url)
        if not domain_allowed(parsed.hostname, domains):
            raise TargetDomainNotAuthorized("项目目标未获当前授权域名允许。")
        prefix = normalize_path(target.get("path_prefix") or parsed.path or "/")
        result.append(
            {
                "url": urlunsplit((parsed.scheme, parsed.netloc, "/", "", "")),
                "path_prefix": prefix,
                "include_subdomains": bool(target.get("include_subdomains", False)),
            }
        )
    unique = {stable(target): target for target in result}
    return sorted(unique.values(), key=lambda target: (target["url"], target["path_prefix"]))


def url_in_scope(url, targets, grant_domains):
    try:
        parsed = urlsplit(normalize_url(url))
        if not domain_allowed(parsed.hostname, grant_domains):
            return False
        for target in targets:
            base = urlsplit(target["url"])
            host_ok = parsed.hostname == base.hostname or (
                target.get("include_subdomains", False) and parsed.hostname.endswith("." + base.hostname)
            )
            prefix = normalize_path(target.get("path_prefix", "/")).rstrip("/")
            if (
                host_ok
                and (parsed.scheme, parsed.port) == (base.scheme, base.port)
                and (not prefix or parsed.path == prefix or parsed.path.startswith(prefix + "/"))
            ):
                return True
    except (ValueError, AccessError, UnicodeError):
        return False
    return False


def current_grant(store, c, actor, identifier, *, execute=False, tool=None):
    # The grant may be intentionally shared; use Store's current authorization path.
    grant = store._get(c, "grants", identifier, actor)
    if grant.get("revoked") or (grant.get("expires_at") is not None and grant["expires_at"] <= time.time()):
        raise AccessError("安全测试授权已撤销或过期。")
    allowed = grant.get("tools", [])
    if execute and not security_tool_allowed("security.check.execute", allowed):
        raise AccessError("当前授权未包含安全检查执行能力。")
    if tool and not security_tool_allowed(tool, allowed):
        raise AccessError("此安全工具不在当前授权内。")
    return grant


def security_tool_allowed(name, patterns):
    return name.startswith("security.") and any(pattern in {"*", "security.*", name} for pattern in patterns)


def _parent_domains(host):
    while "." in host:
        host = host.split(".", 1)[1]
        yield host


def _project_domain_grant(project, domains):
    """Canonical intersection of the project host ranges with this grant's host ranges."""
    if project.get("environment", "authorized_http") != "authorized_http":
        return []
    patterns = {str(value).lower().strip().rstrip(".") for value in domains or []}
    subtrees = {value[2:] for value in patterns if value.startswith("*.")}
    exact = {domain for domain in patterns if domain != "*" and not domain.startswith("*.")}
    result = []
    for target in project.get("targets") or []:
        host = urlsplit(target["url"]).hostname
        ancestor_covers_tree = "*" in patterns or any(parent in subtrees for parent in _parent_domains(host))
        covers_root = ancestor_covers_tree or host in exact
        children = []
        if target.get("include_subdomains"):
            if ancestor_covers_tree or host in subtrees:
                children = ["*"]
            else:
                suffix = "." + host
                # Remove rules already covered by an ancestor wildcard to keep equivalent grants equal.
                for candidate in patterns:
                    base = candidate.removeprefix("*.")
                    if base.endswith(suffix) and not any(parent in subtrees for parent in _parent_domains(base)):
                        children.append(candidate)
                children.sort()
        result.append([host, covers_root, children])
    return result


def scope_digest(project, grant, *, legacy=False):
    fields = {
        key: project.get(key)
        for key in (
            "targets",
            "allowed_checks",
            "grant_id",
            "context",
            "environment",
            "source_ids",
            "source_digests",
            "rules",
        )
    }
    auth = {
        key: grant.get(key)
        for key in ("id", "tools", "domains", "expires_at", "revoked", "allow_private_network")
    }
    if legacy:
        return stable(fields, auth)
    auth["domains"] = _project_domain_grant(project, grant.get("domains"))
    return "v2:" + stable(fields, auth)


def scope_matches(snapshot, project, grant):
    """Old runs retain the complete historical grant fence; new runs compare the scoped v2 representation."""
    if not isinstance(snapshot, str):
        return False
    if snapshot.startswith("v2:"):
        return snapshot == scope_digest(project, grant)
    if not re.fullmatch(r"[a-f0-9]{64}", snapshot):
        return False
    return snapshot == scope_digest(project, grant, legacy=True)


def project_access(store, c, actor, identifier, *, execute=False, tool=None):
    project = owned(store, c, actor, "security_projects", identifier)
    context = project.get("context")
    if context:
        from hive.platform_v1.authorization import AuthorizationService
        from hive.platform_v1.contracts import PlatformContext, PlatformError
        from hive.platform_v1.identity import IdentityService

        repo = getattr(store, "_security_platform_repository", None) or getattr(
            store, "_assistant_platform_repository", None
        )
        if repo is None:
            raise AccessError("当前组织任职校验不可用。")
        try:
            fresh = IdentityService(repo).validate_context(PlatformContext(**context), c=c)
            AuthorizationService(repo).require(fresh, "ai:assistant", c=c)
        except PlatformError as error:
            raise AccessError(str(error)) from error
    if execute:
        if project["status"] != "active":
            raise AccessError("已归档项目不能执行新的安全动作。")
        grant = current_grant(store, c, actor, project["grant_id"], execute=True, tool=tool)
        if project.get("environment", "authorized_http") == "authorized_http":
            normalize_targets(project["targets"], grant.get("domains", []))
    return project


def bind_context(store, c, actor, assignment_id):
    if not assignment_id:
        return None
    from hive.platform_v1.authorization import AuthorizationService
    from hive.platform_v1.contracts import PlatformError
    from hive.platform_v1.identity import IdentityService

    repo = getattr(store, "_security_platform_repository", None) or getattr(
        store, "_assistant_platform_repository", None
    )
    if repo is None:
        raise AccessError("组织任职服务未配置。")
    try:
        context = IdentityService(repo).resolve(actor, assignment_id, c=c)
        AuthorizationService(repo).require(context, "ai:assistant", c=c)
        return asdict(context)
    except PlatformError as error:
        raise AccessError(str(error)) from error
