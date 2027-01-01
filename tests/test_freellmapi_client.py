# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import json
import os
import unittest
from unittest.mock import patch

from core.freellmapi_client import FreeLLMAPIClient


class _Response:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.payload


class TestFreeLLMAPIClient(unittest.TestCase):
    def test_default_timeout_covers_slow_local_model_and_respects_cap(self):
        client = FreeLLMAPIClient()
        with patch.dict(os.environ, {"FREELLMAPI_TIMEOUT": "invalid"}):
            self.assertEqual(client._timeout(), 120.0)
        with patch.dict(os.environ, {"FREELLMAPI_TIMEOUT": "900"}):
            self.assertEqual(client._timeout(), 600.0)

    def test_chat_completion_uses_openai_compatible_local_gateway(self):
        responses = [
            {"choices": [{"message": {"content": "local reply"}}]},
        ]

        def fake_urlopen(request, timeout):
            self.assertEqual(request.full_url, "http://127.0.0.1:31415/v1/chat/completions")
            self.assertEqual(request.get_header("Authorization"), "Bearer test-key")
            payload = json.loads(request.data.decode("utf-8"))
            self.assertEqual(payload["model"], "auto")
            self.assertEqual(payload["messages"][0]["content"], "hello")
            return _Response(responses.pop(0))

        with patch.dict(os.environ, {
            "FREELLMAPI_ENABLED": "true",
            "FREELLMAPI_API_KEY": "test-key",
            "FREELLMAPI_BASE_URL": "http://127.0.0.1:31415/v1",
            "FREELLMAPI_MODEL": "auto",
        }, clear=False), patch("urllib.request.urlopen", side_effect=fake_urlopen):
            client = FreeLLMAPIClient()
            self.assertEqual(client.chat_completion([{"role": "user", "content": "hello"}], max_tokens=20), "local reply")

    def test_chat_completion_passes_optional_json_response_format(self):
        def fake_urlopen(request, timeout):
            payload = json.loads(request.data.decode("utf-8"))
            self.assertEqual(payload["response_format"], {"type": "json_object"})
            return _Response({"choices": [{"message": {"content": '{"ok":true}'}}]})

        with patch.dict(os.environ, {"FREELLMAPI_ENABLED": "true", "FREELLMAPI_API_KEY": "test-key"}, clear=False), patch(
            "urllib.request.urlopen", side_effect=fake_urlopen
        ):
            result = FreeLLMAPIClient().chat_completion(
                [{"role": "user", "content": "Return JSON"}], response_format={"type": "json_object"}
            )
        self.assertEqual(result, '{"ok":true}')

    def test_models_are_normalized(self):
        with patch.dict(os.environ, {"FREELLMAPI_API_KEY": "test-key"}, clear=False), patch(
            "urllib.request.urlopen",
            return_value=_Response({"data": [{"id": "auto"}, {"id": "model:free", "name": "Free Model"}]}),
        ):
            models = FreeLLMAPIClient().fetch_available_models()
            self.assertEqual([model["id"] for model in models], ["auto", "model:free"])
            self.assertTrue(all(model["is_free"] for model in models))

    def test_provider_timeout_is_normalized_as_truthful_failure(self):
        with patch.dict(os.environ, {"FREELLMAPI_API_KEY": "test-key"}, clear=False), patch(
            "urllib.request.urlopen", side_effect=TimeoutError("gateway timed out")
        ):
            with self.assertRaisesRegex(RuntimeError, "request failed"):
                FreeLLMAPIClient().chat_completion([{"role": "user", "content": "hello"}], max_tokens=8)


if __name__ == "__main__":
    unittest.main()
