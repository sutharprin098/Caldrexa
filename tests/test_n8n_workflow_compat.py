import os
import tempfile
import time
import unittest
from unittest.mock import patch

from core.nodes.base import BaseNode, ExecutionContext, NodeResult, NodePort, PortType, register_node
from core.queue.job_store import JobStore
from core.queue.worker import CaldrexaWorker
from core.workflow_model import normalize_workflow, resolve_expression
from core.dynamic_compiler import DynamicCompilerEngine


@register_node
class _RetryProbeNode(BaseNode):
    node_type = "test_retry_probe"
    title = "Retry Probe"
    inputs = []
    outputs = [NodePort(name="result", port_type=PortType.JSON)]

    def run(self, inputs, config, ctx):
        marker = config["marker"]
        if not os.path.exists(marker):
            with open(marker, "w", encoding="utf-8") as handle:
                handle.write("first attempt")
            raise RuntimeError("intentional first-attempt failure")
        return NodeResult(outputs={"result": {"retried": True}})


class TestN8nWorkflowCompatibility(unittest.TestCase):
    def test_ai_compiler_never_synthesizes_human_approval_gate(self):
        flow = DynamicCompilerEngine().synthesize_flow("Fetch Delhi weather, analyze it, wait for human approval, then show dashboard")
        node_types = [node["type"] for node in flow["nodes"]]
        self.assertNotIn("human_approval", node_types)
        self.assertIn("output_dashboard", node_types)

    def test_repeated_ai_edit_does_not_add_approval_gate(self):
        compiler = DynamicCompilerEngine()
        nodes = [
            {"id": "trigger", "type": "trigger", "data": {"title": "Trigger", "config": {}}},
            {"id": "python", "type": "python_process", "data": {"title": "Analysis", "config": {}}},
            {"id": "dashboard", "type": "output_dashboard", "data": {"title": "Dashboard", "config": {"project_id": "approval-test"}}},
        ]
        edges = [
            {"source": "trigger", "target": "python", "sourceHandle": "event", "targetHandle": "data"},
            {"source": "python", "target": "dashboard", "sourceHandle": "result", "targetHandle": "result"},
        ]
        with patch("core.dashboard_synthesizer.update_project_dashboard", return_value={}):
            edited = compiler.modify_flow(nodes, edges, "Add human approval before the dashboard")
        self.assertEqual(len(edited["nodes"]), 3)
        self.assertNotIn("human_approval", [node["type"] for node in edited["nodes"]])

    def test_remove_and_not_use_edits_delete_targets_without_synthesizing_nodes(self):
        compiler = DynamicCompilerEngine()
        nodes = [
            {"id": "trigger", "type": "trigger", "data": {"title": "Trigger", "config": {}}},
            {"id": "sentinel", "type": "data_source", "data": {"title": "Sentinel-2 Imagery", "config": {"source": "planetary_computer"}}},
            {"id": "replicate", "type": "api_request", "data": {"title": "API • replicate.com", "config": {}}},
            {"id": "python", "type": "python_process", "data": {"title": "Geospatial & AI Python", "config": {}}},
            {"id": "custom", "type": "custom_python", "data": {"title": "Autonomous Custom Studio", "config": {}}},
            {"id": "dashboard", "type": "output_dashboard", "data": {"title": "Output Dashboard", "config": {"project_id": "110"}}},
        ]
        edges = [
            {"source": "trigger", "target": "sentinel"},
            {"source": "sentinel", "target": "python"},
            {"source": "replicate", "target": "python"},
            {"source": "python", "target": "custom"},
            {"source": "custom", "target": "dashboard"},
        ]
        edited = compiler.modify_flow(
            nodes,
            edges,
            "Sentinel-2 ka use nahi hoga. Remove Sentinel-2 imagery, the generic Replicate API request, and the custom nodes. Do not create a replacement node. Keep the dashboard.",
        )
        ids = {node["id"] for node in edited["nodes"]}
        self.assertEqual(ids, {"trigger", "python", "dashboard"})
        self.assertFalse(any("Sentinel" in node["data"].get("title", "") for node in edited["nodes"]))
        self.assertFalse(any(node["type"] in {"api_request", "custom_python"} for node in edited["nodes"]))
        self.assertIn("dashboard", ids)
        self.assertFalse(any(edge["source"] not in ids or edge["target"] not in ids for edge in edited["edges"]))

    def test_multi_source_prompt_creates_real_fan_in_and_source_specific_bboxes(self):
        from unittest.mock import patch
        import core.dashboard_synthesizer as dashboard_synthesizer

        prompt = "Monitor earthquakes in Nepal and weather in Delhi and combine both into a dashboard"
        with patch("core.openrouter_client.OpenRouterClient.is_configured", return_value=False), patch.object(dashboard_synthesizer, "synthesize_project_dashboard", return_value={}):
            flow = DynamicCompilerEngine().synthesize_flow(prompt)

        sources = [node for node in flow["nodes"] if node["type"] == "data_source"]
        self.assertEqual({node["data"]["config"]["source"] for node in sources}, {"open_meteo", "usgs_feeds"})
        weather = next(node for node in sources if node["data"]["config"]["source"] == "open_meteo")
        usgs = next(node for node in sources if node["data"]["config"]["source"] == "usgs_feeds")
        self.assertIn("77.10,28.50", weather["data"]["config"]["bbox"])
        self.assertIn("85.20,27.60", usgs["data"]["config"]["bbox"])
        python_node = next(node for node in flow["nodes"] if node["type"] == "python_process")
        self.assertEqual(python_node["data"]["config"].get("analysis"), "multi_source")
        self.assertEqual(
            {edge["source"] for edge in flow["edges"] if edge["target"] == python_node["id"]},
            {weather["id"], usgs["id"]},
        )

    def test_multi_source_runtime_reports_only_upstream_feature_counts(self):
        from core.nodes.base import ExecutionContext
        from core.nodes.pipeline_nodes import PythonProcessNode

        data = {
            "type": "FeatureCollection",
            "features": [],
            "_caldrexa_datasets": [
                {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"source": "open_meteo"}}]},
                {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"source": "usgs_feeds", "mag": 3.2}}]},
            ],
        }
        result = PythonProcessNode().run(
            {"data": data},
            {"analysis": "multi_source"},
            ExecutionContext("job", "run", "node", os.getcwd()),
        )
        metrics = result.metrics
        self.assertEqual(metrics["dataset_count"], 2)
        self.assertEqual(metrics["feature_count"], 2)
        self.assertEqual(metrics["open_meteo_feature_count"], 1)
        self.assertEqual(metrics["usgs_feeds_feature_count"], 1)

    def test_aircraft_prompt_uses_authenticated_sam3_node_not_generic_get(self):
        import core.dashboard_synthesizer as dashboard_synthesizer

        prompt = (
            "Build a civilian airport aircraft segmentation workflow using historical satellite imagery "
            "and Replicate SAM3 API https://replicate.com/mattsays/sam3-image"
        )
        with patch("core.openrouter_client.OpenRouterClient.is_configured", return_value=False), patch.object(dashboard_synthesizer, "synthesize_project_dashboard", return_value={}):
            flow = DynamicCompilerEngine().synthesize_flow(prompt)

        node_types = [node["type"] for node in flow["nodes"]]
        self.assertIn("replicate_sam3", node_types)
        self.assertNotIn("api_request", node_types)
        sam = next(node for node in flow["nodes"] if node["type"] == "replicate_sam3")
        self.assertEqual(sam["data"]["config"]["prompt"], "Passenger airplane viewed from above.")
        source = next(node for node in flow["nodes"] if node["type"] == "data_source")
        source_config = source["data"]["config"]
        self.assertEqual(source_config["asset_key"], "visual")
        self.assertTrue(source_config["clip_to_bbox"])
        ids = {node["id"] for node in flow["nodes"]}
        self.assertFalse(any(edge["source"] not in ids or edge["target"] not in ids for edge in flow["edges"]))

    def test_sam3_mask_is_georeferenced_on_source_raster_crs(self):
        from PIL import Image
        import rasterio
        from rasterio.transform import from_origin
        from core.nodes.pipeline_nodes import ReplicateSam3Node

        with tempfile.TemporaryDirectory() as tmp:
            source_path = os.path.join(tmp, "source.tif")
            mask_path = os.path.join(tmp, "mask.png")
            output_path = os.path.join(tmp, "mask_georef.tif")
            with rasterio.open(
                source_path, "w", driver="GTiff", width=4, height=4, count=1,
                dtype="uint8", crs="EPSG:4326", transform=from_origin(77.0, 29.0, 0.01, 0.01)
            ) as dst:
                dst.write(__import__("numpy").ones((1, 4, 4), dtype="uint8"))
            mask = Image.new("L", (4, 4), 0)
            mask.putpixel((1, 1), 255)
            mask.putpixel((2, 1), 255)
            mask.save(mask_path)
            result = ReplicateSam3Node._georeference_masks(
                [mask_path], {"path": source_path, "filename": "source.tif"}, output_path, "Passenger airplane viewed from above."
            )
            self.assertGreaterEqual(result["polygon_count"], 1)
            self.assertEqual(result["source_crs"], "EPSG:4326")
            self.assertTrue(result["geojson"]["features"][0]["geometry"])
            with rasterio.open(output_path) as output:
                self.assertEqual(str(output.crs), "EPSG:4326")
                self.assertEqual((output.width, output.height), (4, 4))

    def test_sam3_node_returns_real_georeferenced_output_contract(self):
        import io
        import zipfile
        from PIL import Image
        import rasterio
        from rasterio.transform import from_origin
        from core.nodes.base import ExecutionContext
        from core.nodes.pipeline_nodes import ReplicateSam3Node

        with tempfile.TemporaryDirectory() as tmp:
            source_path = os.path.join(tmp, "source.tif")
            with rasterio.open(
                source_path, "w", driver="GTiff", width=4, height=4, count=1,
                dtype="uint8", crs="EPSG:4326", transform=from_origin(77.0, 29.0, 0.01, 0.01)
            ) as dst:
                dst.write(__import__("numpy").ones((1, 4, 4), dtype="uint8"))

            def write_artifact(_url, path, _ctx):
                image = Image.new("L", (4, 4), 0)
                image.putpixel((1, 1), 255)
                payload = io.BytesIO()
                image.save(payload, format="PNG")
                with zipfile.ZipFile(path, "w") as archive:
                    archive.writestr("mask_1.png", payload.getvalue())
                return os.path.getsize(path)

            upstream = {
                "type": "FeatureCollection",
                "features": [],
                "downloaded_assets": [{"path": source_path, "filename": "source.tif", "status": "verified"}],
                "raster_layer": {"path": source_path, "url": "/source.tif", "bounds": [[28.96, 77.0], [29.0, 77.04]]},
            }
            with patch.dict(os.environ, {"REPLICATE_API_TOKEN": "test-token"}), \
                    patch("core.data_lake.get_project_root", return_value=tmp), \
                    patch.object(ReplicateSam3Node, "_request", return_value={"id": "prediction-test", "status": "succeeded", "output": "https://example.test/output.zip"}), \
                    patch.object(ReplicateSam3Node, "_download_artifact", side_effect=write_artifact):
                result = ReplicateSam3Node().run(
                    {"data": upstream},
                    {"prompt": "Passenger airplane viewed from above.", "return_zip": True},
                    ExecutionContext("job", "run", "sam3", tmp, metadata={"project_id": "sam3-test"}),
                )
            payload = result.outputs["result"]
            self.assertEqual(payload["georeferencing"], "source_raster_transform")
            self.assertGreaterEqual(payload["polygon_count"], 1)
            self.assertEqual(payload["source_crs"], "EPSG:4326")
            self.assertEqual(payload["raster_layer"]["overlay_role"], "segmentation_mask")

    def test_sam3_provider_error_keeps_actionable_detail_without_token(self):
        import io
        import urllib.error
        from core.nodes.pipeline_nodes import ReplicateSam3Node

        error = urllib.error.HTTPError(
            "https://api.replicate.com/v1/account", 403, "Forbidden", {},
            io.BytesIO(b'{"detail":"error code: 1010"}')
        )
        with patch("urllib.request.urlopen", side_effect=error):
            with self.assertRaisesRegex(RuntimeError, r"Replicate API request failed \(403\): error code: 1010"):
                ReplicateSam3Node._request("https://api.replicate.com/v1/account", "r8_secret", method="GET")

    def test_sam3_large_geotiff_is_downsampled_only_for_transport(self):
        import numpy as np
        import rasterio
        from rasterio.transform import from_origin
        from core.nodes.pipeline_nodes import ReplicateSam3Node

        with tempfile.TemporaryDirectory() as tmp:
            source_path = os.path.join(tmp, "large.tif")
            data = np.zeros((3, 2200, 2200), dtype="uint8")
            data[0, :, :] = 80
            data[1, :, :] = 120
            data[2, :, :] = 160
            with rasterio.open(
                source_path, "w", driver="GTiff", width=2200, height=2200,
                count=3, dtype="uint8", crs="EPSG:4326",
                transform=from_origin(77.0, 29.0, 0.0001, 0.0001)
            ) as dst:
                dst.write(data)
            encoded = ReplicateSam3Node._find_image(source_path)
            self.assertTrue(encoded.startswith("data:image/jpeg;base64,"))
            self.assertLess(len(encoded), 12 * 1024 * 1024)

    def test_replicate_connection_test_never_returns_a_token(self):
        from fastapi.testclient import TestClient
        from core.nodes.pipeline_nodes import ReplicateSam3Node
        from backend.server import app

        with patch("core.secrets_vault.get_secret", return_value="r8_test_token"), \
                patch.object(ReplicateSam3Node, "_request", return_value={"id": "acct_1", "username": "tester"}):
            response = TestClient(app).post("/api/replicate/test")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "connected")
        self.assertNotIn("r8_test_token", response.text)

    def test_normalize_removes_old_approval_and_reconnects_flow(self):
        nodes, edges = normalize_workflow(
            [
                {"id": "source", "type": "trigger"},
                {"id": "approval", "type": "human_approval"},
                {"id": "dashboard", "type": "output_dashboard"},
            ],
            [
                {"source": "source", "target": "approval"},
                {"source": "approval", "target": "dashboard"},
            ],
        )
        self.assertEqual({node["id"] for node in nodes}, {"source", "dashboard"})
        self.assertEqual([(edge["source"], edge["target"]) for edge in edges], [("source", "dashboard")])

    def test_normalizes_parameters_connections_and_safe_expressions(self):
        nodes, edges = normalize_workflow(
            [
                {"id": "a", "name": "Input", "type": "n8n-nodes-base.manualTrigger", "typeVersion": 1, "parameters": {}},
                {"id": "b", "name": "HTTP", "type": "n8n-nodes-base.httpRequest", "typeVersion": 4, "parameters": {"url": "={{$json.url}}"}},
            ],
            [],
            {"a": {"main": [[{"node": "b", "type": "main", "index": 0}]]}},
        )
        self.assertEqual(nodes[0]["type"], "trigger")
        self.assertEqual(nodes[1]["type"], "http_request")
        self.assertEqual(edges[0]["source"], "a")
        self.assertEqual(edges[0]["target"], "b")
        self.assertEqual(
            resolve_expression("={{$json.url}}", {"_items": [{"json": {"url": "https://example.test"}}]}, {}),
            "https://example.test",
        )

    def test_itemized_n8n_connections_and_execution_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(os.path.join(tmp, "jobs.db"))
            worker = CaldrexaWorker(store=store, work_dir=tmp)
            nodes = [
                {"id": "trigger", "name": "Manual Trigger", "type": "n8n-nodes-base.manualTrigger", "parameters": {"mode": "manual"}},
                {
                    "id": "python",
                    "name": "Format Event",
                    "type": "n8n-nodes-base.code",
                    "parameters": {
                        "code": "def run(inputs, config, ctx):\n    return {'outputs': {'result': {'mode': inputs['data']['mode'], 'label': config['label']}}}",
                        "label": "={{$json.mode}}",
                    },
                },
            ]
            connections = {"trigger": {"main": [[{"node": "python", "type": "main", "index": 0}]]}}
            run_id = store.enqueue_pipeline(nodes, [], {"connections": connections, "mode": "manual"})
            while worker.run_once():
                pass
            status = store.get_run_status(run_id)
            self.assertEqual(status["status"], "completed")
            python_job = next(job for job in status["jobs"] if job["node_id"] == "python")
            self.assertEqual(python_job["status"], "completed")
            self.assertEqual(python_job["result"]["outputs"]["result"]["mode"], "manual")
            self.assertEqual(python_job["result"]["outputs"]["result"]["label"], "manual")
            self.assertGreaterEqual(python_job["result"]["executionData"]["itemCount"], 1)
            self.assertEqual(python_job["result"]["items"][0]["json"]["mode"], "manual")
            self.assertEqual(status["mode"], "manual")

    def test_node_retry_is_persisted_and_succeeds_without_fake_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(os.path.join(tmp, "jobs.db"))
            worker = CaldrexaWorker(store=store, work_dir=tmp)
            marker = os.path.join(tmp, "attempt.marker")
            run_id = store.enqueue_pipeline([
                {"id": "probe", "type": "test_retry_probe", "maxTries": 2, "parameters": {"marker": marker}},
            ], [])
            while worker.run_once():
                pass
            status = store.get_run_status(run_id)
            self.assertEqual(status["status"], "completed")
            job = status["jobs"][0]
            self.assertEqual(job["attempt"], 2)
            self.assertTrue(job["result"]["outputs"]["result"]["retried"])

    def test_pause_nodes_are_removed_and_workflow_is_reconnected(self):
        nodes, edges = normalize_workflow(
            [
                {"id": "trigger", "type": "trigger"},
                {"id": "delay", "type": "wait"},
                {"id": "resume", "type": "resume"},
                {"id": "python", "type": "python_process"},
            ],
            [
                {"source": "trigger", "target": "delay"},
                {"source": "delay", "target": "resume"},
                {"source": "resume", "target": "python"},
            ],
        )
        self.assertEqual({node["id"] for node in nodes}, {"trigger", "python"})
        self.assertEqual([(edge["source"], edge["target"]) for edge in edges], [("trigger", "python")])


if __name__ == "__main__":
    unittest.main()
