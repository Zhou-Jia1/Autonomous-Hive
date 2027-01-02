"""Stable, bounded bridge spool; enterprise originals never become task files."""

import hashlib
import os
import stat
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from hive.materials import filename
from hive.store import AccessError, ConflictError


@dataclass(frozen=True)
class SpoolMaterial:
    path: Path
    name: str
    sha256: str
    bytes: int
    origin: dict


def _regular_path(root, relative):
    root = Path(root)
    if not root.is_absolute():
        raise AccessError("材料工作区不是可信绝对目录。")
    value = str(relative).replace("\\", "/")
    parts = value.split("/")
    if (
        ":" in value
        or value.startswith("/")
        or any(p in {"", ".", ".."} or p.lower() in {".receipts", ".executions"} for p in parts)
    ):
        raise AccessError("材料须为当前工作区普通文件。")
    for part in parts:
        filename(part)
    # lstat every component before resolving; junctions are not ordinary dirs.
    current = root
    for component in [None, *parts]:
        if component is not None:
            current = current / component
        info = current.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(
            stat, "FILE_ATTRIBUTE_REPARSE_POINT", 1024
        ):
            raise AccessError("材料不能经过链接或重解析目录。")
    target = current.resolve(strict=True)
    if (
        not target.is_relative_to(root.resolve(strict=True))
        or not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
    ):
        raise AccessError("材料必须是独立的工作区常规文件。")
    return target, info


def _directory_chain(path, *, create=False):
    path = Path(path).absolute()
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current = current / part
        if create:
            try:
                current.mkdir()
            except FileExistsError:
                pass
        info = current.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 1024)
        ):
            raise AccessError("桥接目录不能经过链接或重解析路径。")
    return path


class EnterpriseToolMaterials:
    def __init__(self, store, *, task_materials=None, workspace_resolver=None, spool_root=None):
        self.store = store
        self.task_materials = task_materials
        self.workspace_resolver = workspace_resolver
        self.spool_root = Path(spool_root or store.data_dir / "enterprise_tool_spool").absolute()

    @contextmanager
    def spool(self, user, task, root_task_id, origin):
        filename(origin.display_name)
        if origin.kind == "task_input":
            if self.task_materials is None:
                raise AccessError("任务材料桥尚未接通。")
            material, path = self.task_materials.path(user, origin.material_id)
            if (
                material["task_id"] != root_task_id
                or material["owner_id"] != user.user_id
                or material["scope"] != "private"
                or material["sha256"] != origin.expected_sha256
                or material["bytes"] != origin.expected_bytes
            ):
                raise AccessError("材料不属于本私有主任务或摘要不一致。")
            directory = Path(self.task_materials.data_dir) / "materials" / user.tenant_id / root_task_id
            relative = Path(material["file_id"]) / filename(material["name"])
            source, before = _regular_path(directory.absolute(), relative.as_posix())
            if source != path:
                raise AccessError("任务材料路径与原始归属不一致。")
            attribution = {
                "kind": "task_input",
                "material_id": origin.material_id,
                "root_task_id": root_task_id,
            }
        else:
            if self.workspace_resolver is None:
                raise AccessError("当前任务工作区尚未接通。")
            expected = Path(self.store.data_dir).absolute() / "workspaces" / user.tenant_id / task["id"]
            _directory_chain(expected)
            actual = Path(self.workspace_resolver(task)).absolute()
            if actual.resolve() != expected.resolve():
                raise AccessError("材料不是当前任务的实际工作区。")
            source, before = _regular_path(expected, origin.relative_path)
            attribution = {
                "kind": "workspace_generated",
                "task_id": task["id"],
                "statement": "模型或工作区生成的提案说明，不代表官方资质、身份、银行或外部认证。",
            }
        if before.st_size != origin.expected_bytes:
            raise ConflictError("材料实际字节数已变化。")
        directory = self.spool_root / user.tenant_id / root_task_id
        if directory.is_relative_to((Path(self.store.data_dir) / "workspaces").absolute()):
            raise AccessError("材料spool不能位于普通任务工作区。")
        # Validate existing components before creating a child; do not follow a
        # pre-existing junction and only reject it after writing outside spool.
        _directory_chain(directory, create=True)
        # The spool is outside all normal task workspaces and controlled by host.
        if directory.resolve().is_relative_to((Path(self.store.data_dir) / "workspaces").resolve()):
            raise AccessError("材料spool不能位于普通任务工作区。")
        fd = os.open(
            source,
            os.O_RDONLY
            | getattr(os, "O_BINARY", 0)
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0),
        )
        temp_path = None
        try:
            with os.fdopen(fd, "rb") as stream:
                start = os.fstat(stream.fileno())
                if (
                    not stat.S_ISREG(start.st_mode)
                    or start.st_nlink != 1
                    or (start.st_dev, start.st_ino) != (before.st_dev, before.st_ino)
                ):
                    raise AccessError("材料在打开期间发生替换。")
                with tempfile.NamedTemporaryFile(
                    mode="w+b", dir=directory, prefix="bridge-", delete=False
                ) as output:
                    temp_path = Path(output.name)
                    digest, size = hashlib.sha256(), 0
                    while chunk := stream.read(65536):
                        size += len(chunk)
                        if size > origin.expected_bytes or size > 100_000_000:
                            raise ConflictError("材料字节数超出原始声明。")
                        digest.update(chunk)
                        output.write(chunk)
                    output.flush()
                    os.fsync(output.fileno())
                end = os.fstat(stream.fileno())
                if (
                    (end.st_dev, end.st_ino, end.st_size, end.st_mtime_ns)
                    != (start.st_dev, start.st_ino, start.st_size, start.st_mtime_ns)
                    or size != origin.expected_bytes
                    or digest.hexdigest() != origin.expected_sha256
                ):
                    raise ConflictError("材料实际内容与原始摘要不一致。")
            yield SpoolMaterial(
                temp_path,
                origin.display_name,
                digest.hexdigest(),
                size,
                {**attribution, "sha256": digest.hexdigest(), "bytes": size},
            )
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
