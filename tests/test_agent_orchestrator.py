# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient
from core.agent_orchestrator import ProjectWorkspaceManager, MultiAgentOrchestrator, AGENT_ROSTER
from backend.server import app


class TestCaldrexaMultiAgentSystem(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.pm = ProjectWorkspaceManager(self.tmp_dir.name)
        self.orchestrator = MultiAgentOrchestrator(self.pm)
        self.client = TestClient(app)

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_agent_roster_has_five_specialized_agents(self):
        self.assertEqual(len(AGENT_ROSTER), 5)
        ids = {a["id"] for a in AGENT_ROSTER}
        self.assertEqual(ids, {
            "architect_agent",
            "connector_agent",
            "trainer_agent",
            "ui_synthesizer_agent",
            "qa_verifier_agent",
        })

    def test_project_open_read_write_and_path_traversal_block(self):
        res = self.pm.open_or_create_project("demo-proj", name="Demo")
        self.assertEqual(res["status"], "success")
        proj_path = res["project"]["path"]

        self.pm.write_file(proj_path, "src/custom.py", "X = 42\n")
        content = self.pm.read_file(proj_path, "src/custom.py")
        self.assertEqual(content, "X = 42\n")

        with self.assertRaises(PermissionError):
            self.pm.read_file(proj_path, "../../etc/passwd")

    def test_multi_agent_swarm_builds_and_passes_project_tests(self):
        res = self.orchestrator.run_swarm(
            "glof-bnn-test",
            "Build GLOF Bayesian Neural Network precursor tracker for Gepang Gath",
            custom_api_url="https://api.open-meteo.com/v1/forecast"
        )
        self.assertEqual(res["status"], "ready_to_deploy")
        self.assertTrue(res["test_result"]["passed"])
        rel_paths = {f["rel_path"] for f in res["files"]}
        self.assertIn("src/pipeline.py", rel_paths)
        self.assertIn("src/connectors.py", rel_paths)
        self.assertIn("models/trainer.py", rel_paths)
        self.assertIn("pages/dashboard.html", rel_paths)
        self.assertIn("tests/test_pipeline.py", rel_paths)

    def test_api_endpoints_end_to_end(self):
        roster_resp = self.client.get("/api/agents/roster")
        self.assertEqual(roster_resp.status_code, 200)
        self.assertEqual(len(roster_resp.json()["agents"]), 5)

        swarm_resp = self.client.post("/api/agents/run-swarm", json={
            "project_dir": os.path.join(self.tmp_dir.name, "api-proj"),
            "objective": "Himalayan GLOF hazard tracking"
        })
        self.assertEqual(swarm_resp.status_code, 200)
        body = swarm_resp.json()
        self.assertEqual(body["status"], "ready_to_deploy")
        self.assertTrue(body["test_result"]["passed"])

        dash_resp = self.client.get("/api/projects/dashboard", params={
            "project_dir": body["project"]["path"]
        })
        self.assertEqual(dash_resp.status_code, 200)
        self.assertIn("Live Dashboard", dash_resp.text)


if __name__ == "__main__":
    unittest.main()
