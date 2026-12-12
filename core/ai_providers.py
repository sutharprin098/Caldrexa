"""Small, real HTTP clients for supported AI providers.

Keys are read from the encrypted Caldrexa vault and are never returned by the
configuration API. The provider APIs are intentionally normalized to one chat
contract so nodes and the assistant can share them.
"""
import json, os, urllib.request
from typing import Any, Dict, List, Optional
from core.secrets_vault import get_secret, set_secret

PROVIDERS = {
    "freellmapi": {"key": "FREELLMAPI_API_KEY", "model": "auto"},
    "openai": {"key": "OPENAI_API_KEY", "model": "gpt-4o-mini"},
    "anthropic": {"key": "ANTHROPIC_API_KEY", "model": "claude-3-5-haiku-latest"},
    "gemini": {"key": "GEMINI_API_KEY", "model": "gemini-2.0-flash"},
}

def provider_status() -> List[Dict[str, Any]]:
    rows = []
    for name, cfg in PROVIDERS.items():
        if name == "freellmapi":
            from core.freellmapi_client import FreeLLMAPIClient
            client = FreeLLMAPIClient()
            rows.append({"id": name, "configured": client.is_configured(), "model": client._model()})
        else:
            rows.append({"id": name, "configured": bool(get_secret(cfg["key"]) or os.environ.get(cfg["key"], "")), "model": cfg["model"]})
    return rows

def save_provider_key(provider: str, api_key: str, model: Optional[str] = None) -> Dict[str, Any]:
    name = (provider or "").lower().strip()
    if name == "openrouter":
        name = "freellmapi"
    if name not in PROVIDERS or not api_key.strip():
        raise ValueError("Supported provider and API key are required")
    set_secret(PROVIDERS[name]["key"], api_key.strip())
    if model:
        set_secret(f"{name.upper()}_MODEL", model.strip())
    return {"provider": name, "configured": True, "model": model or get_secret(f"{name.upper()}_MODEL", PROVIDERS[name]["model"])}

def chat(provider: str, messages: List[Dict[str, str]], model: Optional[str] = None, max_tokens: int = 1500) -> str:
    name = (provider or "freellmapi").lower().strip()
    # Keep old clients working while routing the legacy name to the local
    # gateway instead of sending traffic to OpenRouter.
    if name == "openrouter":
        name = "freellmapi"
    if name == "freellmapi":
        from core.freellmapi_client import FreeLLMAPIClient
        return FreeLLMAPIClient().chat_completion(messages, model=model, max_tokens=max_tokens)
    cfg = PROVIDERS.get(name)
    if not cfg: raise ValueError(f"Unsupported AI provider: {name}")
    key = get_secret(cfg["key"]) or os.environ.get(cfg["key"], "")
    if not key: raise RuntimeError(f"{name} API key is not configured")
    selected = model or get_secret(f"{name.upper()}_MODEL", cfg["model"])
    if name == "anthropic":
        body = {"model": selected, "max_tokens": max_tokens, "messages": messages}
        req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=json.dumps(body).encode(), headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=90) as r: return json.loads(r.read()).get("content", [{}])[0].get("text", "")
    if name == "gemini":
        body = {"contents": [{"role": "user", "parts": [{"text": "\n".join(m["content"] for m in messages)}]}]}
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{selected}:generateContent?key={key}"
        req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"content-type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=90) as r: return json.loads(r.read()).get("candidates", [{}])[0].get("content", {}).get("parts", [{}])[0].get("text", "")
    base = "https://api.openai.com/v1/chat/completions" if name == "openai" else "https://openrouter.ai/api/v1/chat/completions"
    body = {"model": selected, "messages": messages, "max_tokens": max_tokens}
    req = urllib.request.Request(base, data=json.dumps(body).encode(), headers={"Authorization": f"Bearer {key}", "content-type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=90) as r: return json.loads(r.read()).get("choices", [{}])[0].get("message", {}).get("content", "")
