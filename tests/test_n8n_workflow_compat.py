# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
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
    def test_invalid_explicit_bbox_is_rejected_instead_of_defaulted(self):
        with self.assertRaisesRegex(ValueError, "Invalid bounding box"):
            DynamicCompilerEngine()._select_data_source_and_bbox("Fetch weather with bbox 999,999,999,999")

    def test_invalid_bbox_is_reported_as_client_error_over_http(self):
        from fastapi.testclient import TestClient
        from backend.server import app

        response = TestClient(app).post("/api/synthesize/flow", json={"prompt": "Fetch weather with bbox 999,999,999,999"})
        self.assertEqual(response.status_code, 422)
        self.assertIn("Invalid bounding box", response.json()["detail"])

    def test_incomplete_explicit_node_count_blocks_chat_auto_execution(self):
        from fastapi.testclient import TestClient
        from backend.server import app

        mock_plan = {
            "title": "Delhi Weather Workflow",
            "location_name": "Delhi",
            "bbox": "77.0,28.4,77.4,28.8",
            "requires_location": True,
            "source_type": "open_meteo",
            "collection": "forecast",
            "needs_trigger": True,
            "needs_python": False,
            "needs_dashboard": True,
        }
        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict(os.environ, {"CALDREXA_PROJECTS_DIR": tmp}), \
             patch("core.ai_router.AIRouterClient.is_configured", return_value=False), \
             patch.object(DynamicCompilerEngine, "_research_online_context", return_value=""), \
             patch.object(DynamicCompilerEngine, "_ai_plan_open_request", return_value=mock_plan), \
             patch("core.python_packages.ensure_workflow_packages", return_value=[]) as install_packages:
            response = TestClient(app).post("/api/chat/message", json={
                "message": "Build a 25-node weather workflow in Delhi", "mode": "action",
            })
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertFalse(body["auto_execute"])
        self.assertFalse(body["flow"]["execution_plan"]["canExecute"])
        self.assertIn("Requested 25 nodes", body["reply"])
        install_packages.assert_not_called()

    def test_incomplete_node_count_remains_blocked_after_followup_edit(self):
        from fastapi.testclient import TestClient
        from backend.server import app
        from core.project_store import save_project_flow, load_project_flow

        nodes = [{"id": "python", "type": "python_process", "position": {"x": 100, "y": 100}, "data": {"title": "Python", "config": {}}}]
        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict(os.environ, {"CALDREXA_PROJECTS_DIR": tmp}), \
             patch("core.ai_router.AIRouterClient.is_configured", return_value=False):
            save_project_flow("qa_count", {"flow_title": "QA", "prompt": "Build a 25-node workflow", "nodes": nodes, "edges": []})
            response = TestClient(app).post("/api/chat/message", json={
                "message": "Move the Python node to the right side", "mode": "action", "project_id": "qa_count",
                "current_nodes": nodes, "current_edges": [],
            })
            persisted = load_project_flow("qa_count")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertFalse(body["auto_execute"])
        self.assertFalse(body["flow"]["execution_plan"]["canExecute"])
        self.assertEqual(persisted["prompt"], "Build a 25-node workflow")

    def test_relative_local_path_is_preserved_including_when_missing(self):
        result = DynamicCompilerEngine._extract_local_files_and_bbox("Load data/storage/does_not_exist_999.geojson")
        self.assertEqual(result["paths"], ["data/storage/does_not_exist_999.geojson"])

    def test_local_filename_does_not_create_osm_feed_and_path_reaches_node(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict(os.environ, {"CALDREXA_PROJECTS_DIR": tmp}), \
             patch.object(DynamicCompilerEngine, "_research_online_context", return_value=""), \
             patch.object(DynamicCompilerEngine, "_ai_plan_open_request", return_value=None), \
             patch("core.ai_router.AIRouterClient.is_configured", return_value=False):
            flow = DynamicCompilerEngine().synthesize_flow("Load local building data/storage/openstreetmap_latest.geojson and show a dashboard")
        local = [node for node in flow["nodes"] if node["type"] == "data" and node["data"]["config"].get("adapter") == "local"]
        self.assertEqual(len(local), 1)
        self.assertEqual(local[0]["data"]["config"]["file_path"], "data/storage/openstreetmap_latest.geojson")
        self.assertFalse(any(node.get("data", {}).get("config", {}).get("source") == "openstreetmap" for node in flow["nodes"]))
        self.assertTrue(any(edge["source"] == local[0]["id"] for edge in flow["edges"]))

    def test_alert_threshold_is_preserved_for_creation_and_modification(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict(os.environ, {"CALDREXA_PROJECTS_DIR": tmp}), \
             patch.object(DynamicCompilerEngine, "_research_online_context", return_value=""), \
             patch("core.ai_router.AIRouterClient.is_configured", return_value=False):
            compiler = DynamicCompilerEngine()
            # Offline planner without verifiable input must refuse rather than invent templates.
            with patch.object(compiler, "_ai_plan_open_request", return_value=None):
                with self.assertRaises(RuntimeError):
                    compiler.synthesize_flow("Monitor NDVI in Delhi and alert when mean NDVI is below 0.25")
            mock_plan = {
                "title": "Delhi NDVI Monitor",
                "location_name": "Delhi",
                "bbox": "77.0,28.4,77.4,28.8",
                "requires_location": True,
                "source_type": "planetary_computer",
                "collection": "sentinel-2-l2a",
                "needs_trigger": False,
                "needs_python": True,
                "needs_dashboard": False,
                "needs_alert": True,
                "output_schema": ["mean_ndvi"],
            }
            with patch.object(compiler, "_ai_plan_open_request", return_value=mock_plan):
                flow = compiler.synthesize_flow("Monitor NDVI in Delhi and alert when mean NDVI is below 0.25")
            alert = next(node for node in flow["nodes"] if node["type"] == "output" and node["data"]["config"].get("output_mode") == "alert")
            self.assertEqual({k: alert["data"]["config"][k] for k in ("condition", "metric_key", "threshold")},
                             {"condition": "lt", "metric_key": "mean_ndvi", "threshold": 0.25})
            nodes = [{"id": "p", "type": "python_process", "data": {"title": "NDVI", "config": {}}}]
            edited = compiler.modify_flow(nodes, [], "Add an alert when mean NDVI is at least 0.25")
            alert = next(node for node in edited["nodes"] if node["type"] == "output" and node["data"]["config"].get("output_mode") == "alert")
            self.assertEqual(alert["type"], "output")

    def test_alert_comparisons_respect_inclusive_boundaries(self):
        from core.nodes.pipeline_nodes import AlertNode
        ctx = ExecutionContext("job", "run", "node", os.getcwd())
        for condition, expected in (("gt", False), ("gte", True), ("lt", False), ("lte", True)):
            with self.subTest(condition=condition):
                result = AlertNode().run({"result": {"metrics": {"mean_ndvi": 0.25}}},
                                         {"condition": condition, "metric_key": "mean_ndvi", "threshold": 0.25}, ctx)
                self.assertEqual(result.outputs["alert"]["triggered"], expected)
        with self.assertRaisesRegex(ValueError, "Alert metric 'mean_ndvi' is missing"):
            AlertNode().run({"result": {"metrics": {}}},
                            {"condition": "gt", "metric_key": "mean_ndvi", "threshold": 0.25}, ctx)

    def test_alert_uses_its_own_threshold_not_an_earlier_filter(self):
        parsed = DynamicCompilerEngine._parse_alert_threshold(
            "Fetch earthquakes with magnitude >= 4.5 and alert when mean NDVI < 0.25",
            available_metrics=["mean_ndvi", "magnitude"],
        )
        self.assertEqual(parsed, {"condition": "lt", "metric_key": "mean_ndvi", "threshold": 0.25})
        with self.assertRaises(ValueError):
            DynamicCompilerEngine._parse_alert_threshold("Alert when unknown index exceeds 3")

    def test_synthesized_condition_preserves_direction_and_missing_metric_fails(self):
        from core.nodes.pipeline_nodes import ConditionBranchNode
        mock_plan = {
            "title": "Delhi Earthquakes Condition",
            "location_name": "Delhi",
            "bbox": "77.0,28.4,77.4,28.8",
            "requires_location": True,
            "source_type": "usgs_feeds",
            "collection": "bbox_query",
            "needs_trigger": False,
            "needs_python": False,
            "needs_condition": True,
            "needs_alert": True,
            "needs_dashboard": False,
            "output_schema": ["max_magnitude"],
        }
        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict(os.environ, {"CALDREXA_PROJECTS_DIR": tmp}), \
             patch.object(DynamicCompilerEngine, "_research_online_context", return_value=""), \
             patch.object(DynamicCompilerEngine, "_ai_plan_open_request", return_value=mock_plan), \
             patch("core.ai_router.AIRouterClient.is_configured", return_value=False):
            flow = DynamicCompilerEngine().synthesize_flow("Monitor earthquakes in Delhi and if max_magnitude <= 4.5 then alert")
        cond_node = next((node for node in flow["nodes"] if node["type"] == "logic" and node["data"]["config"].get("operation") == "condition"), None)
        self.assertIsNotNone(cond_node)
        config = cond_node["data"]["config"]
        ctx = ExecutionContext("job", "run", "node", os.getcwd())
        node = ConditionBranchNode()
        self.assertIn("true_out", node.run({"data": {"metrics": {"max_magnitude": 4.5}}}, config, ctx).outputs)
        self.assertIn("false_out", node.run({"data": {"metrics": {"max_magnitude": 5}}}, config, ctx).outputs)
        with self.assertRaises(KeyError):
            node.run({"data": {"metrics": {}}}, config, ctx)

    def test_condition_and_alert_branch_runs_through_queue_at_threshold(self):
        from core.nodes.base import NodeRegistry

        code = "def run(inputs, config, ctx):\n    return {'metrics': {'mean_ndvi': 0.25}}\n"
        nodes = [
            {"id": "p", "type": "python_process", "data": {"config": {"code": code}}},
            {"id": "if", "type": "condition_if", "data": {"config": {"preset": "Custom expression", "expression": "float(metrics['mean_ndvi']) >= 0.25"}}},
            {"id": "alert", "type": "alert", "data": {"config": {"condition": "gte", "metric_key": "mean_ndvi", "threshold": 0.25}}},
            {"id": "other", "type": "python_process", "data": {"config": {"code": code}}},
        ]
        edges = [
            {"source": "p", "target": "if", "sourceHandle": "result", "targetHandle": "data"},
            {"source": "if", "target": "alert", "sourceHandle": "true_out", "targetHandle": "result"},
            {"source": "if", "target": "other", "sourceHandle": "false_out", "targetHandle": "data"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            NodeRegistry.load_builtins()
            store = JobStore(os.path.join(tmp, "jobs.db"))
            run_id = store.enqueue_pipeline(nodes, edges)
            worker = CaldrexaWorker(store=store, work_dir=tmp)
            while worker.run_once():
                pass
            run = store.get_run_status(run_id)
        self.assertEqual(run["status"], "completed")
        jobs = {job["node_id"]: job for job in run["jobs"]}
        self.assertTrue(jobs["alert"]["result"]["outputs"]["alert"]["triggered"])
        self.assertEqual(jobs["other"]["result"]["status"], "skipped")

    def test_synthesized_local_file_executes_through_queue(self):
        import json
        from core.nodes.base import NodeRegistry

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "buildings.geojson")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"type": "FeatureCollection", "features": [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [77.1, 28.6]}, "properties": {"name": "observed"}}]}, handle)
            with patch.dict(os.environ, {"CALDREXA_PROJECTS_DIR": os.path.join(tmp, "projects")}), \
                 patch.object(DynamicCompilerEngine, "_research_online_context", return_value=""), \
                 patch.object(DynamicCompilerEngine, "_ai_plan_open_request", return_value=None), \
                 patch("core.ai_router.AIRouterClient.is_configured", return_value=False):
                flow = DynamicCompilerEngine().synthesize_flow(f"Load local building footprints from {path} in Delhi")
                NodeRegistry.load_builtins()
                store = JobStore(os.path.join(tmp, "jobs.db"))
                run_id = store.enqueue_pipeline(flow["nodes"], flow["edges"])
                worker = CaldrexaWorker(store=store, work_dir=tmp)
                while worker.run_once():
                    pass
                run = store.get_run_status(run_id)
            self.assertEqual(run["status"], "completed")
            local_job = next(job for job in run["jobs"] if job["node_type"] == "data")
            self.assertEqual(local_job["status"], "completed")
            self.assertEqual(local_job["result"]["outputs"]["data"]["geojson"]["features"][0]["properties"]["name"], "observed")

    def test_queue_database_can_be_isolated_per_server(self):
        with tempfile.TemporaryDirectory() as tmp:
            isolated = os.path.join(tmp, "isolated.db")
            explicit = os.path.join(tmp, "explicit.db")
            with patch.dict(os.environ, {"CALDREXA_JOB_DB_PATH": isolated}):
                self.assertEqual(JobStore().db_path, isolated)
                self.assertEqual(JobStore(explicit).db_path, explicit)

    def test_ai_compiler_never_synthesizes_human_approval_gate(self):
        mock_plan = {
            "title": "Delhi Weather Analysis Dashboard",
            "location_name": "Delhi",
            "bbox": "77.0,28.4,77.4,28.8",
            "requires_location": True,
            "source_type": "open_meteo",
            "collection": "forecast",
            "needs_trigger": False,
            "needs_python": True,
            "needs_dashboard": True,
        }
        with patch("core.ai_router.AIRouterClient.is_configured", return_value=False), \
             patch.object(DynamicCompilerEngine, "_ai_plan_open_request", return_value=mock_plan):
            flow = DynamicCompilerEngine().synthesize_flow("Fetch Delhi weather, analyze it, wait for human approval, then show dashboard")
        node_types = [node["type"] for node in flow["nodes"]]
        self.assertNotIn("human_approval", node_types)
        self.assertIn("output", node_types)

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
        with patch("core.ai_router.AIRouterClient.is_configured", return_value=False), \
             patch("core.dashboard_synthesizer.update_project_dashboard", return_value={}):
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
        with patch("core.ai_router.AIRouterClient.is_configured", return_value=False):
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

    def test_removing_alert_does_not_create_a_replacement(self):
        nodes = [
            {"id": "python", "type": "python_process", "data": {"title": "Analysis", "config": {}}},
            {"id": "alert", "type": "alert", "data": {"title": "Alert", "config": {}}},
        ]
        edited = DynamicCompilerEngine().modify_flow(nodes, [], "Delete the Alert node")
        self.assertEqual([node["id"] for node in edited["nodes"]], ["python"])

    def test_removing_missing_ai_prompt_preserves_dashboard_and_edges(self):
        nodes = [
            {"id": "python", "type": "python_process", "data": {"title": "Geospatial & AI Python", "config": {}}},
            {"id": "dashboard", "type": "output_dashboard", "data": {"title": "Output Dashboard", "config": {}}},
        ]
        edges = [{"source": "python", "target": "dashboard", "sourceHandle": "result", "targetHandle": "result"}]
        with patch("core.ai_router.AIRouterClient.is_configured", return_value=False):
            edited = DynamicCompilerEngine().modify_flow(
                nodes, edges, "Delete the AI / LLM Prompt node and reconnect Geospatial & AI Python directly to Output Dashboard."
            )
        self.assertEqual(edited["nodes"], nodes)
        self.assertEqual(edited["edges"], edges)
        self.assertIn("no matching node", edited["summary"])

    def test_missing_node_edit_does_not_auto_execute_workflow_over_http(self):
        from fastapi.testclient import TestClient
        from backend.server import app

        nodes = [
            {"id": "python", "type": "python_process", "data": {"title": "Geospatial & AI Python", "config": {}}},
            {"id": "dashboard", "type": "output_dashboard", "data": {"title": "Output Dashboard", "config": {}}},
        ]
        edges = [{"source": "python", "target": "dashboard", "sourceHandle": "result", "targetHandle": "result"}]
        with patch("core.ai_router.AIRouterClient.is_configured", return_value=False):
            response = TestClient(app).post("/api/chat/message", json={
                "message": "Delete the AI / LLM Prompt node and reconnect Geospatial & AI Python directly to Output Dashboard.",
                "mode": "action", "project_id": "qa_noop", "current_nodes": nodes, "current_edges": edges,
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["action"], "no_op")
        self.assertFalse(response.json()["auto_execute"])
        self.assertIn("no matching node", response.json()["reply"])

    def test_removing_intermediate_node_preserves_external_port_handles(self):
        nodes = [
            {"id": "python", "type": "python_process", "data": {"title": "Analysis", "config": {}}},
            {"id": "prompt", "type": "ai_prompt", "data": {"title": "AI / LLM Prompt", "config": {}}},
            {"id": "dashboard", "type": "output_dashboard", "data": {"title": "Output Dashboard", "config": {}}},
        ]
        edges = [
            {"source": "python", "target": "prompt", "sourceHandle": "result", "targetHandle": "data"},
            {"source": "prompt", "target": "dashboard", "sourceHandle": "result", "targetHandle": "result"},
        ]
        edited = DynamicCompilerEngine().modify_flow(nodes, edges, "Delete the AI / LLM Prompt node")
        self.assertEqual(len(edited["edges"]), 1)
        edge = edited["edges"][0]
        self.assertEqual((edge["source"], edge["sourceHandle"], edge["target"], edge["targetHandle"]),
                         ("python", "result", "dashboard", "result"))

    def test_removing_multiple_nodes_does_not_cross_connect_unrelated_branches(self):
        nodes = [
            {"id": name, "type": "alert" if name.startswith("alert") else "python_process",
             "data": {"title": name, "config": {}}}
            for name in ("source_a", "source_b", "alert_a", "alert_b", "sink_a", "sink_b")
        ]
        edges = [
            {"source": "source_a", "target": "alert_a", "sourceHandle": "result", "targetHandle": "data"},
            {"source": "alert_a", "target": "sink_a", "sourceHandle": "result", "targetHandle": "data"},
            {"source": "source_b", "target": "alert_b", "sourceHandle": "result", "targetHandle": "data"},
            {"source": "alert_b", "target": "sink_b", "sourceHandle": "result", "targetHandle": "data"},
        ]
        # This test covers the deterministic graph-splicing fallback. Keep an
        # available live/native LLM from reinterpreting the edit under test.
        with patch.object(DynamicCompilerEngine, "_native_agent_enabled", return_value=False), \
             patch("core.ai_router.AIRouterClient.is_configured", return_value=False):
            edited = DynamicCompilerEngine().modify_flow(nodes, edges, "Delete alert nodes")
        self.assertEqual({(edge["source"], edge["target"]) for edge in edited["edges"]},
                         {("source_a", "sink_a"), ("source_b", "sink_b")})

    def test_add_ai_prompt_after_named_node_inserts_it_into_live_path(self):
        nodes = [
            {"id": "python", "type": "python_process", "position": {"x": 100, "y": 100}, "data": {"title": "Geospatial & AI Python", "config": {}}},
            {"id": "dashboard", "type": "output_dashboard", "data": {"title": "Output Dashboard", "config": {}}},
        ]
        edges = [{"source": "python", "target": "dashboard", "sourceHandle": "result", "targetHandle": "result"}]
        with patch("core.ai_router.AIRouterClient.is_configured", return_value=False):
            edited = DynamicCompilerEngine().modify_flow(nodes, edges, "Add an AI / LLM Prompt node after Geospatial & AI Python to summarize the top 3 at-risk hospitals.")
        ai_node = next(node for node in edited["nodes"] if node["type"] == "processing" and node["data"]["config"].get("engine") == "ai_llm")
        self.assertIn("top 3 at-risk hospitals", ai_node["data"]["config"]["user_prompt"])
        self.assertEqual({(edge["source"], edge["target"]) for edge in edited["edges"]},
                         {("python", ai_node["id"]), (ai_node["id"], "dashboard")})
        self.assertEqual(next(node for node in edited["nodes"] if node["id"] == "python")["position"], {"x": 100, "y": 100})

    def test_add_ai_prompt_after_missing_node_does_not_guess(self):
        nodes = [{"id": "python", "type": "python_process", "data": {"title": "Analysis", "config": {}}}]
        edited = DynamicCompilerEngine().modify_flow(nodes, [], "Add an AI / LLM Prompt node after Missing Analysis to summarize the input")
        self.assertEqual(edited["nodes"], nodes)
        self.assertIn("not added", edited["summary"])

    def test_named_insertion_anchor_stops_at_sentence_punctuation(self):
        nodes = [{"id": "python", "type": "python_process", "data": {"title": "Analysis", "config": {}}}]
        with patch.object(DynamicCompilerEngine, "_native_agent_enabled", return_value=False), \
             patch("core.ai_router.AIRouterClient.is_configured", return_value=False):
            edited = DynamicCompilerEngine().modify_flow(
                nodes, [], "Add an AI / LLM Prompt node after Analysis. Configure it to summarize the input."
            )
        self.assertEqual(len(edited["nodes"]), 2)
        self.assertEqual(edited["nodes"][0]["id"], "python")
        self.assertEqual(edited["edges"][0]["source"], "python")

    def test_chat_action_inserts_ai_prompt_on_requested_path(self):
        from fastapi.testclient import TestClient
        from backend.server import app

        nodes = [
            {"id": "python", "type": "python_process", "data": {"title": "Geospatial & AI Python", "config": {}}},
            {"id": "dashboard", "type": "output_dashboard", "data": {"title": "Output Dashboard", "config": {}}},
        ]
        edges = [{"source": "python", "target": "dashboard", "sourceHandle": "result", "targetHandle": "result"}]
        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict(os.environ, {"CALDREXA_PROJECTS_DIR": tmp}), \
             patch("core.ai_router.AIRouterClient.is_configured", return_value=False), \
             TestClient(app) as client:
            response = client.post("/api/chat/message", json={
                "message": "Add an AI / LLM Prompt node after Geospatial & AI Python to summarize the top 3 at-risk hospitals.",
                "mode": "action", "project_id": "qa_add_prompt", "current_nodes": nodes, "current_edges": edges,
            })
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["action"], "synthesize_flow")
        ai_node = next(node for node in data["flow"]["nodes"] if node["type"] == "processing" and node["data"]["config"].get("engine") == "ai_llm")
        self.assertEqual({(edge["source"], edge["target"]) for edge in data["flow"]["edges"]},
                         {("python", ai_node["id"]), (ai_node["id"], "dashboard")})

    def test_unrecognized_edit_does_not_insert_unrelated_processing(self):
        nodes = [{"id": "python", "type": "python_process", "data": {"title": "Analysis", "config": {}}}]
        with patch("core.ai_router.AIRouterClient.is_configured", return_value=False):
            edited = DynamicCompilerEngine().modify_flow(nodes, [], "Apply an unsupported arbitrary transformation")
        self.assertEqual(edited["nodes"], nodes)
        self.assertEqual(edited["edges"], [])
        self.assertIn("could not apply", edited["summary"])

    def test_multi_source_prompt_creates_real_fan_in_and_source_specific_bboxes(self):
        from unittest.mock import patch
        import core.dashboard_synthesizer as dashboard_synthesizer

        prompt = "Monitor earthquakes in Nepal and weather in Delhi and combine both into a dashboard"
        with patch("core.ai_router.AIRouterClient.is_configured", return_value=False), \
             patch.object(DynamicCompilerEngine, "_ai_plan_open_request", return_value=None):
            with self.assertRaises(RuntimeError):
                DynamicCompilerEngine().synthesize_flow(prompt)
        mock_plan = {
            "title": "Nepal Earthquakes & Delhi Weather",
            "location_name": "South Asia",
            "bbox": "77.10,27.60,85.40,28.70",
            "requires_location": True,
            "source_type": "usgs_feeds",
            "sources": [
                {"source_type": "open_meteo", "collection": "forecast", "label": "Delhi Weather", "bbox": "77.10,28.50,77.35,28.75"},
                {"source_type": "usgs_feeds", "collection": "bbox_query", "label": "Nepal Earthquakes", "bbox": "85.20,27.60,85.45,27.85"},
            ],
            "needs_trigger": False,
            "needs_python": True,
            "needs_dashboard": True,
        }
        with patch("core.ai_router.AIRouterClient.is_configured", return_value=False), \
             patch.object(DynamicCompilerEngine, "_ai_plan_open_request", return_value=mock_plan), \
             patch.object(dashboard_synthesizer, "synthesize_project_dashboard", return_value={}):
            flow = DynamicCompilerEngine().synthesize_flow(prompt)

        sources = [node for node in flow["nodes"] if node["type"] == "data"]
        self.assertEqual({node["data"]["config"]["source"] for node in sources}, {"open_meteo", "usgs_feeds"})
        weather = next(node for node in sources if node["data"]["config"]["source"] == "open_meteo")
        usgs = next(node for node in sources if node["data"]["config"]["source"] == "usgs_feeds")
        self.assertIn("77.10,28.50", weather["data"]["config"]["bbox"])
        self.assertIn("85.20,27.60", usgs["data"]["config"]["bbox"])
        python_node = next(node for node in flow["nodes"] if node["type"] == "processing")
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

    def test_custom_python_is_not_bypassed_by_builtin_analysis(self):
        from core.nodes.pipeline_nodes import PythonProcessNode

        ctx = ExecutionContext("job", "run", "node", os.getcwd())
        for analysis in ("multi_source", "ndvi"):
            for code in (
                'def run (inputs, config, ctx):\n    return {"marker": "custom run"}',
                'def main():\n    return {"marker": "custom main"}',
                'result = {"marker": "custom script"}',
            ):
                with self.subTest(analysis=analysis, code=code):
                    result = PythonProcessNode().run({}, {"analysis": analysis, "code": code}, ctx)
                    self.assertTrue(result.outputs["result"]["marker"].startswith("custom "))

    def test_aircraft_prompt_uses_authenticated_sam3_node_not_generic_get(self):
        from core.nodes.base import NodeRegistry

        NodeRegistry.load_builtins()
        catalog = {entry["node_type"]: entry for entry in NodeRegistry.get_catalog(include_extended=True)}
        self.assertNotIn("replicate_sam3", catalog)
        self.assertIn("external_model", catalog["processing"]["capabilities"])
        # Verify offline compiler does not synthesize hardcoded airport/aircraft templates.
        with patch("core.ai_router.AIRouterClient.is_configured", return_value=False), \
             patch.object(DynamicCompilerEngine, "_ai_plan_open_request", return_value=None):
            flow = DynamicCompilerEngine().synthesize_flow(
                "Build a civilian airport aircraft segmentation workflow using Replicate SAM3 API https://replicate.com/mattsays/sam3-image"
            )
        self.assertNotIn("replicate_sam3", [node["type"] for node in flow["nodes"]])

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

        from core.nodes.engines import ExternalModelEngine
        with patch("core.secrets_vault.get_secret", return_value="r8_test_token"), \
                patch.object(ExternalModelEngine, "request_replicate", return_value={"id": "acct_1", "username": "tester"}), \
                patch("backend.server._require_local_project_workspace"):
            response = TestClient(app).post("/api/replicate/test")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "connected")
        self.assertNotIn("r8_test_token", response.text)

    def test_normalize_removes_old_approval_and_reconnects_flow(self):
        nodes, edges = normalize_workflow(
            [
                {"id": "source", "type": "trigger"},
                {"id": "approval", "type": "human_approval"},
                {"id": "legacy", "type": "db_query"},
                {"id": "dashboard", "type": "output_dashboard"},
            ],
            [
                {"source": "source", "target": "approval"},
                {"source": "approval", "target": "legacy"},
                {"source": "legacy", "target": "dashboard"},
            ],
        )
        self.assertEqual({node["id"] for node in nodes}, {"source", "approval", "dashboard"})
        self.assertEqual([(edge["source"], edge["target"]) for edge in edges], [("source", "approval"), ("approval", "dashboard")])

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
        self.assertEqual(nodes[1]["type"], "data")
        self.assertEqual(nodes[1]["data"]["config"]["adapter"], "api")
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
        # Queue-backed wait nodes are preserved while obsolete resume aliases are removed and reconnected.
        self.assertEqual({node["id"] for node in nodes}, {"trigger", "delay", "python"})
        self.assertEqual([(edge["source"], edge["target"]) for edge in edges], [("trigger", "delay"), ("delay", "python")])


if __name__ == "__main__":
    unittest.main()
