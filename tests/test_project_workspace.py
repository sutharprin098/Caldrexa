# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.
"""Local project files stay separate from the unified workflow execution runtime."""

from __future__ import annotations

import tempfile
import unittest
import os
import json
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

    def test_hosted_projects_are_bound_to_signed_account(self):
        from core import dashboard_synthesizer, project_store

        with tempfile.TemporaryDirectory() as projects_root, \
             patch.dict(os.environ, {"RENDER": "true", "CALDREXA_PROJECTS_DIR": projects_root}, clear=False), \
             patch.object(dashboard_synthesizer, "PROJECTS_ROOT", projects_root), \
             patch.object(server, "_desktop_cookie_user", return_value={"email": "owner@example.com"}), \
             TestClient(server.app) as client:
            created = client.post("/api/projects/create", json={"name": "private-work"})
            self.assertEqual(created.status_code, 200, created.text)
            project_id = created.json()["project_id"]
            self.assertEqual(project_store.get_project_owner(project_id), "owner@example.com")
            self.assertEqual(client.get(f"/api/projects/{project_id}/flow").status_code, 200)
            self.assertEqual(len(client.get("/api/projects/list").json()["projects"]), 1)

            with patch.object(server, "_desktop_cookie_user", return_value={"email": "other@example.com"}):
                self.assertEqual(client.get(f"/api/projects/{project_id}/flow").status_code, 404)
                self.assertEqual(client.get("/api/projects/list").json()["projects"], [])
                denied_run = client.post("/api/agent/run", json={"project_id": project_id, "prompt": "inspect private"})
                self.assertEqual(denied_run.status_code, 404)

    def test_hosted_memory_is_scoped_to_owned_projects(self):
        from core import dashboard_synthesizer, project_store
        from core.memory_store import MemoryStore

        with tempfile.TemporaryDirectory() as root:
            projects_root = os.path.join(root, "projects")
            os.makedirs(projects_root)
            memory = MemoryStore(os.path.join(root, "memory.sqlite"))
            with patch.dict(os.environ, {"RENDER": "true", "CALDREXA_PROJECTS_DIR": projects_root}, clear=False), \
                 patch.object(dashboard_synthesizer, "PROJECTS_ROOT", projects_root), \
                 patch.object(server, "memory_store", memory), \
                 patch.object(server, "_desktop_cookie_user", return_value={"email": "owner@example.com"}), \
                 TestClient(server.app) as client:
                created = client.post("/api/projects/create", json={"name": "memory-project"})
                self.assertEqual(created.status_code, 200, created.text)
                project_id = created.json()["project_id"]
                global_id = memory.add_memory("Do not reveal shared legacy memory", project_id=None)
                private_id = memory.add_memory("Private project memory", project_id=project_id)
                visible = client.get("/api/memory", params={"project_id": project_id}).json()["memories"]
                self.assertEqual([item["id"] for item in visible], [private_id])

                with patch.object(server, "_desktop_cookie_user", return_value={"email": "other@example.com"}):
                    self.assertEqual(client.get("/api/memory", params={"project_id": project_id}).status_code, 404)
                    self.assertEqual(client.delete(f"/api/memory/{private_id}").status_code, 404)
                    self.assertEqual(client.delete(f"/api/memory/{global_id}").status_code, 404)

    def test_legacy_owner_migration_previews_and_never_overwrites(self):
        from core.project_store import claim_project_owner, get_project_owner
        from scripts.migrate_project_owners import migrate_project_owners

        with tempfile.TemporaryDirectory() as projects_root, \
             patch.dict(os.environ, {"CALDREXA_PROJECTS_DIR": projects_root}, clear=False):
            os.makedirs(os.path.join(projects_root, "legacy_a"))
            os.makedirs(os.path.join(projects_root, "legacy_b"))
            os.makedirs(os.path.join(projects_root, "legacy_c"))
            marker_c = os.path.join(projects_root, "legacy_c", ".owner.json")
            with open(marker_c, "w", encoding="utf-8") as handle:
                handle.write("{malformed owner marker")
            self.assertTrue(claim_project_owner("legacy_b", "existing@example.com"))

            entries, valid = migrate_project_owners(
                {"legacy_a": "owner@example.com", "legacy_b": "wrong@example.com"},
                projects_root,
                apply=True,
            )
            self.assertFalse(valid)
            self.assertEqual(get_project_owner("legacy_a"), None)
            self.assertEqual(get_project_owner("legacy_b"), "existing@example.com")
            self.assertEqual(entries[0]["status"], "would_assign")
            self.assertEqual(entries[1]["status"], "conflict")

            corrupt_preview, valid = migrate_project_owners({"legacy_c": "owner@example.com"}, projects_root)
            self.assertFalse(valid)
            self.assertEqual(corrupt_preview[0]["status"], "conflict")
            self.assertFalse(claim_project_owner("legacy_c", "owner@example.com"))
            with open(marker_c, "r", encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "{malformed owner marker")

            preview, valid = migrate_project_owners({"legacy_a": "owner@example.com"}, projects_root)
            self.assertTrue(valid)
            self.assertEqual(preview[0]["status"], "would_assign")
            self.assertIsNone(get_project_owner("legacy_a"))
            applied, valid = migrate_project_owners({"legacy_a": "owner@example.com"}, projects_root, apply=True)
            self.assertTrue(valid)
            self.assertEqual(applied[0]["status"], "assigned")
            self.assertEqual(get_project_owner("legacy_a"), "owner@example.com")

    def test_legacy_owner_mapping_template_lists_unowned_ids_without_assigning_or_overwriting(self):
        from core.project_store import claim_project_owner
        from scripts.migrate_project_owners import export_owner_mapping_template, main

        with tempfile.TemporaryDirectory() as projects_root, \
             patch.dict(os.environ, {"CALDREXA_PROJECTS_DIR": projects_root}, clear=False):
            os.makedirs(os.path.join(projects_root, "legacy_a"))
            os.makedirs(os.path.join(projects_root, "legacy_b"))
            self.assertTrue(claim_project_owner("legacy_b", "existing@example.com"))

            mapping = export_owner_mapping_template(projects_root)
            self.assertEqual(mapping, {"legacy_a": ""})
            self.assertFalse(os.path.exists(os.path.join(projects_root, "legacy_a", ".owner.json")))

            output = os.path.join(projects_root, "verified-owner-map.json")
            self.assertEqual(main(["--export-template", output, "--projects-root", projects_root]), 0)
            with open(output, "r", encoding="utf-8") as handle:
                self.assertEqual(json.load(handle), {"legacy_a": ""})

            with open(output, "w", encoding="utf-8") as handle:
                handle.write("keep this reviewed mapping")
            self.assertEqual(main(["--export-template", output, "--projects-root", projects_root]), 2)
            with open(output, "r", encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "keep this reviewed mapping")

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
