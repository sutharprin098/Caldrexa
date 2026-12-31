# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import os
import json
import tempfile
import unittest
from unittest.mock import patch

from core.api_client import ApiRequestError, CircuitBreaker, CircuitOpenError, extract_path, request_bytes, request_json, validate_url
from core.code_sandbox import CodePolicyError, validate_user_code
from core.dynamic_compiler import DynamicCompilerEngine
from core.nodes.base import ExecutionContext
from core.nodes.pipeline_nodes import HttpRequestNode
from core import secrets_vault
from fastapi.testclient import TestClient
from backend import server


class TestSecureApiPipeline(unittest.TestCase):
    def test_bounded_binary_download_keeps_pdf_bytes_and_content_type(self):
        import urllib.parse

        class Response:
            status = 200
            headers = {"Content-Length": "4", "Content-Type": "application/pdf"}
            def __init__(self): self.sent = False
            def read(self, size):
                if self.sent: return b""
                self.sent = True
                return b"%PDF"
            def getcode(self): return self.status
            def close(self): pass

        opener = type("Opener", (), {"open": lambda self, request, timeout: Response()})()
        with patch("core.api_client.validate_url", return_value=urllib.parse.urlparse("https://arxiv.org/pdf/1234.5678")), \
             patch("core.api_client.urllib.request.build_opener", return_value=opener):
            result = request_bytes("https://arxiv.org/pdf/1234.5678", max_response_bytes=1024)
        self.assertEqual(result["data"], b"%PDF")
        self.assertEqual(result["content_type"], "application/pdf")
        self.assertEqual(result["bytes"], 4)

    def test_user_code_policy_rejects_process_and_destructive_calls(self):
        with self.assertRaises(CodePolicyError):
            validate_user_code("import subprocess\nsubprocess.run(['whoami'])")
        with self.assertRaises(CodePolicyError):
            validate_user_code("import os\nos.remove('/tmp/output')")
        validate_user_code("import json\nprint(json.dumps({'ok': True}))")

    def test_circuit_breaker_opens_after_repeated_failures_and_resets(self):
        breaker = CircuitBreaker(threshold=2, cooldown_seconds=0.05)
        breaker.failure()
        breaker.failure()
        self.assertEqual(breaker.state, "open")
        with self.assertRaises(CircuitOpenError):
            breaker.before_call()
        import time
        time.sleep(0.15)
        breaker.before_call()
        breaker.success()
        self.assertEqual(breaker.state, "closed")

    def test_provider_connection_failures_trip_circuit_and_stop_calls(self):
        breaker = CircuitBreaker(threshold=2, cooldown_seconds=1)
        opener = type("FailingOpener", (), {"open": lambda self, request, timeout: (_ for _ in ()).throw(OSError("provider offline"))})()
        with patch("core.api_client.validate_url", return_value=__import__("urllib.parse", fromlist=["urlparse"]).urlparse("https://provider.example/data")), patch("core.api_client.urllib.request.build_opener", return_value=opener):
            with self.assertRaises(ApiRequestError):
                request_json("https://provider.example/data", retries=0, circuit_breaker=breaker)
            with self.assertRaises(ApiRequestError):
                request_json("https://provider.example/data", retries=0, circuit_breaker=breaker)
            self.assertEqual(breaker.state, "open")
            with self.assertRaises(CircuitOpenError):
                request_json("https://provider.example/data", retries=0, circuit_breaker=breaker)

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

    def test_explicit_api_prompt_becomes_editable_api_node_without_plaintext_query_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.multiple(
                secrets_vault,
                DATA_DIR=tmp,
                VAULT_FILE=os.path.join(tmp, "vault.json"),
                KEY_FILE=os.path.join(tmp, "key"),
            ):
                compiler = DynamicCompilerEngine()
                prompt = "Build an API workflow from https://example.com/events?api_key=super-secret-value"
                urls = compiler._extract_explicit_api_urls(prompt)
                self.assertEqual(len(urls), 1)
                safe = compiler.sanitize_prompt_for_storage(prompt)
                self.assertNotIn("super-secret-value", safe)
                self.assertIn("{{API_URL_", safe)
                self.assertEqual(len(compiler._extract_explicit_api_urls(safe)), 1)
                protected = compiler._protect_api_url(urls[0])
                self.assertIn("{{API_URL_", protected)
                secret_name = "API_URL_" + safe.split("{{API_URL_")[1].split("}}", 1)[0]
                self.assertEqual(secrets_vault.get_secret(secret_name), "super-secret-value")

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

    def test_workflow_persistence_replaces_plaintext_api_headers(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.multiple(
                secrets_vault,
                DATA_DIR=tmp,
                VAULT_FILE=os.path.join(tmp, "vault.json"),
                KEY_FILE=os.path.join(tmp, "key"),
            ):
                flow = {"nodes": [{
                    "id": "api",
                    "type": "api_request",
                    "data": {"node_type": "api_request", "config": {
                        "url": "https://example.com/data?token=query-secret",
                        "headers_json": '{"Authorization":"Bearer header-secret"}',
                    }},
                }]}
                safe = secrets_vault.protect_workflow_secrets(flow)
                encoded = json.dumps(safe)
                self.assertNotIn("query-secret", encoded)
                self.assertNotIn("header-secret", encoded)
                self.assertIn("{{API_QUERY_", encoded)
                self.assertIn("{{API_HEADER_", encoded)

    def test_configured_api_token_protects_cloud_routes(self):
        client = TestClient(server.app)
        with patch.dict(os.environ, {"CALDREXA_API_TOKEN": "test-api-token"}, clear=False):
            self.assertEqual(client.get("/api/nodes/catalog").status_code, 401)
            response = client.get("/api/nodes/catalog", headers={"Authorization": "Bearer test-api-token"})
            self.assertEqual(response.status_code, 200)

    def test_isolated_package_worker_requires_its_private_token(self):
        from package_worker import app as package_worker_app
        client = TestClient(package_worker_app)
        with patch.dict(os.environ, {"CALDREXA_PACKAGE_WORKER_TOKEN": "worker-token"}, clear=False):
            self.assertEqual(client.get("/health").status_code, 200)
            self.assertEqual(client.get("/install/unknown").status_code, 401)
            self.assertEqual(
                client.get("/install/unknown", headers={"X-Caldrexa-Worker-Token": "worker-token"}).status_code,
                404,
            )


if __name__ == "__main__":
    unittest.main()
