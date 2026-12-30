# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Run live Supabase gateway authentication, isolation, encryption, and quota checks.

The script creates one short-lived confirmed test user and always deletes it.
Credentials are read from Caldrexa's encrypted vault and are never printed.
"""
from __future__ import annotations

import json
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.cloud_deployer import _run_supabase_sql
from core.secrets_vault import get_secret


def _request(url: str, method: str = "GET", payload=None, api_key: str = "", bearer: str = ""):
    headers = {"Accept": "application/json"}
    if api_key:
        headers["apikey"] = api_key
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _check(ok: bool, name: str) -> None:
    if not ok:
        raise RuntimeError(f"Supabase gateway check failed: {name}")


def main() -> int:
    base = (get_secret("SUPABASE_URL") or "").rstrip("/")
    project_ref = get_secret("SUPABASE_PROJECT_REF") or ""
    access_token = get_secret("SUPABASE_ACCESS_TOKEN") or ""
    publishable = get_secret("SUPABASE_PUBLISHABLE_KEY") or get_secret("SUPABASE_ANON_KEY") or ""
    service_key = get_secret("SUPABASE_SERVICE_ROLE_KEY") or get_secret("SUPABASE_SECRET_KEY") or ""
    if not all((base, project_ref, access_token, publishable, service_key)):
        raise RuntimeError("Supabase gateway validation needs configured project credentials in the encrypted vault")

    endpoint = f"{base}/functions/v1/caldrexa-gateway"
    status, _ = _request(endpoint + "/credentials", api_key=publishable)
    _check(status in (401, 403), "anonymous requests are rejected")

    users: list[tuple[str, str, str]] = []
    provider = "openaq"
    credential = f"validation-secret-{secrets.token_urlsafe(18)}"
    quota_subject = "00000000-0000-4000-8000-" + uuid.uuid4().hex[:12]
    try:
        def create_test_user() -> tuple[str, str]:
            email = f"caldrexa-gateway-validation-{uuid.uuid4().hex}@example.invalid"
            password = secrets.token_urlsafe(24)
            status, raw = _request(
                f"{base}/auth/v1/admin/users",
                "POST",
                {"email": email, "password": password, "email_confirm": True},
                service_key,
                service_key,
            )
            _check(status in (200, 201), "temporary authenticated test user creation")
            user_id = str(json.loads(raw).get("id") or "")
            _check(bool(user_id), "temporary test user id returned")
            users.append((user_id, email, password))
            status, raw = _request(
                f"{base}/auth/v1/token?grant_type=password",
                "POST",
                {"email": email, "password": password},
                publishable,
            )
            _check(status == 200, "Supabase Auth session issued")
            user_jwt = str(json.loads(raw).get("access_token") or "")
            _check(bool(user_jwt), "user access token returned")
            return user_id, user_jwt

        user_id, user_jwt = create_test_user()
        other_user_id, other_user_jwt = create_test_user()

        status, _ = _request(endpoint + "/credentials", api_key=publishable, bearer=user_jwt)
        _check(status == 200, "authenticated credential list")
        status, raw = _request(
            endpoint + f"/credentials/{provider}",
            "POST",
            {"provider": provider, "credential": credential},
            publishable,
            user_jwt,
        )
        _check(status == 200 and json.loads(raw).get("status") == "stored", "encrypted credential write")

        query = (
            "select ciphertext, nonce from public.caldrexa_provider_credentials "
            f"where user_id = '{user_id}' and provider = '{provider}'"
        )
        rows = _run_supabase_sql(project_ref, access_token, query)
        _check(
            isinstance(rows, list) and len(rows) == 1
            and rows[0].get("ciphertext") != credential
            and rows[0].get("nonce"),
            "credential ciphertext is stored without plaintext",
        )

        status, raw = _request(endpoint + "/credentials", api_key=publishable, bearer=user_jwt)
        listed = json.loads(raw) if status == 200 else {}
        names = [item.get("provider") for item in listed.get("credentials", [])]
        _check(status == 200 and provider in names and credential not in raw.decode("utf-8", "ignore"), "credential list does not reveal secret")
        status, raw = _request(endpoint + "/credentials", api_key=publishable, bearer=other_user_jwt)
        other_names = [item.get("provider") for item in json.loads(raw).get("credentials", [])] if status == 200 else ["request_failed"]
        _check(status == 200 and provider not in other_names, "credentials are isolated between users")

        status, _ = _request(
            endpoint + "/proxy",
            "POST",
            {"provider": provider, "path": "/v3/../auth/v1/user", "method": "GET"},
            publishable,
            user_jwt,
        )
        _check(status == 400, "provider path traversal rejected")
        status, _ = _request(
            endpoint + "/proxy",
            "POST",
            {
                "provider": "openrouter",
                "path": "/api/v1/chat/completions",
                "method": "POST",
                "payload": {"model": "openai/gpt-4o", "messages": []},
            },
            publishable,
            user_jwt,
        )
        _check(status == 403, "paid OpenRouter model blocked")

        quota_args = {
            "p_user_id": quota_subject,
            "p_provider": "validation",
            "p_monthly_user_limit": 1,
            "p_minute_user_limit": 10,
            "p_monthly_platform_limit": 1000,
            "p_daily_user_limit": 10,
            "p_daily_platform_limit": 1000,
        }
        status, _ = _request(
            f"{base}/rest/v1/rpc/consume_caldrexa_gateway_request",
            "POST", quota_args, service_key, service_key,
        )
        _check(status == 200, "first quota reservation")
        status, raw = _request(
            f"{base}/rest/v1/rpc/consume_caldrexa_gateway_request",
            "POST", quota_args, service_key, service_key,
        )
        _check(status == 400 and b"quota exceeded" in raw, "monthly quota is enforced")

        status, _ = _request(
            endpoint + f"/credentials/{provider}", "DELETE", api_key=publishable, bearer=user_jwt,
        )
        _check(status == 200, "credential deletion")
        print("Supabase gateway validation passed: auth, encrypted credential CRUD, cross-user isolation, traversal rejection, paid-model rejection, and quota enforcement.")
        return 0
    finally:
        _run_supabase_sql(
            project_ref,
            access_token,
            f"delete from public.caldrexa_gateway_usage where owner_id = '{quota_subject}'",
        )
        for user_id, _email, _password in users:
            _request(
                f"{base}/auth/v1/admin/users/{urllib.parse.quote(user_id)}",
                "DELETE",
                api_key=service_key,
                bearer=service_key,
            )


if __name__ == "__main__":
    raise SystemExit(main())
