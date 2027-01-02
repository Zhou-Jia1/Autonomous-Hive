"""Opt-in reverse polling client: python -m hive.assistant.device_client --help.

The token is read from HIVE_ASSISTANT_DEVICE_TOKEN. No login Cookie or model key
is copied to the device. Workspace I/O requires an explicit --allow-workspace-files.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .devices import execute_local_command


class DeviceClient:
    def __init__(self, server, device_id, token, workspace, *, allow_workspace_files=False, transport=None):
        parsed = urlsplit(server)
        if parsed.scheme != "https" and not (
            parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        ):
            raise ValueError("Device server requires HTTPS or loopback HTTP")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("Device server URL cannot contain credentials, query or fragment")
        if not token:
            raise ValueError("Set HIVE_ASSISTANT_DEVICE_TOKEN to the one-time binding credential")
        self.workspace = Path(workspace).resolve(strict=True)
        if not self.workspace.is_dir() or any(
            (self.workspace / name).exists() for name in ("vault.key", "hive.db")
        ):
            raise ValueError("Choose a dedicated device workspace outside the platform data directory")
        self.capabilities = ["diagnostics", "workspace_files"] if allow_workspace_files else ["diagnostics"]
        self.prefix = f"/api/platform/v1/ai/devices/{device_id}/channel"
        self.http = httpx.Client(
            base_url=server.rstrip("/"),
            headers={"Authorization": "Bearer " + token},
            timeout=20,
            follow_redirects=False,
            transport=transport,
        )
        # Only outcomes and fingerprints are saved; the binding secret stays in the process environment.
        self.ledger_path = self.workspace / ".assistant-device-receipts.sqlite"
        with sqlite3.connect(self.ledger_path) as c:
            c.execute(
                "CREATE TABLE IF NOT EXISTS receipts(id TEXT PRIMARY KEY,fingerprint TEXT NOT NULL,outcome TEXT NOT NULL)"
            )

    def _post(self, path, body):
        response = self.http.post(self.prefix + path, json=body)
        response.raise_for_status()
        return response.json()

    def once(self):
        poll = self._post("/poll", {"capabilities": self.capabilities})
        outcomes = []
        for command in poll["commands"]:
            fingerprint = hashlib.sha256(
                json.dumps(
                    {"action": command["action"], "arguments": command["arguments"]},
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest()
            with sqlite3.connect(self.ledger_path) as c:
                previous = c.execute(
                    "SELECT fingerprint,outcome FROM receipts WHERE id=?", (command["id"],)
                ).fetchone()
            if previous:
                if previous[0] != fingerprint:
                    raise ValueError("Device command id was reused for different input")
                outcome = json.loads(previous[1])
            else:
                self._post(
                    "/commands/" + command["id"] + "/authorize", {"delivery_token": command["delivery_token"]}
                )
                try:
                    if (
                        command["action"].startswith("workspace.")
                        and "workspace_files" not in self.capabilities
                    ):
                        raise ValueError("Workspace access was not enabled for this local client")
                    outcome = {
                        "status": "succeeded",
                        "result": execute_local_command(command, self.workspace),
                    }
                except (OSError, UnicodeError, ValueError) as error:
                    outcome = {"status": "failed", "error": str(error)[:1000]}
                with sqlite3.connect(self.ledger_path) as c:
                    c.execute(
                        "INSERT INTO receipts(id,fingerprint,outcome) VALUES(?,?,?)",
                        (command["id"], fingerprint, json.dumps(outcome, ensure_ascii=False)),
                    )
            receipt = self._post(
                "/commands/" + command["id"] + "/receipt",
                {**outcome, "delivery_token": command["delivery_token"]},
            )
            outcomes.append(receipt)
        return outcomes

    def close(self):
        self.http.close()


def main():
    parser = argparse.ArgumentParser(description="Restricted assistant device reverse polling client")
    parser.add_argument("--server", required=True)
    parser.add_argument("--device-id", required=True)
    parser.add_argument("--workspace", required=True, help="Existing dedicated execution directory")
    parser.add_argument(
        "--allow-workspace-files", action="store_true", help="Explicitly allow bounded text file I/O"
    )
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    client = DeviceClient(
        args.server,
        args.device_id,
        os.environ.get("HIVE_ASSISTANT_DEVICE_TOKEN"),
        args.workspace,
        allow_workspace_files=args.allow_workspace_files,
    )
    try:
        while True:
            client.once()
            if args.once:
                break
            time.sleep(3)
    finally:
        client.close()


if __name__ == "__main__":
    main()
