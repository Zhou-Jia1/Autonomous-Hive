"""No network targets. Two participants and a dedicated PostgreSQL in a disposable fixture."""
import json
import os
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psycopg
import pytest

from hive.volume_fence import StorageDiverged
from scripts import cluster_preflight as check
from scripts.verify_scale import database


@pytest.fixture(scope="module")
def db_url(tmp_path_factory):
    dsn = os.getenv("HIVE_TEST_DATABASE_URL")
    if dsn:
        yield dsn
        return
    pytest.importorskip("pgserver")
    with database(tmp_path_factory.mktemp("test-pair"), True, {}) as uri:
        yield uri


def mounts(root):
    for d in ("workspaces", "receipts"):
        (root/d).mkdir(parents=True)
        (root/d/"preserve").write_text(d, encoding="ascii")
    return root


@pytest.fixture
def pair(db_url, monkeypatch, tmp_path):
    monkeypatch.setenv("HIVE_PREFLIGHT_DATABASE_URL", db_url)
    monkeypatch.delenv("HIVE_DATABASE_URL", raising=False)
    share = mounts(tmp_path/"node")
    with psycopg.connect(db_url, autocommit=True) as c:
        stmt = "SELECT nspname FROM pg_namespace WHERE nspname LIKE 'hive_pair_%' ORDER BY 1"
        before = c.execute(stmt).fetchall()
        yield share
        assert c.execute(stmt).fetchall() == before
    for d in ("workspaces", "receipts"):
        assert [f.name for f in (share/d).iterdir()] == ["preserve"]
        assert (share/d/"preserve").read_text("ascii") == d


def invoke(role, path, *args):
    return [sys.executable, "-B", "-X", "utf8", str(Path(check.__file__)),
            role, "--data-dir", str(path), "--timeout", "10", *args]


def test_cli_two_real_processes(pair):
    opts = {"text": True, "encoding": "utf-8", "stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
    with subprocess.Popen(invoke("leader", pair, "--allow-same-host"), **opts) as leader:
        event = json.loads(leader.stdout.readline())
        assert event["state"] == "waiting"
        peer = subprocess.run(invoke("peer", pair, "--run", event["run"], "--allow-same-host"),
                              timeout=15, check=False, **opts)
        out, err = leader.communicate(timeout=15)
        assert not peer.returncode and not leader.returncode
        assert not peer.stderr and not err
    anchor, witness = json.loads(out), json.loads(peer.stdout)
    assert anchor["state"] == "paired" and anchor["cleaned"]
    assert anchor["storage_epochs_read"] == [2, 4]
    assert witness["state"] == "witnessed" and witness["storage_epochs_read"] == [1, 3, 4]
    for result in (anchor, witness):
        assert result["same_node_name"] and not result["physical_host_attested"]
        assert result["release_sha"] == event["release_sha"]
        assert result["run"] == event["run"] and result["max_clock_offset_ms"] < 5000
    assert str(pair) not in out + peer.stdout
    assert os.environ["HIVE_PREFLIGHT_DATABASE_URL"] not in out + peer.stdout


def test_wrong_mount_direction_wrong_build_and_ambiguous_hostname(pair, monkeypatch):
    correct = check.release_digest
    def reject(event):
        run = event["run"]
        with pytest.raises(check.PreflightError, match="same_node_name"):
            check.check("peer", pair, run_id=run)
        with monkeypatch.context() as m:
            m.setattr(check, "release_digest", lambda: "a" * 64)
            with pytest.raises(check.PreflightError, match="release_different"):
                check.check("peer", pair, run_id=run, allow_same_host=True)
        assert correct() == event["release_sha"]
        volume = check.mounted(pair, run)
        volume.directories = volume.directories[::-1]
        with pytest.raises(check.PreflightError, match="mount_role_mismatch"):
            check.assert_markers(volume, run)
        with pytest.raises(check.PreflightError, match="probe_mount_missing"):
            check.check("peer", mounts(pair.parent/"unshared"), run_id=run, allow_same_host=True)
        raise InterruptedError

    with pytest.raises(InterruptedError):
        check.check("leader", pair, announce=reject, allow_same_host=True)


def test_readable_but_detached_clone_cannot_confirm(pair):
    copied = pair.parent / "snapshot"
    ready = threading.Event()
    announced = {}
    def clone(event):
        shutil.copytree(pair, copied)
        announced.update(event)
        ready.set()
    with ThreadPoolExecutor(max_workers=1) as pool:
        leader = pool.submit(check.check, "leader", pair, timeout=10, allow_same_host=True, announce=clone)
        assert ready.wait(6)
        with pytest.raises((check.PreflightError, psycopg.Error)):
            check.check("peer", copied, run_id=announced["run"], allow_same_host=True, timeout=5)
        with pytest.raises(StorageDiverged):
            leader.result(timeout=7)


def test_timeout_removes_only_owned_artifacts_and_schema(pair):
    with pytest.raises(check.PreflightError, match="peer_timeout"):
        check.check("leader", pair, timeout=1)


def test_no_business_database_no_unsafe_name_no_connection_leak(tmp_path, monkeypatch, capsys):
    root = mounts(tmp_path/"workspace")
    secret = "postgresql://test:must-not-print@address.invalid/accept"
    monkeypatch.setenv("HIVE_DATABASE_URL", secret)
    monkeypatch.delenv("HIVE_PREFLIGHT_DATABASE_URL", raising=False)
    def attempt(*args):
        assert check.main([*args, "--data-dir", str(root)]) == 1
        out = capsys.readouterr()
        assert not out.err and "must-not-print" not in out.out and str(root) not in out.out
        return json.loads(out.out)["code"]
    assert attempt("leader") == "dedicated_test_database_required"
    monkeypatch.setenv("HIVE_PREFLIGHT_DATABASE_URL", secret)
    assert attempt("leader") == "business_database_forbidden"
    monkeypatch.setenv("HIVE_PREFLIGHT_DATABASE_URL", "connect_timeout=1")
    assert attempt("leader") == "test_database_name_required"
    assert attempt("peer", "--run", "../other-run") == "invalid_run_id"
    assert attempt("leader", "--run", "e" * 32) == "run_id_is_generated"
