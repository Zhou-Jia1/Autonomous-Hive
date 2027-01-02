"""Current-authority deterministic checks with pinned, bounded read-only HTTP."""

from __future__ import annotations

import base64
import hashlib
import http.client
import ipaddress
import json
import os
import queue
import socket
import ssl
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import unquote, urljoin, urlsplit

from hive.store import AccessError

from .checks import CHECKS, configuration_observations, observation, source_candidates, traffic_observations

_DNS_SLOTS = threading.BoundedSemaphore(4)
_READ_ONLY_METHODS = {"GET", "HEAD", "OPTIONS"}
_REDIRECTS = {301, 302, 303, 307, 308}


def _public_ip(value):
    address = ipaddress.ip_address(value)
    mapped = getattr(address, "ipv4_mapped", None)
    if (
        not address.is_global
        or address.is_multicast
        or address.is_unspecified
        or address.is_reserved
        or getattr(address, "is_site_local", False)
        or mapped is not None
    ):
        raise ValueError("HTTP requires a public unicast address (公网地址).")
    # Avoid translation/tunnel ranges that can address private IPv4 endpoints.
    if address.version == 6 and (
        address in ipaddress.ip_network("64:ff9b::/96")
        or address in ipaddress.ip_network("2002::/16")
        or address in ipaddress.ip_network("2001::/32")
    ):
        raise ValueError("HTTP tunnel/translation addresses are not admitted.")
    return str(address)


def _parse_url(url):
    if not isinstance(url, str) or len(url) > 4096 or any(ord(char) <= 32 for char in url) or "\\" in url:
        raise ValueError("Invalid HTTP URL.")
    parts = urlsplit(url)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
    ):
        raise ValueError("Only HTTP URLs without user information are allowed.")
    host = parts.hostname.encode("idna").decode("ascii").lower().rstrip(".")
    if host in {"localhost", "metadata.google.internal"} or host.endswith(
        (".localhost", ".local", ".internal")
    ):
        raise ValueError("Private and metadata hostnames are blocked.")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        _public_ip(str(literal))
    port = parts.port or (443 if parts.scheme == "https" else 80)
    path = parts.path or "/"
    decoded = path
    for _ in range(4):
        next_value = unquote(decoded)
        if next_value == decoded:
            break
        decoded = next_value
    if any(segment in {".", ".."} for segment in decoded.split("/")) or "\\" in decoded or "%" in decoded:
        raise ValueError("Ambiguous or traversing HTTP path is blocked.")
    if any(ord(char) < 32 for char in decoded):
        raise ValueError("Control characters in paths are blocked.")
    return parts, host, port


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Check deadline exceeded.")
    return remaining


def _bounded_lookup(resolver, host, port, timeout):
    """Bound both DNS wait time and the number of abandoned resolver threads."""
    if not _DNS_SLOTS.acquire(blocking=False):
        raise TimeoutError("DNS resolver capacity exhausted.")
    response = queue.Queue(maxsize=1)

    def resolve():
        try:
            response.put((True, resolver(host, port)))
        except Exception as exc:  # noqa: BLE001 - propagate resolver errors through the bounded queue
            response.put((False, exc))
        finally:
            _DNS_SLOTS.release()

    threading.Thread(target=resolve, daemon=True, name="security-dns").start()
    try:
        success, value = response.get(timeout=timeout)
    except queue.Empty as exc:
        raise TimeoutError("DNS resolution deadline exceeded.") from exc
    if not success:
        raise value
    return value


def _resolve(host, port):
    return list(dict.fromkeys(item[4][0] for item in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)))


@dataclass
class HTTPExchange:
    url: str
    method: str
    status: int
    headers: list[tuple[str, str]] = field(default_factory=list)
    body: bytes = b""
    truncated: bool = False
    peer_ip: str = ""
    request_headers: list[tuple[str, str]] = field(default_factory=list)
    reason: str = ""
    version: int = 11


class _HeaderBudget:
    def __init__(self, reader):
        self.reader, self.remaining, self.active = reader, 65536, True

    def readline(self, limit=-1):
        if not self.active:
            return self.reader.readline(limit)
        limit = min(limit, self.remaining + 1) if limit >= 0 else self.remaining + 1
        line = self.reader.readline(limit)
        self.remaining -= len(line)
        if self.remaining < 0:
            raise ValueError("Response headers exceed the 64 KiB limit.")
        return line

    def __getattr__(self, name):
        return getattr(self.reader, name)


class _BoundedResponse(http.client.HTTPResponse):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fp = _HeaderBudget(self.fp)

    def begin(self):
        super().begin()
        self.fp.active = False


class _PinnedConnection(http.client.HTTPConnection):
    response_class = _BoundedResponse

    def __init__(self, host, port, address, *, secure, timeout):
        super().__init__(host, port, timeout=timeout)
        self.address, self.secure = address, secure
        self.deadline = time.monotonic() + timeout

    def connect(self):
        # Numeric sockaddr only. DNS cannot change between validation and connect.
        family = socket.AF_INET6 if ":" in self.address else socket.AF_INET
        remaining = _remaining(self.deadline)
        self.sock = socket.socket(family, socket.SOCK_STREAM)
        self.sock.settimeout(remaining)
        self.sock.connect((self.address, self.port))
        if self.secure:
            context = ssl.create_default_context()
            self.sock = context.wrap_socket(
                self.sock, server_hostname=self.host, do_handshake_on_connect=False
            )
            self.sock.do_handshake()


class PinnedHTTPTransport:
    """No proxy/environment credentials, automatic redirects, or ambient cookie jar."""

    def request(self, *, url, method, address, timeout, max_bytes):
        if method not in _READ_ONLY_METHODS:
            raise ValueError("HTTP method is not read-only.")
        parts, host, port = _parse_url(url)
        address = _public_ip(address)
        timeout = min(max(float(timeout), 0.001), 60)
        max_bytes = min(max(int(max_bytes), 1), 1024 * 1024)
        connection = _PinnedConnection(host, port, address, secure=parts.scheme == "https", timeout=timeout)
        expired = threading.Event()
        active_socket = [None]

        def abort():
            expired.set()
            # getresponse() can detach/close connection.sock while a response
            # makefile still owns its descriptor (HTTP/1.0 or Connection: close).
            sock = connection.sock or active_socket[0]
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                sock.close()

        timer = threading.Timer(timeout, abort)
        timer.daemon = True
        timer.start()
        try:
            path = parts.path or "/"
            if parts.query:
                path += "?" + parts.query
            host_header = f"[{host}]" if ":" in host else host
            if port != (443 if parts.scheme == "https" else 80):
                host_header += f":{port}"
            request_headers = [
                ("Host", host_header),
                ("User-Agent", "Hive-Security-ReadOnly/1"),
                ("Accept-Encoding", "identity"),
                ("Connection", "close"),
            ]
            connection.request(
                method,
                path,
                headers=dict(request_headers),
            )
            active_socket[0] = connection.sock
            if expired.is_set():
                raise TimeoutError("HTTP deadline exceeded.")
            response = connection.getresponse()
            body = response.read(max_bytes + 1)
            if expired.is_set():
                raise TimeoutError("HTTP deadline exceeded.")
            return HTTPExchange(
                url=url,
                method=method,
                status=response.status,
                headers=response.getheaders(),
                body=body[:max_bytes],
                truncated=len(body) > max_bytes,
                peer_ip=address,
                request_headers=request_headers,
                reason=response.reason,
                version=response.version,
            )
        finally:
            timer.cancel()
            connection.close()


def _evidence(exchange, run, asset, check_id):
    # Raw content goes only to private immutable evidence storage, never observations.
    payload = {
        "request": {"method": exchange.method, "url": exchange.url, "headers": exchange.request_headers},
        "response": {
            "status": exchange.status,
            "reason": exchange.reason,
            "http_version": exchange.version,
            "headers": exchange.headers,
            "body": {"encoding": "base64", "data": base64.b64encode(exchange.body).decode("ascii")},
        },
        "peer_ip": exchange.peer_ip,
        "truncated": exchange.truncated,
    }
    return {
        "evidence_type": "http_exchange",
        "content": json.dumps(payload, ensure_ascii=False),
        "media_type": "application/json",
        "run_id": run["id"],
        "asset_id": asset["id"],
        "check_id": check_id,
        "metadata": {
            "truncated": exchange.truncated,
            "body_sha256": hashlib.sha256(exchange.body).hexdigest(),
            "body_bytes": len(exchange.body),
        },
    }


class Executor:
    def __init__(self, service, *, transport=None, resolver=None, lab=None):
        self.service = service
        self.transport = transport or PinnedHTTPTransport()
        self.resolver = resolver or _resolve
        self.lab = lab
        self._rate_lock = threading.Lock()
        self._next_request = {}

    def health(self, actor=None):
        from .lab import DockerFixtureLab
        from .tool_definitions import capabilities

        if self.lab is None:
            self.lab = DockerFixtureLab()
        return capabilities(lab=self.lab)

    def _admit(self, actor, run, asset, *, url=None, method="GET", check_id=None):
        current = self.service.admit_execution(actor, run, asset, url=url, method=method)
        if check_id and check_id not in current["project"].get("allowed_checks", []):
            raise AccessError("Check is not in the current project allowlist.")
        if check_id and check_id not in current["run"].get("checks", []):
            raise AccessError("Check was not selected in the current run.")
        if url is not None:
            from .policy import url_in_scope

            _parse_url(url)
            if not url_in_scope(
                url, current["project"].get("targets", []), current["grant"].get("domains", [])
            ):
                raise AccessError("URL is outside the project/grant scope intersection.")
        return current

    def _rate_limit(self, project_id, rate, deadline):
        interval = 1 / min(max(float(rate), 0.01), 10)
        with self._rate_lock:
            now = time.monotonic()
            scheduled = max(now, self._next_request.get(project_id, now))
            self._next_request[project_id] = scheduled + interval
            if len(self._next_request) > 1024:
                self._next_request = {key: value for key, value in self._next_request.items() if value >= now}
        while (delay := scheduled - time.monotonic()) > 0:
            if delay >= _remaining(deadline):
                raise TimeoutError("Rate limit exceeds the remaining check deadline.")
            time.sleep(delay)

    def execute(self, actor, run, asset, check_id):
        started = time.monotonic()
        result = {
            "check_id": check_id,
            "asset_id": asset["id"],
            "status": "blocked",
            "observations": [],
            "evidence": [],
            "metrics": {"requests": 0, "response_bytes": 0},
        }
        try:
            if check_id not in CHECKS:
                raise ValueError("Unknown deterministic check.")
            current = self._admit(actor, run, asset, check_id=check_id)
            asset, run = current["asset"], current["run"]
            if asset.get("asset_type") not in CHECKS[check_id].asset_types:
                raise ValueError("Check does not support this asset type.")
            project = current["project"]
            rules = project.get("rules") or {}
            timeout = min(max(float(rules.get("timeout_seconds", 10)), 0.01), 60)
            deadline = started + timeout
            if check_id.startswith("http."):
                self._http(actor, run, asset, check_id, result, rules, deadline)
            elif check_id == "source.static_candidates":
                self._source(actor, run, asset, result, deadline)
            elif check_id == "traffic.review":
                self._traffic(actor, run, asset, result, deadline)
            elif check_id == "lab.http_fixture":
                if project.get("environment") != "lab" or asset.get("asset_type") != "lab":
                    raise AccessError("Lab execution requires a project-bound lab asset.")
                if self.lab is None:
                    from .lab import DockerFixtureLab

                    self.lab = DockerFixtureLab()
                receipt = self.lab.run_fixture(
                    admit=lambda: self._admit(actor, run, asset, check_id=check_id),
                    deadline=deadline,
                )
                result.update(
                    {key: value for key, value in receipt.items() if key not in {"asset_id", "check_id"}}
                )
                for evidence in result["evidence"]:
                    evidence.update(run_id=run["id"], asset_id=asset["id"], check_id=check_id)
            _remaining(deadline)
            self._admit(actor, run, asset, check_id=check_id)
        except (AccessError, ValueError) as exc:
            result.update(status="blocked", reason=str(exc)[:300])
        except TimeoutError:
            result.update(status="failed", reason="Check deadline exceeded.")
        except (OSError, http.client.HTTPException):
            result.update(status="failed", reason="HTTP/DNS transport failed; coverage is incomplete.")
        except Exception:  # noqa: BLE001 - tool boundary must return a failed, incomplete-coverage receipt
            result.update(status="failed", reason="Controlled check failed; coverage is incomplete.")
        result["metrics"]["duration_seconds"] = round(time.monotonic() - started, 4)
        return result

    def _http(self, actor, run, asset, check_id, result, rules, deadline):
        exchanges = []
        max_bytes = min(max(int(rules.get("max_response_bytes", 65536)), 1), 1024 * 1024)
        for method in CHECKS[check_id].methods:
            url = asset.get("url", "")
            for redirect in range(4):
                current = self._admit(actor, run, asset, url=url, method=method, check_id=check_id)
                _, host, port = _parse_url(url)
                addresses = _bounded_lookup(self.resolver, host, port, _remaining(deadline))
                if not addresses or len(addresses) > 64:
                    raise ValueError("DNS must resolve to a bounded nonempty public address set.")
                addresses = [_public_ip(item) for item in addresses]
                if hasattr(self.service, "repo") and hasattr(self.service, "store"):
                    from .governance import GovernanceService

                    GovernanceService(self.service).wait(actor, run, asset, url, method, deadline)
                else:
                    self._rate_limit(current["project"]["id"], rules.get("requests_per_second", 1), deadline)
                self._admit(actor, run, asset, url=url, method=method, check_id=check_id)
                result["metrics"]["requests"] += 1
                exchange = self.transport.request(
                    url=url,
                    method=method,
                    address=addresses[0],
                    timeout=_remaining(deadline),
                    max_bytes=max_bytes,
                )
                result["metrics"]["response_bytes"] += len(exchange.body)
                result["evidence"].append(_evidence(exchange, run, asset, check_id))
                self._admit(actor, run, asset, url=url, method=method, check_id=check_id)
                if exchange.status not in _REDIRECTS:
                    exchanges.append(exchange)
                    break
                locations = [value for name, value in exchange.headers if name.lower() == "location"]
                if len(locations) != 1 or redirect == 3:
                    raise ValueError("Missing/ambiguous redirect or redirect limit reached.")
                url = urljoin(url, locations[0])
        if check_id == "http.configuration":
            result["observations"] = configuration_observations(exchanges[-1])
        else:
            result["observations"] = [
                observation(
                    "Read-only HTTP responses captured",
                    "HEAD and GET were captured independently. Status differences alone do not establish a vulnerability.",
                    statuses=[{"method": item.method, "status": item.status} for item in exchanges],
                )
            ]
        result["status"] = "observed" if result["observations"] else "passed"

    def _source(self, actor, run, asset, result, deadline):
        coding = getattr(self.service.runtime.tools, "coding", None)
        if coding is None or not asset.get("source_id"):
            raise ValueError("A current owned coding source reference is required.")
        reader = getattr(self.service, "read_source_for_check", None)

        def checkpoint():
            _remaining(deadline)
            self._admit(actor, run, asset, check_id="source.static_candidates")
            _remaining(deadline)

        checkpoint()
        snapshot = (
            reader(actor, run, asset, deadline=deadline, cancel=checkpoint) if callable(reader) else None
        )
        source = (
            snapshot["source"] if snapshot else coding._owned(actor, "coding_sources", asset["source_id"])
        )
        if source.get("status") != "ready":
            raise ValueError("Source snapshot is not ready.")
        boundary = coding.source_directory(source)
        root = snapshot["directory"] if snapshot else boundary / source["source_subdirectory"]
        if snapshot and snapshot["sha256"] != source["sha256"]:
            raise AccessError("Current domain source digest does not match the immutable import.")
        if not root.resolve().is_relative_to(boundary.resolve()) or not root.is_dir():
            raise AccessError("Source snapshot escaped its owned import directory.")
        for parent in (root, *root.parents):
            if parent.is_symlink() or getattr(parent, "is_junction", lambda: False)():
                raise AccessError("Source snapshot contains a link or junction.")
            if parent == boundary:
                break
        paths = []
        nodes = 0
        for directory, folders, names in os.walk(root, followlinks=False):
            _remaining(deadline)
            for name in [*folders, *names]:
                checkpoint()
                path = root.__class__(directory) / name
                nodes += 1
                if nodes > 20000 or path.is_symlink() or getattr(path, "is_junction", lambda: False)():
                    raise AccessError("Source snapshot contains a link or exceeds the traversal limit.")
                if not path.resolve().is_relative_to(root.resolve()):
                    raise AccessError("Source path escaped the snapshot.")
                if path.is_file():
                    paths.append(path)
        digest = hashlib.sha256()
        total = scanned_bytes = scanned_files = 0
        observations = []
        for path in sorted(paths):
            _remaining(deadline)
            if len(paths) > 10000:
                raise ValueError("Source file limit exceeded.")
            digest.update(path.relative_to(root).as_posix().encode())
            digest.update(b"\0")
            file_digest = hashlib.sha256()
            content = bytearray()
            file_size = path.stat().st_size
            collect = (
                scanned_files < 512
                and scanned_bytes + file_size <= 4 * 1024 * 1024
                and file_size <= 256 * 1024
            )
            with path.open("rb") as stream:
                while True:
                    checkpoint()
                    chunk = stream.read(65536)
                    _remaining(deadline)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > 250 * 1024 * 1024:
                        raise ValueError("Source byte limit exceeded.")
                    file_digest.update(chunk)
                    if collect:
                        content.extend(chunk)
            digest.update(file_digest.digest())
            self._admit(actor, run, asset, check_id="source.static_candidates")
            if collect:
                scanned_files += 1
                scanned_bytes += len(content)
                if b"\0" not in content and len(observations) < 100:
                    observations.extend(
                        source_candidates(
                            path.relative_to(root).as_posix(),
                            content.decode("utf8", errors="replace"),
                            remaining=100 - len(observations),
                        )
                    )
        if not paths or digest.hexdigest() != source.get("sha256"):
            raise AccessError("Source snapshot digest changed; re-import is required.")
        metadata = {
            "source_id": source["id"],
            "source_sha256": source["sha256"],
            "files": len(paths),
            "analyzed_files": scanned_files,
            "analyzed_bytes": scanned_bytes,
            "candidate_limit_reached": len(observations) >= 100,
            "truncated": scanned_files < len(paths),
        }
        result["observations"] = observations
        result["evidence"] = [
            {
                "evidence_type": "source_analysis",
                "content": json.dumps({"summary": metadata, "candidates": observations}, ensure_ascii=False),
                "media_type": "application/json",
                "metadata": metadata,
                "run_id": run["id"],
                "asset_id": asset["id"],
                "check_id": "source.static_candidates",
            }
        ]
        result["status"] = "observed" if observations else ("skipped" if metadata["truncated"] else "passed")
        if metadata["truncated"]:
            result["reason"] = (
                "Source review was bounded; files outside the analysis budget remain unreviewed."
            )
        result["metrics"].update(source_files=scanned_files, source_bytes=scanned_bytes)

    def _traffic(self, actor, run, asset, result, deadline):
        reader = getattr(self.service, "read_traffic_for_check", None)
        if reader is None:
            raise ValueError("A controlled imported-traffic reader is not configured.")
        traffic = reader(actor, run, asset)
        entries = traffic.get("log", traffic).get("entries", [])
        if not entries:
            result.update(
                status="skipped", reason="No authorized imported traffic is available for this asset."
            )
            return
        review = traffic_observations(traffic, checkpoint=lambda: _remaining(deadline))
        result["observations"] = review.pop("observations")
        result["status"] = (
            "skipped" if review["truncated"] else ("observed" if result["observations"] else "passed")
        )
        if review["truncated"]:
            result["reason"] = (
                "Imported traffic review stopped at a configured limit; the remaining entries are unreviewed."
            )
        result["metrics"].update(
            reviewed_entries=review["reviewed_entries"], unreviewed_entries=review["unreviewed_entries"]
        )
        result["evidence"] = [
            {
                "evidence_type": "traffic_analysis",
                "media_type": "application/json",
                "content": json.dumps({"observations": result["observations"], "review": review}),
                "metadata": {
                    "replayed": False,
                    **review,
                },
                "run_id": run["id"],
                "asset_id": asset["id"],
                "check_id": "traffic.review",
            }
        ]
