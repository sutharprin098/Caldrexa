# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import httpx
from fastapi.testclient import TestClient

from web_portal import app as portal


def test_unconfigured_backend_returns_json_instead_of_portal_html(monkeypatch):
    monkeypatch.setattr(portal, "_get_cfg", lambda key: "" if key == "CALDREXA_API_URL" else "")

    response = TestClient(portal.app).get("/api/pipeline/auto-fix")

    assert response.status_code == 503
    assert response.json() == {"detail": "API backend is not configured"}
    assert response.headers["content-type"].startswith("application/json")
    assert response.headers["cache-control"] == "no-store"


def test_proxy_preserves_method_query_auth_body_and_sse_headers(monkeypatch):
    captured = {}

    class FakeUpstream:
        status_code = 202
        headers = httpx.Headers([
            ("content-type", "text/event-stream"),
            ("cache-control", "no-cache"),
            ("content-disposition", "attachment; filename=flow.json"),
            ("x-request-id", "upstream-123"),
        ])

        async def aiter_raw(self):
            yield b"event: complete\ndata: {\"ok\":true}\n\n"

        async def aclose(self):
            captured["response_closed"] = True

    class FakeClient:
        def __init__(self, **kwargs):
            captured["client_kwargs"] = kwargs

        def build_request(self, method, url, **kwargs):
            captured.update(method=method, url=url, **kwargs)
            return {"method": method, "url": url}

        async def send(self, request, stream=False):
            captured["stream"] = stream
            return FakeUpstream()

        async def aclose(self):
            captured["client_closed"] = True

    monkeypatch.setattr(portal, "_get_cfg", lambda key: "https://api.example.test/api" if key == "CALDREXA_API_URL" else "")
    monkeypatch.setattr(portal.httpx, "AsyncClient", FakeClient)

    response = TestClient(portal.app).post(
        "/api/chat/stream?project_id=p-42",
        content=b'{"prompt":"inspect this project"}',
        headers={
            "Authorization": "Bearer user-token",
            "Cookie": "caldrexa_user=session-token",
            "Content-Type": "application/json",
        },
    )

    assert response.status_code == 202
    assert response.headers["content-type"] == "text/event-stream"
    assert response.headers["content-disposition"] == "attachment; filename=flow.json"
    assert response.headers["x-request-id"] == "upstream-123"
    assert response.content == b"event: complete\ndata: {\"ok\":true}\n\n"
    assert captured["method"] == "POST"
    assert captured["url"] == "https://api.example.test/api/chat/stream?project_id=p-42"
    assert captured["content"] == b'{"prompt":"inspect this project"}'
    assert captured["headers"]["authorization"] == "Bearer user-token"
    assert captured["headers"]["cookie"] == "caldrexa_user=session-token"
    assert captured["headers"]["x-forwarded-host"] == "testserver"
    assert captured["headers"]["x-forwarded-proto"] == "http"
    assert captured["stream"] is True
    assert captured["response_closed"] is True
    assert captured["client_closed"] is True


def test_proxy_rejects_same_host_backend_configuration(monkeypatch):
    monkeypatch.setattr(portal, "_get_cfg", lambda key: "https://testserver:443" if key == "CALDREXA_API_URL" else "")

    response = TestClient(portal.app, base_url="https://testserver").get("/api/projects")

    assert response.status_code == 503
    assert response.json() == {"detail": "API backend configuration is invalid"}


def test_proxy_allows_different_backend_port_on_same_machine(monkeypatch):
    monkeypatch.setattr(portal, "_get_cfg", lambda key: "http://127.0.0.1:18897" if key == "CALDREXA_API_URL" else "")

    target = portal._configured_api_target("mock-health", "", "http://127.0.0.1:18887")

    assert target == "http://127.0.0.1:18897/api/mock-health"


def test_proxy_maps_backend_connection_failure_to_gateway_error(monkeypatch):
    closed = []

    class BrokenClient:
        def __init__(self, **kwargs):
            pass

        def build_request(self, method, url, **kwargs):
            return object()

        async def send(self, request, stream=False):
            raise httpx.ConnectError("offline")

        async def aclose(self):
            closed.append(True)

    monkeypatch.setattr(portal, "_get_cfg", lambda key: "https://api.example.test" if key == "CALDREXA_API_URL" else "")
    monkeypatch.setattr(portal.httpx, "AsyncClient", BrokenClient)

    response = TestClient(portal.app).get("/api/projects")

    assert response.status_code == 502
    assert response.json() == {"detail": "API backend is unavailable"}
    assert closed == [True]


def test_proxy_maps_backend_timeout_to_gateway_timeout(monkeypatch):
    closed = []

    class SlowClient:
        def __init__(self, **kwargs):
            pass

        def build_request(self, method, url, **kwargs):
            return object()

        async def send(self, request, stream=False):
            raise httpx.ReadTimeout("slow")

        async def aclose(self):
            closed.append(True)

    monkeypatch.setattr(portal, "_get_cfg", lambda key: "https://api.example.test" if key == "CALDREXA_API_URL" else "")
    monkeypatch.setattr(portal.httpx, "AsyncClient", SlowClient)

    response = TestClient(portal.app).post("/api/jobs/run-pipeline", json={"flow": {}})

    assert response.status_code == 504
    assert response.json() == {"detail": "API backend timed out"}
    assert closed == [True]
