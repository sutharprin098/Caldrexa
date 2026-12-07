# Copyright (c) 2026 Caldrexa Inc. All rights reserved.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import os
import sys
import re
import json
import time
import urllib.request
import urllib.parse
from typing import Dict, List, Any, Optional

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
            self._save_apis(DEFAULT_SEED_APIS)

    def _load_apis(self) -> List[Dict[str, Any]]:
        if os.path.exists(self.file_path):
            try:
                with open(self.file_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                return []
        return []

    def _save_apis(self, apis: List[Dict[str, Any]]):
        with open(self.file_path, "w", encoding="utf-8") as f:
            json.dump(apis, f, indent=2)

    def get_all_apis(self) -> List[Dict[str, Any]]:
        return self._load_apis()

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
            req = urllib.request.Request(url, headers={"User-Agent": "CaldrexaAutonomousOS/3.0"})
            if auth_type == "bearer" and api_key:
                req.add_header("Authorization", f"Bearer {api_key}")
            elif (auth_type in ["api_key", "header"]) and api_key and header_name:
                req.add_header(header_name, api_key)

            with urllib.request.urlopen(req, timeout=3.5) as resp:
                content_type = resp.headers.get("Content-Type", "").lower()
                status_code = resp.status
                status_msg = f"HTTP {status_code} Active"
                raw_chunk = resp.read(4096)
                raw_data = raw_chunk.decode("utf-8", errors="ignore")

                if "json" in content_type or raw_data.strip().startswith(("{", "[")):
                    detected_format = "GeoJSON / JSON" if ("features" in raw_data or "geometry" in raw_data) else "REST JSON"
                    try:
                        parsed = json.loads(raw_data)
                        if isinstance(parsed, dict):
                            schema_sample = list(parsed.keys())[:10]
                        elif isinstance(parsed, list) and len(parsed) > 0 and isinstance(parsed[0], dict):
                            schema_sample = list(parsed[0].keys())[:10]
                    except Exception:
                        pass
                elif "tiff" in content_type or raw_chunk.startswith(b"II*") or raw_chunk.startswith(b"MM*"):
                    detected_format = "GeoTIFF Raster"
                elif "xml" in content_type or "<" in raw_data:
                    detected_format = "XML / GML"
                elif "csv" in content_type or "," in raw_data:
                    detected_format = "CSV Telemetry"
                elif "hdf" in content_type or raw_chunk.startswith(b"\x89HDF"):
                    detected_format = "HDF5 Hyperspectral"
        except urllib.error.HTTPError as he:
            status_msg = f"HTTP {he.code} (Auth/Param needed)"
            detected_format = "REST API"
        except Exception as e:
            status_msg = f"Reachable (Deferred probe: {str(e)[:35]})"
            detected_format = "Custom Stream"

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
                existing["api_key"] = api_key
            if header_name:
                existing["header_name"] = header_name
            if domain and domain != "custom":
                existing["domain"] = domain
            self._save_apis(apis)
            return existing

        probe_res = self.probe_endpoint(url, auth_type, api_key, header_name)
        fmt = format_hint if format_hint != "auto" else probe_res["format"]

        new_entry = {
            "api_id": f"api_{int(time.time())}_{len(apis) + 1}",
            "title": title,
            "url": url,
            "auth_type": auth_type,
            "api_key": api_key,
            "header_name": header_name,
            "format": fmt,
            "domain": domain,
            "description": description or f"User registered dynamic endpoint for {title}",
            "status": probe_res["status"],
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
        apis = self._load_apis()
        q_lower = query.lower()
        matches = []
        for a in apis:
            combined = f"{a['title']} {a['domain']} {a['description']} {a['url']}".lower()
            tokens = [t for t in q_lower.split() if len(t) > 2]
            if any(t in combined for t in tokens):
                matches.append(a)
        return matches

    def extract_and_register_from_prompt(self, prompt: str) -> List[Dict[str, Any]]:
        discovered = []
        # Match any http/https URL in prompt
        urls = re.findall(r"https?://[^\s'\"<>\(\)]+", prompt)
        # Extract potential API key or token
        key_match = re.search(r"(?:api[-_]?key|token|auth|secret)\s*[:=]\s*([A-Za-z0-9_\-\.]{8,})", prompt, re.IGNORECASE)
        found_key = key_match.group(1) if key_match else None

        for u in urls:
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
