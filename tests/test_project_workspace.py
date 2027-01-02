# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.
"""Local project files stay separate from the unified workflow execution runtime."""

from __future__ import annotations

import tempfile
import unittest
import os
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import server
from core.project_workspace import ProjectWorkspaceManager


class TestProjectWorkspace(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.pm = ProjectWorkspaceManager(self.tmp_dir.name)

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_project_open_read_write_and_relative_traversal_block(self):
        result = self.pm.open_or_create_project("demo-proj", name="Demo")
        self.assertEqual(result["status"], "success")
        project_path = result["project"]["path"]

        self.pm.write_file(project_path, "src/custom.py", "X = 42\n")
        self.assertEqual(self.pm.read_file(project_path, "src/custom.py"), "X = 42\n")
        with self.assertRaises(PermissionError):
            self.pm.read_file(project_path, "../../outside.txt")
        with self.assertRaises(PermissionError):
            self.pm.write_file(project_path, "../../outside.txt", "unsafe")

    def test_project_file_api_uses_workspace_manager(self):
        with patch.object(server, "project_manager", self.pm), patch.object(
            server, "_require_local_project_workspace"
        ), TestClient(server.app) as client:
            opened = client.post("/api/projects/open", json={"project_dir": "api-project", "name": "API Project"})
            self.assertEqual(opened.status_code, 200)
            project_path = opened.json()["project"]["path"]

            written = client.post(
                "/api/projects/file",
                json={"project_dir": project_path, "rel_path": "src/analysis.py", "content": "VALUE = 7\n"},
            )
            self.assertEqual(written.status_code, 200)
            read = client.get(
                "/api/projects/file",
                params={"project_dir": project_path, "rel_path": "src/analysis.py"},
            )
            self.assertEqual(read.status_code, 200)
            self.assertEqual(read.json()["content"], "VALUE = 7\n")

    def test_project_files_are_blocked_on_hosted_deployments(self):
        with patch.dict(os.environ, {"RENDER": "true", "AUTH_MODE": "local"}), TestClient(server.app) as client:
            calls = (
                client.post("/api/projects/open", json={"project_dir": "hosted"}),
                client.get("/api/projects/files", params={"project_dir": "hosted"}),
                client.get("/api/projects/file", params={"project_dir": "hosted", "rel_path": "secret.txt"}),
                client.post(
                    "/api/projects/file",
                    json={"project_dir": "hosted", "rel_path": "secret.txt", "content": "x"},
                ),
                client.get("/api/projects/dashboard", params={"project_dir": "hosted"}),
                client.get("/api/local/fs/list", params={"path": "C:/"}),
                client.get("/api/local/fs/read", params={"path": "C:/Windows/win.ini"}),
                client.post("/api/local/fs/write", json={"path": "C:/hosted.txt", "content": "x"}),
                client.get("/api/connections/load"),
                client.post("/api/connections/save", json={}),
                client.delete("/api/connections/reset"),
                client.post("/api/connections/test-alert"),
                client.post("/api/connections/test-gee"),
                client.get("/api/secrets"),
                client.post("/api/secrets", json={"name": "HOSTED_TEST", "value": "x"}),
                client.delete("/api/secrets/HOSTED_TEST"),
                client.post("/api/replicate/test"),
                client.post("/api/ai/providers", json={"provider": "openai", "api_key": "x"}),
                client.post("/api/ai/providers/test", json={"provider": "openai"}),
                client.delete("/api/ai/providers/openai"),
                client.post("/api/ai/active", json={"provider": "openai"}),
                client.post("/api/openrouter/config", json={"api_key": "x"}),
                client.post("/api/freellmapi/config", json={"api_key": "x"}),
                client.post("/api/openrouter/test"),
                client.post("/api/freellmapi/test"),
                client.get("/api/system/workspace-dir"),
                client.post("/api/system/workspace-dir", json={"workspace_dir": "C:/hosted"}),
                client.post("/api/system/pick-folder"),
                client.get("/api/system/share-live"),
                client.post("/api/system/share-live", json={"port": 8767}),
                client.post("/api/system/share-stop"),
                client.post("/api/cloud/render/connect", json={"api_key": "x"}),
                client.get("/api/cloud/deploy/status"),
                client.post("/api/cloud/deploy/validate", json={"supabase_project_ref": "abcde"}),
                client.post("/api/cloud/deploy/one-click", json={"project_id": "x"}),
                client.post("/api/cloud/render/provision", json={"api_key": "x"}),
                client.get("/api/supabase/status"),
                client.post("/api/supabase/init"),
            )
        self.assertEqual([response.status_code for response in calls], [403] * 38)

    def test_legacy_swarm_and_unsandboxed_project_test_routes_are_removed(self):
        with TestClient(server.app) as client:
            self.assertEqual(client.get("/api/agents/roster").status_code, 404)
            self.assertEqual(
                client.post(
                    "/api/agents/run-swarm",
                    json={"project_dir": "legacy", "objective": "build a workflow"},
                ).status_code,
                405,
            )
            self.assertEqual(
                client.post("/api/projects/run-tests", json={"project_dir": "legacy"}).status_code,
                405,
            )
            self.assertEqual(client.get("/api/swarm/agents").status_code, 404)
            self.assertEqual(client.get("/api/swarm/logs").status_code, 404)
            self.assertEqual(
                client.post("/api/swarm/dispatch", json={"prompt": "build a workflow"}).status_code,
                405,
            )


if __name__ == "__main__":
    unittest.main()
