# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.server import app
from core.dashboard_synthesizer import infer_dashboard_theme
from core.nodes.pipeline_nodes import _build_instant_manual_dashboard


class TestDashboardNavigation(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.client = TestClient(app)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_published_visual_dashboard_has_no_platform_navigation(self):
        project_id = "dashboard-nav-test"
        with patch("core.dashboard_synthesizer.get_project_dir", return_value=self.temp_dir.name):
            published = self.client.post(
                f"/api/projects/{project_id}/designer/publish",
                json={
                    "theme": "light_clean",
                    "widgets": [
                        {
                            "type": "header",
                            "title": "My Dashboard",
                            "subtitle": "Project results",
                            "cols": 12,
                            "height": 80,
                        }
                    ],
                },
            )
            self.assertEqual(published.status_code, 200)

            response = self.client.get(f"/{project_id}/dashboard")

        self.assertEqual(response.status_code, 200)
        self.assertIn("My Dashboard", response.text)
        self.assertNotIn("Edit in Designer", response.text)
        self.assertNotIn("LIVE &bull; dashboard-nav-test", response.text)
        self.assertNotIn("alt=\"Caldrexa\"", response.text)
        self.assertNotIn(">Studio</a>", response.text)
        self.assertNotIn(">Designer</a>", response.text)

    def test_legacy_dashboard_navigation_is_removed_when_served(self):
        project_id = "legacy-nav-test"
        dashboard_dir = os.path.join(self.temp_dir.name, "dashboard")
        os.makedirs(dashboard_dir)
        dashboard_file = os.path.join(dashboard_dir, "index.html")
        with open(dashboard_file, "w", encoding="utf-8") as f:
            f.write(
                '<div class="max-w-7xl mx-auto flex items-center justify-between mb-3">'
                '<div class="flex items-center gap-2"><svg class="w-7 h-7 shrink-0" '
                'viewBox="0 0 64 64" fill="none"></svg>'
                '<span class="font-bold text-sm tracking-tight">Caldrexa</span></div>'
                '<a href="/legacy-nav-test/designer">Edit in Designer</a></div>'
                '<header><a href="/legacy-nav-test">&larr; Studio</a>'
                '<a href="/legacy-nav-test/designer">Designer</a>'
                '<span>LIVE &bull; legacy-nav-test</span></header>'
                '<main><h1>Workflow results</h1></main>'
            )

        with patch("core.dashboard_synthesizer.get_project_dir", return_value=self.temp_dir.name):
            response = self.client.get(f"/{project_id}/dashboard")

        self.assertEqual(response.status_code, 200)
        self.assertIn("Workflow results", response.text)
        self.assertNotIn("Caldrexa</span>", response.text)
        self.assertNotIn("Edit in Designer", response.text)
        self.assertNotIn("Studio</a>", response.text)
        self.assertNotIn("Designer</a>", response.text)
        self.assertNotIn("LIVE &bull; legacy-nav-test", response.text)

    def test_saved_empty_project_gets_dashboard_shell_before_first_run(self):
        project_id = "empty-project-shell-test"
        with patch("core.dashboard_synthesizer.get_project_dir", return_value=self.temp_dir.name), \
             patch("core.project_store.load_project_flow", return_value={
                 "flow_title": "Empty Workspace", "nodes": [], "edges": []
             }):
            response = self.client.get(f"/{project_id}/dashboard")

        self.assertEqual(response.status_code, 200)
        self.assertIn("Empty Workspace", response.text)
        self.assertIn("Live data", response.text)

    def test_pipeline_dashboard_is_read_only_without_platform_chrome(self):
        dashboard_html = _build_instant_manual_dashboard(
            "pipeline-nav-test",
            "Pipeline Results",
        )

        self.assertIn("Pipeline Results", dashboard_html)
        self.assertNotIn('id="run-btn"', dashboard_html)
        self.assertNotIn("Sync Data", dashboard_html)
        self.assertNotIn("Run Pipeline", dashboard_html)
        self.assertNotIn("Caldrexa", dashboard_html)
        self.assertNotIn("LIVE", dashboard_html)
        self.assertNotIn("Edit in Designer", dashboard_html)
        self.assertNotIn("/pipeline-nav-test/designer", dashboard_html)

    def test_light_theme_request_maps_to_light_builder_tokens(self):
        self.assertEqual(infer_dashboard_theme("Create dashboard in light theme"), "light_clean")
        self.assertEqual(infer_dashboard_theme("Change dashboard theme to white"), "light_clean")
        dashboard_html = _build_instant_manual_dashboard(
            "light-theme-test",
            "Light Dashboard",
            builder_cfg={"theme": "light_clean"},
        )
        self.assertIn("--bg: #f8fafc", dashboard_html)
        self.assertIn("--panel: #ffffff", dashboard_html)
        self.assertIn("--text: #0f172a", dashboard_html)

    def test_studio_contains_live_cice_control_center(self):
        ui_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "ui", "index.html")
        with open(ui_path, encoding="utf-8") as f:
            html = f.read()
        self.assertIn('id="btnCiceControl"', html)
        self.assertIn('id="ciceControlModal"', html)
        self.assertIn("/api/cice/metrics", html)
        self.assertNotIn("mock metrics", html.lower())


if __name__ == "__main__":
    unittest.main()
