# Copyright (c) 2026 Caldrexa Inc. All rights reserved.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import os
import sys
import json
import logging
import urllib.request
import urllib.error
from typing import Dict, List, Any, Optional
from core.freellmapi_client import FreeLLMAPIClient

logger = logging.getLogger("CaldrexaAIClient")

class OpenRouterClient:
    CONFIG_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "openrouter_config.json")
    DEFAULT_MODEL = "qwen2.5-coder:3b"

    RECOMMENDED_MODELS = [
        {"id": "qwen2.5-coder:3b", "name": "Ollama Qwen 2.5 Coder 3B (Local)", "is_free": True},
        {"id": "qwen2.5-coder:7b", "name": "Ollama Qwen 2.5 Coder 7B (Local)", "is_free": True},
    ]

    def __init__(self):
        self.api_key = ""
        self.freellmapi = FreeLLMAPIClient()
        self.model = self.freellmapi.model or self.DEFAULT_MODEL

    def _load_saved_config(self):
        if os.path.exists(self.CONFIG_FILE):
            try:
                with open(self.CONFIG_FILE, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                    if cfg.get("api_key"):
                        self.api_key = cfg.get("api_key").strip()
                    if cfg.get("model"):
                        self.model = cfg.get("model").strip()
            except Exception as e:
                logger.warning(f"Failed to load OpenRouter config: {e}")

    def save_config(self, api_key: str, model: str):
        self.freellmapi.save_config(api_key, model)
        self.model = self.freellmapi.model or self.DEFAULT_MODEL

    def _load_env_key(self) -> str:
        if self.api_key:
            return self.api_key
        try:
            from core.secrets_vault import get_secret
            saved = get_secret("OPENROUTER_API_KEY")
            if saved:
                return saved
        except Exception:
            pass
        env_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
        if env_key:
            return env_key
        env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
        if os.path.exists(env_path):
            try:
                with open(env_path, "r", encoding="utf-8") as f:
                    for line in f:
                        if line.strip().startswith("OPENROUTER_API_KEY="):
                            return line.split("=", 1)[1].strip()
            except Exception:
                pass
        return ""

    def _load_env_model(self) -> str:
        env_m = os.environ.get("OPENROUTER_MODEL", "").strip()
        if env_m:
            return env_m
        env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
        if os.path.exists(env_path):
            try:
                with open(env_path, "r", encoding="utf-8") as f:
                    for line in f:
                        if line.strip().startswith("OPENROUTER_MODEL="):
                            val = line.split("=", 1)[1].strip()
                            if val:
                                return val
            except Exception:
                pass
        return self.model

    def _resolve_user_provider(self, model: Optional[str] = None):
        try:
            from core.ai_providers import PROVIDERS
            from core.secrets_vault import get_secret
        except Exception:
            return None, None
        m = (model or "").strip()
        if ":" in m:
            p_cand, m_cand = m.split(":", 1)
            p_cand = p_cand.lower().strip()
            if p_cand in {"freellmapi", "openai", "anthropic", "gemini"}:
                return p_cand, m_cand.strip() or None
        active = (get_secret("ACTIVE_AI_PROVIDER") or "").lower().strip()
        if active == "freellmapi" or (not active and self.freellmapi.is_configured()):
            if self.freellmapi.is_configured():
                return "freellmapi", (None if m in ("", "auto") else m)
        if active in {"openai", "anthropic", "gemini"}:
            cfg = PROVIDERS[active]
            if get_secret(cfg["key"]) or os.environ.get(cfg["key"], ""):
                return active, (None if m in ("", "auto") else m)
        if self.freellmapi.is_configured():
            return "freellmapi", (None if m in ("", "auto") else m)
        for p_name in ("anthropic", "openai", "gemini"):
            cfg = PROVIDERS[p_name]
            if get_secret(cfg["key"]) or os.environ.get(cfg["key"], ""):
                return p_name, (None if m in ("", "auto") else m)
        return None, None

    def is_configured(self) -> bool:
        p_name, _ = self._resolve_user_provider()
        return bool(p_name) or bool(self._load_env_key()) or self.freellmapi.is_configured() or bool(self._ollama_is_running())

    def get_masked_key(self) -> str:
        return self.freellmapi.get_masked_key()

    def test_connection(self) -> Dict[str, Any]:
        if self.freellmapi.is_configured():
            return self.freellmapi.test_connection()
        ollama_model = self._ollama_is_running()
        if not ollama_model:
            return {"status": "error", "message": "Local Ollama is not running on 127.0.0.1:11434."}
        try:
            res = self.chat_completion(
                messages=[{"role": "user", "content": "Respond with only: OK"}],
                max_tokens=10
            )
            return {
                "status": "success",
                "model": f"ollama/{ollama_model}",
                "message": f"Connected to Local Ollama ({ollama_model})",
                "preview": res.strip()
            }
        except Exception as e:
            return {
                "status": "error",
                "model": self.model,
                "message": str(e)
            }

    def _ollama_is_running(self) -> Optional[str]:
        try:
            req = urllib.request.Request("http://127.0.0.1:11434/api/tags", method="GET")
            with urllib.request.urlopen(req, timeout=1.5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                models = [m.get("name") for m in data.get("models", []) if m.get("name")]
                if models:
                    for preferred in ("qwen2.5-coder:3b", "qwen2.5-coder:7b", "qwen2.5:3b"):
                        if preferred in models:
                            return preferred
                    return models[0]
        except Exception:
            return None
        return None

    def _ollama_chat_completion(self, messages: List[Dict[str, str]], max_tokens: int = 400, temperature: float = 0.2) -> str:
        model_name = self._ollama_is_running() or "qwen2.5-coder:3b"
        url = "http://127.0.0.1:11434/api/chat"
        payload = {
            "model": model_name,
            "messages": messages,
            "stream": False,
            "keep_alive": "30m",
            "options": {"num_predict": max_tokens, "temperature": temperature},
        }
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=180) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            content = data.get("message", {}).get("content", "")
            import re
            return re.sub(r"<think>.*?</think>", "", str(content or ""), flags=re.DOTALL).strip()

    def _cloud_chat_completion(self, messages: List[Dict[str, str]], model: Optional[str] = None, max_tokens: int = 2000, temperature: float = 0.2) -> str:
        key = self._load_env_key()
        if not key:
            raise RuntimeError("No OPENROUTER_API_KEY configured")
        m_name = model or self._load_env_model()
        if m_name.startswith("qwen2.5-coder:"):
            m_name = self._load_env_model()
        payload = {
            "model": m_name,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "reasoning": {"effort": "none"},
        }
        req = urllib.request.Request(
            "https://openrouter.ai/api/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
                "HTTP-Referer": "https://caldrexa.ai",
                "X-Title": "Caldrexa Studio",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=90) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            content = data["choices"][0]["message"]["content"]
            import re
            return re.sub(r"<think>.*?</think>", "", str(content or ""), flags=re.DOTALL).strip()

    def chat_completion(self, messages: List[Dict[str, str]], model: Optional[str] = None, max_tokens: int = 2000, temperature: float = 0.2) -> str:
        errors: List[str] = []
        user_prov, user_model = self._resolve_user_provider(model)
        if user_prov:
            try:
                from core.ai_providers import chat as provider_chat
                return provider_chat(user_prov, messages, model=user_model, max_tokens=max_tokens)
            except Exception as exc:
                errors.append(f"{user_prov}: {exc}")
        if self._load_env_key():
            try:
                cloud_model = None if (model or "").strip().lower() in ("", "auto") else model
                return self._cloud_chat_completion(messages, model=cloud_model, max_tokens=max_tokens, temperature=temperature)
            except Exception as exc:
                errors.append(f"OpenRouter: {exc}")
        if self.freellmapi.is_configured():
            try:
                return self.freellmapi.chat_completion(messages, model=model, max_tokens=max_tokens, temperature=temperature)
            except Exception as exc:
                errors.append(f"FreeLLMAPI: {exc}")
        if self._ollama_is_running():
            try:
                return self._ollama_chat_completion(messages, max_tokens=max_tokens, temperature=temperature)
            except Exception as exc:
                errors.append(f"Ollama: {exc}")
        raise RuntimeError("; ".join(errors) if errors else "No AI provider is available.")

    def fetch_available_models(self) -> List[Dict[str, Any]]:
        if self.freellmapi.is_configured():
            return self.freellmapi.fetch_available_models()
        url = "https://openrouter.ai/api/v1/models"
        headers = {"HTTP-Referer": "https://caldrexa.ai", "X-Title": "Caldrexa Studio"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                models = []
                for m in data.get("data", []):
                    m_id = m.get("id", "")
                    models.append({
                        "id": m_id,
                        "name": m.get("name", m_id),
                        "is_free": ":free" in m_id
                    })
                return models
        except Exception:
            return self.RECOMMENDED_MODELS
