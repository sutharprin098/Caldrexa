# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import server
from core.cloud_deployer import CloudDeploymentError, ensure_supabase_runtime, validate_credentials
from core.nodes.base import ExecutionContext
from core.nodes.pipeline_nodes import SupabaseDatabaseNode


class TestCloudDeployer(unittest.TestCase):
    def test_provider_validation_uses_render_and_supabase_apis(self):
        with patch(
            "core.cloud_deployer._json_request",
            side_effect=[[{"owner": {"id": "owner_demo", "name": "Demo"}}], {"id": "ref", "name": "Demo DB", "region": "ap-south-1"}],
        ) as request:
            result = validate_credentials(
                render_api_key="render-key",
                supabase_access_token="supabase-token",
                supabase_project_ref="abcde",
            )
        self.assertTrue(result["render"]["connected"])
        self.assertEqual(result["supabase"]["project"]["name"], "Demo DB")
        self.assertEqual(request.call_count, 2)

    def test_validate_route_rejects_missing_provider_credentials(self):
        client = TestClient(server.app)
        with patch("backend.server._require_local_project_workspace"):
            response = client.post("/api/cloud/deploy/validate", json={"supabase_project_ref": "abcde"})
        self.assertEqual(response.status_code, 400)

    def test_publish_route_returns_render_web_and_worker_steps(self):
        client = TestClient(server.app)
        with patch("core.cloud_deployer.validate_credentials", return_value={"render": {"connected": True}, "supabase": {"connected": True}}), \
             patch("core.cloud_deployer.ensure_supabase_runtime", return_value={"sql": {"connected": True}, "storage": {"bucket": "caldrexa-exports"}}), \
             patch("backend.server.api_provision_render_service", return_value={"status": "creating", "service_url": "https://caldrexa-cloud.onrender.com", "worker_id": "wrk_demo"}), \
             patch("core.secrets_vault.set_secret"), \
             patch("backend.server._require_local_project_workspace"):
            response = client.post("/api/cloud/deploy/one-click", json={
                "project_id": "abc",
                "render_api_key": "render-key",
                "supabase_access_token": "supabase-key",
                "supabase_project_ref": "abcde",
            })
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["render"]["worker_id"], "wrk_demo")
        self.assertEqual(body["steps"][1]["status"], "completed")

    def test_supabase_runtime_provisions_sql_table_and_private_bucket(self):
        with patch("core.cloud_deployer._run_supabase_sql") as sql, patch(
            "core.cloud_deployer._json_request", return_value={"id": "caldrexa-exports", "public": False}
        ) as request:
            result = ensure_supabase_runtime(
                project_ref="abcde",
                management_token="management-token",
                project_url="https://abcde.supabase.co",
                service_role_key="service-role-token",
            )
        self.assertTrue(result["sql"]["connected"])
        self.assertEqual(result["storage"]["bucket"], "caldrexa-exports")
        sql.assert_called_once()
        request.assert_called_once()
        self.assertNotIn("service-role-token", str(result))

    def test_supabase_node_runs_sql_through_management_api(self):
        node = SupabaseDatabaseNode()
        ctx = ExecutionContext("job", "run", "supabase", tempfile.gettempdir())
        with patch("core.cloud_deployer._run_supabase_sql", return_value={"rows": [{"ok": 1}]}):
            result = node.run({}, {
                "supabase_access_token": "sbp-test",
                "supabase_project_ref": "abcde",
                "sql": "select 1 as ok;",
            }, ctx)
        self.assertEqual(result.status, "success")
        self.assertEqual(result.outputs["result"]["provider"], "supabase")
        self.assertNotIn("sbp-test", str(result.outputs))

    def test_node_catalog_has_no_vercel_node(self):
        from core.nodes.base import NodeRegistry
        NodeRegistry.load_builtins()
        self.assertIsNone(NodeRegistry.get("vercel_deploy"))
        self.assertNotIn("vercel_deploy", {item["node_type"] for item in NodeRegistry.get_catalog()})


if __name__ == "__main__":
    unittest.main()
