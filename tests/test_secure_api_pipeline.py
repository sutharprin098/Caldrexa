import os
import tempfile
import unittest
from unittest.mock import patch

from core.api_client import ApiRequestError, extract_path, validate_url
from core.nodes.base import ExecutionContext
from core.nodes.pipeline_nodes import HttpRequestNode
from core import secrets_vault


class TestSecureApiPipeline(unittest.TestCase):
    def test_private_api_hosts_are_denied_by_default(self):
        with patch.dict(os.environ, {"CALDREXA_ALLOW_PRIVATE_API_HOSTS": "false"}, clear=False):
            with self.assertRaisesRegex(ApiRequestError, "private or reserved"):
                validate_url("http://127.0.0.1:8765/api")

    def test_explicit_host_allowlist_allows_internal_api(self):
        with patch.dict(os.environ, {"CALDREXA_API_HOST_ALLOWLIST": "127.0.0.1"}, clear=False):
            self.assertEqual(validate_url("http://127.0.0.1:8765/api").hostname, "127.0.0.1")

    def test_response_path_is_data_only(self):
        self.assertEqual(extract_path({"hourly": {"temperature": [21, 22]}}, "hourly.temperature.1"), 22)
        self.assertIsNone(extract_path({"hourly": {}}, "hourly.temperature"))

    def test_api_node_is_a_first_class_catalog_node_and_maps_real_response(self):
        fake_response = {
            "status_code": 200,
            "content_type": "application/json",
            "data": {"items": [{"id": 1}], "next": None},
            "bytes": 42,
            "url": "https://example.com/data",
        }
        ctx = ExecutionContext("job", "run", "api", tempfile.gettempdir())
        with patch("core.api_client.request_json", return_value=fake_response) as request:
            result = HttpRequestNode().run({}, {
                "api_preset": "Custom URL (use Endpoint URL)",
                "url": "https://example.com/data",
                "method": "GET",
                "headers_json": "{}",
                "query_params_json": '{"region":"Delhi"}',
                "response_path": "items",
                "retries": 0,
            }, ctx)
        self.assertEqual(result.status, "success")
        self.assertEqual(result.outputs["result"]["items"][0]["id"], 1)
        request.assert_called_once()
        self.assertIn("region=Delhi", request.call_args.args[0])

    def test_vault_new_writes_use_authenticated_aes_gcm(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.multiple(
                secrets_vault,
                DATA_DIR=tmp,
                VAULT_FILE=os.path.join(tmp, "vault.json"),
                KEY_FILE=os.path.join(tmp, "key"),
            ):
                secrets_vault.set_secret("weather_key", "secret-value")
                raw = open(secrets_vault.VAULT_FILE, encoding="utf-8").read()
                self.assertIn("v2.", raw)
                self.assertEqual(secrets_vault.get_secret("WEATHER_KEY"), "secret-value")


if __name__ == "__main__":
    unittest.main()
