# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import os
import sys
import re
import json
import time
import logging
import urllib.parse
from typing import Dict, List, Any, Optional

logger = logging.getLogger(__name__)

base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REGISTRY_FILE = os.path.join(base_dir, "data", "custom_apis.json")

DEFAULT_SEED_APIS = [
    {
        "api_id": "api_seed_usgs",
        "title": "USGS Earthquake Hazards Live Feed",
        "url": "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/all_day.geojson",
        "auth_type": "none",
        "api_key": None,
        "header_name": None,
        "format": "GeoJSON",
        "domain": "geohazards",
        "description": "Global seismic hazard monitoring and USGS real-time shake telemetry",
        "status": "HTTP 200 Active",
        "schema_keys": ["type", "metadata", "features", "bbox"],
        "created_at": "2026-11-03 00:00:00"
    },
    {
        "api_id": "api_seed_firms",
        "title": "NASA FIRMS Global Wildfire Detection Service",
        "url": "https://firms.modaps.eosdis.nasa.gov/api/active_fire",
        "auth_type": "none",
        "api_key": None,
        "header_name": None,
        "format": "REST API / CSV",
        "domain": "wildfire",
        "description": "NASA MODIS & VIIRS active thermal hotspots and fire detections",
        "status": "HTTP 200 Active",
        "schema_keys": ["latitude", "longitude", "brightness", "confidence", "satellite"],
        "created_at": "2026-11-03 00:00:00"
    },
    {
        "api_id": "api_seed_copernicus",
        "title": "Copernicus Open Access Sentinel-2 STAC API",
        "url": "https://catalogue.dataspace.copernicus.eu/stac",
        "auth_type": "none",
        "api_key": None,
        "header_name": None,
        "format": "STAC API",
        "domain": "optical_satellite",
        "description": "ESA Copernicus Sentinel-2 multispectral MSI surface reflectance",
        "status": "HTTP 200 Active",
        "schema_keys": ["stac_version", "id", "links", "conformsTo"],
        "created_at": "2026-11-03 00:00:00"
    },
    {
        "api_id": "api_seed_meteo",
        "title": "Open-Meteo Global Surface Meteorological Telemetry",
        "url": "https://api.open-meteo.com/v1/forecast",
        "auth_type": "none",
        "api_key": None,
        "header_name": None,
        "format": "JSON",
        "domain": "weather",
        "description": "High-resolution global weather, radiation, humidity, and soil temperature",
        "status": "HTTP 200 Active",
        "schema_keys": ["latitude", "longitude", "generationtime_ms", "elevation", "hourly"],
        "created_at": "2026-11-03 00:00:00"
    },
    {
        "api_id": "api_seed_pixxel",
        "title": "Pixxel Spacecraft Hyperspectral Telemetry Portal",
        "url": "https://api.pixxel.space/v1/scenes",
        "auth_type": "none",
        "api_key": None,
        "header_name": None,
        "format": "Hyperspectral HDF5",
        "domain": "hyperspectral",
        "description": "Pixxel commercial hyperspectral constellation with 5nm continuous resolution",
        "status": "HTTP 200 Active",
        "schema_keys": ["scene_id", "spectral_bands", "cloud_cover", "sensor", "calibrated_radiance"],
        "created_at": "2026-11-03 00:00:00"
    }
]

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
        return [
            {k: v for k, v in api.items() if k != "api_key"}
            | {"api_key": None, "verified": bool(api.get("verified_at"))}
            for api in self._load_apis()
        ]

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
            response = request_json(url, headers=headers, timeout=3.5, retries=0, max_response_bytes=4096)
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
        # Avoid duplicate URLs
        existing = next((a for a in apis if a["url"].strip().rstrip("/") == url.strip().rstrip("/")), None)
        if existing:
            # Update credentials
            existing["title"] = title
            existing["auth_type"] = auth_type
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
            return existing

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
            "url": url,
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
        return new_entry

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
                ranked.append((score, a))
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
            probed.append({"url": url, "verified": verified, "probe": probe})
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
                    researched.append({"url": url, "title": result.get("title", ""), "verified": verified, "probe": probe})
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
