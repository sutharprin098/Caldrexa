# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from backend.server import app
from core import gee_auth


class TestGeeAuth(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = self.temp_dir.name
        self.connections_file = os.path.join(self.root, "user_connections.json")
        self.key_path = os.path.join(self.root, "gee-key.json")
        with open(self.key_path, "w", encoding="utf-8") as f:
            json.dump(
                {"client_email": "service@example.iam.gserviceaccount.com", "project_id": "gee-project"},
                f,
            )
        with open(self.connections_file, "w", encoding="utf-8") as f:
            json.dump({"gee_key_path": self.key_path}, f)
        self.patches = [
            patch.object(gee_auth, "PROJECT_ROOT", self.root),
            patch.object(gee_auth, "DATA_DIR", self.root),
            patch.object(gee_auth, "CONNECTIONS_FILE", self.connections_file),
            patch.object(gee_auth, "DEFAULT_KEY_PATH", os.path.join(self.root, "missing-key.json")),
            patch.object(gee_auth, "load_dotenv"),
            patch.dict(os.environ, {}, clear=False),
        ]
        for item in self.patches:
            item.start()
        for name in ("EE_SERVICE_ACCOUNT", "EE_PROJECT_ID", "EE_SERVICE_ACCOUNT_KEY_PATH"):
            os.environ.pop(name, None)

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp_dir.cleanup()

    def test_reads_saved_key_and_derives_service_account_and_project(self):
        self.assertEqual(
            gee_auth.get_gee_credentials(),
            ("service@example.iam.gserviceaccount.com", self.key_path, "gee-project"),
        )

    def test_initializes_earth_engine_from_saved_connection(self):
        ee_mock = MagicMock()
        with patch.dict("sys.modules", {"ee": ee_mock}):
            self.assertTrue(gee_auth.initialize_gee(raise_errors=True))
        ee_mock.ServiceAccountCredentials.assert_called_once_with(
            "service@example.iam.gserviceaccount.com", self.key_path
        )
        ee_mock.Initialize.assert_called_once_with(
            ee_mock.ServiceAccountCredentials.return_value, project="gee-project"
        )

    def test_missing_key_fails_with_actionable_error(self):
        with open(self.connections_file, "w", encoding="utf-8") as f:
            json.dump({"gee_key_path": os.path.join(self.root, "missing-key.json")}, f)
        with patch.dict("sys.modules", {"ee": MagicMock()}):
            with self.assertRaisesRegex(RuntimeError, "key file not found"):
                gee_auth.initialize_gee(raise_errors=True)

    def test_saved_key_path_cannot_escape_app_data_directory(self):
        outside_path = os.path.join(os.path.dirname(self.root), "outside-key.json")
        with open(self.connections_file, "w", encoding="utf-8") as f:
            json.dump({"gee_key_path": outside_path}, f)
        with self.assertRaisesRegex(RuntimeError, "inside Caldrexa's data directory"):
            gee_auth.get_gee_credentials()

    def test_connection_test_endpoint_returns_connected_status(self):
        client = TestClient(app)
        with patch.object(gee_auth, "initialize_gee", return_value=True), patch.object(
            gee_auth,
            "get_gee_credentials",
            return_value=("service@example.iam.gserviceaccount.com", self.key_path, "gee-project"),
        ), patch("backend.server._require_local_project_workspace"):
            response = client.post("/api/connections/test-gee")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "connected")
        self.assertEqual(response.json()["project_id"], "gee-project")

    def test_connection_test_endpoint_exposes_configuration_error(self):
        client = TestClient(app)
        with patch.object(gee_auth, "initialize_gee", side_effect=RuntimeError("invalid service account")), patch(
            "backend.server._require_local_project_workspace"
        ):
            response = client.post("/api/connections/test-gee")
        self.assertEqual(response.status_code, 400)
        self.assertIn("invalid service account", response.json()["detail"])


if __name__ == "__main__":
    unittest.main()
