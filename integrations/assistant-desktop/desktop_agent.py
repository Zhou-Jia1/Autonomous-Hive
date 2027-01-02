"""Small container-only desktop agent. It never receives platform credentials."""
import base64
import hmac
import ipaddress
import json
import os
import select
import signal
import socket
import socketserver
import subprocess
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import websocket

TOKEN = os.environ.pop("HIVE_DESKTOP_AGENT_TOKEN")
POLICY = {"domains": [], "pins": {}, "expires_at": 0}
JOBS = {}
LOCK = threading.RLock()
BROWSER = None
CDP_LOCK = threading.RLock()
LAST_HEARTBEAT = time.time()


def json_get(url):
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=5) as response:
        return json.load(response)


def cdp(method, params=None):
    with CDP_LOCK:
        pages = json_get("http://127.0.0.1:9222/json/list")
        page = next(item for item in pages if item["type"] == "page")
        connection = websocket.create_connection(page["webSocketDebuggerUrl"], timeout=12, suppress_origin=True)
        try:
            connection.send(json.dumps({"id": 1, "method": method, "params": params or {}}))
            while True:
                message = json.loads(connection.recv())
                if message.get("id") == 1:
                    if "error" in message:
                        raise RuntimeError(message["error"]["message"])
                    return message.get("result", {})
        finally:
            connection.close()


def browser():
    global BROWSER
    if BROWSER is not None and BROWSER.poll() is None:
        return
    # Chromium's namespace sandbox is unavailable under cap-drop-all on many hosts.
    # The nonroot, no-new-privileges container is the execution boundary.
    BROWSER = subprocess.Popen(["chromium", "--no-sandbox", "--disable-dev-shm-usage", "--disable-quic",
        "--disable-background-networking", "--disable-sync", "--disable-extensions", "--no-first-run",
        "--disable-features=DnsOverHttps,AsyncDns", "--proxy-server=http://127.0.0.1:8888",
        "--proxy-bypass-list=<-loopback>", "--remote-debugging-address=127.0.0.1",
        "--remote-debugging-port=9222", "--remote-allow-origins=http://127.0.0.1:9222",
        "--user-data-dir=/tmp/chromium", "--window-size=1240,680", "--window-position=5,5", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    for _ in range(80):
        try:
            if json_get("http://127.0.0.1:9222/json/list"):
                return
        except (OSError, ValueError):
            time.sleep(.1)
    raise RuntimeError("Chromium did not become ready")


class PolicyProxy(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class ProxyHandler(socketserver.StreamRequestHandler):
    rbufsize = 0  # Do not strand an HTTP request body in a buffered header reader.
    def handle(self):
        upstream = None
        try:
            line = self.rfile.readline(16385)
            if len(line) > 16384:
                return
            method, target, version = line.decode("ascii").strip().split(" ", 2)
            headers = []
            for _ in range(100):
                header = self.rfile.readline(16385)
                if header in (b"\r\n", b"\n", b""):
                    break
                headers.append(header)
            else:
                return
            parsed = urlsplit("https://" + target if method == "CONNECT" else target)
            host, port = (parsed.hostname or "").lower(), parsed.port or (443 if method == "CONNECT" else 80)
            with LOCK:
                policy = dict(POLICY)
            domains = policy.get("domains", [])
            if (policy.get("expires_at", 0) < time.time() or parsed.username or parsed.password
                or port not in (80, 443) or not any(domain == "*" or host == domain.lstrip("*.")
                or domain.startswith("*.") and host.endswith(domain[1:]) for domain in domains)):
                raise ValueError("Destination is not authorized")
            address = policy.get("pins", {}).get(host)
            if not address:
                addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
                ips = [item[4][0] for item in addresses]
                if not ips or any(not ipaddress.ip_address(item).is_global for item in ips):
                    raise ValueError("Destination must resolve to public addresses")
                address = ips[0]
            if not policy.get("allow_private_network") and not ipaddress.ip_address(address).is_global:
                raise ValueError("Private network denied")
            upstream = socket.create_connection((address, port), timeout=8)
            if method == "CONNECT":
                self.wfile.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                self.wfile.flush()
            else:
                if parsed.scheme != "http":
                    raise ValueError("Plain HTTP required")
                path = (parsed.path or "/") + ("?" + parsed.query if parsed.query else "")
                filtered = [h for h in headers if h.split(b":", 1)[0].lower() not in
                    (b"proxy-authorization", b"proxy-connection", b"connection", b"host")]
                upstream.sendall(f"{method} {path} {version}\r\nHost: {parsed.netloc}\r\nConnection: close\r\n".encode()
                    + b"".join(filtered) + b"\r\n")
            sockets = [self.connection, upstream]
            while time.time() < POLICY.get("expires_at", 0):
                ready, _, _ = select.select(sockets, [], [], .25)
                for source in ready:
                    data = source.recv(65536)
                    if not data:
                        return
                    (upstream if source is self.connection else self.connection).sendall(data)
        except (OSError, ValueError, UnicodeError):
            try:
                self.wfile.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass
        finally:
            if upstream:
                upstream.close()


def stop_job(job):
    job["cancelled"] = True
    process = job.get("process")
    if process is not None and process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=3)
        except ProcessLookupError:
            pass


def run_job(job, action, arguments):
    try:
        if action == "terminal.exec":
            command = arguments["command"]
            process = subprocess.Popen(["/bin/sh", "-lc", command], cwd="/workspace", env={
                "HOME": "/home/desktop", "PATH": "/usr/local/bin:/usr/bin:/bin", "DISPLAY": ":99",
                "LANG": "C.UTF-8"}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
            job["process"] = process
            if job.get("cancelled"):
                stop_job(job)
            output = bytearray()
            deadline = time.monotonic() + arguments.get("timeout_seconds", 30)
            # Drain continuously and bound retained output; a full pipe cannot block cancellation.
            while process.poll() is None:
                if job.get("cancelled") or time.monotonic() > deadline:
                    stop_job(job)
                    break
                ready, _, _ = select.select([process.stdout], [], [], .1)
                if ready:
                    chunk = os.read(process.stdout.fileno(), 65536)
                    output.extend(chunk[:max(0, 262144 - len(output))])
            # Synchronous commands cannot leave a background child holding the
            # output pipe indefinitely after their shell has exited.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            while True:
                chunk = process.stdout.read(65536)
                if not chunk:
                    break
                output.extend(chunk[:max(0, 262144 - len(output))])
            code = process.wait()
            result = {"exit_code": code, "output": output.decode("utf-8", errors="replace"), "truncated": len(output) >= 262144}
            job["status"] = "cancelled" if job.get("cancelled") else "succeeded" if code == 0 else "failed"
        elif action == "browser.navigate":
            browser()
            result = cdp("Page.navigate", {"url": arguments["url"]})
            if result.get("errorText"):
                raise RuntimeError(result["errorText"])
            for _ in range(120):
                if job.get("cancelled"):
                    cdp("Page.stopLoading")
                    break
                state = cdp("Runtime.evaluate", {"expression": "JSON.stringify({url:location.href,title:document.title,ready:document.readyState})", "returnByValue": True})
                result = json.loads(state["result"]["value"])
                if result["ready"] == "complete":
                    break
                time.sleep(.1)
            job["status"] = "cancelled" if job.get("cancelled") else "succeeded"
        elif action == "browser.state":
            browser()
            state = cdp("Runtime.evaluate", {"expression": "JSON.stringify({url:location.href,title:document.title,ready:document.readyState,text:document.body?.innerText.slice(0,20000)})", "returnByValue": True})
            result = json.loads(state["result"]["value"])
            job["status"] = "succeeded"
        elif action == "screen.capture":
            path = "/tmp/screen-" + job["id"] + ".png"
            subprocess.run(["scrot", path], check=True, timeout=10)
            result = {"mime_type": "image/png", "data_base64": base64.b64encode(Path(path).read_bytes()).decode()}
            Path(path).unlink(missing_ok=True)
            job["status"] = "succeeded"
        elif action.startswith("desktop."):
            if action == "desktop.click":
                args = ["mousemove", str(arguments["x"]), str(arguments["y"]), "click", str(arguments.get("button", 1))]
            elif action == "desktop.type":
                args = ["type", "--clearmodifiers", "--", arguments["text"]]
            else:
                args = ["key", "--clearmodifiers", arguments["key"]]
            process = subprocess.Popen(["xdotool", *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
            job["process"] = process
            if job.get("cancelled"):
                stop_job(job)
            process.communicate(timeout=10)
            result, job["status"] = {"exit_code": process.returncode}, "succeeded" if process.returncode == 0 else "failed"
        else:
            raise ValueError("Unsupported action")
        job["result"] = result
        if job.get("cancelled"):
            job["status"] = "cancelled"
    except Exception as error:  # noqa: BLE001 - a job failure must become a process receipt
        job["status"], job["error"] = "failed", str(error)[:1000]


class Agent(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def respond(self, status, data, mime="application/json"):
        raw = json.dumps(data).encode() if mime == "application/json" else data
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def authorized(self):
        return hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + TOKEN)

    def do_GET(self):
        if not self.authorized():
            return self.respond(401, {"error": "Unauthorized"})
        if self.path == "/health":
            ready = Path("/tmp/.X11-unix/X99").exists() and BROWSER is not None and BROWSER.poll() is None
            try:
                for port in (5900, 5901):
                    with socket.create_connection(("127.0.0.1", port), timeout=1) as connection:
                        ready = ready and connection.recv(12).startswith(b"RFB ")
            except OSError:
                ready = False
            return self.respond(200, {"ready": ready, "uid": os.getuid(), "capabilities": ["browser.navigate", "browser.state", "screen.capture", "terminal.exec", "desktop.click", "desktop.type", "desktop.key"] if ready else []})
        if self.path.startswith("/assets/"):
            root = Path("/usr/share/novnc").resolve()
            path = (root / self.path[len("/assets/"):]).resolve()
            if not path.is_relative_to(root) or not path.is_file() or path.suffix not in (".js", ".css", ".svg", ".png"):
                return self.respond(404, {})
            import mimetypes
            return self.respond(200, path.read_bytes(), mimetypes.guess_type(path)[0] or "application/octet-stream")
        if self.path.startswith("/jobs/"):
            job = JOBS.get(self.path.split("/")[-1])
            return self.respond(200 if job else 404, {k: v for k, v in job.items() if k != "process"} if job else {})
        return self.respond(404, {})

    def do_POST(self):
        global LAST_HEARTBEAT
        if not self.authorized():
            return self.respond(401, {"error": "Unauthorized"})
        size = int(self.headers.get("Content-Length", 0))
        if size > 65536:
            return self.respond(413, {})
        data = json.loads(self.rfile.read(size) or b"{}")
        if self.path == "/policy":
            with LOCK:
                # An older monitor snapshot must not erase a navigation's newer
                # DNS pins when the heartbeat races with an admitted command.
                applied = data.get("policy_version", 0) >= POLICY.get("policy_version", 0)
                if applied:
                    POLICY.clear()
                    POLICY.update(data)
                    LAST_HEARTBEAT = time.time()
            return self.respond(200, {"applied": applied})
        if self.path == "/execute":
            identifier = data["id"]
            with LOCK:
                if identifier not in JOBS:
                    JOBS[identifier] = {"id": identifier, "action": data["action"], "status": "running", "cancelled": False}
                    threading.Thread(target=run_job, args=(JOBS[identifier], data["action"], data["arguments"]), daemon=True).start()
            return self.respond(202, {"id": identifier})
        if self.path.startswith("/cancel/"):
            job = JOBS.get(self.path.split("/")[-1])
            if job:
                stop_job(job)
                if job.get("action") == "browser.navigate":
                    cdp("Page.stopLoading")
                deadline = time.monotonic() + 6
                while job["status"] == "running" and time.monotonic() < deadline:
                    time.sleep(.02)
            return self.respond(200, {"cancelled": bool(job and job["status"] != "running")})
        return self.respond(404, {})


def watchdog():
    while True:
        time.sleep(1)
        if time.time() - LAST_HEARTBEAT > 20:
            for job in list(JOBS.values()):
                stop_job(job)
            os._exit(0)


threading.Thread(target=PolicyProxy(("127.0.0.1", 8888), ProxyHandler).serve_forever, daemon=True).start()
browser()
threading.Thread(target=watchdog, daemon=True).start()
ThreadingHTTPServer(("0.0.0.0", 8765), Agent).serve_forever()
