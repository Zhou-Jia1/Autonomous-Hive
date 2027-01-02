import hashlib
import io
import json
import socket
import zipfile

import pytest
from test_security_commercial_api import client as client

from hive.security_workbench.report_package import evidence_index


PREFIX = "/api/platform/v1/security"
DRAFTS = PREFIX + "/project-drafts"


def key(value):
    return {"Idempotency-Key": value}


def test_draft_is_an_offline_private_receipt_without_execution_authority(client, monkeypatch):
    browser, app, actor, project, _ = client
    store = app.state.store
    store.update("grants", project["grant_id"], actor, {"revoked": True})
    grants = store.query("grants", actor)
    tasks = store.query("tasks", actor)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_: pytest.fail("draft attempted DNS"))
    monkeypatch.setattr(socket.socket, "connect", lambda *_: pytest.fail("draft attempted outbound connection"))
    body = {"description": "检查收到的配置资料", "targets": [
        {"url": "http://203.0.113.9:8080/preview", "include_subdomains": False},
        {"url": "host.example.invalid/path"}]}
    response = browser.post(DRAFTS, json=body, headers=key("draft"))
    assert response.status_code == 201, response.text
    draft = response.json()
    assert draft["status"] == "draft" and draft["name"] == "203.0.113.9"
    assert "grant_id" not in draft and draft["targets"][1]["url"] == "https://host.example.invalid/path"
    review = draft["input_review"]
    assert (review["status"], review["mode"], review["network_requests"]) == ("completed", "offline", 0)
    assert "明文 HTTP" in " ".join(review["targets"][0]["notes"])
    assert "8080" in " ".join(review["targets"][0]["notes"])
    assert browser.post(DRAFTS, json=body, headers=key("draft")).json()["id"] == draft["id"]
    assert browser.post(DRAFTS, json={**body, "description": "another"}, headers=key("draft")).status_code == 409
    assert browser.get(DRAFTS).json()["items"] == [draft]
    assert browser.get(f"{PREFIX}/projects/{draft['id']}").status_code == 404
    assert store.query("grants", actor) == grants and store.query("tasks", actor) == tasks


def test_draft_update_protects_other_owners_and_stale_tabs(client):
    browser, app, actor, *_ = client
    body = {"name": "需求", "description": "核对材料", "environment": "source"}
    draft = browser.post(DRAFTS, json=body, headers=key("first")).json()
    assert draft["input_review"]["status"] == "empty"
    path = f"{DRAFTS}/{draft['id']}"
    edit = {"version": 1, "name": "更新"}
    response = browser.patch(path, json=edit, headers=key("replace"))
    assert response.status_code == 200 and response.json()["version"] == 2
    assert response.json()["description"] == body["description"] and response.json()["environment"] == "source"
    assert browser.patch(path, json=edit, headers=key("replace")).json() == response.json()
    assert browser.patch(path, json=edit, headers=key("stale-tab")).status_code == 409
    teammate, session = app.state.auth.register("draft-team@example.test", "test-draft-secret", "同事",
                                                invite_token=app.state.auth.invite(actor))
    assert teammate.tenant_id == actor.tenant_id
    browser.cookies.clear()
    browser.cookies.set("hive_session", session)
    assert browser.get(DRAFTS).json()["items"] == []
    denied = browser.patch(path, json={**edit, "version": 2}, headers=key("foreign"))
    assert denied.status_code == 404
    browser.cookies.clear()
    assert browser.get(DRAFTS).status_code == 401


@pytest.mark.parametrize("extra", [{"targets": [{"url": "https://name:pw@host.test"}]},
                                    {"grant_id": "granted"}, {"status": "running"}, {"targets": [{"url": "file:///data"}]}])
def test_invalid_draft_input_is_atomic(client, extra):
    browser, *_ = client
    assert browser.post(DRAFTS, json={"name": "样本", **extra}, headers=key("invalid")).status_code == 422
    assert browser.get(DRAFTS).json()["items"] == []


def test_export_formats_freeze_snapshot_verify_indices_and_reauthorize(client):
    browser, app, actor, project, proof = client
    service = app.state.security_workbench
    finding = service.create_finding(actor, project["id"], {"title": "<old> & sample",
        "description": "Bearer DEMO-SENSITIVE-TEXT", "evidence_ids": [proof["id"]]}, "finding")
    report = service.create_report(actor, project["id"], {"title": "配置快照"}, "report")
    route = f"{PREFIX}/reports/{report['id']}"
    markdown = browser.get(route + "/export?format=md")
    assert markdown.status_code == 200 and markdown.headers["content-type"].startswith("text/markdown")
    assert report["sha256"] in markdown.text and "DEMO-SENSITIVE-TEXT" not in markdown.text
    service.update_finding(actor, finding["id"], {"version": finding["version"], "title": "later version"}, "edit")
    bundle = browser.get(route + "/export?format=zip")
    assert bundle.status_code == 200 and "no-store" in bundle.headers["cache-control"].split(", ")
    assert bundle.content == browser.get(route + "/export?format=zip").content
    with zipfile.ZipFile(io.BytesIO(bundle.content)) as archive:
        assert set(archive.namelist()) == {"report.md", "manifest.json", "evidence-index.json"}
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["source_snapshot_sha256"] == hashlib.sha256(browser.get(route + "/content").content).hexdigest()
        assert manifest["includes_raw_evidence"] is False
        for name, sha in manifest["files"].items():
            assert hashlib.sha256(archive.read(name)).hexdigest() == sha
        assert archive.read("report.md") == markdown.content
        assert b"later version" not in markdown.content and b"reviewed local sample" not in markdown.content
        index = json.loads(archive.read("evidence-index.json"))
        assert index["evidence"][0]["finding_ids"] == [finding["id"]]
        assert index["references_without_metadata"] == []
    assert browser.get(route + "/export?format=zip&finding_id=irrelevant").status_code == 422
    assert browser.get(route + "/export?format=pdf").status_code == 422
    _, outsider = app.state.auth.register("report-other@example.test", "other-user-pass", "其他用户")
    browser.cookies.clear()
    browser.cookies.set("hive_session", outsider)
    for fmt in ("zip", "md"):
        assert browser.get(route + "/export?format=" + fmt).status_code in (403, 404)
    browser.cookies.clear()
    assert browser.get(route + "/export?format=zip").status_code == 401


def test_index_preserves_missing_citations_and_unlinked_metadata():
    index = evidence_index({"findings": [{"id": "F1", "evidence_ids": ["missing", "missing"]}],
                            "checks": [{"id": "C1", "evidence_ids": ["E2"]}],
                            "offline_verifications": [{"id": "V1", "evidence_ids": ["missing"]}],
                            "evidence": [{"id": "E2", "sha256": "sha"}]})
    assert index == {"evidence": [{"id": "E2", "sha256": "sha", "finding_ids": [],
                                   "receipt_ids": ["C1"], "verification_ids": []}],
                     "references_without_metadata": [{"id": "missing", "finding_ids": ["F1"],
                                                      "receipt_ids": [], "verification_ids": ["V1"]}]}
