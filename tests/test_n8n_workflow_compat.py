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

    def test_wait_state_is_durable_and_resume_runs_downstream(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(os.path.join(tmp, "jobs.db"))
            worker = CaldrexaWorker(store=store, work_dir=tmp)
            nodes = [
                {"id": "trigger", "type": "trigger", "parameters": {"mode": "manual"}},
                {"id": "approval", "type": "wait", "parameters": {"wait_mode": "delay", "wait_seconds": 0.01}},
                {"id": "python", "type": "python_process", "parameters": {"code": "def run(inputs, config, ctx):\n    return {'outputs': {'result': {'continued': True}}}"}},
            ]
            edges = [
                {"source": "trigger", "target": "approval", "sourceHandle": "event", "targetHandle": "data"},
                {"source": "approval", "target": "python", "sourceHandle": "result", "targetHandle": "data"},
            ]
            run_id = store.enqueue_pipeline(nodes, edges)
            self.assertTrue(worker.run_once())
            self.assertTrue(worker.run_once())
            waiting = store.get_run_status(run_id)
            self.assertEqual(waiting["status"], "waiting")
            wait_job = next(job for job in waiting["jobs"] if job["node_id"] == "approval")
            self.assertEqual(wait_job["status"], "waiting")
            time.sleep(0.03)
            while worker.run_once():
                pass
            completed = store.get_run_status(run_id)
            self.assertEqual(completed["status"], "completed")
            downstream = next(job for job in completed["jobs"] if job["node_id"] == "python")
            self.assertTrue(downstream["result"]["outputs"]["result"]["continued"])

    def test_delay_wait_auto_resumes_from_persistent_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(os.path.join(tmp, "jobs.db"))
            worker = CaldrexaWorker(store=store, work_dir=tmp)
            nodes = [
                {"id": "trigger", "type": "trigger", "parameters": {"mode": "manual"}},
                {"id": "delay", "type": "wait", "parameters": {"wait_mode": "delay", "wait_seconds": 0.01}},
            ]
            edges = [{"source": "trigger", "target": "delay", "sourceHandle": "event", "targetHandle": "data"}]
            run_id = store.enqueue_pipeline(nodes, edges)
            worker.run_once()
            worker.run_once()
            self.assertEqual(store.get_run_status(run_id)["status"], "waiting")
            time.sleep(0.03)
            while worker.run_once():
                pass
            status = store.get_run_status(run_id)
            self.assertEqual(status["status"], "completed")
            self.assertEqual(next(job for job in status["jobs"] if job["node_id"] == "delay")["status"], "completed")


if __name__ == "__main__":
    unittest.main()
