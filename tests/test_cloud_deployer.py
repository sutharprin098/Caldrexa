import os
import io
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import server
from core.cloud_deployer import _static_dashboard_html, _upload_vercel_file, one_click_deploy, validate_credentials, CloudDeploymentError
from core.nodes.base import ExecutionContext
from core.nodes.pipeline_nodes import SupabaseDatabaseNode, VercelDeployNode


class TestCloudDeployer(unittest.TestCase):
    def test_static_dashboard_runtime_contains_snapshot_and_no_provider_token(self):
        html = _static_dashboard_html(
            "abc",
            "<html><head></head><body><h1>Dashboard</h1></body></html>",
            {"title": "Live", "metrics": {"items": 3}},
            "deployment-key",
        )
        self.assertIn("caldrexa-cloud-static-runtime", html)
        self.assertIn('"items": 3', html)
        self.assertIn("deployment-key", html)
        self.assertNotIn("SUPABASE_SERVICE_ROLE_KEY", html)

    def test_provider_validation_uses_both_provider_apis(self):
        with patch(
            "core.cloud_deployer._json_request",
            side_effect=[{"user": {"username": "demo"}}, {"id": "ref", "name": "Demo DB", "region": "ap-south-1"}],
        ) as request:
            result = validate_credentials(
                vercel_token="vercel-token",
                supabase_access_token="supabase-token",
                supabase_project_ref="abcde",
            )
        self.assertTrue(result["vercel"]["connected"])
        self.assertEqual(result["supabase"]["project"]["name"], "Demo DB")
        self.assertEqual(request.call_count, 2)

    def test_one_click_deploy_persists_snapshot_then_creates_vercel_deployment(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "dashboard"), exist_ok=True)
            with open(os.path.join(tmp, "dashboard", "index.html"), "w", encoding="utf-8") as handle:
                handle.write("<html><head></head><body>Map</body></html>")
            with patch("core.cloud_deployer.get_project_root", return_value=tmp), \
                 patch("core.cloud_deployer.load_project_flow", return_value={"flow_title": "Demo"}), \
                 patch("core.cloud_deployer.load_project_live", return_value={"metrics": {"count": 2}}), \
                 patch("core.cloud_deployer.validate_credentials", return_value={"supabase": {"project": {"name": "Demo"}}}), \
                 patch("core.cloud_deployer._ensure_snapshot_table") as ensure_table, \
                 patch("core.cloud_deployer._save_snapshot") as save_snapshot, \
                 patch("core.cloud_deployer._upload_vercel_file", return_value="digest"), \
                 patch("core.cloud_deployer._create_vercel_deployment", return_value={"url": "https://demo.vercel.app", "id": "dpl_demo"}):
                result = one_click_deploy(
                    project_id="abc",
                    vercel_token="vercel-token",
                    supabase_access_token="supabase-token",
                    supabase_project_ref="abcde",
                )
            self.assertEqual(result["status"], "deployed")
            self.assertEqual(result["vercel"]["url"], "https://demo.vercel.app")
            ensure_table.assert_called_once()
            save_snapshot.assert_called_once()

    def test_validate_route_rejects_missing_provider_credentials(self):
        client = TestClient(server.app)
        response = client.post("/api/cloud/deploy/validate", json={"supabase_project_ref": "abcde"})
        self.assertEqual(response.status_code, 400)

    def test_supabase_node_runs_sql_through_management_api(self):
        node = SupabaseDatabaseNode()
        ctx = ExecutionContext("job", "run", "supabase", tempfile.gettempdir())
        with patch("core.cloud_deployer._run_supabase_sql", return_value={"rows": [{"ok": 1}]}):
            result = node.run({}, {
                "supabase_access_token": "sbp-test",
                "supabase_project_ref": "abcde",
                "operation": "run_sql",
                "sql": "select 1 as ok;",
            }, ctx)
        self.assertEqual(result.status, "success")
        self.assertEqual(result.outputs["result"]["provider"], "supabase")
        self.assertNotIn("sbp-test", str(result.outputs))

    def test_vercel_node_deploys_through_shared_provider_helper(self):
        node = VercelDeployNode()
        ctx = ExecutionContext("job", "run", "vercel", tempfile.gettempdir(), metadata={"project_id": "abc"})
        with patch("core.cloud_deployer.deploy_static_dashboard", return_value={"status": "deployed", "vercel": {"url": "https://demo.vercel.app"}}) as deploy, \
             patch("core.secrets_vault.get_secret", side_effect=lambda name: "vercel-test" if name == "VERCEL_ACCESS_TOKEN" else ""):
            result = node.run({}, {"project_id": "abc"}, ctx)
        self.assertEqual(result.status, "success")
        deploy.assert_called_once()
        self.assertEqual(result.outputs["result"]["vercel"]["url"], "https://demo.vercel.app")

    def test_vercel_upload_routes_team_scoped_tokens_to_team_endpoint(self):
        response = type("Response", (), {"status": 200, "read": lambda self: b"{}", "__enter__": lambda self: self, "__exit__": lambda self, *args: None})()
        with patch("core.cloud_deployer.urllib.request.urlopen", return_value=response) as urlopen:
            digest = _upload_vercel_file("vercel-token", "index.html", b"<html></html>", team_id="team_demo")
        request = urlopen.call_args.args[0]
        self.assertIn("teamId=team_demo", request.full_url)
        self.assertTrue(digest)

    def test_vercel_forbidden_upload_returns_actionable_permission_error(self):
        error = urllib.error.HTTPError(
            "https://api.vercel.com/v2/files", 403, "Forbidden", {},
            io.BytesIO(b'{"error":{"code":"forbidden","resource":"fileUpload"}}'),
        )
        with patch("core.cloud_deployer.urllib.request.urlopen", side_effect=error):
            with self.assertRaisesRegex(CloudDeploymentError, "deployment/file-upload permission"):
                _upload_vercel_file("restricted-token", "index.html", b"content")

    def test_vercel_api_key_error_identifies_non_deployment_credential(self):
        error = urllib.error.HTTPError(
            "https://api.vercel.com/v2/files", 403, "Forbidden", {},
            io.BytesIO(b'{"error":{"code":"forbidden","resource":"fileUpload"}}'),
        )
        with patch("core.cloud_deployer.urllib.request.urlopen", side_effect=error):
            with self.assertRaisesRegex(CloudDeploymentError, "vck_ credential.*vcp_ Personal Access Token"):
                _upload_vercel_file("vck_restricted", "index.html", b"content")


if __name__ == "__main__":
    unittest.main()
