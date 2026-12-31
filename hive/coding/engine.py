"""Container ownership is checked before control. No host command execution API."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

IMAGE = "hive-swarm:633eab4"


class DockerEngine:
    def __init__(self, image=None):
        self.image = image or os.environ.get("HIVE_SWARM_IMAGE", IMAGE)

    def command(self, args, *, env=None, timeout=20):
        docker = shutil.which("docker")
        if not docker:
            raise RuntimeError("Docker runtime unavailable.")
        result = subprocess.run([docker, *args], check=False, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, env=env, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        if result.returncode:
            raise RuntimeError("Docker operation failed. Check the runtime and service status.")
        return result.stdout.strip()

    def health(self):
        if not shutil.which("docker"):
            return {"docker": False, "image": False, "ready": False}
        try:
            self.command(["info", "--format", "{{.ServerVersion}}"], timeout=8)
            self.command(["image", "inspect", self.image, "--format", "{{.Id}}"], timeout=8)
            return {"docker": True, "image": True, "ready": True}
        except (RuntimeError, subprocess.TimeoutExpired):
            return {"docker": True, "image": False, "ready": False}

    @staticmethod
    def name(run):
        if not re.fullmatch(r"[a-f0-9]{32,64}", run["id"]):
            raise ValueError("Invalid coding task ID.")
        return "hive-coding-" + run["id"] + "-" + str(run.get("generation", 1))

    def inspect(self, run):
        name = self.name(run)
        try:
            text = self.command(["inspect", name, "--format", "{{json .}}"])
        except RuntimeError:
            # A missing container and an unavailable daemon have different
            # recovery semantics. Prove the daemon is reachable before absent.
            self.command(["info", "--format", "{{.ServerVersion}}"], timeout=8)
            return None
        item = json.loads(text)
        labels = item.get("Config", {}).get("Labels", {})
        if labels.get("hive.coding.run") != run["id"] or labels.get("hive.coding.tenant") != run["tenant_id"]:
            raise RuntimeError("Could not verify coding container ownership.")
        return {"running": item["State"]["Running"], "exit_code": item["State"]["ExitCode"],
                "id": item["Id"], "oom_killed": item["State"].get("OOMKilled", False)}

    def start(self, run, directory, relay_token):
        env = {key: value for key, value in os.environ.items()
               if key.upper() in {"PATH", "SYSTEMROOT", "TEMP", "TMP", "DOCKER_HOST", "DOCKER_CONTEXT", "USERPROFILE"}}
        env["HIVE_SWARM_MODEL_KEY"] = relay_token
        return self.command(["run", "--detach", "--init", "--name", self.name(run),
            "--label", "hive.coding.run=" + run["id"], "--label", "hive.coding.tenant=" + run["tenant_id"],
            "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--pids-limit", str(max(64, run["max_concurrency"] * 16)),
            "--memory", str(run["memory_bytes"]), "--cpus", str(run["cpu_limit"]),
            "--tmpfs", "/tmp:rw,nosuid,size=268435456", "--env", "HOME=/tmp/home",
            "--env", "HIVE_SWARM_MODEL_KEY", "--mount", "type=bind,source=" + str(Path(directory).resolve()) + ",target=/work",
            self.image], env=env, timeout=60)

    def stop(self, run):
        current = self.inspect(run)
        if current and current["running"]:
            self.command(["stop", "--time", "8", current["id"]], timeout=15)

    def remove(self, run):
        current = self.inspect(run)
        if current and not current["running"]:
            self.command(["rm", current["id"]])
