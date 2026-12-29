# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

"""
Encrypted Secrets / API Keys Vault for Caldrexa.
Stores secrets encrypted at rest in `data/secrets.vault.json` and resolves
`{{SECRET_NAME}}` placeholders inside node configs at runtime.
"""
import base64
import copy
import hashlib
import hmac
import json
import os
import re
import secrets as _secrets
import sys
import time
import urllib.parse
from typing import Any, Dict, List

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _resolve_data_dir() -> str:
    configured = os.environ.get("CALDREXA_DATA_DIR", "").strip()
    if configured:
        return os.path.abspath(os.path.expandvars(os.path.expanduser(configured)))
    if getattr(sys, "frozen", False):
        user_data_root = os.environ.get("LOCALAPPDATA") or os.path.join(
            os.path.expanduser("~"), ".local", "share"
        )
        return os.path.join(user_data_root, "Caldrexa", "data")
    return os.path.join(PROJECT_ROOT, "data")


DATA_DIR = _resolve_data_dir()
VAULT_FILE = os.path.join(DATA_DIR, "secrets.vault.json")
KEY_FILE = os.path.join(DATA_DIR, ".vault.key")

_PLACEHOLDER_RE = re.compile(r"\{\{([A-Za-z0-9_.-]+)\}\}")
_SENSITIVE_HEADER_NAMES = {
    "authorization", "proxy-authorization", "api-key", "apikey", "x-api-key",
    "x-auth-token", "access-token", "x-access-token", "token", "secret",
}
_SENSITIVE_QUERY_NAMES = {"key", "api_key", "apikey", "token", "access_token", "secret", "password", "signature", "sig"}


def _get_master_key() -> bytes:
    env_key = os.environ.get("CALDREXA_VAULT_KEY", "").strip()
    if env_key:
        return hashlib.sha256(env_key.encode("utf-8")).digest()
    os.makedirs(DATA_DIR, exist_ok=True)
    if os.path.exists(KEY_FILE):
        with open(KEY_FILE, "rb") as f:
            raw = f.read().strip()
        if raw:
            return hashlib.sha256(raw).digest()
    raw = base64.urlsafe_b64encode(_secrets.token_bytes(32))
    with open(KEY_FILE, "wb") as f:
        f.write(raw)
    return hashlib.sha256(raw).digest()


def _xor_stream(data: bytes, key: bytes, nonce: bytes) -> bytes:
    out = bytearray(len(data))
    offset = 0
    counter = 0
    while offset < len(data):
        block = hashlib.sha256(key + nonce + counter.to_bytes(4, "big")).digest()
        chunk = data[offset:offset + len(block)]
        for i, b in enumerate(chunk):
            out[offset + i] = b ^ block[i]
        offset += len(block)
        counter += 1
    return bytes(out)


def _encrypt(plaintext: str) -> str:
    key = _get_master_key()
    nonce = _secrets.token_bytes(12)
    # AES-GCM provides authenticated encryption. The v2 marker allows old
    # desktop vaults to be read and upgraded without silently losing secrets.
    encrypted = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), b"caldrexa-secrets-v2")
    return "v2." + base64.urlsafe_b64encode(nonce + encrypted).decode("ascii")


def _decrypt(token: str) -> str:
    key = _get_master_key()
    if token.startswith("v2."):
        raw = base64.urlsafe_b64decode(token[3:].encode("ascii"))
        if len(raw) < 13:
            raise ValueError("Corrupted vault token")
        return AESGCM(key).decrypt(raw[:12], raw[12:], b"caldrexa-secrets-v2").decode("utf-8")

    # Backward-compatible read path for vaults created before AES-GCM. New
    # writes always use v2, so the legacy stream is not used for new secrets.
    raw = base64.urlsafe_b64decode(token.encode("ascii"))
    if len(raw) < 48:
        raise ValueError("Corrupted vault token")
    nonce, tag, ct = raw[:16], raw[16:48], raw[48:]
    expected = hmac.new(key, nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise ValueError("Vault authentication failed")
    return _xor_stream(ct, key, nonce).decode("utf-8")


def _load_vault() -> Dict[str, Any]:
    if not os.path.exists(VAULT_FILE):
        return {}
    try:
        with open(VAULT_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_vault(data: Dict[str, Any]) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(VAULT_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def set_secret(name: str, value: str) -> Dict[str, Any]:
    clean = re.sub(r"[^A-Za-z0-9_.-]", "_", (name or "").strip()).upper()
    if not clean:
        raise ValueError("Secret name is required")
    vault = _load_vault()
    vault[clean] = {
        "enc": _encrypt(str(value)),
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    _save_vault(vault)
    return {"name": clean, "updated_at": vault[clean]["updated_at"]}


def _protected_value(value: str, prefix: str) -> str:
    if not isinstance(value, str) or not value or "{{" in value:
        return value
    name = f"{prefix}_{hashlib.sha256(value.encode('utf-8')).hexdigest()[:16].upper()}"
    set_secret(name, value)
    return "{{" + name + "}}"


def protect_api_config(config: Dict[str, Any]) -> Dict[str, Any]:
    """Return a copy of an API config with credentials replaced by vault refs."""
    safe = copy.deepcopy(config or {})
    url = safe.get("url")
    if isinstance(url, str) and url:
        parts = urllib.parse.urlsplit(url)
        query = []
        for key, value in urllib.parse.parse_qsl(parts.query, keep_blank_values=True):
            if key.lower() in _SENSITIVE_QUERY_NAMES:
                value = _protected_value(value, "API_QUERY")
            query.append((key, value))
        encoded_query = "&".join(
            urllib.parse.quote(str(key), safe="") + "=" + (
                value if str(value).startswith("{{") and str(value).endswith("}}")
                else urllib.parse.quote(str(value), safe="")
            )
            for key, value in query
        )
        safe["url"] = urllib.parse.urlunsplit(parts._replace(query=encoded_query))

    raw_headers = safe.get("headers_json")
    if isinstance(raw_headers, str) and raw_headers.strip():
        try:
            headers = json.loads(raw_headers)
        except json.JSONDecodeError:
            headers = None
        if isinstance(headers, dict):
            for key, value in list(headers.items()):
                if str(key).lower() in _SENSITIVE_HEADER_NAMES:
                    headers[key] = _protected_value(str(value), "API_HEADER")
            safe["headers_json"] = json.dumps(headers, separators=(",", ":"))

    if isinstance(safe.get("api_key"), str) and safe.get("api_key"):
        safe["secret_name"] = _protected_value(str(safe["api_key"]), "API_KEY").strip("{}")
        safe["api_key"] = None
    return safe


def protect_workflow_secrets(flow: Dict[str, Any]) -> Dict[str, Any]:
    """Sanitize provider credentials before flow or queue persistence."""
    safe_flow = copy.deepcopy(flow or {})
    for node in safe_flow.get("nodes", []) if isinstance(safe_flow.get("nodes"), list) else []:
        node_data = node.get("data", {}) if isinstance(node, dict) else {}
        node_type = str(node.get("type") or node_data.get("node_type") or "").lower() if isinstance(node, dict) else ""
        if node_type in {"http_request", "api_request"} and isinstance(node_data, dict):
            node_data["config"] = protect_api_config(node_data.get("config") or {})
        if node_type == "supabase_database" and isinstance(node_data, dict):
            config = node_data.get("config") or {}
            protected_fields = {
                "supabase_database": ("supabase_access_token", "service_role_key"),
            }.get(node_type, ())
            for field in protected_fields:
                value = config.get(field)
                if isinstance(value, str) and value and not (value.startswith("{{") and value.endswith("}}")):
                    config[field] = _protected_value(value, f"{node_type.upper()}_{field.upper()}")
            node_data["config"] = config
    return safe_flow


def delete_secret(name: str) -> bool:
    clean = (name or "").strip().upper()
    vault = _load_vault()
    if clean in vault:
        del vault[clean]
        _save_vault(vault)
        return True
    return False


def list_secrets() -> List[Dict[str, Any]]:
    vault = _load_vault()
    out = []
    for k, v in sorted(vault.items()):
        out.append({
            "name": k,
            "placeholder": f"{{{{{k}}}}}",
            "updated_at": (v or {}).get("updated_at", ""),
        })
    return out


def get_secret(name: str, default: str = "") -> str:
    clean = (name or "").strip().upper()
    vault = _load_vault()
    entry = vault.get(clean)
    if not entry or not entry.get("enc"):
        return os.environ.get(clean, default)
    try:
        return _decrypt(entry["enc"])
    except Exception:
        return default


def get_all_secrets_map() -> Dict[str, str]:
    vault = _load_vault()
    out: Dict[str, str] = {}
    for k in vault:
        val = get_secret(k)
        if val:
            out[k] = val
    return out


def resolve_secrets(obj: Any) -> Any:
    """Recursively resolve `{{SECRET_NAME}}` placeholders in strings, dicts, and lists."""
    if isinstance(obj, str):
        if "{{" not in obj:
            return obj
        return _PLACEHOLDER_RE.sub(lambda m: get_secret(m.group(1), m.group(0)), obj)
    if isinstance(obj, dict):
        return {k: resolve_secrets(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [resolve_secrets(v) for v in obj]
    return obj


_TOKEN_PATTERNS = [
    re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
    re.compile(r"\b(?:sk|pk|sb|sbp|r8|ghp|AIza)[A-Za-z0-9_\-]{12,}\b"),
    re.compile(r"([?&](?:api_key|apikey|token|access_token|key|secret|sig)=)[^&\s]+", re.IGNORECASE),
]


def redact_secrets(obj: Any) -> Any:
    """Scrub all stored secrets, sensitive env values, and token patterns from logs, prompts, or responses."""
    if isinstance(obj, str):
        out = obj
        for val in get_all_secrets_map().values():
            if isinstance(val, str) and len(val) >= 6 and val in out:
                out = out.replace(val, "[REDACTED]")
        for k, v in os.environ.items():
            if v and len(v) >= 8 and any(s in k.upper() for s in ("KEY", "TOKEN", "SECRET", "PASSWORD")):
                if v in out:
                    out = out.replace(v, "[REDACTED]")
        for pat in _TOKEN_PATTERNS:
            if pat.groups >= 1:
                out = pat.sub(r"\1[REDACTED]", out)
            else:
                out = pat.sub("[REDACTED]", out)
        return out
    if isinstance(obj, dict):
        return {
            k: ("[REDACTED]" if any(s in str(k).lower() for s in ("api_key", "secret", "token", "password")) else redact_secrets(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [redact_secrets(v) for v in obj]
    return obj
