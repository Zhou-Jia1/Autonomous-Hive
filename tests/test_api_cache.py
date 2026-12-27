"""Real API successes and authorization errors carry the same no-store boundary."""
from fastapi import FastAPI
from fastapi.responses import Response
from fastapi.testclient import TestClient

from hive.api_cache import ApiNoStoreMiddleware


def test_api_response_preserves_existing_vary_and_replaces_prior_cache_policy():
    app = FastAPI()
    app.add_middleware(ApiNoStoreMiddleware)

    @app.get("/api/resource")
    def resource():
        return Response("private data", headers={"Vary": "Origin", "Cache-Control": "public, max-age=3600"})

    @app.get("/asset")
    def asset():
        return Response("static asset", headers={"Cache-Control": "public, max-age=3600"})

    with TestClient(app) as client:
        result = client.get("/api/resource")
        assert result.text == "private data" and result.headers["cache-control"] == "private, no-store"
        assert {item.strip().lower() for item in result.headers["vary"].split(",")} == {"origin", "cookie", "authorization"}
        assert client.get("/asset").headers["cache-control"] == "public, max-age=3600"


def test_actual_authentication_error_and_success_do_not_reuse_cached_identity(environment):
    from hive.api import create_app

    store, user = environment[:2]
    app = create_app(store.data_dir, run_workers=False)
    with TestClient(app) as client:
        before = client.get("/api/auth/me")
        assert before.status_code == 401 and before.headers["cache-control"] == "private, no-store"
        logged_in = client.post("/api/auth/login", json={"email": user.email, "password": "correct horse battery"})
        assert logged_in.status_code == 200, logged_in.text
        current = client.get("/api/auth/me")
        assert current.status_code == 200 and current.headers["cache-control"] == "private, no-store"
        assert client.post("/api/auth/logout").status_code == 200
        revoked = client.get("/api/auth/me")
        assert revoked.status_code == 401 and revoked.headers["cache-control"] == "private, no-store"
