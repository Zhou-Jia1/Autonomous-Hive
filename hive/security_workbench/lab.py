"""Fixed HTTP acceptance fixture in an owned network-none Docker container.

The script, image and executable are server constants. No host port, user command,
target URL, mount, environment credential or shell is passed to the container.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
import uuid

from hive.store import AccessError

from .checks import observation

_IMAGE = "hive-assistant-desktop:20261129"
_LABEL = "hive.security.lab"
_OWNER = "hive.security.lab.owner"
_FIXTURE = r"""
import http.client
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass
    def do_HEAD(self):
        self.do_GET()
    def do_GET(self):
        if self.path not in ("/health", "/configuration"):
            self.send_error(404)
            return
        body = b"isolated-hive-security-fixture\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        if self.path == "/configuration":
            self.send_header("Set-Cookie", "fixture=nonsecret; Path=/")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

server = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
thread = threading.Thread(target=server.serve_forever, daemon=True)
thread.start()
exchanges = []
try:
    for method, path in (("HEAD", "/health"), ("GET", "/configuration")):
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
        try:
            connection.request(method, path)
            response = connection.getresponse()
            body = response.read(4097)
            if len(body) > 4096 or response.status != 200:
                raise RuntimeError("Unexpected fixture receipt")
            exchanges.append({"request": {"method": method, "path": path},
                              "response": {"status": response.status, "headers": response.getheaders(),
                                           "body": body.decode("utf8")}})
        finally:
            connection.close()
    print(json.dumps({"fixture": "hive-http-v1", "exchanges": exchanges}))
finally:
    server.shutdown()
    server.server_close()
    thread.join(timeout=3)
"""


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Isolated fixture deadline exceeded.")
    return remaining


class DockerFixtureLab:
    def __init__(self):
        self.owner = uuid.uuid4().hex

    @staticmethod
    def _command(arguments, timeout=10, *, deadline=None, admit=None):
        if admit:
            admit()
        if deadline is not None:
            timeout = min(timeout, _remaining(deadline))
        try:
            result = subprocess.run(
                ["docker", *arguments],
                capture_output=True,
                text=True,
                encoding="utf8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            if deadline is not None:
                raise TimeoutError("Docker command exceeded the shared fixture deadline.") from exc
            raise
        if deadline is not None:
            _remaining(deadline)
        return result

    def health(self, *, deadline=None, admit=None):
        try:
            image = self._command(["image", "inspect", _IMAGE], deadline=deadline, admit=admit)
            if image.returncode:
                return {
                    "available": False,
                    "reason": "Required local fixture image is unavailable; no image is pulled.",
                    "image": _IMAGE,
                }
            return {"available": True, "image": _IMAGE, "network": "none", "arbitrary_commands": False}
        except (OSError, subprocess.TimeoutExpired) as exc:
            if deadline is not None and isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
                raise TimeoutError("Docker health exhausted the shared fixture deadline.") from exc
            return {
                "available": False,
                "reason": "Docker daemon/CLI is unavailable or timed out.",
                "image": _IMAGE,
            }

    def _owned(self, container, *, deadline=None, admit=None):
        inspected = self._command(["container", "inspect", container], deadline=deadline, admit=admit)
        if inspected.returncode:
            raise ValueError("Owned lab container is unavailable.")
        data = json.loads(inspected.stdout)[0]
        labels = data.get("Config", {}).get("Labels") or {}
        exact_identity = data.get("Id") == container or data.get("Name") == "/" + container
        if not exact_identity or labels.get(_LABEL) != "v1" or labels.get(_OWNER) != self.owner:
            raise AccessError("Lab controller refuses a container it does not own.")
        return data

    def _cleanup(self, container, *, deadline):
        state = self._owned(container, deadline=deadline)
        removed = self._command(["container", "rm", "--force", state["Id"]], deadline=deadline)
        if removed.returncode:
            raise ValueError("Owned lab container cleanup failed.")

    def _defer_cleanup(self, container, process):
        """Only teardown continues after an expired check; no probe can resume."""

        def reap():
            cleanup_deadline = time.monotonic() + 5
            while time.monotonic() < cleanup_deadline:
                try:
                    self._cleanup(container, deadline=cleanup_deadline)
                    break
                except (OSError, TimeoutError, ValueError):
                    time.sleep(0.1)
            if process is not None:
                try:
                    process.communicate(timeout=0.1)
                except (OSError, subprocess.TimeoutExpired):
                    pass

        threading.Thread(target=reap, daemon=True, name="security-lab-cleanup").start()

    def run_fixture(self, *, admit=None, deadline=None):
        admit = admit or (lambda: None)
        deadline = deadline if deadline is not None else time.monotonic() + 20
        budget = _remaining(deadline)
        # Do not create a container without enough budget to verify ownership
        # and remove it. Every active phase shares this one absolute deadline.
        if budget < 0.5:
            raise TimeoutError("Fixture budget cannot accommodate verified container cleanup.")
        execution_deadline = deadline - min(1.0, budget / 4)
        admit()
        if not self.health(deadline=execution_deadline, admit=admit)["available"]:
            return {
                "status": "blocked",
                "reason": "Isolated fixture image or Docker is unavailable.",
                "observations": [],
                "evidence": [],
                "metrics": {"requests": 0, "response_bytes": 0},
            }
        container = None
        process = None
        name = "hive-security-lab-" + uuid.uuid4().hex
        creation_attempted = False
        try:
            admit()
            creation_attempted = True
            created = self._command(
                [
                    "create",
                    "--name",
                    name,
                    "--label",
                    _LABEL + "=v1",
                    "--label",
                    _OWNER + "=" + self.owner,
                    "--network",
                    "none",
                    "--read-only",
                    "--cap-drop",
                    "ALL",
                    "--security-opt",
                    "no-new-privileges",
                    "--user",
                    "10001:10001",
                    "--pids-limit",
                    "64",
                    "--memory",
                    "128m",
                    "--cpus",
                    "0.5",
                    "--tmpfs",
                    "/tmp:rw,noexec,nosuid,size=16m",
                    "--entrypoint",
                    "python3",
                    _IMAGE,
                    "-I",
                    "-B",
                    "-c",
                    _FIXTURE,
                ],
                deadline=execution_deadline,
                admit=admit,
            )
            if created.returncode:
                raise ValueError("Isolated fixture container creation failed.")
            container = created.stdout.strip()
            state = self._owned(container, deadline=execution_deadline, admit=admit)
            host = state["HostConfig"]
            if (
                host.get("NetworkMode") != "none"
                or not host.get("ReadonlyRootfs")
                or host.get("Binds")
                or host.get("PortBindings")
            ):
                raise AccessError("Fixture container isolation verification failed.")
            admit()
            _remaining(execution_deadline)
            process = subprocess.Popen(
                ["docker", "start", "--attach", container],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf8",
                errors="replace",
            )
            while True:
                admit()
                remaining = _remaining(execution_deadline)
                try:
                    output, _errors = process.communicate(timeout=min(0.05, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
            admit()
            if process.returncode or len(output) > 65536:
                raise ValueError("Isolated fixture did not return a bounded successful receipt.")
            receipt = json.loads(output)
            if receipt.get("fixture") != "hive-http-v1" or len(receipt.get("exchanges", [])) != 2:
                raise ValueError("Unexpected isolated fixture receipt.")
            state = self._owned(container, deadline=execution_deadline, admit=admit)
            if state.get("State", {}).get("ExitCode") != 0:
                raise ValueError("Isolated fixture process failed.")
            isolation = {
                "network": "none",
                "read_only": True,
                "labels_verified": True,
                "container_id": container,
                "image_id": state["Image"],
                "host_ports": False,
                "arbitrary_target": False,
            }
            observations = [
                observation(
                    "Isolated HTTP fixture completed",
                    "Two real read-only requests reached only the fixed loopback service in a network-none container.",
                ),
                observation(
                    "Fixture cookie configuration observed",
                    "The fixed fixture omits cookie protection attributes to exercise informational observations.",
                ),
            ]
            return {
                "status": "observed",
                "observations": observations,
                "evidence": [
                    {
                        "evidence_type": "lab_receipt",
                        "media_type": "application/json",
                        "content": json.dumps({"receipt": receipt, "isolation": isolation}),
                        "metadata": isolation,
                    }
                ],
                "metrics": {
                    "requests": 2,
                    "response_bytes": sum(
                        len(item["response"]["body"].encode()) for item in receipt["exchanges"]
                    ),
                },
                "isolation": isolation,
            }
        finally:
            if process is not None and process.poll() is None:
                process.kill()
            if creation_attempted:
                try:
                    # The cleanup reserve is part of the original budget.
                    # A timed-out create can still have reached the daemon;
                    # its generated name is checked against both own labels.
                    self._cleanup(container or name, deadline=deadline)
                    if process is not None:
                        process.communicate(timeout=min(0.05, _remaining(deadline)))
                except (OSError, TimeoutError, ValueError, subprocess.TimeoutExpired):
                    self._defer_cleanup(container or name, process)
