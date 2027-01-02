# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
from __future__ import annotations

import hashlib
import json
import os
import base64
import time
from unittest.mock import patch

import pytest
from starlette.requests import Request

from backend import server
from core import provider_gateway
from core.nodes.base import ExecutionContext
from core.nodes.base import BaseNode, NodeRegistry, NodeResult
from core.queue.worker import CaldrexaWorker
from core.queue import JobStore
from core.universal_data_engine import run_extended_catalog_provider


def test_gateway_run_context_is_authenticated_encrypted_and_bound_to_owner(monkeypatch):
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "test-worker-shared-root-secret")
    envelope = provider_gateway.seal_session(
        "User@Example.com", "opaque-access-token", "opaque-refresh-token", {"openaq": "private-api-key"},
    )

    assert envelope.startswith("v1.")
    assert "opaque-access-token" not in envelope
    assert "opaque-refresh-token" not in envelope
    assert "private-api-key" not in envelope
    opened = provider_gateway._open_session("user@example.com", envelope)
    assert opened == {
        "access_token": "opaque-access-token",
        "refresh_token": "opaque-refresh-token",
        "provider_credentials": {"openaq": "private-api-key"},
    }
    with pytest.raises(RuntimeError, match="could not be opened"):
        provider_gateway._open_session("other@example.com", envelope)


def test_gateway_request_upserts_encrypted_provider_key_then_calls_proxy(monkeypatch):
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "test-worker-shared-root-secret")
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "demo-public-key")
    jwt_payload = base64.urlsafe_b64encode(json.dumps({"exp": int(time.time()) + 3600}).encode()).decode().rstrip("=")
    access = f"header.{jwt_payload}.signature"
    context = {
        "gateway_owner": "user@example.com",
        "gateway_session": provider_gateway.seal_session("user@example.com", access, "refresh", {"openaq": "private-api-key"}),
    }
    calls = []
    monkeypatch.setattr(provider_gateway, "_request", lambda url, method, token, payload=None: calls.append((url, method, payload)) or {})

    provider_gateway.request_provider(context, "openaq", "/v3/locations", query={"limit": "5"})

    assert calls == [
        ("/functions/v1/caldrexa-gateway/credentials/openaq", "POST", {"provider": "openaq", "credential": "private-api-key"}),
        ("/functions/v1/caldrexa-gateway/proxy", "POST", {
            "provider": "openaq", "path": "/v3/locations", "method": "GET", "query": {"limit": "5"}, "payload": None,
        }),
    ]


def test_gateway_binary_request_keeps_opentopography_key_out_of_query(monkeypatch):
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "test-worker-shared-root-secret")
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "demo-public-key")
    jwt_payload = base64.urlsafe_b64encode(json.dumps({"exp": int(time.time()) + 3600}).encode()).decode().rstrip("=")
    access = f"header.{jwt_payload}.signature"
    context = {
        "gateway_owner": "user@example.com",
        "gateway_session": provider_gateway.seal_session("user@example.com", access, "refresh", {"opentopography": "private-dem-key"}),
    }
    calls = []
    monkeypatch.setattr(provider_gateway, "_request", lambda url, method, token, payload=None: calls.append((url, method, payload)) or {})
    monkeypatch.setattr(provider_gateway, "_request_raw", lambda url, method, token, payload=None: (200, "image/tiff", b"tiff-data"))

    result = provider_gateway.request_provider_bytes(
        context, "opentopography", "/API/globaldem",
        query={"demtype": "COP30", "west": "77.0"},
    )

    assert result == (200, "image/tiff", b"tiff-data")
    assert calls == [(
        "/functions/v1/caldrexa-gateway/credentials/opentopography", "POST",
        {"provider": "opentopography", "credential": "private-dem-key"},
    )]


def test_openaq_data_node_uses_gateway_context(monkeypatch):
    calls = []

    def fake_request(metadata, provider, path, **kwargs):
        calls.append((provider, path, kwargs))
        return {"results": [{"id": 42, "name": "Station", "coordinates": {"latitude": 28.6, "longitude": 77.2}}]}

    monkeypatch.setattr(provider_gateway, "request_provider", fake_request)
    ctx = ExecutionContext(
        run_id="run-1", job_id="job-1", node_id="data-1", work_dir=".",
        metadata={"gateway_owner": "user@example.com", "gateway_session": "v1.ciphertext", "gateway_required": True},
    )
    result = run_extended_catalog_provider("openaq", "locations", [77.0, 28.4, 77.4, 28.8], 25, {}, ctx)

    assert result is not None and result.status == "success"
    assert result.metrics["station_count"] == 1
    assert calls == [("openaq", "/v3/locations", {
        "query": {"limit": "25", "bbox": "77.0,28.4,77.4,28.8"},
        "credential": None,
    })]


def test_supabase_workflow_cannot_bypass_gateway_when_context_is_missing():
    ctx = ExecutionContext(
        run_id="run-1", job_id="job-1", node_id="data-1", work_dir=".",
        metadata={"gateway_required": True},
    )
    with pytest.raises(RuntimeError, match="signed Supabase session"):
        run_extended_catalog_provider("openaq", "locations", None, 25, {}, ctx)


def test_copernicus_catalog_uses_authenticated_gateway_in_supabase_mode(monkeypatch):
    calls = []
    def fake_request(metadata, provider, path, **kwargs):
        calls.append((provider, path, kwargs))
        return {"type": "FeatureCollection", "features": [{"id": "scene-1"}]}
    monkeypatch.setattr("core.provider_gateway.request_provider", fake_request)
    ctx = ExecutionContext(
        run_id="run-1", job_id="job-1", node_id="data-1", work_dir=".",
        metadata={"gateway_owner": "user@example.com", "gateway_session": "v1.ciphertext", "gateway_required": True},
    )
    result = run_extended_catalog_provider(
        "copernicus_dataspace", "SENTINEL-2", [77.0, 28.0, 78.0, 29.0], 3, {}, ctx,
    )
    assert result is not None and result.status == "success"
    assert calls == [("copernicus_dataspace", "/stac/search", {
        "method": "POST",
        "payload": {"bbox": [77.0, 28.0, 78.0, 29.0], "limit": 3, "collections": ["sentinel-2-l2a"]},
    })]


def test_copernicus_catalog_requires_gateway_when_supabase_enabled(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "supabase")
    ctx = ExecutionContext(run_id="run-1", job_id="job-1", node_id="data-1", work_dir=".", metadata={})
    with pytest.raises(RuntimeError, match="signed Supabase gateway session"):
        run_extended_catalog_provider("copernicus_dataspace", "SENTINEL-2", [77, 28, 78, 29], 2, {}, ctx)


def test_planet_commercial_data_node_uses_authenticated_gateway(monkeypatch):
    calls = []

    def fake_request(metadata, provider, path, **kwargs):
        calls.append((provider, path, kwargs))
        return {"features": [{"type": "Feature", "geometry": None, "properties": {"id": "scene-1"}}]}

    monkeypatch.setattr(provider_gateway, "request_provider", fake_request)
    ctx = ExecutionContext(
        run_id="run-planet", job_id="job-planet", node_id="data-planet", work_dir=".",
        metadata={"gateway_owner": "user@example.com", "gateway_session": "v1.ciphertext", "gateway_required": True},
    )
    result = run_extended_catalog_provider("planet", "PSScene", [77.0, 28.4, 77.4, 28.8], 4, {}, ctx)

    assert result is not None and result.status == "success"
    assert result.metrics["scene_count"] == 1
    assert calls == [("planet", "/data/v1/quick-search", {
        "method": "POST",
        "payload": {
            "item_types": ["PSScene"],
            "filter": {"type": "GeometryFilter", "field_name": "geometry", "config": {
                "type": "Polygon", "coordinates": [[[77.0, 28.4], [77.4, 28.4], [77.4, 28.8], [77.0, 28.8], [77.0, 28.4]]],
            }},
        },
    })]


def test_nasa_earthdata_metadata_uses_authenticated_gateway(monkeypatch):
    calls = []

    def fake_request(metadata, provider, path, **kwargs):
        calls.append((provider, path, kwargs))
        return {"feed": {"entry": [{"id": "G123", "title": "Granule", "boxes": ["28 77 29 78"]}]}}

    monkeypatch.setattr(provider_gateway, "request_provider", fake_request)
    ctx = ExecutionContext(
        run_id="run-earthdata", job_id="job-earthdata", node_id="data-earthdata", work_dir=".",
        metadata={"gateway_owner": "user@example.com", "gateway_session": "v1.ciphertext", "gateway_required": True},
    )
    result = run_extended_catalog_provider("nasa_earthdata", "HLSL30", [77.0, 28.0, 78.0, 29.0], 3, {}, ctx)

    assert result is not None and result.status == "success"
    assert result.metrics["granule_count"] == 1
    assert calls == [("earthdata", "/search/granules.json", {
        "query": {"page_size": "3", "short_name": "HLSL30", "bounding_box": "77.0,28.0,78.0,29.0"},
    })]


def test_opentopography_binary_download_uses_authenticated_gateway(monkeypatch, tmp_path):
    calls = []

    def fake_request(metadata, provider, path, **kwargs):
        calls.append((provider, path, kwargs))
        return 200, "image/tiff", b"bounded-tiff-bytes"

    monkeypatch.setattr(provider_gateway, "request_provider_bytes", fake_request)
    monkeypatch.setattr("core.nodes.engines.raster_layer_from_download", lambda path: {"file_path": path})
    ctx = ExecutionContext(
        run_id="run-dem", job_id="job-dem", node_id="data-dem", work_dir=str(tmp_path),
        metadata={"gateway_owner": "user@example.com", "gateway_session": "v1.ciphertext", "gateway_required": True},
    )
    result = run_extended_catalog_provider("opentopography", "COP30", [77.0, 28.0, 78.0, 29.0], 1, {}, ctx)

    assert result is not None and result.status == "success"
    assert result.metrics["size_bytes"] == len(b"bounded-tiff-bytes")
    assert calls == [("opentopography", "/API/globaldem", {"query": {
        "demtype": "COP30", "west": "77.0", "south": "28.0", "east": "78.0", "north": "29.0", "outputFormat": "GTiff",
    }})]


def test_opentopography_fails_closed_without_supabase_gateway(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "supabase")
    ctx = ExecutionContext(run_id="run", job_id="job", node_id="data", work_dir=".", metadata={})
    with pytest.raises(RuntimeError, match="signed Supabase gateway session"):
        run_extended_catalog_provider("opentopography", "COP30", [77.0, 28.0, 78.0, 29.0], 1, {"OPENTOPOGRAPHY_API_KEY": "private"}, ctx)


def test_nasa_firms_csv_uses_authenticated_gateway(monkeypatch):
    calls = []

    def fake_request(metadata, provider, path, **kwargs):
        calls.append((provider, path, kwargs))
        return 200, "text/csv", b"latitude,longitude,brightness\n28.6,77.2,321.5\n"

    monkeypatch.setattr(provider_gateway, "request_provider_bytes", fake_request)
    ctx = ExecutionContext(
        run_id="run-firms", job_id="job-firms", node_id="data-firms", work_dir=".",
        metadata={"gateway_owner": "user@example.com", "gateway_session": "v1.ciphertext", "gateway_required": True},
    )
    result = run_extended_catalog_provider("nasa_firms", "VIIRS_SNPP_NRT", [77.0, 28.0, 78.0, 29.0], 5, {"days": 2}, ctx)

    assert result is not None and result.status == "success"
    assert result.metrics["fire_count"] == 1
    assert result.outputs["data"]["features"][0]["geometry"]["coordinates"] == [77.2, 28.6]
    assert calls == [("nasa_firms", "/api/area/csv/__CALDREXA_CREDENTIAL__/VIIRS_SNPP_NRT/77.0,28.0,78.0,29.0/2", {})]


def test_nasa_firms_fails_closed_without_supabase_gateway(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "supabase")
    ctx = ExecutionContext(run_id="run", job_id="job", node_id="data", work_dir=".", metadata={})
    with pytest.raises(RuntimeError, match="signed Supabase gateway session"):
        run_extended_catalog_provider("nasa_firms", "VIIRS_SNPP_NRT", None, 5, {"NASA_FIRMS_MAP_KEY": "private"}, ctx)


def test_sentinel_hub_catalog_uses_authenticated_gateway(monkeypatch):
    calls = []

    def fake_request(metadata, provider, path, **kwargs):
        calls.append((provider, path, kwargs))
        return {"type": "FeatureCollection", "features": [{"id": "scene-1", "assets": {}}]}

    monkeypatch.setattr(provider_gateway, "request_provider", fake_request)
    ctx = ExecutionContext(
        run_id="run-sentinel", job_id="job-sentinel", node_id="data-sentinel", work_dir=".",
        metadata={"gateway_owner": "user@example.com", "gateway_session": "v1.ciphertext", "gateway_required": True},
    )
    bbox = [77.0, 28.0, 78.0, 29.0]
    result = run_extended_catalog_provider("sentinel_hub", "sentinel-2-l2a", bbox, 4, {}, ctx)

    assert result is not None and result.status == "success"
    assert result.metrics["scene_count"] == 1
    assert calls == [("sentinelhub", "/api/v1/catalog/1.0.0/search", {
        "method": "POST", "payload": {"collections": ["sentinel-2-l2a"], "bbox": bbox, "limit": 4},
    })]


def test_sentinel_hub_fails_closed_without_supabase_gateway(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "supabase")
    ctx = ExecutionContext(run_id="run", job_id="job", node_id="data", work_dir=".", metadata={})
    with pytest.raises(RuntimeError, match="signed Supabase gateway session"):
        run_extended_catalog_provider("sentinel_hub", "sentinel-2-l2a", [77, 28, 78, 29], 2, {
            "SENTINEL_HUB_CLIENT_ID": "private-id", "SENTINEL_HUB_CLIENT_SECRET": "private-secret",
        }, ctx)


def test_usgs_earthexplorer_uses_authenticated_gateway(monkeypatch):
    calls = []

    def fake_request(metadata, provider, path, **kwargs):
        calls.append((provider, path, kwargs))
        return {"data": {"results": [{"entityId": "scene-1", "displayId": "LC08_TEST", "spatialBounds": {
            "coordinates": [[[77.0, 28.0], [78.0, 28.0], [78.0, 29.0], [77.0, 29.0], [77.0, 28.0]]],
        }}]}}

    monkeypatch.setattr(provider_gateway, "request_provider", fake_request)
    ctx = ExecutionContext(
        run_id="run-usgs", job_id="job-usgs", node_id="data-usgs", work_dir=".",
        metadata={"gateway_owner": "user@example.com", "gateway_session": "v1.ciphertext", "gateway_required": True},
    )
    bbox = [77.0, 28.0, 78.0, 29.0]
    result = run_extended_catalog_provider("usgs_earthexplorer", "landsat_ot_c2_l2", bbox, 2, {}, ctx)

    assert result is not None and result.status == "success"
    assert result.metrics["scene_count"] == 1
    assert calls == [("usgs_m2m", "/api/api/json/stable/scene-search", {
        "method": "POST", "payload": {
            "datasetName": "landsat_ot_c2_l2", "maxResults": 2,
            "sceneFilter": {"spatialFilter": {"filterType": "mbr", "lowerLeft": {"latitude": 28.0, "longitude": 77.0}, "upperRight": {"latitude": 29.0, "longitude": 78.0}}},
        },
    })]


def test_usgs_earthexplorer_fails_closed_without_gateway(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "supabase")
    ctx = ExecutionContext(run_id="run", job_id="job", node_id="data", work_dir=".", metadata={})
    with pytest.raises(RuntimeError, match="signed Supabase gateway session"):
        run_extended_catalog_provider("usgs_earthexplorer", "landsat_ot_c2_l2", [77, 28, 78, 29], 2, {
            "USGS_M2M_USERNAME": "private-user", "USGS_M2M_TOKEN": "private-token",
        }, ctx)


def test_supabase_commercial_provider_fails_closed_without_gateway(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "supabase")
    ctx = ExecutionContext(run_id="run", job_id="job", node_id="data", work_dir=".", metadata={})
    with pytest.raises(RuntimeError, match="signed Supabase gateway session"):
        run_extended_catalog_provider("planet", "PSScene", [77.0, 28.4, 77.4, 28.8], 4, {"PLANET_API_KEY": "private"}, ctx)


def test_supported_commercial_provider_uses_signed_gateway(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "supabase")
    ctx = ExecutionContext(
        run_id="run", job_id="job", node_id="data", work_dir=".",
        metadata={"gateway_owner": "user@example.com", "gateway_session": "v1.ciphertext", "gateway_required": True},
    )
    calls = []
    monkeypatch.setattr("core.provider_gateway.request_provider", lambda *args, **kwargs: calls.append((args, kwargs)) or {"features": [{"id": "scene-1"}]})
    result = run_extended_catalog_provider("maxar", "wv03-vnir", [77.0, 28.0, 78.0, 29.0], 2, {"MAXAR_API_KEY": "private"}, ctx)
    assert result is not None and result.status == "success"
    assert result.metrics["scene_count"] == 1
    assert calls[0][0][1:3] == ("maxar", "/discovery/v1/search")
    assert calls[0][1]["query"] == {"bbox": "77.0,28.0,78.0,29.0", "limit": "2", "collections": "wv03-vnir"}


def test_iceye_uses_platform_catalog_via_signed_gateway(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "supabase")
    ctx = ExecutionContext(run_id="run", job_id="job", node_id="data", work_dir=".", metadata={
        "gateway_owner": "user@example.com", "gateway_session": "v1.ciphertext", "gateway_required": True,
    })
    calls = []
    monkeypatch.setattr("core.provider_gateway.request_provider", lambda *args, **kwargs: calls.append((args, kwargs)) or {"data": [{"id": "scene-iceye"}]})
    result = run_extended_catalog_provider("iceye", "sar-spot", [77.0, 28.0, 78.0, 29.0], 3, {}, ctx)
    assert result is not None and result.status == "success"
    assert result.metrics["scene_count"] == 1
    assert calls[0][0][1:3] == ("iceye", "/api/catalog/v1/items")
    assert calls[0][1]["query"] == {"bbox": "77.0,28.0,78.0,29.0", "limit": "3", "collections": "sar-spot"}


def test_local_iceye_exchanges_oauth_credentials_before_catalog_request(monkeypatch):
    calls = []
    def request(url, **kwargs):
        calls.append((url, kwargs))
        if url == "https://auth.iceye.com/oauth/token":
            return {"data": {"access_token": "temporary-access-token"}}
        return {"data": {"data": [{"id": "scene-iceye"}]}}
    monkeypatch.setattr("core.universal_data_engine.request_json", request)
    credential = json.dumps({
        "client_id": "iceye-client", "client_secret": "iceye-secret",
        "token_url": "https://auth.iceye.com/oauth/token",
    })
    result = run_extended_catalog_provider(
        "iceye", "sar-spot", [77.0, 28.0, 78.0, 29.0], 3,
        {"ICEYE_OAUTH_CREDENTIALS": credential},
        ExecutionContext(run_id="run", job_id="job", node_id="data", work_dir=".", metadata={}),
    )
    assert result is not None and result.status == "success"
    assert result.metrics["scene_count"] == 1
    assert calls[0][0] == "https://auth.iceye.com/oauth/token"
    assert calls[0][1]["headers"]["Authorization"].startswith("Basic ")
    assert calls[1][0] == "https://platform.iceye.com/api/catalog/v1/items"
    assert calls[1][1]["headers"]["Authorization"] == "Bearer temporary-access-token"


def test_airbus_uses_authenticated_gateway_with_bounded_aoi_search(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "supabase")
    ctx = ExecutionContext(run_id="run", job_id="job", node_id="data", work_dir=".", metadata={
        "gateway_owner": "user@example.com", "gateway_session": "v1.ciphertext", "gateway_required": True,
    })
    calls = []
    monkeypatch.setattr("core.provider_gateway.request_provider", lambda *args, **kwargs: calls.append((args, kwargs)) or {"features": [{"id": "scene-airbus"}]})
    result = run_extended_catalog_provider("airbus", "pneo", [77.0, 28.0, 78.0, 29.0], 4, {}, ctx)
    assert result is not None and result.status == "success"
    assert result.metrics["scene_count"] == 1
    assert calls[0][0][1:3] == ("airbus", "/api/v2/opensearch")
    assert calls[0][1]["query"] == {
        "bbox": "77.0,28.0,78.0,29.0", "itemsPerPage": "4", "startPage": "1",
        "workspace": "public", "constellation": "PNEO",
    }


def test_local_airbus_exchanges_api_key_and_requests_only_selected_aoi(monkeypatch):
    calls = []
    def request(url, **kwargs):
        calls.append((url, kwargs))
        if "authenticate.foundation.api.oneatlas.airbus.com" in url:
            return {"data": {"access_token": "temporary-airbus-token"}}
        return {"data": {"features": [{"id": "scene-airbus"}]}}
    monkeypatch.setattr("core.universal_data_engine.request_json", request)
    result = run_extended_catalog_provider(
        "airbus", "pneo", [77.0, 28.0, 78.0, 29.0], 4, {"AIRBUS_API_KEY": "private-airbus-key"},
        ExecutionContext(run_id="run", job_id="job", node_id="data", work_dir=".", metadata={}),
    )
    assert result is not None and result.status == "success"
    assert result.metrics["scene_count"] == 1
    assert "grant_type=api_key" in calls[0][1]["body"]
    assert calls[1][0].startswith("https://search.foundation.api.oneatlas.airbus.com/api/v2/opensearch?")
    assert calls[1][1]["headers"]["Authorization"] == "Bearer temporary-airbus-token"
    assert "bbox=77.0%2C28.0%2C78.0%2C29.0" in calls[1][0]


def test_unverified_commercial_provider_fails_closed_on_gateway(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "supabase")
    ctx = ExecutionContext(run_id="run", job_id="job", node_id="data", work_dir=".", metadata={
        "gateway_owner": "user@example.com", "gateway_session": "v1.ciphertext", "gateway_required": True,
    })
    with pytest.raises(RuntimeError, match="direct credential use is disabled"):
        run_extended_catalog_provider("blacksky", "", [77.0, 28.0, 78.0, 29.0], 2, {"BLACKSKY_API_KEY": "private"}, ctx)


def test_pipeline_context_seals_planet_credential_for_gateway(monkeypatch):
    captured = {}
    request = Request({
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "https", "path": "/api/jobs/run-pipeline", "raw_path": b"/api/jobs/run-pipeline",
        "query_string": b"", "headers": [], "client": ("127.0.0.1", 4321), "server": ("testserver", 443),
    })
    suffix = hashlib.sha256(b"owner@example.com").hexdigest()[:24].upper()
    node = {"id": "data-planet", "type": "data", "data": {"config": {"source": "planet", "secret_name": "PLANET_API_KEY"}}}
    maxar_node = {"id": "data-maxar", "type": "data", "data": {"config": {"source": "maxar", "secret_name": "MAXAR_API_KEY"}}}
    iceye_node = {"id": "data-iceye", "type": "data", "data": {"config": {"source": "iceye", "secret_name": "ICEYE_OAUTH_CREDENTIALS"}}}
    airbus_node = {"id": "data-airbus", "type": "data", "data": {"config": {"source": "airbus", "secret_name": "AIRBUS_API_KEY"}}}
    with patch.dict(os.environ, {"AUTH_MODE": "supabase"}), \
         patch.object(server, "_desktop_cookie_user", return_value={"email": "owner@example.com"}), \
         patch("core.secrets_vault.get_secret", side_effect=lambda name: {
             f"CALDREXA_SB_ACCESS_{suffix}": "user-access",
             f"CALDREXA_SB_REFRESH_{suffix}": "user-refresh",
             "PLANET_API_KEY": "planet-user-secret",
             "MAXAR_API_KEY": "maxar-user-secret",
             "ICEYE_OAUTH_CREDENTIALS": json.dumps({"client_id": "iceye-client", "client_secret": "iceye-secret", "token_url": "https://auth.iceye.com/oauth/token"}),
             "AIRBUS_API_KEY": "airbus-user-secret",
         }.get(name, "")), \
         patch("core.secrets_vault.resolve_secrets", side_effect=lambda value: value), \
         patch("core.provider_gateway.seal_session", side_effect=lambda owner, access, refresh, credentials: (
             captured.update({"owner": owner, "access": access, "refresh": refresh, "credentials": credentials}) or "v1.sealed"
         )):
        context = server._bind_workflow_gateway_context([node, maxar_node, iceye_node, airbus_node], {}, request)

    assert context["gateway_required"] is True
    assert context["gateway_session"] == "v1.sealed"
    assert captured["credentials"] == {
        "planet": "planet-user-secret", "maxar": "maxar-user-secret",
        "iceye": '{"client_id": "iceye-client", "client_secret": "iceye-secret", "token_url": "https://auth.iceye.com/oauth/token"}',
        "airbus": "airbus-user-secret",
    }
    assert "planet-user-secret" not in json.dumps(context)
    assert "maxar-user-secret" not in json.dumps(context)
    assert "iceye-secret" not in json.dumps(context)
    assert "airbus-user-secret" not in json.dumps(context)


def test_pipeline_context_seals_optional_earthdata_credential(monkeypatch):
    captured = {}
    request = Request({
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "https", "path": "/api/jobs/run-pipeline", "raw_path": b"/api/jobs/run-pipeline",
        "query_string": b"", "headers": [], "client": ("127.0.0.1", 4321), "server": ("testserver", 443),
    })
    suffix = hashlib.sha256(b"owner@example.com").hexdigest()[:24].upper()
    node = {"id": "data-earth", "type": "data", "data": {"config": {"source": "nasa_earthdata", "secret_name": "NASA_EARTHDATA_TOKEN"}}}
    with patch.dict(os.environ, {"AUTH_MODE": "supabase"}), \
         patch.object(server, "_desktop_cookie_user", return_value={"email": "owner@example.com"}), \
         patch("core.secrets_vault.get_secret", side_effect=lambda name: {
             f"CALDREXA_SB_ACCESS_{suffix}": "user-access",
             f"CALDREXA_SB_REFRESH_{suffix}": "user-refresh",
             "NASA_EARTHDATA_TOKEN": "earthdata-user-secret",
         }.get(name, "")), \
         patch("core.secrets_vault.resolve_secrets", side_effect=lambda value: value), \
         patch("core.provider_gateway.seal_session", side_effect=lambda owner, access, refresh, credentials: (
             captured.update({"credentials": credentials}) or "v1.sealed"
         )):
        context = server._bind_workflow_gateway_context([node], {}, request)

    assert context["gateway_required"] is True
    assert captured["credentials"] == {"earthdata": "earthdata-user-secret"}
    assert "earthdata-user-secret" not in json.dumps(context)


def test_pipeline_context_seals_opentopography_credential(monkeypatch):
    captured = {}
    request = Request({
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "https", "path": "/api/jobs/run-pipeline", "raw_path": b"/api/jobs/run-pipeline",
        "query_string": b"", "headers": [], "client": ("127.0.0.1", 4321), "server": ("testserver", 443),
    })
    suffix = hashlib.sha256(b"owner@example.com").hexdigest()[:24].upper()
    node = {"id": "data-dem", "type": "data", "data": {"config": {"source": "opentopography", "secret_name": "OPENTOPOGRAPHY_API_KEY"}}}
    with patch.dict(os.environ, {"AUTH_MODE": "supabase"}), \
         patch.object(server, "_desktop_cookie_user", return_value={"email": "owner@example.com"}), \
         patch("core.secrets_vault.get_secret", side_effect=lambda name: {
             f"CALDREXA_SB_ACCESS_{suffix}": "user-access",
             f"CALDREXA_SB_REFRESH_{suffix}": "user-refresh",
             "OPENTOPOGRAPHY_API_KEY": "opentopo-user-secret",
         }.get(name, "")), \
         patch("core.secrets_vault.resolve_secrets", side_effect=lambda value: value), \
         patch("core.provider_gateway.seal_session", side_effect=lambda owner, access, refresh, credentials: (
             captured.update({"credentials": credentials}) or "v1.sealed"
         )):
        context = server._bind_workflow_gateway_context([node], {}, request)

    assert context["gateway_required"] is True
    assert captured["credentials"] == {"opentopography": "opentopo-user-secret"}
    assert "opentopo-user-secret" not in json.dumps(context)


def test_pipeline_context_seals_nasa_firms_credential(monkeypatch):
    captured = {}
    request = Request({
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "https", "path": "/api/jobs/run-pipeline", "raw_path": b"/api/jobs/run-pipeline",
        "query_string": b"", "headers": [], "client": ("127.0.0.1", 4321), "server": ("testserver", 443),
    })
    suffix = hashlib.sha256(b"owner@example.com").hexdigest()[:24].upper()
    node = {"id": "data-firms", "type": "data", "data": {"config": {"source": "nasa_firms", "secret_name": "NASA_FIRMS_MAP_KEY"}}}
    with patch.dict(os.environ, {"AUTH_MODE": "supabase"}), \
         patch.object(server, "_desktop_cookie_user", return_value={"email": "owner@example.com"}), \
         patch("core.secrets_vault.get_secret", side_effect=lambda name: {
             f"CALDREXA_SB_ACCESS_{suffix}": "user-access",
             f"CALDREXA_SB_REFRESH_{suffix}": "user-refresh",
             "NASA_FIRMS_MAP_KEY": "firms-user-secret",
         }.get(name, "")), \
         patch("core.secrets_vault.resolve_secrets", side_effect=lambda value: value), \
         patch("core.provider_gateway.seal_session", side_effect=lambda owner, access, refresh, credentials: (
             captured.update({"credentials": credentials}) or "v1.sealed"
         )):
        context = server._bind_workflow_gateway_context([node], {}, request)

    assert context["gateway_required"] is True
    assert captured["credentials"] == {"nasa_firms": "firms-user-secret"}
    assert "firms-user-secret" not in json.dumps(context)


def test_pipeline_context_seals_sentinel_hub_oauth_pair(monkeypatch):
    captured = {}
    request = Request({
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "https", "path": "/api/jobs/run-pipeline", "raw_path": b"/api/jobs/run-pipeline",
        "query_string": b"", "headers": [], "client": ("127.0.0.1", 4321), "server": ("testserver", 443),
    })
    suffix = hashlib.sha256(b"owner@example.com").hexdigest()[:24].upper()
    node = {"id": "data-sentinel", "type": "data", "data": {"config": {"source": "sentinel_hub"}}}
    with patch.dict(os.environ, {"AUTH_MODE": "supabase"}), \
         patch.object(server, "_desktop_cookie_user", return_value={"email": "owner@example.com"}), \
         patch("core.secrets_vault.get_secret", side_effect=lambda name: {
             f"CALDREXA_SB_ACCESS_{suffix}": "user-access",
             f"CALDREXA_SB_REFRESH_{suffix}": "user-refresh",
             "SENTINEL_HUB_CLIENT_ID": "sentinel-client-id",
             "SENTINEL_HUB_CLIENT_SECRET": "sentinel-client-secret",
         }.get(name, "")), \
         patch("core.secrets_vault.resolve_secrets", side_effect=lambda value: value), \
         patch("core.provider_gateway.seal_session", side_effect=lambda owner, access, refresh, credentials: (
             captured.update({"credentials": credentials}) or "v1.sealed"
         )):
        context = server._bind_workflow_gateway_context([node], {}, request)

    assert context["gateway_required"] is True
    assert json.loads(captured["credentials"]["sentinelhub"]) == {
        "client_id": "sentinel-client-id", "client_secret": "sentinel-client-secret",
    }
    assert "sentinel-client-secret" not in json.dumps(context)


def test_pipeline_context_seals_usgs_m2m_pair(monkeypatch):
    captured = {}
    request = Request({
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "https", "path": "/api/jobs/run-pipeline", "raw_path": b"/api/jobs/run-pipeline",
        "query_string": b"", "headers": [], "client": ("127.0.0.1", 4321), "server": ("testserver", 443),
    })
    suffix = hashlib.sha256(b"owner@example.com").hexdigest()[:24].upper()
    node = {"id": "data-usgs", "type": "data", "data": {"config": {"source": "usgs_earthexplorer"}}}
    with patch.dict(os.environ, {"AUTH_MODE": "supabase"}), \
         patch.object(server, "_desktop_cookie_user", return_value={"email": "owner@example.com"}), \
         patch("core.secrets_vault.get_secret", side_effect=lambda name: {
             f"CALDREXA_SB_ACCESS_{suffix}": "user-access",
             f"CALDREXA_SB_REFRESH_{suffix}": "user-refresh",
             "USGS_M2M_USERNAME": "usgs-user",
             "USGS_M2M_TOKEN": "usgs-user-token",
         }.get(name, "")), \
         patch("core.secrets_vault.resolve_secrets", side_effect=lambda value: value), \
         patch("core.provider_gateway.seal_session", side_effect=lambda owner, access, refresh, credentials: (
             captured.update({"credentials": credentials}) or "v1.sealed"
         )):
        context = server._bind_workflow_gateway_context([node], {}, request)

    assert context["gateway_required"] is True
    assert json.loads(captured["credentials"]["usgs_m2m"]) == {
        "username": "usgs-user", "token": "usgs-user-token",
    }
    assert "usgs-user-token" not in json.dumps(context)


def test_pipeline_submission_replaces_client_gateway_context(monkeypatch):
    captured = {}

    class FakeExecutionStore:
        def enqueue_pipeline(self, nodes, edges, context):
            captured.update(context)
            return "run-safe-context"

    fake_store = FakeExecutionStore()
    node = {"id": "data-1", "type": "data_source", "data": {"config": {
        "source": "openaq", "OPENAQ_API_KEY": "workflow-specific-provider-key",
    }}}
    request = Request({
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "https", "path": "/api/jobs/run-pipeline", "raw_path": b"/api/jobs/run-pipeline",
        "query_string": b"", "headers": [], "client": ("127.0.0.1", 4321), "server": ("testserver", 443),
    })
    suffix = hashlib.sha256(b"owner@example.com").hexdigest()[:24].upper()
    with patch.dict(os.environ, {"AUTH_MODE": "supabase"}), \
         patch.object(server, "_require_control_role"), \
         patch.object(server, "_preflight_external_credentials"), \
         patch.object(server, "_desktop_cookie_user", return_value={"email": "owner@example.com"}), \
         patch.object(server, "execution_store", fake_store), \
         patch("core.secrets_vault.get_secret", side_effect=lambda name: {
             f"CALDREXA_SB_ACCESS_{suffix}": "stored-user-access",
             f"CALDREXA_SB_REFRESH_{suffix}": "stored-user-refresh",
             "OPENAQ_API_KEY": "stored-provider-key",
         }.get(name, "")), \
         patch("core.provider_gateway.seal_session", return_value="v1.sealed-user-context") as seal, \
         patch("core.ai_workflow_planner.build_execution_plan", return_value={"status": "ready"}):
        req = server.PipelineExecutionRequest(
            nodes=[node], edges=[], context={
                "gateway_owner": "attacker@example.com",
                "gateway_session": "plaintext-attacker-token",
                "gateway_required": False,
            },
        )
        result = server.enqueue_pipeline_run(req, request)

    assert result["run_id"] == "run-safe-context"
    assert captured["gateway_owner"] == "owner@example.com"
    assert captured["gateway_session"] == "v1.sealed-user-context"
    assert captured["gateway_required"] is True
    seal.assert_called_once_with("owner@example.com", "stored-user-access", "stored-user-refresh", {"openaq": "workflow-specific-provider-key"})
    assert "attacker@example.com" not in json.dumps(captured)
    assert "plaintext-attacker-token" not in json.dumps(captured)
    assert "workflow-specific-provider-key" not in json.dumps(captured)


def test_chat_gateway_context_is_bound_to_signed_user(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "supabase")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "test-worker-shared-root-secret")
    suffix = hashlib.sha256(b"owner@example.com").hexdigest()[:24].upper()
    request = Request({
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "https", "path": "/api/openrouter/chat", "raw_path": b"/api/openrouter/chat",
        "query_string": b"", "headers": [], "client": ("127.0.0.1", 4321), "server": ("testserver", 443),
    })
    with patch.object(server, "_desktop_cookie_user", return_value={"email": "owner@example.com"}), \
         patch("core.secrets_vault.get_secret", side_effect=lambda name: {
             f"CALDREXA_SB_ACCESS_{suffix}": "stored-user-access",
             f"CALDREXA_SB_REFRESH_{suffix}": "stored-user-refresh",
         }.get(name, "")), \
         patch("core.provider_gateway.seal_session", return_value="v1.sealed-user-context") as seal:
        context = server._bind_workflow_gateway_context(
            [], {"gateway_owner": "attacker@example.com"}, request, required_providers={"openrouter"},
        )

    assert context == {
        "gateway_required": True,
        "gateway_owner": "owner@example.com",
        "gateway_session": "v1.sealed-user-context",
        "run_owner": "owner@example.com",
    }
    seal.assert_called_once_with("owner@example.com", "stored-user-access", "stored-user-refresh", {})


def test_supabase_chat_without_signed_session_fails_closed(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "supabase")
    request = Request({
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "https", "path": "/api/openrouter/chat", "raw_path": b"/api/openrouter/chat",
        "query_string": b"", "headers": [], "client": ("127.0.0.1", 4321), "server": ("testserver", 443),
    })
    with patch.object(server, "_desktop_cookie_user", return_value=None):
        with pytest.raises(server.HTTPException) as exc:
            server._bind_workflow_gateway_context([], {}, request, required_providers={"openrouter"})
    assert exc.value.status_code == 401


def test_supabase_chat_uses_free_openrouter_gateway_and_never_direct_client(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "supabase")
    request = Request({
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "https", "path": "/api/openrouter/chat", "raw_path": b"/api/openrouter/chat",
        "query_string": b"", "headers": [], "client": ("127.0.0.1", 4321), "server": ("testserver", 443),
    })
    captured = {}
    monkeypatch.setattr(server, "_bind_workflow_gateway_context", lambda *args, **kwargs: {
        "gateway_owner": "owner@example.com", "gateway_session": "v1.ciphertext", "gateway_required": True,
    })
    monkeypatch.setattr("core.provider_gateway.request_provider", lambda context, provider, path, **kwargs: (
        captured.update({"context": context, "provider": provider, "path": path, **kwargs}) or
        {"choices": [{"message": {"content": "gateway reply"}}]}
    ))
    monkeypatch.setattr(server.openrouter, "chat_completion", lambda *args, **kwargs: pytest.fail("direct OpenRouter call bypassed gateway"))

    reply = server._openrouter_chat_completion(
        [{"role": "user", "content": "hello"}], model="qwen2.5-coder:3b", max_tokens=900, request=request,
    )

    assert reply == "gateway reply"
    assert captured["provider"] == "openrouter"
    assert captured["path"] == "/api/v1/chat/completions"
    assert captured["method"] == "POST"
    assert captured["payload"]["model"] == "openrouter/free"
    assert captured["payload"]["max_tokens"] == 900
    assert captured["payload"]["reasoning"] == {"effort": "none"}


def test_local_chat_keeps_existing_provider_path(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "local")
    monkeypatch.setattr(server.openrouter, "chat_completion", lambda messages, **kwargs: "local reply")
    assert server._openrouter_chat_completion([{"role": "user", "content": "hello"}]) == "local reply"


def test_openrouter_http_route_uses_chat_gateway_in_supabase_mode(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "supabase")
    captured = {}
    monkeypatch.setattr(server, "_openrouter_chat_completion", lambda messages, **kwargs: (
        captured.update({"messages": messages, **kwargs}) or "gateway reply"
    ))
    from fastapi.testclient import TestClient
    response = TestClient(server.app).post("/api/openrouter/chat", json={
        "messages": [{"role": "user", "content": "hello"}], "model": "openrouter/free", "max_tokens": 50,
    })

    assert response.status_code == 200
    assert response.json()["reply"] == "gateway reply"
    assert captured["model"] == "openrouter/free"
    assert captured["max_tokens"] == 50
    assert captured["request"].url.path == "/api/openrouter/chat"


def test_provider_gateway_quota_status_is_preserved_on_chat_routes(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "supabase")
    from fastapi.testclient import TestClient
    client = TestClient(server.app)

    def rate_limited(*args, **kwargs):
        raise provider_gateway.ProviderGatewayError("free-tier quota or rate limit exceeded", 429)

    monkeypatch.setattr(server, "_openrouter_chat_completion", rate_limited)
    direct = client.post("/api/openrouter/chat", json={
        "messages": [{"role": "user", "content": "hello"}], "model": "openrouter/free",
    })
    assert direct.status_code == 429

    monkeypatch.setattr(server, "_process_chat_message", rate_limited)
    normal = client.post("/api/chat/message", json={"message": "hello", "mode": "auto"})
    assert normal.status_code == 429
    streamed = client.post("/api/chat/message/stream", json={"message": "hello", "mode": "auto"})
    assert streamed.status_code == 200
    error_frame = next(frame for frame in streamed.text.split("\n\n") if "event: error" in frame)
    error_payload = json.loads(next(line[5:].strip() for line in error_frame.splitlines() if line.startswith("data:")))
    assert error_payload["status_code"] == 429


def test_openrouter_and_freellmapi_config_routes_report_gateway_mode(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "supabase")
    monkeypatch.setattr(server, "_openrouter_chat_available", lambda request: True)
    from fastapi.testclient import TestClient
    client = TestClient(server.app)

    openrouter_response = client.get("/api/openrouter/config")
    freellmapi_response = client.get("/api/freellmapi/config")

    assert openrouter_response.status_code == 200
    assert freellmapi_response.status_code == 200
    assert openrouter_response.json()["mode"] == "supabase_gateway"
    assert openrouter_response.json()["model"] == "openrouter/free"
    assert freellmapi_response.json()["provider"] == "freellmapi"


def test_local_job_store_persists_refreshed_gateway_ciphertext(tmp_path):
    store = JobStore(str(tmp_path / "gateway-context.sqlite3"))
    run_id = store.enqueue_pipeline([{"id": "trigger", "type": "trigger", "data": {"config": {"mode": "manual"}}}], [], {
        "gateway_owner": "user@example.com", "gateway_session": "v1.old-ciphertext",
    })
    assert store.update_run_context(run_id, {
        "gateway_owner": "user@example.com", "gateway_session": "v1.refreshed-ciphertext",
    })
    assert store.get_run_context(run_id)["gateway_session"] == "v1.refreshed-ciphertext"


def test_worker_persists_gateway_context_refreshed_by_node(tmp_path, monkeypatch):
    class RefreshProbeNode(BaseNode):
        node_type = "gateway_context_refresh_probe"
        title = "Gateway context refresh probe"

        def run(self, inputs, config, ctx):
            ctx.metadata["gateway_session"] = "v1.refreshed-worker-ciphertext"
            return NodeResult(outputs={"output": {"ok": True}}, summary="probe complete")

    NodeRegistry.register(RefreshProbeNode, override=True)
    node_type = RefreshProbeNode.node_type
    store = JobStore(str(tmp_path / "worker-refresh.sqlite3"))
    run_id = store.enqueue_pipeline(
        [{"id": "probe", "type": node_type, "data": {"config": {}}}], [],
        {"gateway_owner": "user@example.com", "gateway_session": "v1.initial-ciphertext"},
    )
    worker = CaldrexaWorker(store=store, work_dir=str(tmp_path / "work"))

    # The persistence behavior under test is independent of scientific payload checks.
    from core.verigeo.runtime import VeriGeoRuntimeMiddleware
    monkeypatch.setattr(
        VeriGeoRuntimeMiddleware, "verify_and_repair_node_output",
        lambda self, node_id, outputs, context_meta=None: (outputs, type("Report", (), {
            "ok": True, "profile": {"scientifically_verified": False}, "errors": [], "warnings": [], "repairs": [],
        })()),
    )

    assert worker.run_once()
    assert store.get_run_context(run_id)["gateway_session"] == "v1.refreshed-worker-ciphertext"
    assert "v1.refreshed-worker-ciphertext" not in json.dumps(store.get_run_status(run_id))
    worker.stop()
