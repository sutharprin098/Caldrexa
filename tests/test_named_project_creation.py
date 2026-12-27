# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.server import app


class TestNamedProjectCreation(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.temp_dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_create_project_persists_user_supplied_name(self):
        with patch("core.dashboard_synthesizer.next_project_id", return_value="042"), patch(
            "core.project_store.get_projects_root", return_value=self.temp_dir.name
        ):
            response = self.client.post("/api/projects/create", json={"name": "Flood Monitoring"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["flow"]["flow_title"], "Flood Monitoring")
        flow_path = os.path.join(self.temp_dir.name, "042", "flow.json")
        with open(flow_path, "r", encoding="utf-8") as flow_file:
            self.assertEqual(json.load(flow_file)["flow_title"], "Flood Monitoring")

    def test_create_project_rejects_blank_name(self):
        with patch("core.dashboard_synthesizer.next_project_id") as next_id:
            response = self.client.post("/api/projects/create", json={"name": "  "})

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"], "Project name cannot be empty.")
        next_id.assert_not_called()

    def test_create_project_rejects_name_over_80_characters(self):
        with patch("core.dashboard_synthesizer.next_project_id") as next_id:
            response = self.client.post("/api/projects/create", json={"name": "x" * 81})

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"], "Project name must be 80 characters or fewer.")
        next_id.assert_not_called()

    def test_create_project_without_name_keeps_legacy_default(self):
        with patch("core.dashboard_synthesizer.next_project_id", return_value="043"), patch(
            "core.project_store.get_projects_root", return_value=self.temp_dir.name
        ):
            response = self.client.post("/api/projects/create")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["flow"]["flow_title"], "Workspace • 043")

    def test_designer_layout_includes_project_name_not_project_id(self):
        with patch("core.dashboard_synthesizer.get_project_dir", return_value=self.temp_dir.name), patch(
            "core.project_store.load_project_flow",
            return_value={"flow_title": "Forest Health Monitor", "nodes": [], "edges": []},
        ):
            response = self.client.get("/api/projects/044/designer")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["project_name"], "Forest Health Monitor")


if __name__ == "__main__":
    unittest.main()
