# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Exercise the signed desktop Supabase-token handoff and live gateway proxy.

All Supabase values are read from the encrypted local vault. The script creates
one temporary confirmed Auth user, uses an isolated temporary desktop vault,
and deletes the Auth user even when a check fails.
"""
from __future__ import annotations

import json
import os
import secrets
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from core import secrets_vault
from core.secrets_vault import get_secret
from core.provider_gateway import request_provider, request_provider_bytes, seal_session
from backend import server
from web_portal.app import _encode_session_cookie


def request(url: str, method: str = "GET", payload=None, key: str = "", bearer: str = ""):
    headers = {"Accept": "application/json"}
    if key:
        headers["apikey"] = key
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=25) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def check(ok: bool, label: str, detail: str = "") -> None:
    if not ok:
        raise RuntimeError(f"Desktop gateway validation failed: {label}" + (f" ({detail})" if detail else ""))


def main() -> int:
    base = (get_secret("SUPABASE_URL") or "").rstrip("/")
    public_key = get_secret("SUPABASE_PUBLISHABLE_KEY") or get_secret("SUPABASE_ANON_KEY") or ""
    service_key = get_secret("SUPABASE_SERVICE_ROLE_KEY") or get_secret("SUPABASE_SECRET_KEY") or ""
    check(bool(base and public_key and service_key), "Supabase credentials are configured")
    email = f"caldrexa-desktop-gateway-{uuid.uuid4().hex}@example.invalid"
    password = secrets.token_urlsafe(24)
    user_id = ""
    temp = tempfile.TemporaryDirectory(prefix="caldrexa-desktop-gateway-")
    env_names = (
        "SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_SERVICE_ROLE_KEY",
        "CALDREXA_AUTH_BROKER_SESSION_SECRET", "CALDREXA_PROJECTS_DIR",
    )
    old_env = {name: os.environ.get(name) for name in env_names}
    os.environ.update({
        "SUPABASE_URL": base,
        "SUPABASE_ANON_KEY": public_key,
        "SUPABASE_SERVICE_ROLE_KEY": service_key,
        "CALDREXA_AUTH_BROKER_SESSION_SECRET": secrets.token_urlsafe(32),
        "CALDREXA_PROJECTS_DIR": os.path.join(temp.name, "projects"),
    })
    try:
        status, raw = request(
            f"{base}/auth/v1/admin/users", "POST",
            {"email": email, "password": password, "email_confirm": True}, service_key, service_key,
        )
        check(status in (200, 201), "temporary Supabase user created")
        user_id = str(json.loads(raw).get("id") or "")
        check(bool(user_id), "temporary user id returned")
        status, raw = request(
            f"{base}/auth/v1/token?grant_type=password", "POST",
            {"email": email, "password": password}, public_key,
        )
        check(status == 200, "Supabase Auth issued a user session")
        tokens = json.loads(raw)
        access, refresh = str(tokens.get("access_token") or ""), str(tokens.get("refresh_token") or "")
        check(bool(access and refresh), "access and refresh tokens returned")

        with patch.multiple(
            secrets_vault,
            DATA_DIR=temp.name,
            VAULT_FILE=os.path.join(temp.name, "secrets.vault.json"),
            KEY_FILE=os.path.join(temp.name, ".vault.key"),
        ):
            client = TestClient(server.app)
            user = {"email": email, "name": "Gateway Validation", "exp": 2_000_000_000}
            broker = _encode_session_cookie(user)
            callback = client.get("/api/auth/broker-callback", follow_redirects=False)
            check(callback.status_code == 200 and "access_token" in callback.text, "signed broker callback served token-handoff page")
            linked = client.post("/api/auth/supabase/session", json={"broker_token": broker, "access_token": access, "refresh_token": refresh})
            check(linked.status_code == 200, "Supabase token bound to signed Caldrexa user", str(linked.status_code))
            worker_context = {
                "gateway_owner": email,
                "gateway_session": seal_session(email, access, refresh, {"openaq": "temporary-invalid-validation-key"}),
            }
            try:
                request_provider(worker_context, "openaq", "/v3/../auth/v1/user")
            except RuntimeError as exc:
                check("HTTP 400" in str(exc), "worker gateway helper upserts the user's encrypted provider credential then enforces path policy")
            else:
                raise RuntimeError("Desktop gateway validation failed: provider path traversal was not rejected")
            earthdata = request_provider(
                worker_context, "earthdata", "/search/granules.json",
                query={"page_size": "1", "short_name": "HLSL30"},
            )
            check(isinstance(earthdata.get("feed"), dict), "authenticated gateway proxies public NASA Earthdata CMR metadata")
            copernicus = request_provider(
                worker_context, "copernicus_dataspace", "/stac/search", method="POST",
                payload={"bbox": [77.0, 28.0, 78.0, 29.0], "limit": 1, "collections": ["sentinel-2-l2a"]},
            )
            check(
                isinstance(copernicus.get("features"), list),
                "authenticated gateway proxies Copernicus Data Space STAC search",
            )
            try:
                request_provider_bytes(
                    worker_context, "opentopography", "/API/globaldem",
                    query={"demtype": "COP30", "west": "77", "south": "28", "east": "78", "north": "29", "outputFormat": "GTiff"},
                )
            except RuntimeError as exc:
                check("HTTP 401" in str(exc) and "user credential is required" in str(exc), "OpenTopography binary route rejects missing per-user credentials")
            else:
                raise RuntimeError("Desktop gateway validation failed: OpenTopography accepted a request without a user credential")
            try:
                request_provider_bytes(
                    worker_context, "nasa_firms",
                    "/api/area/csv/__CALDREXA_CREDENTIAL__/VIIRS_SNPP_NRT/world/1",
                )
            except RuntimeError as exc:
                check("HTTP 401" in str(exc) and "user credential is required" in str(exc), "NASA FIRMS path-key route rejects missing per-user credentials")
            else:
                raise RuntimeError("Desktop gateway validation failed: NASA FIRMS accepted a request without a user credential")
            try:
                request_provider(
                    worker_context, "sentinelhub", "/api/v1/catalog/1.0.0/search", method="POST",
                    payload={"collections": ["sentinel-2-l2a"], "bbox": [77.0, 28.0, 78.0, 29.0], "limit": 1},
                )
            except RuntimeError as exc:
                check("HTTP 401" in str(exc) and "user OAuth credentials are required" in str(exc), "Sentinel Hub OAuth route rejects missing per-user credentials")
            else:
                raise RuntimeError("Desktop gateway validation failed: Sentinel Hub accepted a request without user OAuth credentials")
            try:
                request_provider(
                    worker_context, "usgs_m2m", "/api/api/json/stable/scene-search", method="POST",
                    payload={"datasetName": "landsat_ot_c2_l2", "maxResults": 1, "sceneFilter": {}},
                )
            except RuntimeError as exc:
                check("HTTP 401" in str(exc) and "user M2M credentials are required" in str(exc), "USGS M2M route rejects missing per-user credentials")
            else:
                raise RuntimeError("Desktop gateway validation failed: USGS M2M accepted a request without user credentials")
            gateway = client.post("/api/provider-gateway", json={
                "provider": "openrouter",
                "path": "/api/v1/chat/completions",
                "method": "POST",
                "payload": {
                    "model": "openrouter/free",
                    "messages": [{"role": "user", "content": "Reply with the single word OK."}],
                    "max_tokens": 16,
                },
            })
            check(gateway.status_code == 200, "backend forwarded a free-model request through the live gateway", gateway.text[:300])
            payload = gateway.json()
            check(bool(payload.get("choices")), "gateway returned an OpenRouter completion")
            with patch.dict(os.environ, {"AUTH_MODE": "supabase"}):
                studio_chat = client.post("/api/openrouter/chat", json={
                    "messages": [{"role": "user", "content": "Reply with the single word OK."}],
                    "model": "openrouter/free", "max_tokens": 16,
                })
                studio_stream = client.post("/api/chat/message/stream", json={
                    "message": "What is 2 + 2? Reply with only the number.",
                    "project_id": f"gateway_stream_{uuid.uuid4().hex[:12]}",
                    "mode": "auto",
                    "model": "openrouter/free",
                })
            check(studio_chat.status_code == 200, "Studio OpenRouter chat uses authenticated gateway execution", studio_chat.text[:300])
            check(bool(studio_chat.json().get("reply")), "Studio chat returned a live gateway completion")
            stream_result = None
            for frame in studio_stream.text.replace("\r\n", "\n").split("\n\n"):
                if "event: result" not in frame:
                    continue
                for line in frame.splitlines():
                    if line.startswith("data:"):
                        stream_result = json.loads(line[5:].strip())
            check(studio_stream.status_code == 200, "unified Studio stream returned HTTP 200", studio_stream.text[:300])
            check(bool((stream_result or {}).get("reply")), "unified Studio stream returned a live free-gateway completion")
        print("Desktop gateway validation passed: signed callback, matching-user token binding, encrypted worker context, per-user credential upsert, path rejection, authenticated NASA Earthdata and Copernicus catalog proxies, credential-gated provider rejection, and live openrouter/free completions through both the direct and unified Studio chat routes.")
        return 0
    finally:
        temp.cleanup()
        if user_id:
            usage_status, _ = request(
                f"{base}/rest/v1/caldrexa_gateway_usage?scope=eq.user&owner_id=eq.{urllib.parse.quote(user_id)}",
                "DELETE", key=service_key, bearer=service_key,
            )
            user_status, _ = request(
                f"{base}/auth/v1/admin/users/{urllib.parse.quote(user_id)}",
                "DELETE", key=service_key, bearer=service_key,
            )
            check(usage_status in (200, 204), "temporary usage records removed")
            check(user_status in (200, 204), "temporary Supabase user removed")
        for name, value in old_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


if __name__ == "__main__":
    raise SystemExit(main())
