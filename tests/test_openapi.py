import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from fastapi.testclient import TestClient

from hive.api import create_app
from hive.models import TaskCreate
from hive.openapi import bind_request, preview
from hive.runtime import Runtime


def specification(base="https://example.com/api"):
    return {
        "openapi": "3.1.0",
        "info": {"title": "Inventory", "version": "1"},
        "servers": [{"url": base}],
        "paths": {
            "/items/{id}": {
                "get": {
                    "operationId": "getItem",
                    "summary": "读取库存项",
                    "parameters": [
                        {"name": "id", "in": "path", "required": True, "schema": {"type": "string"}},
                        {"name": "lang", "in": "query", "schema": {"type": "string"}},
                        {"name": "X-Trace", "in": "header", "schema": {"type": "string"}},
                    ],
                    "responses": {
                        "200": {
                            "description": "Item",
                            "content": {
                                "application/json": {"schema": {"$ref": "#/components/schemas/Item"}}
                            },
                        }
                    },
                }
            }
        },
        "components": {
            "schemas": {
                "Item": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}
            }
        },
    }


def test_openapi_contract_refs_parameter_binding_and_diagnostics():
    document = specification()
    result = preview(document, "inventory")
    candidate = result["operations"][0]["candidate"]
    assert not result["warnings"]
    assert candidate["input_schema"]["required"] == ["path"]
    assert candidate["output_schema"]["properties"]["data"]["required"] == ["id"]
    url, body, headers = bind_request(
        candidate["configuration"],
        {"path": {"id": "name/with space"}, "query": {"lang": "zh"}, "headers": {"X-Trace": "test"}},
    )
    assert (
        url == "https://example.com/api/items/name%2Fwith%20space?lang=zh"
        and body is None
        and headers == {"X-Trace": "test"}
    )
    with pytest.raises(ValueError, match="invalid"):
        bind_request(candidate["configuration"], {"path": {"id": ".."}})
    document["paths"]["/unsupported"] = {"post": {"requestBody": {"content": {"multipart/form-data": {}}}}}
    document["paths"]["/external"] = {
        "get": {"responses": {"200": {"$ref": "https://other.example/response"}}}
    }
    result = preview(document, "inventory")
    assert len(result["operations"]) == 1 and len(result["warnings"]) == 2


def test_openapi_expansion_budget_rejects_reference_fanout():
    document = specification()
    schemas = document["components"]["schemas"]
    schemas["Layer0"] = {"type": "string"}
    for index in range(1, 18):
        schemas[f"Layer{index}"] = {
            "type": "object",
            "properties": {
                "a": {"$ref": f"#/components/schemas/Layer{index - 1}"},
                "b": {"$ref": f"#/components/schemas/Layer{index - 1}"},
            },
        }
    schemas["Item"] = {"$ref": "#/components/schemas/Layer17"}
    result = preview(document, "bounded")
    assert result["warnings"] and not result["operations"]


@pytest.mark.asyncio
async def test_imported_operation_runs_real_http_and_activates_only_after_evaluation(environment):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append({"path": self.path, "trace": self.headers.get("X-Trace")})
            content = json.dumps(
                {
                    "id": unquote(urlsplit(self.path).path.split("/")[-1]),
                    "lang": parse_qs(urlsplit(self.path).query)["lang"][0],
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    store, user, vault, grant, provider = environment
    base = f"http://127.0.0.1:{server.server_port}"
    store.update("grants", grant["id"], user, {"domains": ["127.0.0.1"], "allow_private_network": True})
    app = create_app(store.data_dir, run_workers=False)
    _, token = app.state.auth.login(user.email, "correct horse battery")
    runtime = Runtime(store, vault, store.data_dir)
    task = runtime.create_task(
        user,
        TaskCreate(
            title="API validation", goal="Validate contract", grant_id=grant["id"], provider_id=provider["id"]
        ),
    )
    try:
        with TestClient(app) as client:
            auth = {"Authorization": "Bearer " + token}
            result = client.post(
                "/api/capabilities/openapi/preview",
                headers=auth,
                json={"document": specification(base), "prefix": "inventory"},
            )
            assert result.status_code == 200
            candidate = result.json()["operations"][0]["candidate"]
            candidate["test_cases"] = [
                {
                    "input": {
                        "path": {"id": "hello world"},
                        "query": {"lang": "zh"},
                        "headers": {"X-Trace": "test"},
                    },
                    "expected": {
                        "status": 200,
                        "url": base + "/items/hello%20world?lang=zh",
                        "content": json.dumps({"id": "hello world", "lang": "zh"}),
                        "data": {"id": "hello world", "lang": "zh"},
                    },
                }
            ]
            imported = client.post(
                "/api/capabilities/import", headers=auth, json={"version": 1, "capabilities": [candidate]}
            )
            assert imported.status_code == 200
            capability = imported.json()["items"][0]
            assert capability["status"] == "candidate" and not seen
            evaluation = await runtime.tools.execute(
                user, task, "capabilities.evaluate", {"id": capability["id"]}, "validate-import"
            )
            evaluated = json.loads(runtime.tools.read_receipt(task, evaluation))
            assert evaluated["status"] == "active" and seen == [
                {"path": "/items/hello%20world?lang=zh", "trace": "test"}
            ]
            proposal = await runtime.tools.execute(
                user,
                task,
                "capabilities.propose",
                {**candidate, "name": "inventory.generated"},
                "propose-generated",
            )
            generated = json.loads(runtime.tools.read_receipt(task, proposal))
            assert generated["status"] == "candidate" and generated["id"] in proposal["summary"]
            verified = await runtime.tools.execute(
                user, task, "capabilities.evaluate", {"id": generated["id"]}, "verify-generated"
            )
            assert json.loads(runtime.tools.read_receipt(task, verified))["status"] == "active"
            assert any(item["name"] == "inventory.generated" for item in runtime.tools.available(user, task))
            assert len(seen) == 2
            edited = client.patch(
                f"/api/capabilities/{capability['id']}",
                headers=auth,
                json={**candidate, "description": "Updated contract"},
            )
            assert edited.json()["status"] == "candidate" and edited.json()["evaluations"] == []
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_package_import_export_and_owner_boundaries(environment):
    store, user, _vault, _grant, _provider = environment
    app = create_app(store.data_dir, run_workers=False)
    _, token = app.state.auth.login(user.email, "correct horse battery")
    auth = {"Authorization": "Bearer " + token}
    credential = store.create(
        "credentials",
        {
            "name": "Portable credential",
            "encrypted_headers": _vault.seal('{"Authorization":"Bearer secret"}'),
        },
        user,
    )
    candidate = {
        "name": "custom.lookup",
        "description": "Lookup",
        "kind": "http",
        "configuration": {
            "url": "https://example.com/api",
            "credential_id": credential["id"],
        },
    }
    with TestClient(app) as client:
        # Candidate registration never calls the service; exported packages omit credentials.
        created = client.post("/api/capabilities", headers=auth, json=candidate).json()
        exported = client.get(f"/api/capabilities/{created['id']}/export", headers=auth)
        assert exported.status_code == 200 and credential["id"] not in exported.text
        assert client.post("/api/capabilities/import", headers=auth, json=exported.json()).status_code == 409
        package = exported.json()
        package["capabilities"][0]["name"] = "custom.copy"
        assert client.post("/api/capabilities/import", headers=auth, json=package).status_code == 200
        client.post("/api/auth/register", json={"email": "other@example.com", "password": "a long password"})
        assert client.get(f"/api/capabilities/{created['id']}/export").status_code == 404
        catalog = client.get("/api/capabilities/catalog").json()
        assert not any(item["source"] == "custom" for item in catalog["items"])
