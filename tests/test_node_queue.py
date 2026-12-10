# Copyright (c) 2026 Caldrexa Inc. All rights reserved.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.dynamic_compiler import DynamicCompilerEngine
from core.nodes.base import ExecutionContext, NodeRegistry
import core.nodes.pipeline_nodes as pipeline_nodes
from core.nodes.pipeline_nodes import (
    DataSourceNode,
    OutputDashboardNode,
    PythonProcessNode,
    inspect_python_parameters,
)
from core.queue.job_store import JobStore
from core.queue.worker import CaldrexaWorker


class TestSixNodeArchitecture(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        test_projects_dir = os.path.join(self.tmp_dir.name, "projects")
        for patcher in (
            patch.dict(os.environ, {"CALDREXA_PROJECTS_DIR": test_projects_dir}),
            patch.object(pipeline_nodes, "LIVE_DASHBOARD_FILE", os.path.join(self.tmp_dir.name, "live_dashboard.json")),
            patch.object(pipeline_nodes, "STORAGE_DIR", os.path.join(self.tmp_dir.name, "storage")),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.db_path = os.path.join(self.tmp_dir.name, "test_jobs.db")
        self.work_dir = os.path.join(self.tmp_dir.name, "exports")
        self.store = JobStore(db_path=self.db_path)
        self.worker = CaldrexaWorker(
            store=self.store,
            worker_tags=["default", "gis", "gpu"],
            work_dir=self.work_dir,
        )

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_catalog_contains_only_six_core_nodes(self):
        NodeRegistry.load_builtins()
        catalog = NodeRegistry.get_catalog()
        node_types = {n["node_type"] for n in catalog}
        expected = {"trigger", "data_source", "data_storage", "python_process", "output_dashboard", "alert"}
        self.assertEqual(node_types, expected)

    def test_inspect_python_parameters(self):
        code = "def main(data: dict, threshold: float = 0.3):\n    return data\n"
        params = inspect_python_parameters(code)
        self.assertEqual(params, [{"name": "data", "type": "dict"}, {"name": "threshold", "type": "float"}])

    def test_data_source_template_requires_explicit_bbox_unless_input_provides_one(self):
        node = DataSourceNode()
        with self.assertRaisesRegex(ValueError, "Set a bounding box"):
            node._parse_bbox({}, {"require_explicit_bbox": True, "bbox": ""})

        self.assertEqual(
            node._parse_bbox({"event": {"bbox": [-122.5, 37.5, -122.0, 38.0]}}, {"require_explicit_bbox": True, "bbox": ""}),
            [-122.5, 37.5, -122.0, 38.0],
        )

    def test_dashboard_outputs_only_real_metrics_and_chart_values(self):
        ctx = ExecutionContext(job_id="j-real-output", run_id="r-real-output", node_id="python", work_dir=self.work_dir)
        input_data = {
            "type": "FeatureCollection",
            "features": [{"type": "Feature", "id": "observed-1", "properties": {"name": "Observed feature"}}],
        }
        processed = PythonProcessNode().run({"data": input_data}, {}, ctx)
        result = processed.outputs["result"]
        self.assertEqual(result["chart"]["values"], [])
        self.assertEqual(result["metrics"], {"feature_count": 1})

        dashboard_path = os.path.join(self.tmp_dir.name, "live_dashboard.json")
        project_path = os.path.join(self.tmp_dir.name, "project")
        with patch("core.nodes.pipeline_nodes.LIVE_DASHBOARD_FILE", dashboard_path), patch(
            "core.dashboard_synthesizer.get_project_dir", return_value=project_path
        ):
            OutputDashboardNode().run(
                {},
                {"project_id": "empty-output-test", "title": "Empty Output Test", "render_mode": "instant_no_ai"},
                ctx,
            )

        with open(dashboard_path, "r", encoding="utf-8") as dashboard_file:
            snapshot = json.load(dashboard_file)
        self.assertEqual(snapshot["chart"]["labels"], [])
        self.assertEqual(snapshot["chart"]["values"], [])

    def test_ai_synthesizer_builds_6_node_pipeline(self):
        from unittest.mock import patch
        import core.dashboard_synthesizer as ds
        with patch.object(ds, "PROJECTS_ROOT", os.path.join(self.tmp_dir.name, "projects")):
            compiler = DynamicCompilerEngine()
            # 1. Full prompt -> all 6 nodes
            flow = compiler.synthesize_flow("Monitor Mumbai weather rainfall, store locally, analyze in Python, show on dashboard and alert on Gmail")
            self.assertEqual(flow["status"], "success")
            pid = flow.get("project_id", "")
            self.assertEqual(pid, "001")
            self.assertEqual(flow.get("dashboard_url"), f"/{pid}/dashboard")
            types = [n["type"] for n in flow["nodes"]]
            self.assertEqual(types, ["trigger", "data_source", "data_storage", "python_process", "output_dashboard", "alert"])
            data_node = flow["nodes"][1]
            self.assertEqual(data_node["data"]["config"]["source"], "open_meteo")

            # 2. Minimal prompt -> ONLY trigger + data_source (no storage, no dashboard, no alert)
            min_flow = compiler.synthesize_flow("Fetch Mumbai weather")
            self.assertEqual([n["type"] for n in min_flow["nodes"]], ["trigger", "data_source"])
            self.assertIsNone(min_flow.get("dashboard_url"))

            from fastapi.testclient import TestClient
            from backend.server import app
            client = TestClient(app)
            dash_resp = client.get(flow["dashboard_url"])
            self.assertEqual(dash_resp.status_code, 200)
            self.assertIn(pid, dash_resp.text)
            self.assertIn("h-[520px]", dash_resp.text)
            live_resp = client.get(f"/api/apps/{pid}/live")
            self.assertEqual(live_resp.status_code, 200)

    def test_persistent_ai_memory_and_free_alert_channels(self):
        from unittest.mock import patch
        from core.memory_store import MemoryStore
        from core.nodes.base import ExecutionContext
        from core.nodes.pipeline_nodes import AlertNode

        mem_db = os.path.join(self.tmp_dir.name, "mem.db")
        ms = MemoryStore(db_path=mem_db)
        ms.extract_and_save_from_prompt("Always monitor Mumbai rainfall")
        ms.append_chat("user", "Remember I prefer dark mode")
        ctx_str = ms.build_system_context()
        self.assertIn("Mumbai", ctx_str)
        self.assertEqual(len(ms.get_chat_history()), 1)

        alert_node = AlertNode()
        ctx = ExecutionContext(job_id="j1", run_id="r1", node_id="n_alert", work_dir=self.work_dir)
        with patch.object(alert_node, "_send_gmail") as mock_gmail, \
             patch.object(alert_node, "_send_telegram") as mock_tg, \
             patch.object(alert_node, "_send_webhook") as mock_wh:
            res = alert_node.run(
                {"result": {"metrics": {"feature_count": 3}}},
                {
                    "condition": "gt",
                    "metric_key": "feature_count",
                    "threshold": 0,
                    "message": "Flood risk!",
                    "gmail_user": "me@gmail.com",
                    "gmail_app_password": "abcd",
                    "alert_to_email": "you@gmail.com",
                    "telegram_bot_token": "tok",
                    "telegram_chat_id": "123",
                    "webhook_url": "https://discord.com/api/webhooks/test",
                },
                ctx,
            )
        self.assertEqual(res.status, "success")
        self.assertEqual(res.outputs["alert"]["channels"], ["desktop", "gmail", "telegram", "webhook"])
        mock_gmail.assert_called_once()
        mock_tg.assert_called_once()
        mock_wh.assert_called_once()

    def test_end_to_end_6_node_pipeline_with_local_data_dashboard_and_alert(self):
        sample_geojson = os.path.join(self.tmp_dir.name, "sample.geojson")
        with open(sample_geojson, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "id": "zone_1",
                            "geometry": {"type": "Point", "coordinates": [77.21, 28.61]},
                            "properties": {"id": "zone_1", "cloud_cover": 18.5},
                        }
                    ],
                },
                f,
            )

        nodes = [
            {"id": "n1", "type": "trigger", "data": {"title": "Trigger", "config": {"mode": "new_data"}}},
            {
                "id": "n2",
                "type": "data_source",
                "data": {"title": "Local Data", "worker_tag": "gis", "config": {"source": "local_files", "file_path": sample_geojson}},
            },
            {
                "id": "n3",
                "type": "data_storage",
                "data": {"title": "Storage", "config": {"collection": "test_e2e_stream", "skip_if_duplicate": False}},
            },
            {"id": "n4", "type": "python_process", "data": {"title": "Python", "config": {}}},
            {"id": "n5", "type": "output_dashboard", "data": {"title": "Dashboard", "config": {"title": "E2E Test Dashboard"}}},
            {
                "id": "n6",
                "type": "alert",
                "data": {
                    "title": "Alert",
                    "config": {"condition": "gt", "metric_key": "feature_count", "threshold": 0, "message": "New zone detected!"},
                },
            },
        ]
        edges = [
            {"id": "e1", "source": "n1", "target": "n2", "sourceHandle": "event", "targetHandle": "event"},
            {"id": "e2", "source": "n2", "target": "n3", "sourceHandle": "data", "targetHandle": "data"},
            {"id": "e3", "source": "n3", "target": "n4", "sourceHandle": "data", "targetHandle": "data"},
            {"id": "e4", "source": "n4", "target": "n5", "sourceHandle": "result", "targetHandle": "result"},
            {"id": "e5", "source": "n4", "target": "n6", "sourceHandle": "result", "targetHandle": "result"},
        ]

        run_id = self.store.enqueue_pipeline(nodes, edges)
        processed = 0
        while self.worker.run_once():
            processed += 1

        self.assertEqual(processed, 6)
        status = self.store.get_run_status(run_id)
        self.assertEqual(status["status"], "completed")
        self.assertTrue(all(j["status"] == "completed" for j in status["jobs"]))

        # Verify live dashboard snapshot written
        self.assertTrue(os.path.exists(pipeline_nodes.LIVE_DASHBOARD_FILE))
        with open(pipeline_nodes.LIVE_DASHBOARD_FILE, "r", encoding="utf-8") as f:
            snap = json.load(f)
        self.assertEqual(snap["title"], "E2E Test Dashboard")
        self.assertEqual(snap["metrics"]["features"], 1)

        # Verify alert recorded in JobStore
        alerts = self.store.get_alerts()
        self.assertGreaterEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["message"], "New zone detected!")

    def test_failure_and_retry_from_node(self):
        nodes = [
            {"id": "n1", "type": "trigger", "data": {"title": "Trigger", "config": {"mode": "manual"}}},
            {
                "id": "n2",
                "type": "python_process",
                "data": {"title": "Broken", "config": {"code": "def run(inputs, config, ctx):\n    raise RuntimeError('fail')\n"}},
            },
            {"id": "n3", "type": "output_dashboard", "data": {"title": "Dashboard", "config": {}}},
        ]
        edges = [
            {"id": "e1", "source": "n1", "target": "n2", "sourceHandle": "event", "targetHandle": "data"},
            {"id": "e2", "source": "n2", "target": "n3", "sourceHandle": "result", "targetHandle": "result"},
        ]
        run_id = self.store.enqueue_pipeline(nodes, edges)
        while self.worker.run_once():
            pass

        st = self.store.get_run_status(run_id)
        self.assertEqual(st["status"], "failed")
        by_id = {j["node_id"]: j for j in st["jobs"]}
        self.assertEqual(by_id["n1"]["status"], "completed")
        self.assertEqual(by_id["n2"]["status"], "failed")
        self.assertEqual(by_id["n3"]["status"], "pending")
        n1_ts = by_id["n1"]["finished_at"]

        with self.store._connect() as conn:
            conn.execute(
                "UPDATE jobs SET config_json = ? WHERE run_id = ? AND node_id = ?",
                (json.dumps({"code": "def run(inputs, config, ctx):\n    return {'outputs': {'result': {'metrics': {'ok': 1}}}}\n"}), run_id, "n2"),
            )
        self.store.retry_from_node(run_id, "n2")
        while self.worker.run_once():
            pass

        st_after = self.store.get_run_status(run_id)
        self.assertEqual(st_after["status"], "completed")
        by_id_after = {j["node_id"]: j for j in st_after["jobs"]}
        self.assertEqual(by_id_after["n1"]["finished_at"], n1_ts)


if __name__ == "__main__":
    unittest.main()
