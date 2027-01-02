from fastapi.testclient import TestClient

from hive.api import create_app


def test_upgraded_console_is_default_and_management_remains_available(tmp_path, monkeypatch):
    console, legacy = tmp_path / "console", tmp_path / "legacy"
    console.mkdir()
    legacy.mkdir()
    (legacy / "assets").mkdir()
    (console / "index.html").write_text("real-hive-console", encoding="utf-8")
    (legacy / "index.html").write_text("management-console", encoding="utf-8")
    monkeypatch.setenv("HIVE_CONSOLE_DIR", str(console))
    monkeypatch.setenv("HIVE_WEB_DIR", str(legacy))
    with TestClient(create_app(tmp_path / "data", run_workers=False)) as client:
        response = client.get("/", follow_redirects=False)
        assert response.status_code == 307 and response.headers["location"] == "/console/"
        assert client.get("/console/").text == "real-hive-console"
        assert client.get("/legacy/").text == "management-console"
        assert client.get("/api/tasks").status_code == 401
