import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import server
from core.cloud_deployer import _static_dashboard_html, one_click_deploy, validate_credentials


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


if __name__ == "__main__":
    unittest.main()
