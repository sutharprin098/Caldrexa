import os
import tempfile
import unittest

from core.nodes.base import BaseNode, ExecutionContext, NodeResult, NodePort, PortType, register_node
from core.queue.job_store import JobStore
from core.queue.worker import CaldrexaWorker
from core.workflow_model import normalize_workflow, resolve_expression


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


if __name__ == "__main__":
    unittest.main()
