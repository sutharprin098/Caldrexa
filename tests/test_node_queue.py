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
from core.pipeline_engine import CaldrexaPipelineExecutor
from core.ai_workflow_planner import build_execution_plan
from core.geospatial_catalog import search_catalog


class TestCoreNodeArchitecture(unittest.TestCase):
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

    def test_catalog_contains_core_nodes_without_pause_controls(self):
        NodeRegistry.load_builtins()
        catalog = NodeRegistry.get_catalog()
        node_types = {n["node_type"] for n in catalog}
        expected = {"trigger", "data_source", "data_storage", "python_process", "output_dashboard", "alert", "supabase_database"}
        self.assertEqual(node_types, expected)
        self.assertNotIn("wait", node_types)
        self.assertNotIn("resume", node_types)
        self.assertNotIn("db_query", node_types)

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

    def test_pipeline_validation_rejects_cycles_before_jobs_are_created(self):
        with self.assertRaisesRegex(ValueError, "cycle"):
            self.store.enqueue_pipeline(
                [{"id": "a", "type": "trigger"}, {"id": "b", "type": "trigger"}],
                [{"source": "a", "target": "b"}, {"source": "b", "target": "a"}],
            )

    def test_agent_mode_rejects_unregistered_nodes_instead_of_inventing_code(self):
        executor = CaldrexaPipelineExecutor()
        result = executor.execute_graph(
            [{"id": "mystery", "type": "made_up_node", "data": {"title": "Mystery"}}],
            [],
            {"mode": "agent", "max_retries": 0},
        )
        self.assertEqual(result["status"], "failed")
        self.assertIn("Unregistered node type", result["logs"][0]["error"])

    def test_agent_plan_blocks_before_queue_for_unregistered_nodes(self):
        plan = build_execution_plan(
            [{"id": "bad", "type": "made_up_node", "data": {"title": "Bad"}}],
            [], prompt="build a workflow", mode="agent",
        )
        self.assertEqual(plan["status"], "blocked")
        self.assertFalse(plan["canExecute"])
        self.assertTrue(plan["warnings"])

    def test_geospatial_catalog_resolves_intent_to_real_source_contract(self):
        rows = search_catalog("elevation")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["collection"], "cop-dem-glo-30")
        self.assertIn("data", rows[0]["asset_keys"])
        self.assertEqual(search_catalog("not-a-real-dataset"), [])

    def test_local_raster_runs_through_downstream_python_and_dashboard(self):
        import numpy as np
        import rasterio
        from rasterio.transform import from_bounds

        raster_path = os.path.join(self.tmp_dir.name, "local_scene.tif")
        with rasterio.open(
            raster_path,
            "w",
            driver="GTiff",
            height=12,
            width=12,
            count=1,
            dtype="float32",
            crs="EPSG:4326",
            transform=from_bounds(77.0, 28.0, 77.2, 28.2, 12, 12),
        ) as dst:
            dst.write(np.arange(144, dtype=np.float32).reshape(12, 12), 1)

        nodes = [
            {"id": "t", "type": "trigger", "data": {"title": "Trigger", "config": {"mode": "manual"}}},
            {"id": "local", "type": "local_data", "data": {"title": "Local Raster", "worker_tag": "gis", "config": {"file_path": raster_path, "data_type": "raster"}}},
            {"id": "python", "type": "python_process", "data": {"title": "Raster Analysis", "config": {}}},
            {"id": "dashboard", "type": "output_dashboard", "data": {"title": "Raster Dashboard", "config": {"project_id": "local-raster-e2e", "render_mode": "instant_no_ai"}}},
        ]
        edges = [
            {"source": "t", "target": "local", "sourceHandle": "event", "targetHandle": "event"},
            {"source": "local", "target": "python", "sourceHandle": "data", "targetHandle": "data"},
            {"source": "python", "target": "dashboard", "sourceHandle": "result", "targetHandle": "result"},
        ]

        run_id = self.store.enqueue_pipeline(nodes, edges, {"project_id": "local-raster-e2e"})
        while self.worker.run_once():
            pass

        status = self.store.get_run_status(run_id)
        self.assertEqual(status["status"], "completed")
        by_id = {job["node_id"]: job for job in status["jobs"]}
        self.assertTrue(all(job["status"] == "completed" for job in by_id.values()))
        raster_result = by_id["local"]["result"]
        self.assertEqual(raster_result["metrics"]["width"], 12)
        self.assertEqual(raster_result["outputs"]["data"]["raster_layer"]["bounds"], [[77.0, 28.0], [77.2, 28.2]])
        self.assertGreater(by_id["python"]["result"]["outputs"]["result"]["metrics"]["feature_count"], 0)
        dashboard_snapshot = by_id["dashboard"]["result"]["outputs"]["dashboard"]
        self.assertEqual(dashboard_snapshot["raster_layer"]["bounds"], [[77.0, 28.0], [77.2, 28.2]])

    def test_large_dag_and_unregistered_worker_tag_are_executable(self):
        code = "def run(inputs, config, ctx):\n    return {'outputs': {'result': {'metrics': {'step': config.get('step')}}}}\n"
        nodes = [{"id": "trigger", "type": "trigger", "data": {"title": "Trigger", "worker_tag": "research", "config": {"mode": "manual"}}}]
        edges = []
        previous = "trigger"
        for index in range(25):
            node_id = f"step_{index}"
            nodes.append({"id": node_id, "type": "python_process", "data": {"title": node_id, "worker_tag": "research", "config": {"code": code, "step": index}}})
            edges.append({"source": previous, "target": node_id, "sourceHandle": "result" if previous != "trigger" else "event", "targetHandle": "data"})
            previous = node_id

        worker = CaldrexaWorker(store=self.store, work_dir=self.work_dir)
        run_id = self.store.enqueue_pipeline(nodes, edges)
        processed = 0
        while worker.run_once():
            processed += 1
        status = self.store.get_run_status(run_id)
        self.assertEqual(processed, 26)
        self.assertEqual(status["status"], "completed")
        self.assertEqual(status["jobs"][-1]["result"]["outputs"]["result"]["metrics"]["step"], 24)

    def test_multiple_local_inputs_are_combined_at_a_single_downstream_port(self):
        paths = []
        for index in range(2):
            path = os.path.join(self.tmp_dir.name, f"local_{index}.geojson")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({
                    "type": "FeatureCollection",
                    "features": [{
                        "type": "Feature",
                        "id": f"feature-{index}",
                        "geometry": {"type": "Point", "coordinates": [77.0 + index, 28.0]},
                        "properties": {"source_index": index},
                    }],
                }, handle)
            paths.append(path)

        nodes = [
            {"id": "trigger", "type": "trigger", "data": {"title": "Trigger", "config": {"mode": "manual"}}},
            {"id": "local_a", "type": "local_data", "data": {"title": "Local A", "worker_tag": "gis", "config": {"file_path": paths[0], "data_type": "vector"}}},
            {"id": "local_b", "type": "local_data", "data": {"title": "Local B", "worker_tag": "gis", "config": {"file_path": paths[1], "data_type": "vector"}}},
            {"id": "python", "type": "python_process", "data": {"title": "Combined Analysis", "config": {}}},
        ]
        edges = [
            {"source": "trigger", "target": "local_a", "sourceHandle": "event", "targetHandle": "event"},
            {"source": "trigger", "target": "local_b", "sourceHandle": "event", "targetHandle": "event"},
            {"source": "local_a", "target": "python", "sourceHandle": "data", "targetHandle": "data"},
            {"source": "local_b", "target": "python", "sourceHandle": "data", "targetHandle": "data"},
        ]

        run_id = self.store.enqueue_pipeline(nodes, edges)
        while self.worker.run_once():
            pass

        status = self.store.get_run_status(run_id)
        self.assertEqual(status["status"], "completed")
        python_result = next(job for job in status["jobs"] if job["node_id"] == "python")["result"]
        self.assertEqual(python_result["outputs"]["result"]["metrics"]["feature_count"], 2)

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

    def test_ndvi_selects_verified_raster_from_fan_in_without_using_metadata(self):
        import numpy as np
        import rasterio
        from rasterio.transform import from_origin

        paths = {}
        arrays = {
            "B04": np.full((8, 8), 200, dtype="uint16"),
            "B08": np.full((8, 8), 600, dtype="uint16"),
            "SCL": np.full((8, 8), 4, dtype="uint8"),
        }
        for key, array in arrays.items():
            path = os.path.join(self.tmp_dir.name, f"fan_in_{key}.tif")
            paths[key] = path
            with rasterio.open(
                path,
                "w",
                driver="GTiff",
                height=8,
                width=8,
                count=1,
                dtype=array.dtype,
                crs="EPSG:32643",
                transform=from_origin(500000, 3000040, 10, 10),
            ) as dst:
                dst.write(array, 1)

        ctx = ExecutionContext(
            job_id="j-fan-in-ndvi",
            run_id="r-fan-in-ndvi",
            node_id="python",
            work_dir=self.work_dir,
            metadata={"project_id": "fan-in-ndvi"},
        )
        raster_payload = {
            "type": "FeatureCollection",
            "features": [],
            "raster_assets": {key: {"path": path, "asset_key": key} for key, path in paths.items()},
            "scene_id": "fan-in-scene",
        }
        weather_payload = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"source": "open_meteo"}}]}

        result = PythonProcessNode().run(
            {"data": [raster_payload, weather_payload]},
            {"analysis": "ndvi", "project_id": "fan-in-ndvi"},
            ctx,
        )

        self.assertEqual(result.status, "success")
        self.assertEqual(result.metrics["mean_ndvi"], 0.5)
        self.assertEqual(result.metrics["crs"], "EPSG:32643")
        self.assertTrue(any("selected verified Sentinel raster payload" in entry["message"] for entry in ctx.logs))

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
            self.assertIn(len(flow["flow_title"].split()), (5, 6))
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
            # AI-generated dashboards may choose different responsive sizing
            # classes; the stable runtime contract is the map mount itself.
            self.assertIn('id="map"', dash_resp.text)
            live_resp = client.get(f"/api/apps/{pid}/live")
            self.assertEqual(live_resp.status_code, 200)

    def test_ai_synthesizer_builds_supabase_sql_without_cloud_deploy_node(self):
        from unittest.mock import patch
        import core.dashboard_synthesizer as ds
        with patch.object(ds, "PROJECTS_ROOT", os.path.join(self.tmp_dir.name, "projects")):
            flow = DynamicCompilerEngine().synthesize_flow("Create a Delhi weather SQL table in Supabase and publish the dashboard on Render")
        types = [node["type"] for node in flow["nodes"]]
        self.assertEqual(types, ["trigger", "data_source", "supabase_database", "output_dashboard"])
        supabase = next(node for node in flow["nodes"] if node["type"] == "supabase_database")
        self.assertIn("create table", supabase["data"]["config"]["sql"].lower())
        self.assertEqual(set(supabase["data"]["config"]), {"supabase_access_token", "supabase_project_ref", "sql"})
        self.assertNotIn("vercel_deploy", types)
        dashboard = next(node for node in flow["nodes"] if node["type"] == "output_dashboard")
        self.assertEqual(flow["edges"][-1]["target"], dashboard["id"])

    def test_repeated_chat_edits_modify_existing_nodes_in_place(self):
        compiler = DynamicCompilerEngine()
        nodes = [
            {"id": "trigger", "type": "trigger", "position": {"x": 40, "y": 180}, "data": {"title": "Trigger", "node_type": "trigger", "config": {}}},
            {"id": "python", "type": "python_process", "position": {"x": 300, "y": 180}, "data": {"title": "Python Analysis", "node_type": "python_process", "config": {}}},
        ]
        edges = [{"source": "trigger", "target": "python", "sourceHandle": "event", "targetHandle": "data"}]

        moved = compiler.modify_flow(nodes, edges, "Move the Python node to the right side")
        python_node = next(node for node in moved["nodes"] if node["id"] == "python")
        self.assertGreater(python_node["position"]["x"], 300)
        self.assertEqual(len(moved["nodes"]), 2)

        renamed = compiler.modify_flow(moved["nodes"], moved["edges"], "Rename the Python node to Rain Analysis")
        python_node = next(node for node in renamed["nodes"] if node["id"] == "python")
        self.assertEqual(python_node["data"]["title"], "Rain Analysis")
        self.assertEqual(len(renamed["nodes"]), 2)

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
