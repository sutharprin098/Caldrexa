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


class TestDesignerDashboardData(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.temp_dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_published_widgets_bind_to_selected_outputs_without_sample_values(self):
        widgets = [
            {"type": "kpi", "title": "Mean NDVI", "metric_key": "mean_ndvi"},
            {"type": "chart", "title": "Time Series", "chart_key": "dashboard.chart"},
            {
                "type": "map",
                "title": "Study Area",
                "geojson_key": "dashboard.geojson",
                "raster_key": "dashboard.raster_layer",
            },
            {"type": "table", "title": "Observations", "table_key": "dashboard.table"},
            {"type": "alerts", "title": "Warnings", "alerts_key": "alerts"},
            {"type": "text", "title": "Hidden block", "visible": False},
        ]

        with patch("core.dashboard_synthesizer.get_project_dir", return_value=self.temp_dir.name):
            response = self.client.post(
                "/api/projects/045/designer/publish",
                json={"theme": "dark_ops", "widgets": widgets},
            )

        self.assertEqual(response.status_code, 200)
        dashboard_path = os.path.join(self.temp_dir.name, "dashboard", "index.html")
        with open(dashboard_path, "r", encoding="utf-8") as dashboard_file:
            html = dashboard_file.read()
        with open(os.path.join(self.temp_dir.name, "designer_layout.json"), "r", encoding="utf-8") as layout_file:
            saved_layout = json.load(layout_file)

        self.assertIn('data-kpi-key="dashboard.metrics.mean_ndvi"', html)
        self.assertIn('data-chart-key="dashboard.chart"', html)
        self.assertIn('data-geojson-key="dashboard.geojson"', html)
        self.assertIn('data-table-key="dashboard.table"', html)
        self.assertIn('data-alerts-key="alerts"', html)
        self.assertNotIn("Hidden block", html)
        self.assertNotIn("Station A", html)
        self.assertNotIn("72%", html)
        self.assertTrue(any(widget["title"] == "Hidden block" for widget in saved_layout["widgets"]))


if __name__ == "__main__":
    unittest.main()
