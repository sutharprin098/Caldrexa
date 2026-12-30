# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import os
import re
import json
import time
import hashlib
import logging
import urllib.parse
from typing import Dict, List, Any, Optional

logger = logging.getLogger(__name__)

base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REGISTRY_FILE = os.path.join(base_dir, "data", "custom_apis.json")


def _redact_api_url(url: Any) -> str:
    """Remove credentials embedded in API URLs before returning them to callers."""
    try:
        parts = urllib.parse.urlsplit(str(url or ""))
        hostname = parts.hostname or ""
        if parts.port:
            hostname = f"{hostname}:{parts.port}"
        sensitive = {"key", "api_key", "apikey", "token", "access_token", "secret", "password", "signature", "sig"}
        query = [
            (key, "[redacted]" if key.lower() in sensitive else value)
            for key, value in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        ]
        return urllib.parse.urlunsplit(parts._replace(netloc=hostname, query=urllib.parse.urlencode(query)))
    except (TypeError, ValueError):
        return ""


def _protect_api_url(url: str) -> str:
    """Move sensitive query values to the encrypted vault before persistence."""
    parts = urllib.parse.urlsplit(str(url or ""))
    if parts.username or parts.password:
        raise ValueError("Credentials embedded in URL user-info are not accepted; store credentials in the encrypted vault.")
    sensitive = {"key", "api_key", "apikey", "token", "access_token", "secret", "password", "signature", "sig"}
    query = []
    for key, value in urllib.parse.parse_qsl(parts.query, keep_blank_values=True):
        if key.lower() in sensitive and value and not (value.startswith("{{") and value.endswith("}}")):
            secret_name = "API_URL_" + hashlib.sha256(f"{key}={value}".encode("utf-8")).hexdigest()[:16].upper()
            try:
                from core.secrets_vault import set_secret
                set_secret(secret_name, value)
            except Exception as exc:
                raise RuntimeError("Could not protect a credential embedded in the API URL; the URL was not saved.") from exc
            value = "{{" + secret_name + "}}"
        query.append((key, value))
    encoded_query = "&".join(
        urllib.parse.quote(key, safe="") + "=" + (
            value if value.startswith("{{") and value.endswith("}}") else urllib.parse.quote(value, safe="")
        )
        for key, value in query
    )
    return urllib.parse.urlunsplit(parts._replace(query=encoded_query))


def _public_api_record(api: Dict[str, Any]) -> Dict[str, Any]:
    """Return an API registry row safe for model context and public responses."""
    safe = {
        **{key: value for key, value in api.items() if key not in {"api_key", "url"}},
        "api_key": None,
        "url": _redact_api_url(api.get("url")),
        "verified": bool(api.get("verified_at") or api.get("verified")),
    }
    credential_values = []
    if api.get("api_key"):
        credential_values.append(str(api["api_key"]))
    try:
        parts = urllib.parse.urlsplit(str(api.get("url") or ""))
        credential_values.extend(value for value in (parts.username, parts.password) if value)
        sensitive = {"key", "api_key", "apikey", "token", "access_token", "secret", "password", "signature", "sig"}
        credential_values.extend(
            value for key, value in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
            if key.lower() in sensitive and value and not (value.startswith("{{") and value.endswith("}}"))
        )
    except ValueError:
        pass
    raw_url = str(api.get("url") or "")
    for key, value in list(safe.items()):
        if not isinstance(value, str):
            continue
        clean = value.replace(raw_url, safe["url"]) if raw_url else value
        for secret in credential_values:
            clean = clean.replace(secret, "[redacted]")
        safe[key] = clean
    return safe


class DynamicApiRegistry:
    def __init__(self):
        self.file_path = REGISTRY_FILE
        os.makedirs(os.path.dirname(self.file_path), exist_ok=True)
        if not os.path.exists(self.file_path):
            # A fresh installation starts empty. APIs enter the registry only
            # through explicit user input, a connector/plugin, or a verified
            # discovery probe; no provider is silently selected.
            self._save_apis([])

    def _load_apis(self) -> List[Dict[str, Any]]:
        if os.path.exists(self.file_path):
            try:
                with open(self.file_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as exc:
                logger.warning("API registry could not be read: %s", exc)
                return []
        return []

    def _save_apis(self, apis: List[Dict[str, Any]]):
        with open(self.file_path, "w", encoding="utf-8") as f:
            json.dump(apis, f, indent=2)

    def get_all_apis(self) -> List[Dict[str, Any]]:
        # Never return credentials through a catalog endpoint. Older local
        # registries may still contain api_key from before the vault existed.
        return [_public_api_record(api) for api in self._load_apis()]

    def probe_endpoint(
        self,
        url: str,
        auth_type: str = "none",
        api_key: Optional[str] = None,
        header_name: Optional[str] = None
    ) -> Dict[str, Any]:
        detected_format = "JSON"
        status_msg = "Unknown"
        schema_sample = []

        try:
            from core.api_client import request_json
            headers = {"User-Agent": "CaldrexaAutonomousOS/3.0"}
            if auth_type == "bearer" and api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            elif (auth_type in ["api_key", "header"]) and api_key and header_name:
                headers[header_name] = api_key
            response = request_json(url, headers=headers, timeout=8.0, retries=1, max_response_bytes=262_144)
            content_type = response.get("content_type", "")
            status_code = response.get("status_code", 0)
            status_msg = f"HTTP {status_code} Active"
            parsed = response.get("data")
            raw_data = json.dumps(parsed) if isinstance(parsed, (dict, list)) else str(parsed or "")

            if "json" in content_type or isinstance(parsed, (dict, list)):
                    detected_format = "GeoJSON / JSON" if ("features" in raw_data or "geometry" in raw_data) else "REST JSON"
                    if isinstance(parsed, dict):
                        schema_sample = list(parsed.keys())[:10]
                    elif isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
                        schema_sample = list(parsed[0].keys())[:10]
            elif "tiff" in content_type:
                    detected_format = "GeoTIFF Raster"
            elif "xml" in content_type or "<" in raw_data:
                    detected_format = "XML / GML"
            elif "csv" in content_type or "," in raw_data:
                    detected_format = "CSV Telemetry"
            elif "hdf" in content_type:
                    detected_format = "HDF5 Hyperspectral"
        except Exception as e:
            status_msg = f"Probe failed: {str(e)[:120]}"
            detected_format = "Unavailable"

        status_msg = _public_api_record({"url": url, "api_key": api_key, "status": status_msg})["status"]

        return {
            "status": status_msg,
            "format": detected_format,
            "schema_keys": schema_sample
        }

    def register_api(
        self,
        title: str,
        url: str,
        auth_type: str = "none",
        api_key: Optional[str] = None,
        header_name: Optional[str] = None,
        format_hint: str = "auto",
        domain: str = "custom",
        description: str = ""
    ) -> Dict[str, Any]:
        apis = self._load_apis()
        protected_url = _protect_api_url(url)
        # Avoid duplicate URLs
        url_signature = _redact_api_url(url).rstrip("/")
        existing = next((a for a in apis if _redact_api_url(a.get("url")).rstrip("/") == url_signature), None)
        if existing:
            # Update credentials
            existing["title"] = title
            existing["auth_type"] = auth_type
            existing["url"] = protected_url
            if api_key:
                secret_name = existing.get("secret_name") or f"API_{existing['api_id']}"
                from core.secrets_vault import set_secret
                set_secret(secret_name, api_key)
                existing["secret_name"] = secret_name
                existing["api_key"] = None
            if header_name:
                existing["header_name"] = header_name
            if domain and domain != "custom":
                existing["domain"] = domain
            self._save_apis(apis)
            return _public_api_record(existing)

        probe_res = self.probe_endpoint(url, auth_type, api_key, header_name)
        fmt = format_hint if format_hint != "auto" else probe_res["format"]

        api_id = f"api_{int(time.time())}_{len(apis) + 1}"
        secret_name = None
        if api_key:
            secret_name = f"API_{api_id}"
            from core.secrets_vault import set_secret
            set_secret(secret_name, api_key)
        new_entry = {
            "api_id": api_id,
            "title": title,
            "url": protected_url,
            "auth_type": auth_type,
            "api_key": None,
            "secret_name": secret_name,
            "header_name": header_name,
            "format": fmt,
            "domain": domain,
            "description": description or f"User registered dynamic endpoint for {title}",
            "status": probe_res["status"],
            "verified_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) if re.match(r"HTTP 2\d\d\b", probe_res["status"]) else None,
            "verified": bool(re.match(r"HTTP 2\d\d\b", probe_res["status"])),
            "schema_keys": probe_res["schema_keys"],
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S")
        }

        apis.append(new_entry)
        self._save_apis(apis)
        return _public_api_record(new_entry)

    def delete_api(self, api_id: str) -> bool:
        apis = self._load_apis()
        initial_len = len(apis)
        apis = [a for a in apis if a["api_id"] != api_id]
        if len(apis) < initial_len:
            self._save_apis(apis)
            return True
        return False

    def find_matching_apis(self, query: str) -> List[Dict[str, Any]]:
        """Rank registered endpoints by data-driven token similarity."""
        from difflib import SequenceMatcher
        apis = self._load_apis()
        q_tokens = {token for token in re.findall(r"[a-z0-9][a-z0-9_-]{2,}", (query or "").lower())}
        ranked = []
        for a in apis:
            fields = " ".join(str(a.get(key) or "") for key in ("title", "domain", "description", "url")).lower()
            api_tokens = set(re.findall(r"[a-z0-9][a-z0-9_-]{2,}", fields))
            overlap = len(q_tokens & api_tokens) / max(1, len(q_tokens))
            phrase_score = SequenceMatcher(None, " ".join(sorted(q_tokens)), fields).quick_ratio() if q_tokens else 0.0
            score = overlap * 0.8 + phrase_score * 0.2
            if score >= 0.12:
                ranked.append((score, _public_api_record(a)))
        ranked.sort(key=lambda item: item[0], reverse=True)
        return [api for _, api in ranked]

    def discover(self, query: str = "", explicit_urls: Optional[List[str]] = None) -> Dict[str, Any]:
        """Discover only verifiable integrations and expose their observed schema.

        This is deliberately conservative: semantic ranking selects registered
        candidates, while every user-supplied URL is probed before it can be
        offered to the planner. No endpoint is fabricated from a keyword.
        """
        explicit = []
        for url in explicit_urls or []:
            clean = str(url).strip().rstrip(".,;:)")
            if clean.startswith(("http://", "https://")) and clean not in explicit:
                explicit.append(clean)
        probed = []
        for url in explicit[:8]:
            probe = self.probe_endpoint(url)
            verified = bool(re.match(r"HTTP 2\d\d\b", str(probe.get("status", ""))))
            probed.append({"url": _redact_api_url(url), "verified": verified, "probe": probe})
        registered = [api for api in self.get_all_apis() if api.get("verified")]
        ranked = [api for api in self.find_matching_apis(query) if api.get("verified_at")]
        researched = []
        if query and os.environ.get("CALDREXA_DISABLE_WEB_DISCOVERY", "").lower() not in {"1", "true", "yes"}:
            try:
                from core.web_search import search_web
                for result in search_web(f"{query} public API dataset JSON endpoint", max_results=5, timeout=5):
                    url = str(result.get("url") or "").strip().rstrip(".,;:)")
                    if not url.startswith(("http://", "https://")) or any(item.get("url") == url for item in probed):
                        continue
                    probe = self.probe_endpoint(url)
                    verified = bool(re.match(r"HTTP 2\d\d\b", str(probe.get("status", ""))))
                    researched.append({"url": _redact_api_url(url), "title": result.get("title", ""), "verified": verified, "probe": probe})
            except Exception as exc:
                # Search is advisory; an unavailable search backend must not
                # turn a valid user-provided API into a false success.
                logger.warning("Dynamic API web discovery unavailable: %s", exc)
                researched = []
        return {"registered": ranked or registered, "explicit": probed, "researched": researched}

    def extract_and_register_from_prompt(self, prompt: str) -> List[Dict[str, Any]]:
        discovered = []
        # Match any http/https URL in prompt
        urls = re.findall(r"https?://[^\s'\"<>\(\)]+", prompt)
        # Extract potential API key or token
        key_match = re.search(r"(?:api[-_]?key|token|auth|secret)\s*[:=]\s*([A-Za-z0-9_\-\.]{8,})", prompt, re.IGNORECASE)
        found_key = key_match.group(1) if key_match else None

        for u in urls:
            u = u.rstrip(".,;:)")
            domain_name = urllib.parse.urlparse(u).netloc.split(".")[0]
            title = f"Prompt-Discovered Sensor ({domain_name.capitalize()})"
            auth_type = "bearer" if found_key and "token" in prompt.lower() else ("api_key" if found_key else "none")
            header_name = "Authorization" if auth_type == "bearer" else ("X-API-Key" if found_key else None)
            reg = self.register_api(
                title=title,
                url=u,
                auth_type=auth_type,
                api_key=found_key,
                header_name=header_name,
                domain=domain_name or "custom_sensor",
                description=f"Auto-extracted and registered by AI Swarm from prompt"
            )
            discovered.append(reg)
        return discovered
