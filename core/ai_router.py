# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import json
import os
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Dict, List, Any, Optional

from core import ai_providers as providers
from core.freellmapi_client import FreeLLMAPIClient
from core.secrets_vault import get_secret

_AI_REQUEST_CONTEXT: ContextVar[Any] = ContextVar("caldrexa_ai_request_context", default=None)


class AIRouterClient:
    DEFAULT_MODEL = "qwen2.5-coder:3b"

    RECOMMENDED_MODELS = [
        {"id": "qwen2.5-coder:3b", "name": "Ollama Qwen 2.5 Coder 3B (Local)", "is_free": True},
        {"id": "qwen2.5-coder:7b", "name": "Ollama Qwen 2.5 Coder 7B (Local)", "is_free": True},
    ]

    def __init__(self):
        self.freellmapi = FreeLLMAPIClient()
        self.model = self.freellmapi.model or self.DEFAULT_MODEL

    @contextmanager
    def bind_request(self, request):
        """Bind one incoming request to AI calls made in its worker thread."""
        token = _AI_REQUEST_CONTEXT.set(request)
        try:
            yield
        finally:
            _AI_REQUEST_CONTEXT.reset(token)

    def save_config(self, api_key: str, model: str):
        self.freellmapi.save_config(api_key, model)
        self.model = self.freellmapi.model or self.DEFAULT_MODEL

    def _resolve_user_provider(self, model: Optional[str] = None):
        requested = (model or "").strip()
        prefix, separator, name = requested.partition(":")
        if separator and prefix.lower() in providers.PROVIDERS:
            return prefix.lower(), name.strip() or None
        active = (get_secret("ACTIVE_AI_PROVIDER") or "").strip().lower()
        candidates = dict.fromkeys([active, "freellmapi", "anthropic", *providers.PROVIDERS])
        for provider in candidates:
            if provider not in providers.PROVIDERS:
                continue
            if provider == "freellmapi":
                configured = self.freellmapi.is_configured()
            else:
                key = providers.PROVIDERS[provider]["key"]
                configured = get_secret(key) or os.environ.get(key)
            if configured:
                return provider, (None if requested in ("", "auto") else requested)
        return None, None

    def is_configured(self) -> bool:
        p_name, _ = self._resolve_user_provider()
        # An OpenRouter key alone must not silently enable a potentially paid
        # fallback. OpenRouter is only available when a caller explicitly asks
        # for a free model in chat_completion.
        return bool(p_name) or bool(providers.local_ollama_model())

    def get_masked_key(self) -> str:
        return self.freellmapi.get_masked_key()

    def test_connection(self) -> Dict[str, Any]:
        try:
            provider, model = self._resolve_user_provider()
            messages = [{"role": "user", "content": "Reply with OK only."}]
            if provider:
                result = providers.test_provider_connection(provider, model)
                if result.get("status") == "ok":
                    result.update(status="success", preview=result.get("reply"), message=f"Connected to {provider}")
                return result
            reply = providers.ollama_chat_completion(messages, max_tokens=10)
            provider = "Ollama"
            return {"status": "success", "provider": provider, "message": f"Connected to {provider}", "preview": reply}
        except Exception as e:
            return {
                "status": "error",
                "model": self.model,
                "message": str(e)
            }

    def chat_completion(self, messages: List[Dict[str, str]], model: Optional[str] = None, max_tokens: int = 2000, temperature: float = 0.2) -> str:
        request = _AI_REQUEST_CONTEXT.get()
        if os.environ.get("AUTH_MODE", "").strip().lower() == "supabase":
            if request is None:
                raise RuntimeError("Authenticated provider gateway request context is required in Supabase mode")
            # The Studio stream worker carries the signed user's request in a
            # context-local binding. Keep every model call on that request's
            # encrypted, authenticated free-only provider gateway path.
            from backend.server import _openrouter_chat_completion
            return _openrouter_chat_completion(
                messages, model=model, max_tokens=max_tokens,
                temperature=temperature, request=request,
            )
        errors: List[str] = []
        requested_model = (model or "").strip().lower()
        is_openrouter_model = requested_model.startswith("openrouter/")
        explicit_free_openrouter = is_openrouter_model and (
            requested_model.endswith(":free") or requested_model == "openrouter/free"
        )
        if is_openrouter_model:
            if not explicit_free_openrouter:
                raise RuntimeError("Only explicitly selected free OpenRouter models are allowed.")
            if providers.openrouter_key():
                try:
                    return providers.openrouter_chat_completion(messages, model=model, max_tokens=max_tokens, temperature=temperature)
                except Exception as exc:
                    errors.append(f"OpenRouter free model: {exc}")
            if self.freellmapi.is_configured():
                try:
                    return self.freellmapi.chat_completion(messages, max_tokens=max_tokens, temperature=temperature)
                except Exception as exc:
                    errors.append(f"FreeLLMAPI: {exc}")
            if providers.local_ollama_model():
                try:
                    return providers.ollama_chat_completion(messages, max_tokens=max_tokens, temperature=temperature)
                except Exception as exc:
                    errors.append(f"Ollama: {exc}")
            raise RuntimeError("; ".join(errors) if errors else "No free AI provider is available.")
        user_prov, user_model = self._resolve_user_provider(model)
        if user_prov:
            try:
                return providers.chat(user_prov, messages, model=user_model, max_tokens=max_tokens, temperature=temperature)
            except Exception as exc:
                errors.append(f"{user_prov}: {exc}")
        if user_prov != "freellmapi" and self.freellmapi.is_configured():
            try:
                return self.freellmapi.chat_completion(messages, model=model, max_tokens=max_tokens, temperature=temperature)
            except Exception as exc:
                errors.append(f"FreeLLMAPI: {exc}")
        if providers.local_ollama_model():
            try:
                return providers.ollama_chat_completion(messages, max_tokens=max_tokens, temperature=temperature)
            except Exception as exc:
                errors.append(f"Ollama: {exc}")
        raise RuntimeError("; ".join(errors) if errors else "No AI provider is available.")

    def chat_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        model: Optional[str] = None,
        max_tokens: int = 1800,
        temperature: float = 0.1,
    ) -> Dict[str, Any]:
        """Provider-agnostic structured tool-calling via JSON action protocol.

        Works uniformly across OpenRouter, FreeLLMAPI, OpenAI, Anthropic,
        Gemini, and Ollama without brittle per-provider tool-schema drift.
        """
        from core.structured_ai import parse_json_document

        tool_lines = [
            f"- {t['name']}: {t.get('description', '')} | args={json.dumps(t.get('parameters', {}))}"
            for t in (tools or [])
        ]
        protocol = (
            "You are operating inside a structured tool-calling loop. "
            "Respond with ONE JSON object ONLY (no prose outside JSON):\n"
            '  {"thought": "brief reasoning", "action": "tool_call", "tool": "<tool_name>", "args": { ... }}\n'
            "OR when ready to reply to the user with completed verified work or a clarification question:\n"
            '  {"thought": "brief reasoning", "action": "final", "status": "completed|needs_clarification|blocked", "reply": "...", "summary": "..."}\n\n'
            "Available tools:\n" + "\n".join(tool_lines)
        )
        full_msgs = [{"role": "system", "content": protocol}] + [
            {"role": str(m.get("role", "user")), "content": str(m.get("content", ""))}
            for m in messages
        ]
        raw = self.chat_completion(full_msgs, model=model, max_tokens=max_tokens, temperature=temperature)
        try:
            parsed = parse_json_document(raw)
        except Exception:
            return {"thought": "", "action": "final", "status": "completed", "reply": raw, "raw": raw}
        if not isinstance(parsed, dict):
            return {"thought": "", "action": "final", "status": "completed", "reply": raw, "raw": raw}
        if parsed.get("action") == "tool_call" and parsed.get("tool"):
            return {
                "thought": str(parsed.get("thought") or ""),
                "action": "tool_call",
                "tool": str(parsed["tool"]),
                "args": parsed.get("args") if isinstance(parsed.get("args"), dict) else {},
                "raw": raw,
            }
        return {
            "thought": str(parsed.get("thought") or ""),
            "action": "final",
            "status": str(parsed.get("status") or "completed"),
            "reply": str(parsed.get("reply") or parsed.get("summary") or raw),
            "summary": str(parsed.get("summary") or ""),
            "data": parsed.get("data"),
            "raw": raw,
        }

    def fetch_available_models(self) -> List[Dict[str, Any]]:
        provider, _ = self._resolve_user_provider()
        if provider == "freellmapi":
            return self.freellmapi.fetch_available_models()
        if provider:
            return [{"id": model, "name": model} for model in providers.PROVIDERS[provider]["models"]]
        return providers.openrouter_models() or self.RECOMMENDED_MODELS
