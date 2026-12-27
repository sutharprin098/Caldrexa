# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import unittest
from unittest.mock import patch

from core.dynamic_compiler import DynamicCompilerEngine
from core.nodes.pipeline_nodes import DataSourceNode


class TestPureAIDrivenWorkflow(unittest.TestCase):
    def test_ai_plan_controls_dem_water_index_trigger_and_clipping(self):
        import core.dashboard_synthesizer as dashboard_synthesizer

        ai_plan = {
            "title": "Lahore Flood Risk",
            "location_name": "Lahore",
            "bbox": "74.1542,31.4057,74.4742,31.7257",
            "trigger": {"mode": "manual", "schedule_interval": "none (manual)"},
            "source_type": "planetary_computer",
            "sources": [
                {
                    "source_type": "planetary_computer",
                    "collection": "cop-dem-glo-30",
                    "label": "Elevation Data",
                    "bbox": "74.1542,31.4057,74.4742,31.7257",
                    "download_assets": True,
                    "asset_key": "data",
                    "asset_keys": "",
                    "required_asset_keys": "",
                    "clip_to_bbox": True,
                },
                {
                    "source_type": "planetary_computer",
                    "collection": "sentinel-2-l2a",
                    "label": "Water Index",
                    "bbox": "74.1542,31.4057,74.4742,31.7257",
                    "download_assets": True,
                    "asset_key": "B03",
                    "asset_keys": "B03,B08,SCL",
                    "required_asset_keys": "B03,B08,SCL",
                    "clip_to_bbox": True,
                },
            ],
            "python_title": "Flood Risk Analyzer",
            "needs_python": True,
            "needs_dashboard": True,
        }

        prompt = (
            "Build a geospatial workflow for Lahore, Pakistan to detect flood-prone "
            "low-lying areas using elevation and water indices, generate risk zones, "
            "and display the results on an interactive map dashboard."
        )
        with patch.object(DynamicCompilerEngine, "_ai_plan_open_request", return_value=ai_plan), \
             patch("core.ai_router.AIRouterClient.is_configured", return_value=False), \
             patch.object(dashboard_synthesizer, "synthesize_project_dashboard", return_value={}):
            flow = DynamicCompilerEngine().synthesize_flow(prompt)

        trigger = next(n for n in flow["nodes"] if n["type"] == "trigger")
        self.assertEqual(trigger["data"]["config"]["mode"], "manual")

        data_nodes = [n for n in flow["nodes"] if n["type"] == "data_source"]
        self.assertEqual(len(data_nodes), 2)

        elev = next(n for n in data_nodes if n["data"]["title"] == "Elevation Data")
        self.assertEqual(elev["data"]["config"]["collection"], "cop-dem-glo-30")
        self.assertEqual(elev["data"]["config"]["asset_key"], "data")
        self.assertTrue(elev["data"]["config"]["clip_to_bbox"])

        water = next(n for n in data_nodes if n["data"]["title"] == "Water Index")
        self.assertEqual(water["data"]["config"]["collection"], "sentinel-2-l2a")
        self.assertEqual(water["data"]["config"]["asset_key"], "B03")
        self.assertEqual(water["data"]["config"]["asset_keys"], "B03,B08,SCL")
        self.assertTrue(water["data"]["config"]["clip_to_bbox"])

        py_node = next(n for n in flow["nodes"] if n["type"] == "python_process")
        self.assertEqual(py_node["data"]["title"], "Flood Risk Analyzer")

    def test_ndvi_prompt_is_not_blocked_from_ai_python_synthesis(self):
        import core.dashboard_synthesizer as dashboard_synthesizer

        ndvi_plan = {
            "title": "Islamabad NDVI",
            "location_name": "Islamabad",
            "bbox": "72.90,33.55,73.20,33.80",
            "trigger": {"mode": "manual", "schedule_interval": "none (manual)"},
            "source_type": "planetary_computer",
            "sources": [
                {
                    "source_type": "planetary_computer",
                    "collection": "sentinel-2-l2a",
                    "label": "Sentinel-2 NDVI",
                    "bbox": "72.90,33.55,73.20,33.80",
                    "download_assets": True,
                    "asset_key": "B04",
                    "asset_keys": "B04,B08,SCL",
                    "required_asset_keys": "B04,B08,SCL",
                    "clip_to_bbox": True,
                }
            ],
            "python_title": "AI NDVI Processor",
            "needs_python": True,
            "needs_dashboard": True,
        }
        ai_code = "def run(inputs, config, ctx):\n    return {'outputs': {'result': {}}, 'preview': {}, 'metrics': {}, 'summary': 'ok'}\n"
        with patch.object(DynamicCompilerEngine, "_native_agent_enabled", return_value=False), \
             patch.object(DynamicCompilerEngine, "_ai_plan_open_request", return_value=ndvi_plan), \
             patch("core.ai_router.AIRouterClient.is_configured", return_value=True), \
             patch("core.ai_router.AIRouterClient.chat_completion", return_value=ai_code), \
             patch.object(dashboard_synthesizer, "synthesize_project_dashboard", return_value={}):
            flow = DynamicCompilerEngine().synthesize_flow("Compute NDVI vegetation health for Islamabad")

        py_node = next(n for n in flow["nodes"] if n["type"] == "python_process")
        self.assertEqual(py_node["data"]["title"], "AI NDVI Processor")
        self.assertIn("def run(inputs, config, ctx):", py_node["data"]["config"]["code"])
        self.assertNotIn("analysis", py_node["data"]["config"])

    def test_data_source_schema_defaults_clip_to_bbox(self):
        schema_by_name = {f.name: f for f in DataSourceNode.config_schema}
        self.assertTrue(schema_by_name["clip_to_bbox"].default)


if __name__ == "__main__":
    unittest.main()
