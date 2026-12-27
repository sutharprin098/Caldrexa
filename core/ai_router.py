# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import os
from typing import Dict, List, Any, Optional

from core import ai_providers as providers
from core.freellmapi_client import FreeLLMAPIClient
from core.secrets_vault import get_secret


class AIRouterClient:
    DEFAULT_MODEL = "qwen2.5-coder:3b"

    RECOMMENDED_MODELS = [
        {"id": "qwen2.5-coder:3b", "name": "Ollama Qwen 2.5 Coder 3B (Local)", "is_free": True},
        {"id": "qwen2.5-coder:7b", "name": "Ollama Qwen 2.5 Coder 7B (Local)", "is_free": True},
    ]

    def __init__(self):
        self.freellmapi = FreeLLMAPIClient()
        self.model = self.freellmapi.model or self.DEFAULT_MODEL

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
        return bool(p_name) or bool(providers.openrouter_key()) or bool(providers.local_ollama_model())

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
            if providers.openrouter_key():
                reply = providers.openrouter_chat_completion(messages, max_tokens=10)
                provider = "OpenRouter"
            else:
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
        errors: List[str] = []
        user_prov, user_model = self._resolve_user_provider(model)
        if user_prov:
            try:
                return providers.chat(user_prov, messages, model=user_model, max_tokens=max_tokens)
            except Exception as exc:
                errors.append(f"{user_prov}: {exc}")
        if providers.openrouter_key():
            try:
                cloud_model = None if (model or "").strip().lower() in ("", "auto") else model
                return providers.openrouter_chat_completion(messages, model=cloud_model, max_tokens=max_tokens, temperature=temperature)
            except Exception as exc:
                errors.append(f"OpenRouter: {exc}")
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

    def fetch_available_models(self) -> List[Dict[str, Any]]:
        provider, _ = self._resolve_user_provider()
        if provider == "freellmapi":
            return self.freellmapi.fetch_available_models()
        if provider:
            return [{"id": model, "name": model} for model in providers.PROVIDERS[provider]["models"]]
        return providers.openrouter_models() or self.RECOMMENDED_MODELS
