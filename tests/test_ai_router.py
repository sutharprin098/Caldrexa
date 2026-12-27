# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
from unittest.mock import Mock

from core import ai_providers
from core.ai_router import AIRouterClient


def test_active_provider_controls_chat_connection_and_model_list(monkeypatch):
    router = AIRouterClient()
    secrets = {"ACTIVE_AI_PROVIDER": "gemini", "GEMINI_API_KEY": "test"}
    monkeypatch.setattr("core.ai_router.get_secret", secrets.get)
    monkeypatch.setattr(router.freellmapi, "is_configured", lambda: True)
    chat = Mock(return_value="OK")
    monkeypatch.setattr(ai_providers, "chat", chat)
    messages = [{"role": "user", "content": "Hi"}]
    assert router.chat_completion(messages, model="openai:test-model") == "OK"
    chat.assert_called_once_with("openai", messages, model="test-model", max_tokens=2000, temperature=0.2)
    assert router.test_connection()["provider"] == "gemini"
    assert chat.call_args.args[0] == "gemini"
    assert [row["id"] for row in router.fetch_available_models()] == ai_providers.PROVIDERS["gemini"]["models"]
