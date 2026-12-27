# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import json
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


if __name__ == "__main__":
    unittest.main()
