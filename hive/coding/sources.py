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
        raise ValueError("Invalid source file path.")
    parsed = PurePosixPath(value)
    if parsed.is_absolute() or ".." in parsed.parts or not parsed.parts:
        raise ValueError("Source path outside the workspace.")
    for part in parsed.parts:
        stem = part.split(".", 1)[0].upper()
        if part.endswith((".", " ")) or any(char in part for char in '<>"|?*') or stem in {
            "CON", "PRN", "AUX", "NUL", *(f"COM{x}" for x in range(1, 10)), *(f"LPT{x}" for x in range(1, 10)),
        }:
            raise ValueError("The source path contains a Windows-incompatible filename.")
    return parsed


def digest_tree(root):
    digest = hashlib.sha256()
    count, size = 0, 0
    for file in sorted(root.rglob("*")):
        if file.is_symlink() or getattr(file, "is_junction", lambda: False)():
            raise ValueError("The source contains a symbolic link or junction.")
        if file.is_file():
            count += 1
            size += file.stat().st_size
            if count > MAX_FILES or size > MAX_SOURCE:
                raise ValueError("The source exceeds the file count or extracted size limit.")
            digest.update(file.relative_to(root).as_posix().encode())
            digest.update(b"\0")
            with file.open("rb") as stream:
                digest.update(hashlib.file_digest(stream, "sha256").digest())
    if not count:
        raise ValueError("Source directory empty.")
    return {"sha256": digest.hexdigest(), "files": count, "bytes": size}


def unpack_source(content, target):
    if len(content) > MAX_UPLOAD:
        raise ValueError("Source ZIP files must be 50 MB or smaller.")
    target.mkdir(parents=True, exist_ok=False)
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            if len(archive.infolist()) > MAX_FILES:
                raise ValueError("Too many entries in the source ZIP.")
            seen, total = set(), 0
            for info in archive.infolist():
                name = relative_name(info.filename.rstrip("/"))
                if any(part.casefold() in EXCLUDED for part in name.parts):
                    continue
                if info.flag_bits & 1 or stat.S_IFMT(info.external_attr >> 16) == stat.S_IFLNK:
                    raise ValueError("The source ZIP contains encrypted files or symbolic links.")
                key = str(name).casefold()
                if key in seen:
                    raise ValueError("The source ZIP contains duplicate paths or paths differing only in case.")
                seen.add(key)
                output = target.joinpath(*name.parts)
                if not output.resolve().is_relative_to(target.resolve()):
                    raise ValueError("Source path out of bounds.")
                if info.is_dir():
                    output.mkdir(parents=True, exist_ok=True)
                    continue
                output.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, output.open("xb") as dest:
                    while chunk := source.read(65536):
                        total += len(chunk)
                        if total > MAX_SOURCE:
                            raise ValueError("Extracted source ZIP exceeds 250 MB.")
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
        raise AccessError("Source must be in the current task workspace.")
    current = selected
    while current != boundary:
        if current.is_symlink() or getattr(current, "is_junction", lambda: False)():
            raise AccessError("The source path contains a junction or symbolic link.")
        current = current.parent
    target.mkdir(parents=True, exist_ok=False)
    files, total = 0, 0
    try:
        for directory, folders, names in os.walk(selected, followlinks=False):
            folders[:] = [name for name in folders if name not in EXCLUDED]
            for name in [*folders, *names]:
                file = Path(directory) / name
                if file.is_symlink() or getattr(file, "is_junction", lambda: False)():
                    raise AccessError("The source contains a junction or symbolic link.")
            for name in names:
                if name in EXCLUDED:
                    continue
                file = Path(directory) / name
                files += 1
                if files > MAX_FILES:
                    raise ValueError("The source exceeds the file count or extracted size limit.")
                dest = target / file.relative_to(selected)
                dest.parent.mkdir(parents=True, exist_ok=True)
                with file.open("rb") as reader, dest.open("xb") as writer:
                    while chunk := reader.read(65536):
                        total += len(chunk)
                        if total > MAX_SOURCE:
                            raise ValueError("The source exceeds the extracted size limit.")
                        writer.write(chunk)
        return target, digest_tree(target)
    except Exception:
        shutil.rmtree(target)
        raise
