"""Bounded, traversal-safe source imports. Uploaded Git metadata is excluded."""
from __future__ import annotations

import hashlib
import io
import os
import shutil
import stat
import zipfile
from pathlib import Path, PurePosixPath

from hive.store import AccessError

MAX_UPLOAD = 50 * 1024 * 1024
MAX_SOURCE = 250 * 1024 * 1024
MAX_FILES = 10000
EXCLUDED = {".git", ".swarm", "node_modules", "__pycache__", ".venv"}


def relative_name(value):
    if not isinstance(value, str) or not value or "\\" in value or ":" in value or any(ord(x) < 32 for x in value):
        raise ValueError("源码文件路径格式无效。")
    parsed = PurePosixPath(value)
    if parsed.is_absolute() or ".." in parsed.parts or not parsed.parts:
        raise ValueError("源码文件路径超出工作区。")
    for part in parsed.parts:
        stem = part.split(".", 1)[0].upper()
        if part.endswith((".", " ")) or any(char in part for char in '<>"|?*') or stem in {
            "CON", "PRN", "AUX", "NUL", *(f"COM{x}" for x in range(1, 10)), *(f"LPT{x}" for x in range(1, 10)),
        }:
            raise ValueError("源码路径包含不兼容的 Windows 文件名。")
    return parsed


def digest_tree(root):
    digest = hashlib.sha256()
    count, size = 0, 0
    for file in sorted(root.rglob("*")):
        if file.is_symlink() or getattr(file, "is_junction", lambda: False)():
            raise ValueError("源码包含符号链接或目录联接。")
        if file.is_file():
            count += 1
            size += file.stat().st_size
            if count > MAX_FILES or size > MAX_SOURCE:
                raise ValueError("源码超过文件数量或展开体积限制。")
            digest.update(file.relative_to(root).as_posix().encode())
            digest.update(b"\0")
            with file.open("rb") as stream:
                digest.update(hashlib.file_digest(stream, "sha256").digest())
    if not count:
        raise ValueError("源码目录为空。")
    return {"sha256": digest.hexdigest(), "files": count, "bytes": size}


def unpack_source(content, target):
    if len(content) > MAX_UPLOAD:
        raise ValueError("源码 ZIP 最大为 50 MB。")
    target.mkdir(parents=True, exist_ok=False)
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            if len(archive.infolist()) > MAX_FILES:
                raise ValueError("源码 ZIP 的成员数量过多。")
            seen, total = set(), 0
            for info in archive.infolist():
                name = relative_name(info.filename.rstrip("/"))
                if any(part.casefold() in EXCLUDED for part in name.parts):
                    continue
                if info.flag_bits & 1 or stat.S_IFMT(info.external_attr >> 16) == stat.S_IFLNK:
                    raise ValueError("源码 ZIP 包含加密文件或符号链接。")
                key = str(name).casefold()
                if key in seen:
                    raise ValueError("源码 ZIP 包含重复或大小写冲突路径。")
                seen.add(key)
                output = target.joinpath(*name.parts)
                if not output.resolve().is_relative_to(target.resolve()):
                    raise ValueError("源码路径越界。")
                if info.is_dir():
                    output.mkdir(parents=True, exist_ok=True)
                    continue
                output.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, output.open("xb") as dest:
                    while chunk := source.read(65536):
                        total += len(chunk)
                        if total > MAX_SOURCE:
                            raise ValueError("源码 ZIP 展开体积超过 250 MB。")
                        dest.write(chunk)
        # ZIP downloads commonly wrap all files in one directory.
        children = list(target.iterdir())
        source = children[0] if len(children) == 1 and children[0].is_dir() else target
        return source, digest_tree(source)
    except Exception:
        # This is the exact newly-created import directory, never a user path.
        shutil.rmtree(target)
        raise


def copy_workspace(source, task_workspace, target):
    boundary = task_workspace.resolve()
    if source != ".":
        relative_name(source)
    selected = boundary.joinpath(*PurePosixPath(source).parts)
    if not selected.resolve().is_relative_to(boundary) or not selected.is_dir():
        raise AccessError("源码须位于当前任务工作区。")
    current = selected
    while current != boundary:
        if current.is_symlink() or getattr(current, "is_junction", lambda: False)():
            raise AccessError("源码路径包含联接或符号链接。")
        current = current.parent
    target.mkdir(parents=True, exist_ok=False)
    files, total = 0, 0
    try:
        for directory, folders, names in os.walk(selected, followlinks=False):
            folders[:] = [name for name in folders if name not in EXCLUDED]
            for name in [*folders, *names]:
                file = Path(directory) / name
                if file.is_symlink() or getattr(file, "is_junction", lambda: False)():
                    raise AccessError("源码包含联接或符号链接。")
            for name in names:
                if name in EXCLUDED:
                    continue
                file = Path(directory) / name
                files += 1
                if files > MAX_FILES:
                    raise ValueError("源码超过文件数量或展开体积限制。")
                dest = target / file.relative_to(selected)
                dest.parent.mkdir(parents=True, exist_ok=True)
                with file.open("rb") as reader, dest.open("xb") as writer:
                    while chunk := reader.read(65536):
                        total += len(chunk)
                        if total > MAX_SOURCE:
                            raise ValueError("源码超过展开体积限制。")
                        writer.write(chunk)
        return target, digest_tree(target)
    except Exception:
        shutil.rmtree(target)
        raise
