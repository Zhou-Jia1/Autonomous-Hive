import hashlib
import io
import os
import subprocess
from types import SimpleNamespace

import pytest
from test_enterprise_decimal import decimal_case as decimal_fixture
from test_enterprise_decimal import decimal_pg_url as postgres_fixture

from hive.enterprise.tool_materials import EnterpriseToolMaterials
from hive.enterprise.tool_models import GeneratedWorkspaceFile, TaskInputMaterial
from hive.store import AccessError, ConflictError
from hive.tools import Tools

decimal_case = decimal_fixture
decimal_pg_url = postgres_fixture


@pytest.fixture
def materials_case(decimal_case):
    store, user, _ = decimal_case
    user = store.principal(user.user_id)
    task = store.create("tasks", {"title": "实际私有材料任务", "goal": "本地提案", "status": "paused"}, user)
    tools = Tools(store, store.data_dir)
    bridge = EnterpriseToolMaterials(
        store, task_materials=tools.materials, workspace_resolver=tools.workspace
    )
    return SimpleNamespace(**locals())


def generated(data, path="proposal.txt"):
    return GeneratedWorkspaceFile(
        kind="workspace_generated",
        relative_path=path,
        expected_sha256=hashlib.sha256(data).hexdigest(),
        expected_bytes=len(data),
        display_name="proposal.txt",
    )


def test_stable_spool_consumes_verified_copy_not_reopened_workspace(materials_case):
    c = materials_case
    data = b"actual generated proposal, not official certification"
    source = c.tools.workspace(c.task) / "proposal.txt"
    source.write_bytes(data)
    with c.bridge.spool(c.user, c.task, c.task["id"], generated(data)) as spool:
        source.write_bytes(b"changed after stable spool")
        assert spool.path.read_bytes() == data
        assert not spool.path.is_relative_to(c.tools.workspace(c.task))
        assert spool.origin["kind"] == "workspace_generated" and "不代表官方" in spool.origin["statement"]
    assert not spool.path.exists()


def test_task_input_requires_exact_root_and_actual_original_bytes(materials_case):
    c = materials_case
    data = b"actual immutable private task input"
    material = c.tools.materials.upload(c.user, c.task["id"], "input.txt", io.BytesIO(data))
    origin = TaskInputMaterial(
        kind="task_input",
        material_id=material["id"],
        expected_sha256=material["sha256"],
        expected_bytes=len(data),
        display_name="original.txt",
    )
    with c.bridge.spool(c.user, c.task, c.task["id"], origin) as spool:
        assert spool.path.read_bytes() == data
    other = c.store.create(
        "tasks", {"title": "other private universe", "goal": "other", "status": "paused"}, c.user
    )
    with pytest.raises(AccessError), c.bridge.spool(c.user, other, other["id"], origin):
        pass
    _, path = c.tools.materials.path(c.user, material["id"])
    path.write_bytes(b"X" * len(data))
    with pytest.raises(ConflictError), c.bridge.spool(c.user, c.task, c.task["id"], origin):
        pass


def test_generated_hardlink_and_wrong_digest_rejected(materials_case):
    c = materials_case
    data = b"synthetic sensitive bytes outside workspace"
    sensitive = c.store.data_dir / "sensitive.txt"
    sensitive.write_bytes(data)
    target = c.tools.workspace(c.task) / "proposal.txt"
    os.link(sensitive, target)
    with pytest.raises(AccessError), c.bridge.spool(c.user, c.task, c.task["id"], generated(data)):
        pass
    target.unlink()
    target.write_bytes(data)
    with (
        pytest.raises(ConflictError),
        c.bridge.spool(c.user, c.task, c.task["id"], generated(b"Y" * len(data))),
    ):
        pass


@pytest.mark.parametrize(
    "path",
    [
        ".Receipts/secret.txt",
        ".receipts /secret.txt",
        ".Executions/data.txt",
        "../secret.txt",
        "CON.txt",
        "nested/LPT1",
        "proposal.txt.",
        "proposal.txt ",
        "https://host/file",
    ],
)
def test_actual_filesystem_boundary_rejects_windows_aliases_even_without_dto(materials_case, path):
    c = materials_case
    c.tools.workspace(c.task)
    origin = SimpleNamespace(
        kind="workspace_generated",
        relative_path=path,
        expected_sha256="0" * 64,
        expected_bytes=1,
        display_name="file.txt",
    )
    with pytest.raises((AccessError, ValueError)), c.bridge.spool(c.user, c.task, c.task["id"], origin):
        pass


def test_resolver_cannot_redirect_to_other_task_and_symlink_is_not_regular(materials_case):
    c = materials_case
    data = b"isolated real generated evidence"
    workspace = c.tools.workspace(c.task)
    outside = c.store.data_dir / "outside"
    outside.mkdir()
    (outside / "proposal.txt").write_bytes(data)
    other = EnterpriseToolMaterials(c.store, workspace_resolver=lambda _: outside)
    with pytest.raises(AccessError), other.spool(c.user, c.task, c.task["id"], generated(data)):
        pass
    relative = "proposal.txt"
    try:
        os.symlink(outside / "proposal.txt", workspace / relative)
    except OSError:
        # Windows permits a real directory junction without symlink privilege.
        junction = workspace / "linked"
        q = lambda p: "'" + str(p).replace("'", "''") + "'"
        result = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-Command",
                "New-Item -ItemType Junction -Path " + q(junction) + " -Target " + q(outside) + " | Out-Null",
            ],
            capture_output=True,
            check=False,
        )
        assert result.returncode == 0, "Actual junction creation failed; do not silently claim link coverage"
        relative = "linked/proposal.txt"
    with pytest.raises(AccessError), c.bridge.spool(c.user, c.task, c.task["id"], generated(data, relative)):
        pass


def test_spool_configuration_cannot_write_inside_task_workspace(materials_case):
    c = materials_case
    data = b"actual local generated explanation"
    workspace = c.tools.workspace(c.task)
    (workspace / "proposal.txt").write_bytes(data)
    target = workspace / "forbidden-spool"
    bridge = EnterpriseToolMaterials(c.store, workspace_resolver=c.tools.workspace, spool_root=target)
    with pytest.raises(AccessError), bridge.spool(c.user, c.task, c.task["id"], generated(data)):
        pass
    assert not target.exists()
