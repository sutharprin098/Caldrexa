# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import io
import json
import unittest
import urllib.error
from unittest.mock import patch

from core import supabase_schema


class _FakeResponse:
    def __init__(self, body: str, status: int = 200):
        self._body = body.encode("utf-8")
        self.status = status

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestSupabaseSchema(unittest.TestCase):
    def test_sql_file_contains_all_required_tables_and_reload(self):
        sql = supabase_schema.get_schema_sql().lower()
        for table in supabase_schema.REQUIRED_TABLES:
            self.assertIn(f"create table if not exists public.{table}", sql)
        self.assertIn("create table if not exists public.caldrexa_deployment_snapshots", sql)
        self.assertIn("notify pgrst, 'reload schema'", sql)

    def test_ensure_supabase_schema_runs_management_api_when_configured(self):
        with patch("urllib.request.urlopen", return_value=_FakeResponse("[]", 200)) as mock_open:
            res = supabase_schema.ensure_supabase_schema(
                access_token="sbp_test_token",
                project_ref="proj123",
                force=True,
            )
        self.assertEqual(res["status"], "ready")
        self.assertEqual(res["project_ref"], "proj123")
        req = mock_open.call_args.args[0]
        self.assertIn("/v1/projects/proj123/database/query", req.full_url)

    def test_ensure_supabase_schema_reports_needs_token_on_401(self):
        err = urllib.error.HTTPError(
            "https://api.supabase.com/v1/projects/proj123/database/query",
            401,
            "Unauthorized",
            {},
            io.BytesIO(b'{"message":"Invalid access token"}'),
        )
        with patch("urllib.request.urlopen", side_effect=err):
            res = supabase_schema.ensure_supabase_schema(
                access_token="sbp_expired",
                project_ref="proj123",
                force=True,
            )
        self.assertEqual(res["status"], "needs_token")
        self.assertEqual(res["http_status"], 401)

    def test_check_supabase_tables_detects_pgrst205(self):
        def fake_open(req, timeout=5):
            if "caldrexa_users" in req.full_url:
                return _FakeResponse("[]", 200)
            raise urllib.error.HTTPError(
                req.full_url,
                404,
                "Not Found",
                {},
                io.BytesIO(json.dumps({"code": "PGRST205"}).encode("utf-8")),
            )

        with patch("urllib.request.urlopen", side_effect=fake_open):
            res = supabase_schema.check_supabase_tables(
                supabase_url="https://example.supabase.co",
                supabase_key="sb_secret_test",
            )
        self.assertTrue(res["configured"])
        self.assertFalse(res["ready"])
        self.assertIn("caldrexa_users", res["present"])
        self.assertIn("caldrexa_user_telemetry", res["missing"])


if __name__ == "__main__":
    unittest.main()
