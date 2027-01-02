from test_security_hive import start
from test_security_hive import system as _system

from hive.security_workbench.intelligence import IntelligenceService
from hive.security_workbench.intelligence_tools import read_intelligence
from hive.security_workbench.tools import model_context

system = _system


def test_native_intelligence_is_selected_asset_only_and_marks_superseded_sources(system):
    _, actor, _, _, project, _ = system
    runner, run, task = start(system)
    service = runner.service
    intelligence = IntelligenceService(service)
    body = {
        "project_version": project["version"],
        "source_type": "manual",
        "source_url": "https://example.com/advisories",
        "source_published_at": "2026-11-01T12:00:00Z",
        "records": [
            {
                "advisory_id": "CVE-2026-12345",
                "title": "Synthetic source",
                "published_at": "2026-11-01T10:00:00Z",
                "affected": [{"ecosystem": "pypi", "name": "fixture-component", "versions": ["1.0.0"]}],
            }
        ],
    }
    intelligence.import_metadata(actor, project["id"], body, "import")
    intelligence.match_assets(
        actor,
        project["id"],
        {
            "project_version": project["version"],
            "assets": [
                {
                    "asset_id": run["assets"][0],
                    "components": [{"ecosystem": "pypi", "name": "fixture-component", "version": "1.0.0"}],
                }
            ],
        },
        "match",
    )
    current = read_intelligence(service, actor, task)
    assert current["matches"] and all(row["stale"] is False for row in current["matches"])
    assert all(
        row["asset_id"] in run["assets"] and not row["confirmed_vulnerable"] for row in current["matches"]
    )
    assert model_context(service, actor, task)["intelligence_hint"]["available"] is True
    changed = {
        **body,
        "source_modified_at": "2026-11-02T12:00:00Z",
        "records": [{**body["records"][0], "modified_at": "2026-11-02T10:00:00Z"}],
    }
    intelligence.import_metadata(actor, project["id"], changed, "updated-source")
    assert all(row["stale"] is True for row in read_intelligence(service, actor, task)["matches"])
    intelligence.match_assets(
        actor,
        project["id"],
        {
            "project_version": project["version"],
            "assets": [
                {
                    "asset_id": run["assets"][0],
                    "components": [{"ecosystem": "pypi", "name": "other-component", "version": "1.0.0"}],
                }
            ],
        },
        "new-fingerprint",
    )
    latest = read_intelligence(service, actor, task)
    assert all(row["component"]["name"] == "other-component" for row in latest["matches"])
