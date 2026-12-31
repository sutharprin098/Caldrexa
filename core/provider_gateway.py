# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Authenticated Supabase provider gateway client for queued workflows."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class ProviderGatewayError(RuntimeError):
    """Provider gateway failure retaining its HTTP status for API callers."""

    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = int(status_code)


def _secret(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if value:
        return value
    try:
        from core.secrets_vault import get_secret
        return (get_secret(name) or "").strip()
    except Exception:
        return ""


def _context_key() -> bytes:
    root = _secret("SUPABASE_SERVICE_ROLE_KEY") or _secret("SUPABASE_SECRET_KEY")
    if not root:
        raise RuntimeError("Provider gateway session encryption is not configured")
    return hashlib.sha256(b"caldrexa-provider-run-context-v1\0" + root.encode("utf-8")).digest()


def seal_session(
    email: str, access_token: str, refresh_token: str = "",
    provider_credentials: Optional[Dict[str, str]] = None,
) -> str:
    owner = str(email or "").strip().lower()
    if not owner or not access_token:
        raise ValueError("A signed-in user and Supabase access token are required")
    clear = json.dumps({
        "access_token": access_token,
        "refresh_token": refresh_token,
        "provider_credentials": provider_credentials or {},
    }, separators=(",", ":")).encode()
    nonce = os.urandom(12)
    cipher = AESGCM(_context_key()).encrypt(nonce, clear, owner.encode("utf-8"))
    return "v1." + base64.urlsafe_b64encode(nonce + cipher).decode("ascii")


def _open_session(email: str, envelope: str) -> Dict[str, str]:
    owner = str(email or "").strip().lower()
    if not owner or not str(envelope or "").startswith("v1."):
        raise RuntimeError("Authenticated provider gateway context is unavailable")
    try:
        raw = base64.urlsafe_b64decode(envelope[3:].encode("ascii"))
        clear = AESGCM(_context_key()).decrypt(raw[:12], raw[12:], owner.encode("utf-8"))
        data = json.loads(clear.decode("utf-8"))
        access = str(data.get("access_token") or "")
        if not access:
            raise ValueError("access token missing")
        credentials = data.get("provider_credentials") if isinstance(data.get("provider_credentials"), dict) else {}
        return {
            "access_token": access,
            "refresh_token": str(data.get("refresh_token") or ""),
            "provider_credentials": {str(k): str(v) for k, v in credentials.items() if isinstance(v, str)},
        }
    except Exception as exc:
        raise RuntimeError("Authenticated provider gateway context could not be opened") from exc


def _refresh_if_needed(email: str, session: Dict[str, str], metadata: Dict[str, Any]) -> str:
    access = session["access_token"]
    try:
        parts = access.split(".")
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        expiry = int(json.loads(base64.urlsafe_b64decode(payload).decode("utf-8")).get("exp", 0))
    except Exception as exc:
        raise RuntimeError("Supabase gateway session has an invalid token") from exc
    if expiry > int(time.time()) + 45:
        return access
    refresh = session.get("refresh_token") or ""
    base = _secret("SUPABASE_URL").rstrip("/")
    public_key = _secret("SUPABASE_ANON_KEY") or _secret("SUPABASE_PUBLISHABLE_KEY")
    if not refresh or not base or not public_key:
        raise RuntimeError("Supabase gateway session expired; sign in again")
    req = urllib.request.Request(
        f"{base}/auth/v1/token?grant_type=refresh_token",
        data=json.dumps({"refresh_token": refresh}).encode(),
        headers={"apikey": public_key, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as response:
            tokens = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise RuntimeError("Supabase gateway session expired; sign in again") from exc
    new_access = str(tokens.get("access_token") or "")
    if not new_access:
        raise RuntimeError("Supabase gateway session refresh returned no access token")
    session["access_token"] = new_access
    session["refresh_token"] = str(tokens.get("refresh_token") or refresh)
    metadata["gateway_session"] = seal_session(
        email, session["access_token"], session["refresh_token"], session.get("provider_credentials"),
    )
    return new_access


def _request(url: str, method: str, token: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    base = _secret("SUPABASE_URL").rstrip("/")
    public_key = _secret("SUPABASE_ANON_KEY") or _secret("SUPABASE_PUBLISHABLE_KEY")
    if not base or not public_key:
        raise RuntimeError("Supabase provider gateway is not configured")
    raw = json.dumps(payload, separators=(",", ":")).encode() if payload is not None else None
    req = urllib.request.Request(
        base + url,
        data=raw,
        headers={"apikey": public_key, "Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            status, body = response.status, response.read(5_242_881)
    except urllib.error.HTTPError as exc:
        status, body = exc.code, exc.read(5_242_881)
    except Exception as exc:
        raise ProviderGatewayError("Provider gateway request failed", 502) from exc
    if len(body) > 5_242_880:
        raise RuntimeError("Provider gateway response exceeded the configured limit")
    try:
        result = json.loads(body.decode("utf-8"))
    except Exception as exc:
        raise RuntimeError("Provider gateway returned invalid JSON") from exc
    if not 200 <= status < 300:
        detail = str(result.get("error") or result.get("detail") or "provider request rejected")[:240]
        raise ProviderGatewayError(f"Provider gateway returned HTTP {status}: {detail}", status)
    return result


def _request_raw(url: str, method: str, token: str, payload: Optional[Dict[str, Any]] = None) -> tuple[int, str, bytes]:
    """Call the gateway when the upstream result is binary or otherwise non-JSON."""
    base = _secret("SUPABASE_URL").rstrip("/")
    public_key = _secret("SUPABASE_ANON_KEY") or _secret("SUPABASE_PUBLISHABLE_KEY")
    if not base or not public_key:
        raise RuntimeError("Supabase provider gateway is not configured")
    raw = json.dumps(payload, separators=(",", ":")).encode() if payload is not None else None
    req = urllib.request.Request(
        base + url,
        data=raw,
        headers={"apikey": public_key, "Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as response:
            status = response.status
            content_type = str(response.headers.get("Content-Type") or "")
            body = response.read(5_242_881)
    except urllib.error.HTTPError as exc:
        status = exc.code
        content_type = str(exc.headers.get("Content-Type") or "")
        body = exc.read(5_242_881)
    except Exception as exc:
        raise ProviderGatewayError("Provider gateway request failed", 502) from exc
    if len(body) > 5_242_880:
        raise RuntimeError("Provider gateway response exceeded the configured limit")
    if not 200 <= status < 300:
        try:
            result = json.loads(body.decode("utf-8"))
            detail = str(result.get("error") or result.get("detail") or "provider request rejected")[:240]
        except Exception:
            detail = body.decode("utf-8", errors="replace")[:240] or "provider request rejected"
        raise ProviderGatewayError(f"Provider gateway returned HTTP {status}: {detail}", status)
    return status, content_type, body


def request_provider(
    metadata: Dict[str, Any], provider: str, path: str, *, method: str = "GET",
    query: Optional[Dict[str, str]] = None, payload: Optional[Dict[str, Any]] = None,
    credential: Optional[str] = None,
) -> Dict[str, Any]:
    owner = str(metadata.get("gateway_owner") or "").strip().lower()
    session = _open_session(owner, str(metadata.get("gateway_session") or ""))
    token = _refresh_if_needed(owner, session, metadata)
    credential = credential or session.get("provider_credentials", {}).get(provider)
    if credential:
        _request(
            f"/functions/v1/caldrexa-gateway/credentials/{urllib.parse.quote(provider, safe='')}",
            "POST", token, {"provider": provider, "credential": credential},
        )
    return _request(
        "/functions/v1/caldrexa-gateway/proxy",
        "POST", token,
        {"provider": provider, "path": path, "method": method, "query": query or {}, "payload": payload},
    )


def request_provider_bytes(
    metadata: Dict[str, Any], provider: str, path: str, *, method: str = "GET",
    query: Optional[Dict[str, str]] = None, payload: Optional[Dict[str, Any]] = None,
    credential: Optional[str] = None,
) -> tuple[int, str, bytes]:
    """Proxy bounded binary data while keeping provider credentials in the gateway."""
    owner = str(metadata.get("gateway_owner") or "").strip().lower()
    session = _open_session(owner, str(metadata.get("gateway_session") or ""))
    token = _refresh_if_needed(owner, session, metadata)
    credential = credential or session.get("provider_credentials", {}).get(provider)
    if credential:
        _request(
            f"/functions/v1/caldrexa-gateway/credentials/{urllib.parse.quote(provider, safe='')}",
            "POST", token, {"provider": provider, "credential": credential},
        )
    return _request_raw(
        "/functions/v1/caldrexa-gateway/proxy",
        "POST", token,
        {"provider": provider, "path": path, "method": method, "query": query or {}, "payload": payload},
    )
