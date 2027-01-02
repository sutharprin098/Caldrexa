# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""OpenAI-compatible client for the local FreeLLMAPI desktop gateway."""

from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional


logger = logging.getLogger("CaldrexaFreeLLMAPI")


class FreeLLMAPIClient:
    """Use the user's local FreeLLMAPI gateway without exposing its key."""

    CONFIG_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "freellmapi_config.json")
    DEFAULT_BASE_URL = "http://127.0.0.1:31415/v1"
    DEFAULT_MODEL = "auto"

    def __init__(self) -> None:
        self.api_key = ""
        self.model = self.DEFAULT_MODEL
        self.base_url = self.DEFAULT_BASE_URL
        self._load_saved_config()

    def _load_saved_config(self) -> None:
        try:
            if os.path.exists(self.CONFIG_FILE):
                with open(self.CONFIG_FILE, "r", encoding="utf-8") as handle:
                    cfg = json.load(handle)
                self.model = str(cfg.get("model") or self.model).strip()
                self.base_url = str(cfg.get("base_url") or self.base_url).strip()
        except Exception as exc:
            logger.warning("Failed to load FreeLLMAPI config: %s", exc)

    @staticmethod
    def _dotenv_value(name: str) -> str:
        value = os.environ.get(name, "").strip()
        if value:
            return value
        env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
        if not os.path.exists(env_path):
            return ""
        try:
            with open(env_path, "r", encoding="utf-8") as handle:
                for raw in handle:
                    line = raw.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, candidate = line.split("=", 1)
                    if key.strip() == name:
                        return candidate.strip().strip("\"'")
        except Exception:
            return ""
        return ""

    def _load_api_key(self) -> str:
        if self.api_key:
            return self.api_key
        try:
            from core.secrets_vault import get_secret
            saved = get_secret("FREELLMAPI_API_KEY")
            if saved:
                return saved.strip()
        except Exception:
            pass
        return self._dotenv_value("FREELLMAPI_API_KEY")

    def _value(self, name: str, fallback: str) -> str:
        value = self._dotenv_value(name)
        if not value:
            try:
                from core.secrets_vault import get_secret
                value = get_secret(name)
            except Exception:
                value = ""
        return value or fallback

    def _enabled(self) -> bool:
        return self._value("FREELLMAPI_ENABLED", "true").lower() not in {"0", "false", "no", "off"}

    def _base_url(self) -> str:
        base = self._value("FREELLMAPI_BASE_URL", self.base_url).rstrip("/")
        return base if base.endswith("/v1") else f"{base}/v1"

    def _model(self, requested: Optional[str] = None) -> str:
        return (requested or self._value("FREELLMAPI_MODEL", self.model) or self.DEFAULT_MODEL).strip()

    def _timeout(self) -> float:
        try:
            return min(max(float(self._value("FREELLMAPI_TIMEOUT", "120")), 5.0), 600.0)
        except ValueError:
            return 120.0

    def _headers(self) -> Dict[str, str]:
        key = self._load_api_key()
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        return headers

    def _request_json(self, path: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        method = "POST" if payload is not None else "GET"
        body_bytes = json.dumps(payload).encode("utf-8") if payload is not None else None
        last_exc: Optional[Exception] = None
        for attempt in range(2):
            request = urllib.request.Request(
                f"{self._base_url()}/{path.lstrip('/')}",
                data=body_bytes,
                headers=self._headers(),
                method=method,
            )
            try:
                with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                    try:
                        raw_bytes = response.read(4 * 1024 * 1024)
                    except TypeError:
                        raw_bytes = response.read()[:4 * 1024 * 1024]
                    raw = raw_bytes.decode("utf-8", errors="replace")
                try:
                    parsed = json.loads(raw)
                except json.JSONDecodeError as exc:
                    raise RuntimeError(f"FreeLLMAPI returned non-JSON response: {raw[:200]}") from exc
                if not isinstance(parsed, dict):
                    raise RuntimeError("FreeLLMAPI returned a non-object JSON payload.")
                return parsed
            except urllib.error.HTTPError as exc:
                try:
                    err_bytes = exc.read(1024)
                except TypeError:
                    err_bytes = exc.read()[:1024]
                detail = err_bytes.decode("utf-8", errors="replace")[:500]
                if exc.code == 401:
                    raise RuntimeError("FreeLLMAPI rejected the key. Set FREELLMAPI_API_KEY to the gateway key.") from exc
                last_exc = RuntimeError(f"FreeLLMAPI HTTP {exc.code}: {detail}")
                if exc.code in {429, 502, 503, 504} and attempt == 0:
                    time.sleep(0.6)
                    continue
                raise last_exc from exc
            except urllib.error.URLError as exc:
                last_exc = RuntimeError(f"FreeLLMAPI is unreachable at {self._base_url()}: {exc.reason}")
                if attempt == 0:
                    time.sleep(0.5)
                    continue
                raise last_exc from exc
            except (TimeoutError, OSError) as exc:
                last_exc = RuntimeError(f"FreeLLMAPI request failed at {self._base_url()}: {str(exc)[:240]}")
                if attempt == 0:
                    time.sleep(0.5)
                    continue
                raise last_exc from exc
        raise last_exc or RuntimeError("FreeLLMAPI request failed")

    def is_configured(self) -> bool:
        return self._enabled() and bool(self._load_api_key())

    def get_masked_key(self) -> str:
        key = self._load_api_key()
        return f"{key[:4]}…{key[-4:]}" if len(key) >= 10 else ("configured" if key else "not configured")

    def save_config(self, api_key: str = "", model: str = "", base_url: str = "") -> None:
        if api_key.strip():
            self.api_key = api_key.strip()
            try:
                from core.secrets_vault import set_secret
                set_secret("FREELLMAPI_API_KEY", self.api_key)
            except Exception as exc:
                logger.warning("Could not persist FreeLLMAPI key in the vault: %s", exc)
        if model.strip():
            self.model = model.strip()
        if base_url.strip():
            self.base_url = base_url.strip()
        os.makedirs(os.path.dirname(self.CONFIG_FILE), exist_ok=True)
        with open(self.CONFIG_FILE, "w", encoding="utf-8") as handle:
            json.dump({"model": self.model, "base_url": self.base_url}, handle, indent=2)

    def chat_completion(
        self,
        messages: List[Dict[str, str]],
        model: Optional[str] = None,
        max_tokens: int = 2000,
        temperature: float = 0.2,
        response_format: Optional[Dict[str, Any]] = None,
    ) -> str:
        if not self.is_configured():
            raise RuntimeError("FreeLLMAPI is not configured. Set FREELLMAPI_API_KEY and start FreeLLMAPI.")
        payload: Dict[str, Any] = {
            "model": self._model(model),
            "messages": messages,
            "max_tokens": max(1, min(int(max_tokens), 32768)),
            "temperature": temperature,
        }
        if response_format is not None:
            payload["response_format"] = response_format
        data = self._request_json("chat/completions", payload)
        try:
            content = data["choices"][0]["message"].get("content", "")
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError("FreeLLMAPI returned an invalid chat completion response") from exc
        return re.sub(r"<think>.*?</think>", "", str(content or ""), flags=re.DOTALL).strip()

    def fetch_available_models(self) -> List[Dict[str, Any]]:
        if not self.is_configured():
            return []
        data = self._request_json("models")
        models: List[Dict[str, Any]] = []
        for model in data.get("data", []) if isinstance(data, dict) else []:
            model_id = str(model.get("id") or "").strip()
            if model_id:
                models.append({
                    "id": model_id,
                    "name": model.get("name") or model_id,
                    "is_free": ":free" in model_id or model_id in {"auto", "auto:free"},
                })
        return models

    def test_connection(self) -> Dict[str, Any]:
        try:
            models = self.fetch_available_models()
            reply = self.chat_completion(
                [{"role": "user", "content": "Respond with only: OK"}],
                max_tokens=8,
                temperature=0,
            )
            return {
                "status": "success",
                "provider": "freellmapi",
                "model": self._model(),
                "base_url": self._base_url(),
                "model_count": len(models),
                "message": "Connected to local FreeLLMAPI",
                "preview": reply,
            }
        except Exception as exc:
            return {"status": "error", "provider": "freellmapi", "base_url": self._base_url(), "message": str(exc)}
