# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import json
import base64
import hashlib
import hmac
import os
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import server
from core import secrets_vault


class TestDesktopSession(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.client = TestClient(server.app)

    def tearDown(self):
        self.temp_dir.cleanup()

    def _patch_vault_paths(self):
        return patch.multiple(
            secrets_vault,
            DATA_DIR=self.temp_dir.name,
            VAULT_FILE=os.path.join(self.temp_dir.name, "secrets.vault.json"),
            KEY_FILE=os.path.join(self.temp_dir.name, ".vault.key"),
        )

    def test_frozen_app_uses_stable_user_data_directory(self):
        with patch.dict(os.environ, {"LOCALAPPDATA": self.temp_dir.name}), patch.object(
            secrets_vault.sys, "frozen", True, create=True
        ):
            self.assertEqual(
                secrets_vault._resolve_data_dir(),
                os.path.join(self.temp_dir.name, "Caldrexa", "data"),
            )

    def test_saved_session_restores_account_without_browser_cookie(self):
        user = {
            "email": "user@example.com",
            "name": "Caldrexa User",
            "exp": int(time.time()) + 3600,
        }
        with self._patch_vault_paths(), patch.object(
            server, "_desktop_sb_req", return_value=None
        ):
            secrets_vault.set_secret("CALDREXA_DESKTOP_SESSION", json.dumps(user))

            response = self.client.get("/api/account")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["signed_in"])
        self.assertEqual(response.json()["user"]["email"], user["email"])

    def test_logout_clears_the_saved_session(self):
        user = {
            "email": "user@example.com",
            "name": "Caldrexa User",
            "exp": int(time.time()) + 3600,
        }
        with self._patch_vault_paths(), patch.object(
            server, "_desktop_sb_req", return_value=None
        ):
            secrets_vault.set_secret("CALDREXA_DESKTOP_SESSION", json.dumps(user))
            logout_response = self.client.post("/api/auth/logout")
            account_response = self.client.get("/api/account")

        self.assertEqual(logout_response.status_code, 200)
        self.assertFalse(account_response.json()["signed_in"])

    def test_hosted_account_never_uses_or_clears_shared_legacy_session(self):
        user = {
            "email": "other-user@example.com",
            "name": "Other User",
            "exp": int(time.time()) + 3600,
        }
        with self._patch_vault_paths(), patch.dict(os.environ, {"RENDER": "true"}), patch.object(
            server, "_desktop_sb_req", return_value=None
        ):
            secrets_vault.set_secret("CALDREXA_DESKTOP_SESSION", json.dumps(user))
            account_response = self.client.get("/api/account")
            logout_response = self.client.post("/api/auth/logout")
            stored_session = secrets_vault.get_secret("CALDREXA_DESKTOP_SESSION")

        self.assertEqual(account_response.status_code, 200)
        self.assertFalse(account_response.json()["signed_in"])
        self.assertEqual(logout_response.status_code, 200)
        self.assertEqual(stored_session, json.dumps(user))

    def test_forged_unsigned_desktop_cookie_is_rejected(self):
        user = {"email": "attacker@example.com", "exp": int(time.time()) + 3600}
        forged = base64.urlsafe_b64encode(json.dumps(user).encode()).decode()
        with self._patch_vault_paths(), patch.object(server, "_desktop_sb_req", return_value=None):
            self.client.cookies.set("caldrexa_user", forged)
            response = self.client.get("/api/account")
        self.assertFalse(response.json()["signed_in"])

    def test_broker_rejects_unsigned_token(self):
        user = {"email": "attacker@example.com", "exp": int(time.time()) + 3600}
        unsigned = base64.urlsafe_b64encode(json.dumps(user).encode()).decode()
        with patch.dict(os.environ, {"CALDREXA_AUTH_BROKER_SESSION_SECRET": "shared-test-secret"}):
            response = self.client.get("/api/auth/broker-callback", params={"token": unsigned}, follow_redirects=False)
        self.assertIn("oauth=invalid_token", response.headers["location"])

    def test_signed_broker_token_becomes_verified_desktop_session(self):
        user = {"email": "broker-user@example.com", "name": "Broker User", "exp": int(time.time()) + 3600}
        secret = "shared-test-secret"
        with self._patch_vault_paths(), patch.dict(os.environ, {"CALDREXA_AUTH_BROKER_SESSION_SECRET": secret}), \
             patch.object(server, "_desktop_sb_req", return_value=None):
            from web_portal.app import _encode_session_cookie
            token = _encode_session_cookie(user)
            callback = self.client.get("/api/auth/broker-callback", follow_redirects=False)
            self.assertEqual(callback.status_code, 200)
            self.assertIn("access_token", callback.text)
            handoff = self.client.post("/api/auth/broker-session", json={"broker_token": token})
            self.assertEqual(handoff.status_code, 200)
            account = self.client.get("/api/account")
        self.assertTrue(account.json()["signed_in"])
        self.assertEqual(account.json()["user"]["email"], user["email"])

    def test_supabase_tokens_are_bound_to_matching_signed_user(self):
        import urllib.request

        user = {"email": "broker-user@example.com", "name": "Broker User", "exp": int(time.time()) + 3600}
        with self._patch_vault_paths(), patch.dict(os.environ, {"CALDREXA_AUTH_BROKER_SESSION_SECRET": "shared-test-secret"}), \
             patch.object(server, "_desktop_sb_req", return_value=None), patch.object(server, "_desktop_sb_cfg", return_value=("https://demo.supabase.co", "anon")):
            from web_portal.app import _encode_session_cookie
            token = _encode_session_cookie(user)
            callback = self.client.get("/api/auth/broker-callback", params={"token": token}, follow_redirects=False)

            class FakeResponse:
                def __enter__(self): return self
                def __exit__(self, *args): return False
                def read(self): return json.dumps({"email": user["email"]}).encode()

            with patch.object(urllib.request, "urlopen", return_value=FakeResponse()):
                linked = self.client.post("/api/auth/supabase/session", json={"broker_token": token, "access_token": "user-access", "refresh_token": "user-refresh"})
            self.assertEqual(linked.status_code, 200, linked.text)
            self.assertEqual(linked.json()["status"], "linked")
            from core.secrets_vault import get_secret
            import hashlib
            suffix = hashlib.sha256(user["email"].encode()).hexdigest()[:24].upper()
            self.assertEqual(get_secret(f"CALDREXA_SB_ACCESS_{suffix}"), "user-access")
            self.assertEqual(get_secret(f"CALDREXA_SB_REFRESH_{suffix}"), "user-refresh")

            with patch.object(urllib.request, "urlopen", return_value=type("FakeResponse", (), {
                "__enter__": lambda self: self,
                "__exit__": lambda self, *args: False,
                "read": lambda self: json.dumps({"email": "attacker@example.com"}).encode(),
            })()):
                other = self.client.post("/api/auth/supabase/session", json={"broker_token": token, "access_token": "other-user"})
            self.assertEqual(other.status_code, 403)

    def test_provider_gateway_requires_signed_login_and_fixed_provider(self):
        guest = self.client.post("/api/provider-gateway", json={"provider": "earthdata", "path": "/search/collections"})
        self.assertEqual(guest.status_code, 401)
        user = {"email": "broker-user@example.com", "name": "Broker User", "exp": int(time.time()) + 3600}
        with self._patch_vault_paths(), patch.dict(os.environ, {"CALDREXA_AUTH_BROKER_SESSION_SECRET": "shared-test-secret"}), \
             patch.object(server, "_desktop_sb_req", return_value=None):
            from web_portal.app import _encode_session_cookie
            token = _encode_session_cookie(user)
            self.client.get("/api/auth/broker-callback", params={"token": token}, follow_redirects=False)
            denied = self.client.post("/api/provider-gateway", json={"provider": "arbitrary-host", "path": "/"})
        self.assertEqual(denied.status_code, 400)

    def test_studio_google_login_uses_supabase_portal_broker_when_configured(self):
        import urllib.parse

        with patch.dict(os.environ, {
            "AUTH_MODE": "supabase",
            "CALDREXA_WEB_PORTAL_URL": "https://caldrexa.vercel.app",
        }), patch.object(server, "_google_oauth_cfg", return_value=("google-client", "google-secret")):
            client = TestClient(server.app, base_url="https://caldrexa.onrender.com")
            response = client.get("/api/auth/google/login", follow_redirects=False)
            status = client.get("/api/auth/google/status")
        self.assertEqual(response.status_code, 307)
        target = urllib.parse.urlparse(response.headers["location"])
        self.assertEqual(target.netloc, "caldrexa.vercel.app")
        self.assertEqual(target.path, "/api/auth/google/login")
        self.assertEqual(
            urllib.parse.parse_qs(target.query)["desktop_redirect"][0],
            "https://caldrexa.onrender.com/api/auth/broker-callback",
        )
        self.assertEqual(status.json()["mode"], "supabase_broker")

    def test_auth_status_does_not_report_forged_cookie_user(self):
        user = {"email": "attacker@example.com", "exp": int(time.time()) + 3600}
        forged = base64.urlsafe_b64encode(json.dumps(user).encode()).decode()
        with self._patch_vault_paths():
            self.client.cookies.set("caldrexa_user", forged)
            response = self.client.get("/api/auth/google/status")
        self.assertIsNone(response.json()["user"])


if __name__ == "__main__":
    unittest.main()


