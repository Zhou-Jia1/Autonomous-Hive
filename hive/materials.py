"""Immutable task inputs and inspectable, downloadable worker files."""

import hashlib
import json
import os
import re
import tempfile
import uuid
import zipfile
from pathlib import Path

from hive.store import AccessError
from hive.toolkits.local import LocalTools


def filename(value):
    name = value or "file.bin"
    if (
        len(name) > 180
        or name in {".", ".."}
        or name != name.rstrip(". ")
        or re.search(r'[\\/:*?"<>|\x00-\x1f]', name)
        or re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", name.rstrip(". "))
    ):
        raise ValueError("Use a filename without directory paths, device names or control characters")
    return name


def save_upload(stream, target, maximum=100_000_000):
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.parent / f".upload-{uuid.uuid4().hex}"
    digest, size = hashlib.sha256(), 0
    try:
        with temporary.open("xb") as output:
            while data := stream.read(65536):
                size += len(data)
                if size > maximum:
                    raise ValueError(f"File exceeds {maximum} bytes")
                digest.update(data)
                output.write(data)
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return {"bytes": size, "sha256": digest.hexdigest()}


class Materials:
    def __init__(self, store, tools):
        self.store, self.tools = store, tools
        self.data_dir = tools.data_dir

    def root(self, principal, task_id):
        task = self.store.get("tasks", task_id, principal)
        return self.store.get("tasks", task.get("root_id", task["id"]), principal)

    def upload(self, principal, task_id, name, stream):
        root = self.root(principal, task_id)
        # Team visibility alone does not permit changing another member's task inputs.
        self.store.update("tasks", root["id"], principal, {})
        if root["status"] in {"completed", "cancelled", "failed"}:
            raise ValueError("Add files to an active or paused task, or create a follow-up task")
        name, material_id = filename(name), uuid.uuid4().hex
        path = self.data_dir / "materials" / root["tenant_id"] / root["id"] / material_id / name
        metadata = save_upload(stream, path)
        try:
            return self.store.create(
                "materials",
                {"name": name, "file_id": material_id, **metadata},
                principal,
                scope=root["scope"],
                task_id=root["id"],
            )
        except BaseException:
            path.unlink(missing_ok=True)
            raise

    def path(self, principal, material_id):
        material = self.store.get("materials", material_id, principal)
        root = self.root(principal, material["task_id"])
        directory = (self.data_dir / "materials" / material["tenant_id"] / root["id"]).resolve()
        path = (directory / material["file_id"] / filename(material["name"])).resolve()
        if not path.is_relative_to(directory) or not path.is_file():
            raise ValueError("Material file is unavailable")
        return material, path

    def list(self, principal, task):
        root = self.root(principal, task["id"])
        return self.store.query("materials", principal, filters={"task_id": root["id"]}, limit=1000)

    def copy(self, principal, task, material_id, destination=None):
        material, source = self.path(principal, material_id)
        root = self.root(principal, task["id"])
        if material["task_id"] != root["id"]:
            raise AccessError("Material belongs to a different task universe")
        if hashlib.sha256(source.read_bytes()).hexdigest() != material["sha256"]:
            raise ValueError("Material integrity check failed")
        relative = destination or f"inputs/{material['file_id'][:8]}-{material['name']}"
        local = LocalTools(self.tools, task)
        target = local.target(relative)
        with source.open("rb") as stream:
            metadata = save_upload(stream, target)
        return {"path": relative, "material_id": material_id, **metadata}

    def workspace(self, principal, task_id, include_inputs=False, universe=True):
        root = self.root(principal, task_id)
        tasks = (
            [root, *self.store.query("tasks", principal, filters={"root_id": root["id"]}, limit=1500)]
            if universe
            else [self.store.get("tasks", task_id, principal)]
        )
        files, truncated = [], False
        for task in tasks:
            directory = self.tools.workspace(task)
            for path in directory.rglob("*"):
                relative = path.relative_to(directory)
                if any(part.startswith(".") for part in relative.parts) or not path.is_file():
                    continue
                if not include_inputs and relative.parts[0] == "inputs":
                    continue
                checked = self.tools.scoped_path(task, str(relative))
                if checked != path.resolve():
                    continue
                info = checked.stat()
                files.append(
                    {
                        "task_id": task["id"],
                        "task_title": task["title"],
                        "path": relative.as_posix(),
                        "name": path.name,
                        "bytes": info.st_size,
                        "modified_at": info.st_mtime,
                    }
                )
                if len(files) >= 2000:
                    truncated = True
                    break
            if truncated:
                break
        files.sort(key=lambda file: (-file["modified_at"], file["path"]))
        return {"root_task_id": root["id"], "files": files, "truncated": truncated or len(tasks) >= 1501}

    def preview(self, principal, task_id, relative, offset=0, page=1):
        task = self.store.get("tasks", task_id, principal)
        self.root(principal, task_id)
        local = LocalTools(self.tools, task)
        path = local.source(relative)
        suffix = path.suffix.lower()
        if suffix in {".xlsx", ".csv"}:
            return {
                "kind": "table",
                **local.execute("table.read", {"path": relative, "offset": offset, "limit": 100}),
            }
        if suffix in {".pdf", ".docx"}:
            return {
                "kind": "document",
                **local.execute(
                    "document.read",
                    {"path": relative, "offset": offset, "start_page": page, "max_pages": 5, "limit": 20000},
                ),
            }
        if suffix in {
            ".txt",
            ".md",
            ".json",
            ".py",
            ".js",
            ".ts",
            ".tsx",
            ".html",
            ".css",
            ".xml",
            ".yaml",
            ".yml",
            ".log",
            ".sql",
        }:
            text = path.read_text(encoding="utf-8-sig")
            return {
                "kind": "text",
                "text": text[offset : offset + 20000],
                "offset": offset,
                "next_offset": min(len(text), offset + 20000),
                "total_characters": len(text),
            }
        return {"kind": "binary", "message": "Download the original file to view this format.", "bytes": path.stat().st_size}

    def bundle(self, principal, task_id, universe=True):
        listing = self.workspace(principal, task_id, universe=universe)
        if listing["truncated"]:
            raise ValueError("File listing is truncated; download selected worker files separately")
        if not listing["files"] or sum(file["bytes"] for file in listing["files"]) > 200_000_000:
            raise ValueError("A bundle requires files and supports at most 200 MB uncompressed")
        for file in listing["files"]:
            if any(not part for part in file["path"].split("/")):
                raise ValueError("Delivery paths must contain named files and directories")
            for part in file["path"].split("/"):
                filename(part)
        directory = self.data_dir / "exports"
        directory.mkdir(parents=True, exist_ok=True)
        descriptor, path = tempfile.mkstemp(prefix="delivery-", suffix=".zip", dir=directory)
        os.close(descriptor)
        target = Path(path)
        try:
            with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
                for file in listing["files"]:
                    task = self.store.get("tasks", file["task_id"], principal)
                    source = self.tools.scoped_path(task, file["path"])
                    archive.write(source, f"{task['id'][:12]}/{file['path']}")
                archive.writestr("manifest.json", json.dumps(listing, ensure_ascii=False, indent=2))
            return target
        except BaseException:
            target.unlink(missing_ok=True)
            raise
