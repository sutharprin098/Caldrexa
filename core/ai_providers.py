# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Small, real HTTP clients for supported AI providers.

Keys are read from the encrypted Caldrexa vault and are never returned by the
configuration API. The provider APIs are intentionally normalized to one chat
contract so nodes and the assistant can share them.
"""
import json
import os
import re
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from core.freellmapi_client import FreeLLMAPIClient
from core.secrets_vault import get_secret, set_secret, delete_secret

PROVIDERS = {
    "freellmapi": {
        "key": "FREELLMAPI_API_KEY",
        "model": "auto",
        "label": "FreeLLMAPI",
        "models": ["auto"],
    },
    "openai": {
        "key": "OPENAI_API_KEY",
        "model": "gpt-4o-mini",
        "label": "OpenAI",
        "models": ["gpt-4o-mini", "gpt-4o", "o3-mini", "gpt-4.1-mini", "gpt-4.1"],
    },
    "anthropic": {
        "key": "ANTHROPIC_API_KEY",
        "model": "claude-3-5-sonnet-latest",
        "label": "Claude (Anthropic)",
        "models": ["claude-3-5-sonnet-latest", "claude-3-5-haiku-latest", "claude-3-7-sonnet-latest"],
    },
    "gemini": {
        "key": "GEMINI_API_KEY",
        "model": "gemini-3.5-flash-lite",
        "label": "Gemini (Google)",
        "models": ["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-flash-latest", "gemini-pro-latest"],
    },
}


def _mask_key(val: str) -> str:
    s = (val or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "*" * len(s)
    return f"{s[:4]}...{s[-4:]}"


def provider_status() -> List[Dict[str, Any]]:
    rows = []
    active_provider = get_secret("ACTIVE_AI_PROVIDER") or "freellmapi"
    for name, cfg in PROVIDERS.items():
        if name == "freellmapi":
            from core.freellmapi_client import FreeLLMAPIClient
            client = FreeLLMAPIClient()
            rows.append({
                "id": name,
                "label": cfg["label"],
                "configured": client.is_configured(),
                "masked_key": client.get_masked_key(),
                "model": client._model(),
                "models": cfg["models"],
                "active": active_provider == name,
            })
        else:
            raw_key = get_secret(cfg["key"]) or os.environ.get(cfg["key"], "")
            selected_model = get_secret(f"{name.upper()}_MODEL") or cfg["model"]
            rows.append({
                "id": name,
                "label": cfg["label"],
                "configured": bool(raw_key),
                "masked_key": _mask_key(raw_key),
                "model": selected_model,
                "models": cfg["models"],
                "active": active_provider == name,
            })
    return rows


def save_provider_key(provider: str, api_key: str = "", model: Optional[str] = None) -> Dict[str, Any]:
    name = (provider or "").lower().strip()
    if name == "openrouter":
        name = "freellmapi"
    if name not in PROVIDERS:
        raise ValueError(f"Unsupported provider: {provider}")
    clean_key = (api_key or "").strip()
    existing_key = get_secret(PROVIDERS[name]["key"]) or os.environ.get(PROVIDERS[name]["key"], "")
    if not clean_key and not existing_key and not model:
        raise ValueError("API key is required")
    if clean_key:
        set_secret(PROVIDERS[name]["key"], clean_key)
    if model and model.strip():
        set_secret(f"{name.upper()}_MODEL", model.strip())
    active_model = get_secret(f"{name.upper()}_MODEL") or PROVIDERS[name]["model"]
    return {
        "provider": name,
        "configured": bool(clean_key or existing_key),
        "masked_key": _mask_key(clean_key or existing_key),
        "model": active_model,
    }


def remove_provider_key(provider: str) -> Dict[str, Any]:
    name = (provider or "").lower().strip()
    if name not in PROVIDERS:
        raise ValueError(f"Unsupported provider: {provider}")
    delete_secret(PROVIDERS[name]["key"])
    if get_secret("ACTIVE_AI_PROVIDER") == name:
        set_secret("ACTIVE_AI_PROVIDER", "freellmapi")
    return {"provider": name, "configured": False}


def set_active_provider(provider: str, model: Optional[str] = None) -> Dict[str, Any]:
    name = (provider or "freellmapi").lower().strip()
    if name not in PROVIDERS:
        raise ValueError(f"Unsupported provider: {provider}")
    set_secret("ACTIVE_AI_PROVIDER", name)
    if model and model.strip():
        set_secret(f"{name.upper()}_MODEL", model.strip())
    return {"active_provider": name, "model": get_secret(f"{name.upper()}_MODEL") or PROVIDERS[name]["model"]}


def test_provider_connection(provider: str, model: Optional[str] = None) -> Dict[str, Any]:
    name = (provider or "").lower().strip()
    if name == "freellmapi":
        from core.freellmapi_client import FreeLLMAPIClient
        return FreeLLMAPIClient().test_connection()
    reply = chat(name, [{"role": "user", "content": "Reply with OK only."}], model=model, max_tokens=16)
    return {"status": "ok", "provider": name, "reply": (reply or "").strip()[:80]}


def chat(provider: str, messages: List[Dict[str, str]], model: Optional[str] = None, max_tokens: int = 1500, temperature: float = 0.2) -> str:
    name = (provider or "freellmapi").lower().strip()
    if name == "openrouter":
        return openrouter_chat_completion(messages, model=model, max_tokens=max_tokens, temperature=temperature)
    if name == "freellmapi":
        from core.freellmapi_client import FreeLLMAPIClient
        return FreeLLMAPIClient().chat_completion(messages, model=model, max_tokens=max_tokens, temperature=temperature)
    cfg = PROVIDERS.get(name)
    if not cfg:
        raise ValueError(f"Unsupported AI provider: {name}")
    key = get_secret(cfg["key"]) or os.environ.get(cfg["key"], "")
    if not key:
        raise RuntimeError(f"{name} API key is not configured")
    selected = model or get_secret(f"{name.upper()}_MODEL") or cfg["model"]
    if name == "anthropic":
        system_parts = [m["content"] for m in messages if m.get("role") == "system" and m.get("content")]
        chat_msgs = [{"role": "assistant" if m.get("role") == "assistant" else "user", "content": m.get("content", "")} for m in messages if m.get("role") != "system"]
        if not chat_msgs:
            chat_msgs = [{"role": "user", "content": "Hello"}]
        body: Dict[str, Any] = {"model": selected, "max_tokens": max_tokens, "messages": chat_msgs}
        if system_parts:
            body["system"] = "\n\n".join(system_parts)
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=json.dumps(body).encode(),
            headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=90) as r:
            return json.loads(r.read()).get("content", [{}])[0].get("text", "")
    if name == "gemini":
        contents = []
        for m in messages:
            role = "model" if m.get("role") == "assistant" else "user"
            contents.append({"role": role, "parts": [{"text": m.get("content", "")}]})
        body = {"contents": contents, "generationConfig": {"maxOutputTokens": max_tokens}}
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{selected}:generateContent?key={key}"
        req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"content-type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=90) as r:
            return json.loads(r.read()).get("candidates", [{}])[0].get("content", {}).get("parts", [{}])[0].get("text", "")
    base = "https://api.openai.com/v1/chat/completions"
    body = {"model": selected, "messages": messages, "max_tokens": max_tokens}
    req = urllib.request.Request(base, data=json.dumps(body).encode(), headers={"Authorization": f"Bearer {key}", "content-type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=90) as r:
        return json.loads(r.read()).get("choices", [{}])[0].get("message", {}).get("content", "")


def openrouter_key() -> str:
    return get_secret("OPENROUTER_API_KEY") or FreeLLMAPIClient._dotenv_value("OPENROUTER_API_KEY")


def local_ollama_model() -> Optional[str]:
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


def ollama_chat_completion(messages: List[Dict[str, str]], max_tokens: int = 400, temperature: float = 0.2) -> str:
    model_name = local_ollama_model() or "qwen2.5-coder:3b"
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
        return re.sub(r"<think>.*?</think>", "", str(content or ""), flags=re.DOTALL).strip()


def openrouter_chat_completion(messages: List[Dict[str, str]], model: Optional[str] = None, max_tokens: int = 2000, temperature: float = 0.2) -> str:
    key = openrouter_key()
    if not key:
        raise RuntimeError("No OPENROUTER_API_KEY configured")
    m_name = model or FreeLLMAPIClient._dotenv_value("OPENROUTER_MODEL") or "openrouter/auto"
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
        return re.sub(r"<think>.*?</think>", "", str(content or ""), flags=re.DOTALL).strip()


def openrouter_models() -> List[Dict[str, Any]]:
    url = "https://openrouter.ai/api/v1/models"
    headers = {"HTTP-Referer": "https://caldrexa.ai", "X-Title": "Caldrexa Studio"}
    key = openrouter_key()
    if key:
        headers["Authorization"] = f"Bearer {key}"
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
        return []
