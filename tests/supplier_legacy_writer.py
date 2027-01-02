"""Explicit fixed-N5 writer transport for authentic historical test contracts.

This adapter calls real services in a separate interpreter. It never manufactures
facts, approvals, stamps or source values. The current interpreter keeps current
receipts, finance, governance and permission enforcement.
"""

import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

N5_RELEASE = "enterprise-goal-20261110-n5"
N5_MANIFEST_SHA256 = "3768a3f1f80b42f32fade3e74c9dd7350aa86c72d541cb28a11b1b662087cd48"
GUARD_PROTOCOL = "supplier_legacy_fixture_v1"


def checked_path(value):
    """Reject aliases before resolving: resolve alone would erase a junction."""
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise RuntimeError("Historical fixture paths must be explicit absolute paths")
    for item in (path, *path.parents):
        try:
            metadata = item.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(metadata.st_mode) or getattr(metadata, "st_file_attributes", 0) & getattr(
            stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0
        ):
            raise RuntimeError("Historical writer rejects linked or reparse-point paths")
    return path.resolve()


def supplier_tree():
    """The actual source snapshot, independent of its enclosing directory name."""
    root = checked_path(Path(__file__).absolute()).parents[1]
    if not (root / "hive/__init__.py").is_file():
        raise RuntimeError("Historical transport requires an explicit source snapshot")
    return root


def release_path():
    if override := os.environ.get("HIVE_SUPPLIER_N5_RELEASE"):
        return checked_path(override)
    candidate = supplier_tree() / "tests/fixtures" / N5_RELEASE
    if candidate.is_dir():
        return checked_path(candidate)
    raise RuntimeError("Pinned N5 release is absent; set HIVE_SUPPLIER_N5_RELEASE to its verified archive")


def verified_release(path):
    path = checked_path(path)
    if path != release_path():
        raise RuntimeError("Historical writer must use the pinned N5 release")
    metadata = checked_path(path / "release.json")
    if hashlib.sha256(metadata.read_bytes()).hexdigest() != N5_MANIFEST_SHA256:
        raise RuntimeError("Historical writer N5 manifest changed")
    manifest = json.loads(metadata.read_text(encoding="utf-8"))
    if manifest["release"] != N5_RELEASE:
        raise RuntimeError("Historical writer release identity changed")
    expected = {name: value for name, value in manifest["files"].items() if name.startswith("hive/")}
    for name, value in expected.items():
        actual = checked_path(path / name)
        if (
            not actual.resolve().is_relative_to(path / "hive")
            or hashlib.sha256(actual.read_bytes()).hexdigest() != value
        ):
            raise RuntimeError("Historical writer N5 source changed")
    actual_python = set()
    for directory, dirs, files in os.walk(checked_path(path / "hive"), followlinks=False):
        for name in dirs + files:
            checked_path(Path(directory) / name)
        actual_python.update((Path(directory) / name).relative_to(path).as_posix()
                             for name in files if name.endswith(".py"))
    if actual_python != {name for name in expected if name.endswith(".py")}:
        raise RuntimeError("Historical writer has unmanifested Python inputs")
    return {"release": N5_RELEASE, "manifest_sha256": N5_MANIFEST_SHA256, "hive_files": len(expected)}


def require_test_schema(schema):
    if not isinstance(schema, str) or not re.fullmatch(r"decimal_test_[0-9a-f]{32}", schema):
        raise RuntimeError("Historical writer requires an actual isolated decimal test schema")


def protect_fixture_path(path):
    """Never adopt live/restore/backup/release or source directories as fixtures."""
    source = supplier_tree()
    protected = [source / name for name in ("hive", "tests", "scripts", "docs", "web", "console")]
    for ancestor in (source, *source.parents):
        protected.extend(ancestor / ".hive" / name for name in ("local", "backups", "releases"))
        control = ancestor / ".hive/deployment-control"
        if control.is_dir():
            for metadata in control.glob("*.json"):
                value = json.loads(metadata.read_text(encoding="utf-8-sig"))
                if isinstance(value, dict) and isinstance(value.get("data_dir"), str):
                    protected.append(Path(value["data_dir"]).resolve())
    for target in protected:
        target = target.resolve()
        if path.is_relative_to(target) or target.is_relative_to(path):
            raise RuntimeError("Historical fixture cannot overlap production, backup, release or source data")


def base_marker(base):
    return base.parent / (base.name + ".supplier-fixture-base.json")


def prepare_fixture_base(value):
    """Explicit one-time intent for a fresh pytest --basetemp, outside its cleanup."""
    base = checked_path(value)
    protect_fixture_path(base)
    marker = checked_path(base_marker(base))
    if base.exists() or marker.exists() or not base.parent.is_dir():
        raise RuntimeError("Custom fixture basetemp must be fresh with an existing parent")
    payload = {"protocol": GUARD_PROTOCOL, "base": str(base), "source": str(supplier_tree()),
               "helper_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
               "token": secrets.token_hex(32)}
    with marker.open("x", encoding="utf-8") as stream:
        json.dump(payload, stream, sort_keys=True)
    return marker


def fixture_scope(root, parent_pid):
    if not os.environ.get("PYTEST_CURRENT_TEST"):
        raise RuntimeError("Historical fixture transport is restricted to active pytest cases")
    protect_fixture_path(root)
    if declared := os.environ.get("HIVE_SUPPLIER_TEST_BASETEMP"):
        base = checked_path(declared)
        protect_fixture_path(base)
        marker = checked_path(base_marker(base))
        if not marker.is_file():
            raise RuntimeError("Custom fixture basetemp requires its fresh explicit marker")
        payload = json.loads(marker.read_text(encoding="utf-8"))
        if (payload.get("protocol") != GUARD_PROTOCOL or payload.get("base") != str(base)
                or payload.get("source") != str(supplier_tree())
                or payload.get("helper_sha256") != hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
                or not re.fullmatch(r"[0-9a-f]{64}", str(payload.get("token", "")))):
            raise RuntimeError("Custom fixture basetemp marker does not match this source")
        if root == base or not root.is_relative_to(base):
            raise RuntimeError("Historical data must belong to one case below the declared basetemp")
        return {"base": str(base), "base_token": payload["token"]}
    temporary = checked_path(Path(tempfile.gettempdir()).absolute())
    for base in root.parents:
        if (re.fullmatch(r"pytest-\d+", base.name) and base.parent.name.startswith("pytest-of-")
                and base.is_relative_to(temporary)):
            lock = checked_path(base / ".lock")
            if not lock.is_file() or lock.read_text(encoding="utf-8").strip() != str(parent_pid):
                raise RuntimeError("Historical default pytest basetemp is not owned by the active runner")
            return {"base": str(base), "base_token": None}
    raise RuntimeError("Use the active default pytest tmp_path or an explicitly prepared basetemp")


def check_fixture_contents(root):
    for directory, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            path = checked_path(Path(directory) / name)
            if path.is_file() and path.stat().st_nlink != 1:
                raise RuntimeError("Historical fixture cannot contain hard-linked data files")


def prepare_fixture_guard(root, data):
    root, data = checked_path(root), checked_path(data)
    if not root.is_dir() or not data.is_dir() or not data.is_relative_to(root):
        raise RuntimeError("Historical writer requires an actual dedicated fixture directory")
    scope = fixture_scope(root, os.getpid())
    check_fixture_contents(data)
    marker = checked_path(root / ".supplier-legacy-fixture.json")
    payload = {"protocol": GUARD_PROTOCOL, "root": str(root), "data": str(data),
               "source": str(supplier_tree()), "parent_pid": os.getpid(), **scope,
               "token": secrets.token_hex(32)}
    if marker.exists():
        saved = json.loads(marker.read_text(encoding="utf-8"))
        return validate_fixture_guard(root, data, saved)
    with marker.open("x", encoding="utf-8") as stream:
        json.dump(payload, stream, sort_keys=True)
    return payload


def validate_fixture_guard(root, data, guard):
    if not isinstance(guard, dict):
        raise TypeError("Historical transport requires its explicit fixture guard")
    root, data = checked_path(root), checked_path(data)
    if not root.is_dir() or not data.is_dir() or not data.is_relative_to(root):
        raise RuntimeError("Historical transport cannot open non-fixture data")
    scope = fixture_scope(root, guard.get("parent_pid"))
    check_fixture_contents(data)
    marker = checked_path(root / ".supplier-legacy-fixture.json")
    if (not marker.is_file() or json.loads(marker.read_text(encoding="utf-8")) != guard
            or guard.get("protocol") != GUARD_PROTOCOL or guard.get("root") != str(root)
            or guard.get("data") != str(data) or guard.get("source") != str(supplier_tree())
            or {k: guard.get(k) for k in scope} != scope
            or not re.fullmatch(r"[0-9a-f]{64}", str(guard.get("token", "")))):
        raise RuntimeError("Historical fixture guard does not match the exact case and data")
    return guard


def bind_legacy_orders(context, monkeypatch, fixture_root, *, order_kind="allocated"):
    """Wrap only this dedicated fixture's real service object, not its class."""
    data_dir, fixture_root = checked_path(context.store.data_dir), checked_path(fixture_root)
    guard = prepare_fixture_guard(fixture_root, data_dir)
    pinned = release_path()
    verified_release(pinned)
    database_url = getattr(context.store, "database_url", None)
    if database_url:
        with context.store._read_snapshot() as connection:
            schema = connection.execute("SELECT current_schema() AS schema").fetchone()["schema"]
        require_test_schema(schema)
    context.legacy_writer_audits = []
    if order_kind not in {"legacy", "allocated"}:
        raise ValueError("Historical writer requires an actual L or M order kind")
    order_service = context.orders if order_kind == "allocated" else context.sourcing

    def call(operation, actor, body, source_id=None):
        if hasattr(body, "model_dump"):
            body = body.model_dump()
        request = {
            "operation": operation,
            "order_kind": order_kind,
            "data_dir": str(data_dir),
            "fixture_root": str(fixture_root),
            "fixture_guard": guard,
            "database_url": database_url,
            "actor_id": actor.user_id,
            "tenant_id": actor.tenant_id,
            "body": body,
            "source_id": source_id,
        }
        completed = subprocess.run(
            [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--child", str(pinned)],
            input=json.dumps(request, ensure_ascii=False).encode("utf-8"),
            capture_output=True,
            timeout=300,
            check=False,
        )
        try:
            response = json.loads(completed.stdout.decode("utf-8"))
        except (ValueError, UnicodeError) as error:
            raise RuntimeError("Historical writer returned no valid audited response") from error
        if completed.returncode or not response.get("ok"):
            raise RuntimeError(
                "Historical N5 service rejected transport: " + str(response.get("error_type", "unknown"))
            )
        audit = response["audit"]
        if (
            audit["outside_fixed"]
            or audit["model_calls"] != 0
            or audit["manifest_sha256"] != N5_MANIFEST_SHA256
        ):
            raise RuntimeError("Historical writer source or zero-model audit failed")
        context.legacy_writer_audits.append(audit)
        (fixture_root / f"legacy-writer-{len(context.legacy_writer_audits)}-audit.json").write_text(
            json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return response["result"]

    monkeypatch.setattr(order_service, "create_order", lambda actor, body: call("create_order", actor, body))
    monkeypatch.setattr(
        order_service,
        "issue_order",
        lambda actor, source_id, body: call("issue_order", actor, body, source_id),
    )
    return context


def bind_legacy_sourcing(context, monkeypatch, fixture_root):
    return bind_legacy_orders(context, monkeypatch, fixture_root, order_kind="legacy")


def child(path, request):
    audit = verified_release(path)
    data_dir, fixture_root = checked_path(request["data_dir"]), checked_path(request["fixture_root"])
    validate_fixture_guard(fixture_root, data_dir, request.get("fixture_guard"))
    if request["database_url"]:
        import psycopg

        # Validate the actual search_path before a Store constructor can migrate it.
        with psycopg.connect(request["database_url"], autocommit=True) as connection:
            require_test_schema(connection.execute("SELECT current_schema()").fetchone()[0])
    sys.path.insert(0, str(Path(path).resolve()))
    from hive.auth import Auth
    from hive.enterprise.procurement_lot_orders import ProcurementLotService
    from hive.provider import ModelProvider
    from hive.store import Store

    calls = []

    async def forbidden_model(*args, **kwargs):
        calls.append(True)
        raise AssertionError("Historical business transport cannot call a model")

    ModelProvider.request = forbidden_model
    if request["database_url"]:
        from hive.postgres import PostgresStore

        store = PostgresStore(data_dir, request["database_url"])
        with store._read_snapshot() as connection:
            require_test_schema(connection.execute("SELECT current_schema() AS schema").fetchone()["schema"])
    else:
        store = Store(data_dir)
    try:
        Auth(store)
        actor = store.principal(request["actor_id"])
        if actor.tenant_id != request["tenant_id"]:
            raise RuntimeError("Historical transport actor belongs to another tenant")
        if request["order_kind"] == "allocated":
            service = ProcurementLotService(store)
        elif request["order_kind"] == "legacy":
            from hive.enterprise.procurement_sourcing import ProcurementSourcingService

            service = ProcurementSourcingService(store)
        else:
            raise RuntimeError("Historical transport requires an actual L or M service")
        if request["operation"] == "create_order":
            result = service.create_order(actor, request["body"])
        elif request["operation"] == "issue_order":
            result = service.issue_order(actor, request["source_id"], request["body"])
        else:
            raise RuntimeError("Historical transport only exposes actual order creation and issuance")
        loaded = {
            name: str(Path(module.__file__).resolve())
            for name, module in list(sys.modules.items())
            if (name == "hive" or name.startswith("hive.")) and getattr(module, "__file__", None)
        }
        outside = {
            name: filename
            for name, filename in loaded.items()
            if not Path(filename).is_relative_to(Path(path).resolve() / "hive")
        }
        if outside or calls:
            raise RuntimeError("Historical writer loaded non-N5 source or called a model")
        audit.update(
            operation=request["operation"],
            order_kind=request["order_kind"],
            actor_id=actor.user_id,
            tenant_id=actor.tenant_id,
            loaded_hive=loaded,
            outside_fixed=outside,
            model_calls=len(calls),
            database_kind="postgres" if request["database_url"] else "sqlite",
        )
        return {"ok": True, "result": result, "audit": audit}
    finally:
        if close := getattr(store, "close", None):
            close()


if __name__ == "__main__":
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "--prepare-fixture-base":
            marker = prepare_fixture_base(sys.argv[2])
            print(json.dumps({"fixture_base_prepared": True, "marker": str(marker)}))
            raise SystemExit(0)
        if len(sys.argv) != 3 or sys.argv[1] != "--child":
            raise RuntimeError("Historical writer requires its explicit audited transport")
        response = child(sys.argv[2], json.loads(sys.stdin.buffer.read().decode("utf-8")))
    except Exception as error:  # noqa: BLE001 -- redact all transport failures, including connection details
        # Never echo a database URL, body or connection error to test logs.
        sys.stdout.buffer.write(json.dumps({"ok": False, "error_type": type(error).__name__}).encode("utf-8"))
        raise SystemExit(1)
    sys.stdout.buffer.write(json.dumps(response, ensure_ascii=True).encode("utf-8"))
