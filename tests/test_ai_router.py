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


def test_openrouter_is_not_used_as_automatic_fallback(monkeypatch):
    router = AIRouterClient()
    monkeypatch.setattr("core.ai_router.get_secret", lambda key: None)
    monkeypatch.setattr(router.freellmapi, "is_configured", lambda: True)
    monkeypatch.setattr(ai_providers, "openrouter_key", lambda: "configured")
    monkeypatch.setattr(ai_providers, "chat", Mock(side_effect=TimeoutError("local timeout")))
    paid_fallback = Mock(side_effect=AssertionError("OpenRouter fallback must not run"))
    monkeypatch.setattr(ai_providers, "openrouter_chat_completion", paid_fallback)
    monkeypatch.setattr(ai_providers, "local_ollama_model", lambda: None)

    try:
        router.chat_completion([{"role": "user", "content": "hello"}])
    except RuntimeError as exc:
        assert "local timeout" in str(exc)
    else:
        raise AssertionError("expected provider error")
    paid_fallback.assert_not_called()


def test_explicit_free_openrouter_model_is_allowed(monkeypatch):
    router = AIRouterClient()
    monkeypatch.setattr("core.ai_router.get_secret", lambda key: None)
    monkeypatch.setattr(router.freellmapi, "is_configured", lambda: False)
    monkeypatch.setattr(ai_providers, "openrouter_key", lambda: "configured")
    free_route = Mock(return_value="free reply")
    monkeypatch.setattr(ai_providers, "openrouter_chat_completion", free_route)

    assert router.chat_completion([{"role": "user", "content": "hello"}], model="openrouter/free") == "free reply"
    free_route.assert_called_once()


def test_explicit_paid_openrouter_model_is_rejected(monkeypatch):
    router = AIRouterClient()
    monkeypatch.setattr("core.ai_router.get_secret", lambda key: None)
    paid_route = Mock(side_effect=AssertionError("paid model must not run"))
    monkeypatch.setattr(ai_providers, "openrouter_chat_completion", paid_route)

    try:
        router.chat_completion([{"role": "user", "content": "hello"}], model="openrouter/some-paid-model")
    except RuntimeError as exc:
        assert "Only explicitly selected free" in str(exc)
    else:
        raise AssertionError("paid OpenRouter model should be rejected")
    paid_route.assert_not_called()


def test_explicit_free_openrouter_failure_falls_back_only_to_local_provider(monkeypatch):
    router = AIRouterClient()
    monkeypatch.setattr("core.ai_router.get_secret", lambda key: None)
    monkeypatch.setattr(router.freellmapi, "is_configured", lambda: False)
    monkeypatch.setattr(ai_providers, "openrouter_key", lambda: "configured")
    monkeypatch.setattr(
        ai_providers,
        "openrouter_chat_completion",
        Mock(side_effect=TimeoutError("free endpoint unavailable")),
    )
    monkeypatch.setattr(ai_providers, "local_ollama_model", lambda: "qwen2.5-coder:3b")
    local = Mock(return_value="local reply")
    monkeypatch.setattr(ai_providers, "ollama_chat_completion", local)

    assert router.chat_completion([{"role": "user", "content": "hello"}], model="openrouter/free") == "local reply"
    local.assert_called_once()


def test_request_bound_router_uses_authenticated_free_gateway(monkeypatch):
    router = AIRouterClient()
    request = object()
    gateway = Mock(return_value='{"action":"final","reply":"gateway reply"}')
    monkeypatch.setenv("AUTH_MODE", "supabase")
    monkeypatch.setattr("backend.server._openrouter_chat_completion", gateway)

    with router.bind_request(request):
        # Downstream synthesizers and repair helpers construct their own
        # AIRouterClient instance; they must inherit this request's context.
        result = AIRouterClient().chat_with_tools(
            [{"role": "user", "content": "Create a workflow"}],
            [],
            model="openrouter/free",
        )

    assert result["reply"] == "gateway reply"
    gateway.assert_called_once()
    assert gateway.call_args.kwargs["request"] is request
    assert gateway.call_args.kwargs["model"] == "openrouter/free"
    from core.ai_router import _AI_REQUEST_CONTEXT
    assert _AI_REQUEST_CONTEXT.get() is None


def test_supabase_mode_rejects_unbound_router_calls(monkeypatch):
    router = AIRouterClient()
    monkeypatch.setenv("AUTH_MODE", "supabase")
    monkeypatch.setattr(router.freellmapi, "is_configured", lambda: True)
    try:
        router.chat_completion([{"role": "user", "content": "hello"}])
    except RuntimeError as exc:
        assert "gateway request context is required" in str(exc)
    else:
        raise AssertionError("Supabase mode must not fall back to a local provider without request context")
