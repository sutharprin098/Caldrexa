# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Caldrexa Studio Six Universal Core Nodes Architecture.

Registers ONLY the six universal core nodes in `NodeRegistry`:
  1. `trigger`    (TriggerNode)    — Manual, schedule, webhook, file watch, and event triggers
  2. `data`       (DataNode)       — Satellite/STAC, DEM, raster, vector, local files, SQL databases, REST APIs
  3. `processing` (ProcessingNode) — Python, GIS/remote sensing, AI/LLM, external ML models (incl. SAM3), GAS agents
  4. `logic`      (LogicNode)      — Conditions, multi-way switch, bounded loops, fan-in merge, durable wait, subworkflows
  5. `storage`    (StorageNode)    — Local deduplicated persistence, SQL/Supabase database writes, cloud storage, caching
  6. `output`     (OutputNode)     — Dynamic live dashboards, maps, charts, tables, scientific reports, alerts, exports
"""
from __future__ import annotations

import ast
import csv
import hashlib
import io
import json
import logging
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

from core.data_source_registry import DataSourceRegistry
from core.nodes.base import (
    BaseNode,
    ExecutionContext,
    NodeConfigField,
    NodePort,
    NodeResult,
    PortType,
    register_node,
)
from core.nodes.engines import (
    AlertDeliveryEngine,
    DEFAULT_REPLICATE_SAM3_MODEL,
    ExternalModelEngine,
    _DASHBOARD_THEMES,
    build_live_data_dashboard_html as _build_instant_manual_dashboard,
    raster_layer_from_download,
    run_sql_database_operation,
)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STORAGE_DIR = os.path.join(PROJECT_ROOT, "data", "storage")
LIVE_DASHBOARD_FILE = os.path.join(PROJECT_ROOT, "data", "live_dashboard.json")
_API_CIRCUITS: Dict[str, Any] = {}
logger = logging.getLogger(__name__)


def _api_circuit_for(url: str):
    """Share a bounded circuit breaker across API calls targeting one host."""
    from core.api_client import CircuitBreaker

    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if not host:
        return None
    if host not in _API_CIRCUITS:
        threshold = max(1, min(int(os.environ.get("CALDREXA_API_CIRCUIT_FAILURES", "5")), 20))
        cooldown = max(1.0, min(float(os.environ.get("CALDREXA_API_CIRCUIT_COOLDOWN", "30")), 600.0))
        _API_CIRCUITS[host] = CircuitBreaker(threshold=threshold, cooldown_seconds=cooldown)
    return _API_CIRCUITS[host]


def inspect_python_parameters(code: str) -> List[Dict[str, Any]]:
    """Extract parameter names & type hints from `def main(...)` or `def run(...)` using AST."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in ("main", "run"):
            params = []
            for arg in node.args.args:
                if arg.arg in ("inputs", "config", "ctx", "self"):
                    continue
                ann = ast.unparse(arg.annotation) if arg.annotation and hasattr(ast, "unparse") else "any"
                params.append({"name": arg.arg, "type": ann})
            return params
    return []


def _read_vector_file(fp: str):
    try:
        import geopandas as gpd
        import pyogrio  # noqa: F401
    except (ImportError, OSError) as exc:
        raise RuntimeError(
            "Reading Shapefile, GeoPackage, or KML files requires the Pyogrio/GDAL GIS libraries. "
            "Run `python -m pip install -r requirements.txt` to enable vector drivers."
        ) from exc
    return gpd.read_file(fp, engine="pyogrio")


DEFAULT_PYTHON_CODE = '''def run(inputs, config, ctx):
    """Process upstream inputs and return structured outputs, metrics, and previews."""
    data = inputs.get("data") or inputs.get("result") or inputs.get("input") or {}
    features = []
    metrics = {}
    raster_passthrough = {}
    if isinstance(data, dict) and isinstance(data.get("_caldrexa_datasets"), list):
        datasets = data["_caldrexa_datasets"]
        per_source = {}
        for ds in datasets:
            if isinstance(ds, dict):
                ds_feats = ds.get("features") or (ds.get("geojson") or {}).get("features") or []
                for feat in ds_feats:
                    if isinstance(feat, dict):
                        features.append(feat)
                        src = str((feat.get("properties") or {}).get("source") or "").strip()
                        if src:
                            key = f"{src}_feature_count"
                            per_source[key] = per_source.get(key, 0) + 1
        metrics["dataset_count"] = len(datasets)
        metrics["feature_count"] = len(features)
        metrics.update(per_source)
    elif isinstance(data, dict):
        geo = data.get("geojson") if isinstance(data.get("geojson"), dict) else None
        raw_feats = data.get("features") if isinstance(data.get("features"), list) else (geo.get("features") if geo and isinstance(geo.get("features"), list) else [])
        features = [f for f in raw_feats if isinstance(f, dict)]
        if isinstance(data.get("metrics"), dict):
            metrics.update(data["metrics"])
        if features or data.get("type") == "FeatureCollection" or geo is not None:
            metrics["feature_count"] = len(features)
        for rk in ("raster_layer", "raster_layers", "downloaded_assets", "raster_assets"):
            if data.get(rk) is not None:
                raster_passthrough[rk] = data[rk]
    return {
        "outputs": {
            "result": {
                "geojson": {"type": "FeatureCollection", "features": features},
                "chart": {"label": "Values", "labels": [], "values": []},
                "metrics": metrics,
                **raster_passthrough,
            }
        },
        "metrics": metrics,
        "summary": f"Processed {len(features)} features.",
    }
'''

CONDITION_PRESETS: Dict[str, str] = {
    "Custom expression": "True",
    "Non-empty metrics": "len(metrics) > 0",
    "Metric value > 0": "float(metrics.get('value', 0)) > 0",
}


# ============================================================
# 1. UNIVERSAL TRIGGER NODE
# ============================================================
@register_node
class TriggerNode(BaseNode):
    node_type = "trigger"
    title = "Trigger"
    category = "trigger"
    description = "Manual execution, cron/interval scheduling, webhooks, file watch, and event-based automation."
    icon = "zap"
    worker_tag = "default"
    capabilities = ["manual", "schedule", "cron", "webhook", "file_watch", "event"]
    inputs = [
        NodePort(name="event", port_type=PortType.ANY, required=False, description="Optional incoming webhook or event payload"),
    ]
    outputs = [
        NodePort(name="event", port_type=PortType.JSON, description="Trigger event & metadata payload"),
    ]
    config_schema = [
        NodeConfigField(
            name="mode",
            label="Trigger Mode",
            field_type="select",
            default="manual",
            options=["manual", "schedule", "webhook", "file_watch", "event"],
        ),
        NodeConfigField(
            name="schedule_interval",
            label="Schedule Interval",
            field_type="select",
            default="every_5_min",
            options=[
                "none (manual)",
                "every_10_sec",
                "every_30_sec",
                "every_1_min",
                "every_5_min",
                "every_15_min",
                "every_1_hour",
                "daily_at_time",
                "cron",
            ],
            show_when={"mode": ["schedule"]},
        ),
        NodeConfigField(
            name="cron_expression",
            label="Cron Expression (5-field)",
            field_type="text",
            default="*/15 * * * *",
            placeholder="*/15 * * * *",
            show_when={"mode": ["schedule"]},
        ),
        NodeConfigField(
            name="run_at_time",
            label="Daily Time (HH:MM, 24h)",
            field_type="text",
            default="09:00",
            placeholder="09:00",
            show_when={"mode": ["schedule"]},
        ),
        NodeConfigField(
            name="watch_path",
            label="Watched File or Folder Path",
            field_type="file",
            default="",
            show_when={"mode": ["file_watch"]},
        ),
        NodeConfigField(
            name="event_key",
            label="Deduplication Event Key (auto if empty)",
            field_type="text",
            default="",
        ),
    ]

    def run(self, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        mode = str(config.get("mode") or "manual").strip().lower()
        interval = str(config.get("schedule_interval") or "none (manual)").strip()
        run_at = str(config.get("run_at_time") or "").strip()
        watch_path = str(config.get("watch_path") or "").strip()
        file_meta: Dict[str, Any] = {}
        if mode == "file_watch" and watch_path:
            if not os.path.exists(watch_path):
                return NodeResult(status="failed", error=f"Watched path does not exist: {watch_path}")
            stat = os.stat(watch_path)
            file_meta = {"watch_path": watch_path, "mtime": stat.st_mtime, "size_bytes": stat.st_size}
        event_key = str(config.get("event_key") or "").strip() or (
            f"file_{int(file_meta['mtime'])}" if file_meta else f"{mode}_{int(time.time())}"
        )
        payload: Dict[str, Any] = {
            "mode": mode,
            "schedule_interval": interval,
            "cron_expression": str(config.get("cron_expression") or "").strip(),
            "run_at_time": run_at,
            "event_key": event_key,
            "triggered_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "webhook_payload": inputs.get("webhook_payload") or inputs.get("event") or config.get("webhook_payload") or {},
            **file_meta,
        }
        if config.get("bbox"):
            payload["bbox"] = config["bbox"]
        ctx.log(f"Trigger fired (mode={mode}, schedule={interval}, key={event_key})")
        return NodeResult(
            status="success",
            outputs={"event": payload},
            metrics={"mode": mode, "schedule": interval},
            summary=f"Triggered ({interval if mode == 'schedule' else mode})",
        )


# ============================================================
# 2. UNIVERSAL DATA NODE
# ============================================================
@register_node
class DataNode(BaseNode):
    node_type = "data"
    title = "Data"
    category = "data"
    description = "Universal data connector: Satellite/STAC imagery, DEM, raster, vector, local files, SQL databases, REST APIs, and remote servers."
    icon = "database"
    worker_tag = "gis"
    capabilities = [
        "satellite", "stac", "cog", "dem", "raster", "vector",
        "local_files", "netcdf", "hdf5", "geoparquet", "lidar",
        "api", "http", "wms", "wfs", "wcs", "wmts", "ogc_api", "arcgis_rest", "websocket",
        "database", "sql", "postgresql", "postgis", "mysql", "mongodb", "supabase",
        "cloud_storage", "s3", "azure_blob", "gcs", "minio",
    ]
    inputs = [
        NodePort(name="event", port_type=PortType.ANY, required=False, description="Optional trigger event"),
        NodePort(name="data", port_type=PortType.ANY, required=False, description="Optional upstream spatial/query context"),
    ]
    outputs = [
        NodePort(name="data", port_type=PortType.ANY, description="Fetched GeoJSON, raster descriptors, table rows, or API/SQL dataset"),
    ]
    config_schema = [
        NodeConfigField(
            name="adapter",
            label="Data Adapter",
            field_type="select",
            default="auto",
            options=["auto", "catalog", "local", "api", "database", "cloud_storage"],
            description="Select how data is ingested (auto-detected when set to 'auto').",
        ),
        # Catalog / Satellite / Geospatial Feed fields
        NodeConfigField(
            name="source",
            label="Catalog / Feed Source",
            field_type="select",
            default="",
            options=[
                "",
                "planetary_computer",
                "aws_earth_search",
                "copernicus_dataspace",
                "nasa_earthdata",
                "gee",
                "opentopography",
                "sentinel_hub",
                "usgs_earthexplorer",
                "esri_world_imagery",
                "openstreetmap",
                "overture_maps",
                "geoboundaries",
                "natural_earth",
                "hydrosheds",
                "worldpop",
                "geofabrik",
                "wikipedia_geo",
                "usgs_feeds",
                "nasa_eonet",
                "nasa_firms",
                "open_meteo",
                "open_meteo_aqi",
                "open_meteo_air_quality",
                "glofas",
                "open_meteo_flood",
                "ecmwf",
                "noaa",
                "openaq",
                "nasa_power",
                "planet",
                "maxar",
                "airbus",
                "iceye",
                "capella_space",
                "blacksky",
            ],
            show_when={"adapter": ["auto", "catalog"]},
        ),
        NodeConfigField(
            name="collection",
            label="Dataset / Collection / Layer",
            field_type="text",
            default="",
            placeholder="e.g. sentinel-2-l2a, cop-dem-glo-30, all_day, wildfires, building",
            show_when={"adapter": ["auto", "catalog"]},
        ),
        NodeConfigField(
            name="bbox",
            label="AOI Bounding Box [west,south,east,north] (optional for global feeds)",
            field_type="text",
            default="",
            placeholder="e.g. 77.10,28.50,77.30,28.70 (leave blank for global feeds)",
            show_when={"adapter": ["auto", "catalog"]},
        ),
        NodeConfigField(
            name="place_name",
            label="Place / Boundary Name (optional)",
            field_type="text",
            default="",
            placeholder="e.g. Shimla, California",
            show_when={"adapter": ["auto", "catalog"]},
        ),
        NodeConfigField(
            name="limit",
            label="Max Records / Scenes",
            field_type="number",
            default=20,
            show_when={"adapter": ["auto", "catalog"]},
        ),
        NodeConfigField(
            name="download_assets",
            label="Download real GeoTIFF raster assets",
            field_type="boolean",
            default=True,
            show_when={"adapter": ["auto", "catalog"]},
        ),
        NodeConfigField(
            name="asset_keys",
            label="Satellite Asset Keys (comma-separated, optional)",
            field_type="text",
            default="",
            placeholder="B04,B08,SCL or data",
            show_when={"adapter": ["auto", "catalog"]},
        ),
        NodeConfigField(
            name="clip_to_bbox",
            label="Stream AOI COG Window Only",
            field_type="boolean",
            default=True,
            show_when={"adapter": ["auto", "catalog"]},
        ),
        # Local file / raster / vector / table fields
        NodeConfigField(
            name="file_path",
            label="Local File or Folder Path (.tif, .geojson, .shp, .gpkg, .kml, .csv, .nc, .h5, .parquet, .las, .laz)",
            field_type="file",
            default="",
            show_when={"adapter": ["auto", "local", "catalog"]},
        ),
        NodeConfigField(
            name="data_type",
            label="Local Format Mode",
            field_type="select",
            default="auto",
            options=["auto", "raster", "vector", "table", "scientific", "pointcloud"],
            show_when={"adapter": ["local"]},
        ),
        NodeConfigField(
            name="variable",
            label="NetCDF / HDF5 Variable (optional)",
            field_type="text",
            default="",
            show_when={"adapter": ["local"]},
        ),
        NodeConfigField(
            name="band",
            label="Raster Band",
            field_type="text",
            default="1",
            show_when={"adapter": ["local"]},
        ),
        NodeConfigField(
            name="colormap",
            label="Raster Colormap",
            field_type="select",
            default="viridis",
            options=["viridis", "terrain", "rdylgn", "inferno", "blues", "grayscale"],
            show_when={"adapter": ["local"]},
        ),
        # HTTP / REST / OGC / STAC / ArcGIS / WebSocket fields
        NodeConfigField(
            name="protocol",
            label="Protocol",
            field_type="select",
            default="auto",
            options=["auto", "rest", "stac", "wms", "wfs", "wcs", "wmts", "ogc_api", "arcgis_rest", "websocket", "custom_api", "private_server"],
            show_when={"adapter": ["api"]},
        ),
        NodeConfigField(
            name="url",
            label="API / Protocol / Remote Server URL",
            field_type="text",
            default="",
            placeholder="https://api.example.com/data or wss://stream.example.com",
            show_when={"adapter": ["auto", "api"]},
        ),
        NodeConfigField(
            name="layer",
            label="Layer / FeatureType / Coverage (WMS/WFS/WCS/ArcGIS)",
            field_type="text",
            default="",
            show_when={"adapter": ["api"]},
        ),
        NodeConfigField(
            name="method",
            label="HTTP Method",
            field_type="select",
            default="GET",
            options=["GET", "POST", "PUT", "PATCH", "DELETE"],
            show_when={"adapter": ["api"]},
        ),
        NodeConfigField(
            name="headers_json",
            label="HTTP Headers (JSON)",
            field_type="code",
            default="{}",
            show_when={"adapter": ["api"]},
        ),
        NodeConfigField(
            name="query_params_json",
            label="Query Parameters (JSON)",
            field_type="code",
            default="{}",
            show_when={"adapter": ["api"]},
        ),
        NodeConfigField(
            name="body_json",
            label="Request Body (JSON)",
            field_type="code",
            default="",
            show_when={"adapter": ["api"]},
        ),
        NodeConfigField(
            name="secret_name",
            label="Vault Secret Name (optional)",
            field_type="text",
            default="",
            placeholder="e.g. WEATHER_API_KEY",
            show_when={"adapter": ["api"]},
        ),
        NodeConfigField(
            name="secret_auth",
            label="Secret Auth Mode",
            field_type="select",
            default="none",
            options=["none", "bearer", "api_key"],
            show_when={"adapter": ["api"]},
        ),
        NodeConfigField(
            name="response_path",
            label="Response Dotted Path (optional)",
            field_type="text",
            default="",
            show_when={"adapter": ["api"]},
        ),
        # Databases (SQLite / PostgreSQL / PostGIS / MySQL / MongoDB / Supabase) fields
        NodeConfigField(
            name="db_provider",
            label="Database Provider",
            field_type="select",
            default="sqlite",
            options=["sqlite", "postgresql", "postgis", "mysql", "mongodb", "supabase"],
            show_when={"adapter": ["database"]},
        ),
        NodeConfigField(
            name="db_path",
            label="SQLite Database Filename",
            field_type="text",
            default="project.db",
            show_when={"adapter": ["database"]},
        ),
        NodeConfigField(
            name="supabase_project_ref",
            label="Supabase Project Ref",
            field_type="text",
            default="",
            show_when={"adapter": ["database"]},
        ),
        NodeConfigField(
            name="mongo_collection",
            label="MongoDB Collection (for mongodb)",
            field_type="text",
            default="",
            show_when={"adapter": ["database"]},
        ),
        NodeConfigField(
            name="sql",
            label="SQL Query",
            field_type="code",
            default="",
            placeholder="SELECT * FROM observations LIMIT 100;",
            show_when={"adapter": ["database"]},
        ),
        # Cloud Object Storage (AWS S3 / Azure Blob / GCS / MinIO) fields
        NodeConfigField(
            name="storage_provider",
            label="Cloud Storage Provider",
            field_type="select",
            default="aws_s3",
            options=["aws_s3", "azure_blob", "gcs", "minio"],
            show_when={"adapter": ["cloud_storage"]},
        ),
        NodeConfigField(
            name="bucket",
            label="Bucket / Container Name",
            field_type="text",
            default="",
            show_when={"adapter": ["cloud_storage"]},
        ),
        NodeConfigField(
            name="object_key",
            label="Object Key / Blob Path (blank = list objects)",
            field_type="text",
            default="",
            show_when={"adapter": ["cloud_storage"]},
        ),
        NodeConfigField(
            name="endpoint_url",
            label="MinIO / S3-Compatible Endpoint URL (optional)",
            field_type="text",
            default="",
            show_when={"adapter": ["cloud_storage"]},
        ),
    ]

    _raster_layer_from_download = staticmethod(raster_layer_from_download)

    def _http_json(self, url: str, payload: Any = None, timeout: int = 15) -> Any:
        from core.api_client import validate_url
        from core.data_lake import ResourceBudgetExceeded

        validate_url(url)
        data_bytes = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"User-Agent": "Caldrexa/2.0 (universal data connector)"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data_bytes, headers=headers, method="POST" if payload is not None else "GET")
        last_error = None
        max_bytes = min(max(int(os.environ.get("CALDREXA_API_MAX_RESPONSE_BYTES", str(20 * 1024 * 1024))), 1024), 50 * 1024 * 1024)
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    raw = resp.read(max_bytes + 1)
                    if len(raw) > max_bytes:
                        raise ResourceBudgetExceeded(
                            f"Remote JSON response exceeds {max_bytes} byte safety budget.",
                            {"limit_bytes": max_bytes, "budget": "http_response_bytes"},
                        )
                    body = raw.decode("utf-8")
                    result = json.loads(body)
                    if not isinstance(result, dict):
                        raise ValueError("Remote data source returned a non-object response.")
                    return result
            except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ConnectionError, json.JSONDecodeError) as exc:
                last_error = exc
                if attempt < 2:
                    time.sleep(0.75 * (attempt + 1))
        raise RuntimeError(f"Remote data source unavailable after 3 attempts: {last_error}") from last_error

    @staticmethod
    def _extract_generic_geojson(payload: Any, source_label: str = "api_request") -> Optional[Dict[str, Any]]:
        if not isinstance(payload, dict):
            return None
        if payload.get("type") == "FeatureCollection" and isinstance(payload.get("features"), list):
            return payload

        def _extract_lat_lon(rec: Dict[str, Any]) -> Optional[tuple]:
            lat_keys = ("latitude", "lat", "lat_deg")
            lon_keys = ("longitude", "lon", "lng", "long", "lon_deg")
            lat_v = next((rec.get(k) for k in lat_keys if isinstance(rec.get(k), (int, float)) and not isinstance(rec.get(k), bool)), None)
            lon_v = next((rec.get(k) for k in lon_keys if isinstance(rec.get(k), (int, float)) and not isinstance(rec.get(k), bool)), None)
            if lat_v is not None and lon_v is not None and -90 <= float(lat_v) <= 90 and -180 <= float(lon_v) <= 180:
                return float(lat_v), float(lon_v)
            for nest_key in ("location", "coord", "coordinates", "position", "geo"):
                nested = rec.get(nest_key)
                if isinstance(nested, dict):
                    res = _extract_lat_lon(nested)
                    if res is not None:
                        return res
                elif isinstance(nested, (list, tuple)) and len(nested) >= 2 and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in nested[:2]):
                    lon_c, lat_c = float(nested[0]), float(nested[1])
                    if -90 <= lat_c <= 90 and -180 <= lon_c <= 180:
                        return lat_c, lon_c
            return None

        candidate_lists: List[List[Any]] = []
        for val in payload.values():
            if isinstance(val, list) and val and isinstance(val[0], dict):
                candidate_lists.append(val)
            elif isinstance(val, dict):
                for sub_val in val.values():
                    if isinstance(sub_val, list) and sub_val and isinstance(sub_val[0], dict):
                        candidate_lists.append(sub_val)

        feats = []
        for lst in candidate_lists:
            for item in lst[:1000]:
                if not isinstance(item, dict):
                    continue
                geom = item.get("geometry") if isinstance(item.get("geometry"), dict) and item["geometry"].get("type") and item["geometry"].get("coordinates") else None
                if geom is None:
                    coords = _extract_lat_lon(item)
                    if coords is not None:
                        geom = {"type": "Point", "coordinates": [coords[1], coords[0]]}
                if geom is None:
                    continue
                props = {k: v for k, v in item.items() if isinstance(v, (str, int, float, bool))}
                props.setdefault("source", source_label)
                feats.append({"type": "Feature", "geometry": geom, "properties": props})
            if feats:
                return {"type": "FeatureCollection", "features": feats}

        top_coords = _extract_lat_lon(payload)
        if top_coords is not None:
            props = {k: v for k, v in payload.items() if isinstance(v, (str, int, float, bool))}
            props.setdefault("source", source_label)
            return {
                "type": "FeatureCollection",
                "features": [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [top_coords[1], top_coords[0]]}, "properties": props}],
            }
        return None

    def _load_kml_kmz(self, fp: str) -> Dict[str, Any]:
        ext = os.path.splitext(fp)[1].lower()
        if ext == ".kmz":
            with zipfile.ZipFile(fp, "r") as zf:
                kml_names = [n for n in zf.namelist() if n.lower().endswith(".kml")]
                if not kml_names:
                    raise RuntimeError("No .kml found inside .kmz")
                kml_bytes = zf.read(kml_names[0])
        else:
            with open(fp, "rb") as f:
                kml_bytes = f.read()
        root = ET.fromstring(kml_bytes)
        features = []
        for pm in root.iter():
            if not pm.tag.lower().endswith("placemark"):
                continue
            name, coords_txt, is_poly = "", "", False
            for ch in pm.iter():
                tag = ch.tag.lower().split("}")[-1]
                if tag == "name" and ch.text:
                    name = ch.text.strip()
                elif tag == "polygon":
                    is_poly = True
                elif tag == "coordinates" and ch.text:
                    coords_txt = ch.text.strip()
            pts = []
            for tok in coords_txt.split():
                parts = tok.split(",")
                if len(parts) >= 2:
                    pts.append([float(parts[0]), float(parts[1])])
            if not pts:
                continue
            if is_poly and len(pts) >= 3:
                if pts[0] != pts[-1]:
                    pts.append(pts[0])
                geom = {"type": "Polygon", "coordinates": [pts]}
            elif len(pts) > 1:
                geom = {"type": "LineString", "coordinates": pts}
            else:
                geom = {"type": "Point", "coordinates": pts[0]}
            features.append({"type": "Feature", "geometry": geom, "properties": {"title": name or "KML Feature", "source": "local_files"}})
        return {"type": "FeatureCollection", "features": features}

    def _run_local_adapter(self, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        fp = str(config.get("file_path") or "").strip().strip('"')
        if not fp and isinstance(inputs.get("data"), dict):
            fp = str(inputs["data"].get("file_path") or "").strip()
        if not fp or not os.path.exists(fp):
            return NodeResult(status="failed", error=f"Local file not found: {fp or '(empty)'}")

        if os.path.isdir(fp):
            supported = {".tif", ".tiff", ".img", ".jp2", ".vrt", ".asc", ".geojson", ".json", ".shp", ".zip", ".gpkg", ".kml", ".kmz", ".csv", ".tsv", ".xlsx", ".xls", ".parquet", ".geoparquet", ".nc", ".nc4", ".h5", ".hdf5", ".he5", ".las", ".laz"}
            child_paths = sorted(
                os.path.join(root, name)
                for root, _, names in os.walk(fp)
                for name in sorted(names)
                if os.path.splitext(name)[1].lower() in supported
            )
            if not child_paths:
                return NodeResult(status="failed", error=f"No supported local data files found in folder: {fp}")
            child_results = []
            for child_path in child_paths:
                child_res = self._run_local_adapter(inputs, {**config, "file_path": child_path}, ctx)
                if child_res.status != "success":
                    return NodeResult(status="failed", error=f"Local folder item failed ({child_path}): {child_res.error}")
                child_results.append(child_res)
            child_data = [r.outputs.get("data") or {} for r in child_results]
            geojsons = [
                (item.get("geojson") if isinstance(item.get("geojson"), dict) else (item if item.get("type") == "FeatureCollection" else None))
                for item in child_data if isinstance(item, dict)
            ]
            geojsons = [g for g in geojsons if g]
            merged_features = [feat for fc in geojsons for feat in (fc.get("features") or [])]
            merged: Dict[str, Any] = {
                "folder_path": fp,
                "files": [item.get("file_path") for item in child_data if isinstance(item, dict)],
                "items": child_data,
                "geojson": {"type": "FeatureCollection", "features": merged_features} if geojsons else None,
                "metrics": {"file_count": len(child_data), "feature_count": len(merged_features)},
            }
            raster_items = [item for item in child_data if isinstance(item, dict) and item.get("raster_layer")]
            if raster_items:
                merged["raster_layers"] = [item["raster_layer"] for item in raster_items]
                merged["raster_layer"] = raster_items[0]["raster_layer"]
                merged["metrics"]["raster_count"] = len(raster_items)
            ctx.log(f"Loaded local folder {os.path.basename(os.path.normpath(fp))} ({len(child_data)} files, {len(merged_features)} features)")
            return NodeResult(
                status="success",
                outputs={"data": merged},
                preview={"type": "geojson", "geojson": merged["geojson"]} if merged["geojson"] else None,
                metrics=merged["metrics"],
                summary=f"Local folder: {len(child_data)} files, {len(merged_features)} features",
            )

        ext = os.path.splitext(fp)[1].lower()
        if ext in (".nc", ".nc4", ".h5", ".hdf5", ".he5", ".parquet", ".geoparquet", ".las", ".laz"):
            from core.universal_data_engine import load_extended_local_file
            local_config = dict(config)
            if not local_config.get("bbox"):
                bbox, bbox_error = DataSourceRegistry.resolve_available_bbox(inputs, local_config)
                if bbox_error:
                    return NodeResult(status="failed", error=f"Invalid local data AOI: {bbox_error}")
                if bbox:
                    local_config["bbox"] = bbox
            ext_res = load_extended_local_file(fp, ext, local_config, ctx)
            if ext_res is not None:
                return ext_res

        mode = str(config.get("data_type") or "auto").strip().lower()
        if mode == "auto":
            if ext in (".tif", ".tiff", ".img", ".jp2", ".vrt", ".asc"):
                mode = "raster"
            elif ext in (".geojson", ".json", ".shp", ".zip", ".gpkg", ".kml", ".kmz"):
                mode = "vector"
            else:
                mode = "table"

        if mode == "raster":
            from core.raster_renderer import inspect_raster_lightweight

            band_val = str(config.get("band") or "1").strip() or "1"
            cmap_val = str(config.get("colormap") or "viridis").strip().lower()
            info = inspect_raster_lightweight(fp, band=band_val, max_sample_dim=512)
            raster_meta = info["raster_meta"]
            chart = info["chart"]
            minx, miny, maxx, maxy = raster_meta["bounds_4326"]
            poly_coords = [[[minx, miny], [maxx, miny], [maxx, maxy], [minx, maxy], [minx, miny]]]
            fc = {
                "type": "FeatureCollection",
                "features": [{"type": "Feature", "geometry": {"type": "Polygon", "coordinates": poly_coords}, "properties": raster_meta}],
            }
            q_path = urllib.parse.quote(fp, safe="")
            q_band = urllib.parse.quote(band_val, safe="")
            q_cmap = urllib.parse.quote(cmap_val, safe="")
            raster_layer = {
                "type": "raster",
                "url": f"/api/raster/preview?path={q_path}&band={q_band}&cmap={q_cmap}&max_dim=1024",
                "tile_url": f"/api/raster/tiles/{{z}}/{{x}}/{{y}}.png?path={q_path}&band={q_band}&cmap={q_cmap}",
                "bounds": [[minx, miny], [maxx, maxy]],
                "bounds_4326": [minx, miny, maxx, maxy],
                "colormap": cmap_val,
                "band": band_val,
                "opacity": 0.85,
                "filename": raster_meta["filename"],
                "width": raster_meta["width"],
                "height": raster_meta["height"],
                "file_size_mb": raster_meta["file_size_mb"],
            }
            metrics = {
                "width": raster_meta["width"],
                "height": raster_meta["height"],
                "bands": raster_meta["bands"],
                "size_mb": raster_meta["file_size_mb"],
                "min": raster_meta["min"],
                "max": raster_meta["max"],
                "mean": raster_meta["mean"],
            }
            ctx.log(f"Loaded Raster {raster_meta['filename']} ({raster_meta['width']}x{raster_meta['height']}, CRS {raster_meta['crs']})")
            out = {
                "file_path": fp,
                "raster_meta": raster_meta,
                "raster_layer": raster_layer,
                "geojson": fc,
                "chart": chart,
                "metrics": metrics,
            }
            return NodeResult(
                status="success",
                outputs={"data": out},
                preview={"type": "geojson", "geojson": fc, "raster_layer": raster_layer},
                metrics=metrics,
                summary=f"Raster: {raster_meta['filename']} ({raster_meta['width']}x{raster_meta['height']}, mean {raster_meta['mean']:.2f})",
            )

        if mode == "vector":
            if ext in (".geojson", ".json"):
                with open(fp, "r", encoding="utf-8") as f:
                    fc = json.load(f)
                if not isinstance(fc, dict) or "features" not in fc:
                    fc = {"type": "FeatureCollection", "features": fc if isinstance(fc, list) else []}
            elif ext in (".kml", ".kmz"):
                fc = self._load_kml_kmz(fp)
            else:
                gdf = _read_vector_file(fp)
                if gdf.crs and gdf.crs.to_epsg() != 4326:
                    gdf = gdf.to_crs(epsg=4326)
                fc = json.loads(gdf.to_json())
            feats = fc.get("features") or []
            total_feats = len(feats)
            fc_preview = {"type": "FeatureCollection", "features": feats[:2500]} if total_feats > 2500 else fc
            chart = None
            if feats and isinstance(feats[0].get("properties"), dict):
                props0 = feats[0]["properties"]
                num_k = next((k for k, v in props0.items() if isinstance(v, (int, float)) and not isinstance(v, bool)), None)
                lbl_k = next((k for k in props0.keys() if k != num_k), num_k)
                if num_k:
                    chart = {
                        "label": num_k,
                        "labels": [str((ft.get("properties") or {}).get(lbl_k, i + 1))[:16] for i, ft in enumerate(feats[:15])],
                        "values": [float((ft.get("properties") or {}).get(num_k) or 0) for ft in feats[:15]],
                    }
            metrics = {"feature_count": total_feats, "features": total_feats, "preview_count": len(fc_preview.get("features") or [])}
            ctx.log(f"Loaded Vector {os.path.basename(fp)} ({total_feats} features)")
            out = {
                "type": "FeatureCollection",
                "features": fc_preview.get("features") or [],
                "file_path": fp,
                "geojson": fc_preview,
                "chart": chart,
                "metrics": metrics,
            }
            return NodeResult(
                status="success",
                outputs={"data": out},
                preview={"type": "geojson", "geojson": fc_preview},
                metrics=metrics,
                summary=f"Vector: {os.path.basename(fp)} ({total_feats} features)",
            )

        # Tabular data (.csv, .tsv, .xlsx, .xls, .parquet)
        import pandas as pd

        file_mb = os.path.getsize(fp) / (1024 * 1024)
        row_limit = 10000 if file_mb > 50 else None
        if ext in (".xlsx", ".xls"):
            df = pd.read_excel(fp, nrows=row_limit)
        elif ext == ".parquet":
            df = pd.read_parquet(fp)
            if row_limit and len(df) > row_limit:
                df = df.head(row_limit)
        elif ext == ".tsv":
            df = pd.read_csv(fp, sep="\t", nrows=row_limit)
        else:
            df = pd.read_csv(fp, nrows=row_limit)

        rows = df.head(200).fillna("").to_dict(orient="records")
        cols = list(df.columns)
        lat_c = str(config.get("lat_col") or "").strip() or next((c for c in cols if str(c).lower() in ("lat", "latitude", "y")), "")
        lon_c = str(config.get("lon_col") or "").strip() or next((c for c in cols if str(c).lower() in ("lon", "lng", "longitude", "x")), "")
        features = []
        if lat_c and lon_c and lat_c in cols and lon_c in cols:
            for r in rows:
                try:
                    la, lo = float(r[lat_c]), float(r[lon_c])
                    if -90 <= la <= 90 and -180 <= lo <= 180:
                        features.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [lo, la]}, "properties": r})
                except Exception:
                    pass
        fc = {"type": "FeatureCollection", "features": features} if features else None
        chart = None
        num_cols = [c for c in cols if pd.api.types.is_numeric_dtype(df[c])]
        if num_cols:
            nk = num_cols[0]
            lk = next((c for c in cols if c != nk), nk)
            chart = {
                "label": str(nk),
                "labels": [str(r.get(lk, i + 1))[:16] for i, r in enumerate(rows[:15])],
                "values": [float(r.get(nk) or 0) if str(r.get(nk, "")).strip() != "" else 0.0 for r in rows[:15]],
            }
        metrics = {"row_count": int(len(df)), "column_count": int(len(cols)), "feature_count": len(features)}
        out = {"file_path": fp, "rows": rows, "table": rows[:50], "columns": [str(c) for c in cols], "geojson": fc, "chart": chart, "metrics": metrics}
        if fc:
            out["type"] = "FeatureCollection"
            out["features"] = features
        return NodeResult(
            status="success",
            outputs={"data": out},
            preview={"type": "geojson", "geojson": fc} if fc else None,
            metrics=metrics,
            summary=f"Table: {os.path.basename(fp)} ({len(df)} rows)",
        )

    def _run_api_adapter(self, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        from core.api_client import ApiRequestError, extract_path, request_json
        from core.secrets_vault import get_secret, resolve_secrets

        cfg = resolve_secrets(config)
        url = str(cfg.get("url") or "").strip()
        if not url:
            return NodeResult(status="failed", error="API Data adapter requires 'url'.")
        protocol = str(cfg.get("protocol") or "auto").strip().lower()
        if protocol != "rest":
            from core.universal_data_engine import UniversalDataEngine, run_protocol_connector
            if protocol == "auto":
                if url.lower().startswith(("ws://", "wss://")):
                    protocol = "websocket"
                elif any(t in url.lower() for t in ("service=wms", "service=wfs", "service=wcs", "service=wmts", "mapserver", "featureserver")):
                    protocol = UniversalDataEngine().detect_protocol(url).get("protocol", "rest")
            proto_res = run_protocol_connector(protocol, url, cfg, ctx)
            if proto_res is not None:
                return proto_res
        method = str(cfg.get("method") or "GET").upper()
        headers = {"User-Agent": "Caldrexa/2.0"}
        try:
            extra_h = json.loads(cfg.get("headers_json") or "{}") if isinstance(cfg.get("headers_json"), str) else (cfg.get("headers_json") or {})
            if isinstance(extra_h, dict):
                headers.update({str(k): str(v) for k, v in extra_h.items()})
        except Exception as exc:
            return NodeResult(status="failed", error=f"Invalid headers JSON: {exc}")

        secret_name = str(cfg.get("secret_name") or "").strip()
        if secret_name:
            secret = get_secret(secret_name)
            if not secret:
                return NodeResult(status="failed", error=f"Saved secret '{secret_name}' was not found")
            auth = str(cfg.get("secret_auth") or "none").lower()
            if auth == "bearer":
                headers["Authorization"] = f"Bearer {secret}"
            elif auth == "api_key":
                headers[str(cfg.get("secret_header") or "X-API-Key")] = secret

        try:
            query = json.loads(cfg.get("query_params_json") or "{}") if isinstance(cfg.get("query_params_json"), str) else (cfg.get("query_params_json") or {})
            if query and not isinstance(query, dict):
                raise ValueError("query parameters must be a JSON object")
            if query:
                parts = urllib.parse.urlsplit(url)
                existing = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
                merged = existing + [(str(k), str(v)) for k, v in query.items()]
                url = urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(merged, doseq=True)))
        except (ValueError, json.JSONDecodeError) as exc:
            return NodeResult(status="failed", error=f"Invalid query parameters JSON: {exc}")

        body: Any = None
        body_str = str(cfg.get("body_json") or "").strip()
        if method in ("POST", "PUT", "PATCH"):
            if body_str:
                try:
                    body = json.loads(body_str)
                except json.JSONDecodeError as exc:
                    ctype_hdr = str(headers.get("Content-Type") or headers.get("content-type") or "").lower()
                    if "application/json" in ctype_hdr:
                        return NodeResult(status="failed", error=f"Invalid body JSON: {exc}")
                    body = body_str
            elif inputs:
                body = inputs.get("data") or inputs.get("event") or inputs

        responses = []
        current_url = url
        max_pages = max(1, min(int(cfg.get("max_pages") or 1), 100))
        for page in range(max_pages):
            try:
                response = request_json(
                    current_url,
                    method=method,
                    headers=headers,
                    body=body,
                    timeout=cfg.get("timeout_seconds") or 25,
                    max_response_bytes=cfg.get("max_response_bytes") or 10 * 1024 * 1024,
                    retries=cfg.get("retries") if cfg.get("retries") is not None else 2,
                    cancel_check=ctx.is_cancelled,
                    circuit_breaker=_api_circuit_for(current_url),
                )
            except ApiRequestError as exc:
                ctx.log(str(exc), "error")
                return NodeResult(status="failed", error=str(exc), summary=f"{method} API request failed on page {page + 1}")
            responses.append(response)
            if page + 1 >= max_pages or not cfg.get("next_url_path"):
                break
            next_url = extract_path(response.get("data"), str(cfg.get("next_url_path") or ""))
            if isinstance(next_url, dict):
                next_url = next_url.get("href") or next_url.get("url")
            if not isinstance(next_url, str) or not next_url.startswith(("http://", "https://")) or next_url == current_url:
                break
            current_url = next_url
            delay = max(0.0, min(float(cfg.get("rate_limit_delay_ms") or 0) / 1000.0, 60.0))
            if delay:
                time.sleep(delay)

        response = responses[0]
        parsed = response.get("data")
        if len(responses) > 1:
            page_values = [item.get("data") for item in responses]
            if all(isinstance(item, list) for item in page_values):
                parsed = [entry for item in page_values for entry in item]
            elif all(isinstance(item, dict) for item in page_values):
                parsed = dict(page_values[0])
                for key in set().union(*(item.keys() for item in page_values)):
                    lists = [item.get(key) for item in page_values if isinstance(item.get(key), list)]
                    if lists:
                        parsed[key] = [entry for values in lists for entry in values]
        selected = extract_path(parsed, str(cfg.get("response_path") or "")) if cfg.get("response_path") else parsed
        ctx.log(f"{method} {url} -> {response['status_code']} ({response['bytes']} bytes, pages={len(responses)})")
        out = dict(selected) if isinstance(selected, dict) else {"items": selected, "count": len(selected) if isinstance(selected, list) else 1}
        if isinstance(out, dict) and "geojson" not in out:
            extracted_geo = self._extract_generic_geojson(out, source_label=url or "api_request")
            if extracted_geo is not None:
                import copy as _copy
                out["geojson"] = _copy.deepcopy(extracted_geo) if extracted_geo is out else extracted_geo
        if "metrics" not in out:
            out["metrics"] = {"http_status": response["status_code"], "response_bytes": response["bytes"]}
        return NodeResult(
            status="success",
            outputs={"data": out, "result": out, "raw": parsed},
            preview={"type": "geojson", "geojson": out.get("geojson")} if isinstance(out.get("geojson"), dict) else None,
            metrics={"http_status": response["status_code"], "response_bytes": response["bytes"]},
            summary=f"{method} {response['status_code']}",
        )

    def run(self, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        registry = DataSourceRegistry()
        validation = registry.validate_config(config, inputs=inputs, strict_runtime=True)
        if not validation["valid"]:
            return NodeResult(status="failed", error="; ".join(validation["errors"]))

        adapter = validation["adapter"]
        if adapter == "local":
            return self._run_local_adapter(inputs, config, ctx)
        if adapter == "api":
            return self._run_api_adapter(inputs, config, ctx)
        if adapter == "cloud_storage":
            from core.universal_data_engine import run_cloud_storage
            from core.data_lake import ResourceBudgetExceeded
            try:
                return run_cloud_storage(config, ctx, out_port="data")
            except ResourceBudgetExceeded as exc:
                details = {
                    **exc.budget_details,
                    "project_id": str(ctx.metadata.get("project_id") or ""),
                    "provider": str(config.get("storage_provider") or "aws_s3").strip().lower(),
                    "bucket": str(config.get("bucket") or "").strip(),
                    "object_key": str(config.get("object_key") or "").strip(),
                }
                return NodeResult(
                    status="waiting",
                    outputs={"wait": {"mode": "approval", "budget_details": details, "message": str(exc)}},
                    metrics={"needs_approval": True, "budget_details": details},
                    summary="Cloud download paused; user approval is required to exceed the configured resource budget.",
                    error=None,
                )
        if adapter == "database":
            db_prov = str(config.get("db_provider") or "sqlite").strip().lower()
            if db_prov in {"postgresql", "postgis", "mysql", "mongodb"}:
                from core.universal_data_engine import run_extended_database
                return run_extended_database(config, ctx, out_port="data")
            return run_sql_database_operation(config, inputs, ctx, out_port="data")

        # Catalog geospatial & satellite feeds
        source = validation["source"]
        collection = validation["collection"]
        bbox: Optional[List[float]] = validation["bbox"]
        limit = max(1, int(config.get("limit") or 20))
        if "dem" in collection.lower() or collection.lower() in {"nasadem", "alos-dem"}:
            limit = max(limit, 100)
        ctx.log(f"Fetching data from '{source}' (collection='{collection or 'default'}', bbox={bbox if bbox is not None else 'GLOBAL'})")

        if source in ("planetary_computer", "aws_earth_search"):
            assert bbox is not None
            stac_url = (
                "https://planetarycomputer.microsoft.com/api/stac/v1/search"
                if source == "planetary_computer"
                else "https://earth-search.aws.element84.com/v1/search"
            )
            col = collection
            try:
                res = self._http_json(stac_url, {"collections": [col], "bbox": bbox, "limit": limit})
            except RuntimeError as primary_error:
                if source != "planetary_computer":
                    raise
                fallback_url = "https://earth-search.aws.element84.com/v1/search"
                ctx.log(f"Checkpoint: Planetary Computer unavailable ({primary_error}); trying AWS Earth Search.")
                try:
                    res = self._http_json(fallback_url, {"collections": [col], "bbox": bbox, "limit": limit})
                    source = "aws_earth_search"
                except RuntimeError as fallback_error:
                    raise RuntimeError(
                        "STAC data source failed at both Planetary Computer and AWS Earth Search. "
                        "Check internet access or provide local rasters."
                    ) from fallback_error
            ctx.log(f"Checkpoint: remote response received; validating {len(res.get('features', []))} scene records.")
            features = []
            downloaded_assets = []
            raster_layers = []
            download_assets = config.get("download_assets", False)
            if isinstance(download_assets, str):
                download_assets = download_assets.strip().lower() in {"1", "true", "yes", "on"}
            project_id = str(ctx.metadata.get("project_id") or config.get("project_id") or "").strip()
            asset_key = str(config.get("asset_key") or "preview").strip()

            def _asset_key_list(value: Any) -> List[str]:
                if isinstance(value, list):
                    values = value
                else:
                    text = str(value or "").strip()
                    if not text:
                        return []
                    try:
                        parsed = json.loads(text)
                        values = parsed if isinstance(parsed, list) else text.split(",")
                    except (TypeError, ValueError, json.JSONDecodeError):
                        values = text.split(",")
                return list(dict.fromkeys(str(item).strip() for item in values if str(item).strip()))

            requested_asset_keys = _asset_key_list(config.get("asset_keys")) or ([asset_key] if asset_key and asset_key != "auto" else [])
            required_asset_keys = [key.upper() for key in _asset_key_list(config.get("required_asset_keys"))]
            raw_max_downloads = str(config.get("max_downloads") or "all").strip().lower()
            is_dem_collection = "dem" in col.lower() or col.lower() in {"nasadem", "alos-dem"}
            if raw_max_downloads in {"all", "0", "*"}:
                max_downloads = 4 if is_dem_collection else max(6, 4 * max(1, len(requested_asset_keys)))
            else:
                max_downloads = max(1, min(int(raw_max_downloads), 50))
            if is_dem_collection and raw_max_downloads == "1":
                max_downloads = 4
            if download_assets and not project_id:
                raise ValueError("A project_id is required to save downloaded raster assets into the project data lake.")
            if download_assets and is_dem_collection:
                if any(link.get("rel") == "next" for link in res.get("links", []) if isinstance(link, dict)):
                    raise ValueError("DEM search has more results than one page; reduce the bounding box before downloading so coverage is complete.")
                if len(res.get("features", [])) > max_downloads:
                    raise ValueError(
                        f"DEM boundary intersects {len(res['features'])} tiles, exceeding the download limit of {max_downloads}. "
                        "Reduce the bounding box or explicitly increase max_downloads before running."
                    )

            def _asset_record(key: str, value: Any) -> Optional[Dict[str, Any]]:
                if not isinstance(value, dict) or not value.get("href"):
                    return None
                roles = value.get("roles") or []
                if any(str(role).lower() == "metadata" for role in roles):
                    return None
                return {
                    "key": key,
                    "href": value.get("href"),
                    "type": value.get("type"),
                    "title": value.get("title"),
                    "roles": roles,
                    "gsd": value.get("gsd"),
                    "shape": value.get("proj:shape"),
                    "crs": value.get("proj:epsg"),
                }

            stac_features = sorted(
                res.get("features", []),
                key=lambda feat: float((feat.get("properties") or {}).get("eo:cloud_cover") if (feat.get("properties") or {}).get("eo:cloud_cover") is not None else 100.0),
            )
            for f in stac_features:
                props = f.get("properties", {})
                raw_assets = f.get("assets") or {}
                asset_records = [r for k, v in raw_assets.items() if (r := _asset_record(k, v))]
                chosen_assets = []
                for requested_key in requested_asset_keys:
                    chosen = next((item for item in asset_records if item["key"].upper() == requested_key.upper()), None)
                    if chosen:
                        chosen_assets.append(chosen)
                if not chosen_assets:
                    preferred = (("data", "elevation", "dem", "rendered_preview", "preview")
                                 if is_dem_collection else
                                 ("rendered_preview", "preview", "B04", "B03", "B02", "visual"))
                    for preferred_key in preferred:
                        chosen = next((item for item in asset_records if item["key"] == preferred_key), None)
                        if chosen:
                            chosen_assets.append(chosen)
                            break
                available_keys = {str(item["key"]).upper() for item in asset_records}
                missing_required = [key for key in required_asset_keys if key not in available_keys]
                if missing_required:
                    raise RuntimeError(
                        f"Scene '{f.get('id')}' is missing required raster asset(s): {', '.join(missing_required)}."
                    )
                downloaded_for_scene = []
                if download_assets and chosen_assets:
                    from core.data_lake import download_asset, download_asset_window, list_manifests

                    scene_id = str(f.get("id") or "scene")
                    for chosen in chosen_assets:
                        if len(downloaded_assets) >= max_downloads:
                            break
                        media_type = str(chosen.get("type") or "").lower()
                        ext = ".tif" if "tif" in media_type else (".png" if "png" in media_type else (".jpg" if "jpeg" in media_type or "jpg" in media_type else ".bin"))
                        filename = f"{scene_id}_{chosen['key']}{ext}"

                        def _download_progress(event: Dict[str, Any], asset_name: str = str(chosen["key"])) -> None:
                            if ctx.is_cancelled():
                                raise RuntimeError("Raster download cancelled before downstream processing.")
                            downloaded_bytes = int(event.get("downloaded_bytes") or 0)
                            total_bytes = int(event.get("total_bytes") or 0)
                            percent = event.get("percent")
                            if percent is None:
                                ctx.log(f"Download progress '{asset_name}': {downloaded_bytes} bytes")
                            else:
                                ctx.log(f"Download progress '{asset_name}': {downloaded_bytes}/{total_bytes} bytes ({percent:.2f}%)")

                        download_metadata = {
                            "scene_id": scene_id,
                            "collection": col,
                            "asset_key": chosen["key"],
                            "media_type": chosen.get("type"),
                            "acquisition_date": props.get("datetime"),
                            "bbox": f.get("bbox"),
                            "crs": chosen.get("crs") or props.get("proj:epsg"),
                            "gsd": chosen.get("gsd"),
                            "native_shape": chosen.get("shape"),
                        }
                        downloaded = None
                        asset_path = urllib.parse.urlsplit(chosen["href"]).path.lower()
                        clip_raster = config.get("clip_to_bbox", True) and ("tif" in media_type or asset_path.endswith((".tif", ".tiff")))
                        if clip_raster:
                            requested_bbox = [float(v) for v in bbox]
                            for manifest in reversed(list_manifests(project_id)):
                                if (manifest.get("source_url") == chosen.get("href")
                                        and manifest.get("download_mode") == "cog_window"
                                        and manifest.get("requested_bbox_wgs84") == requested_bbox
                                        and os.path.isfile(str(manifest.get("path") or ""))):
                                    downloaded = manifest
                                    ctx.log(f"Reusing verified cached raster '{chosen['key']}'")
                                    break
                        if downloaded is None and clip_raster:
                            downloaded = download_asset_window(
                                project_id,
                                chosen["href"],
                                bbox=bbox,
                                filename=filename,
                                metadata=download_metadata,
                                progress_callback=_download_progress,
                            )
                        elif downloaded is None:
                            downloaded = download_asset(
                                project_id,
                                chosen["href"],
                                filename=filename,
                                metadata=download_metadata,
                                progress_callback=_download_progress,
                            )
                        downloaded["file_url"] = f"/api/data/file/{project_id}/{downloaded['asset_id']}"
                        downloaded["preview_url"] = f"/api/raster/preview?path={urllib.parse.quote(downloaded['path'])}" if ext == ".tif" else downloaded["file_url"]
                        downloaded_assets.append(downloaded)
                        downloaded_for_scene.append(downloaded)
                        rl = self._raster_layer_from_download(downloaded, props.get("datetime"))
                        if rl:
                            raster_layers.append(rl)
                downloaded = downloaded_for_scene[0] if downloaded_for_scene else None
                features.append({
                    "type": "Feature",
                    "id": f.get("id"),
                    "geometry": f.get("geometry"),
                    "properties": {
                        "id": f.get("id"),
                        "datetime": props.get("datetime"),
                        "cloud_cover": props.get("eo:cloud_cover", 0),
                        "source": source,
                        "collection": col,
                        "assets": {k: v.get("href") for k, v in raw_assets.items() if isinstance(v, dict) and v.get("href")},
                        "asset_details": asset_records,
                        "downloaded_asset": downloaded,
                        "downloaded_assets": downloaded_for_scene,
                    },
                })
            fc: Dict[str, Any] = {"type": "FeatureCollection", "features": features}
            mosaic_layer = None
            from core.data_lake import clip_raster_to_boundary, mosaic_raster_assets

            boundary_fc = None
            upstream_data = inputs.get("data") or inputs.get("event") or inputs.get("input")
            if isinstance(upstream_data, dict):
                b_feats = [
                    bf for bf in (upstream_data.get("features") or [])
                    if isinstance(bf, dict)
                    and (bf.get("geometry") or {}).get("type") in ("Polygon", "MultiPolygon")
                    and (bf.get("properties") or {}).get("layer_type") == "boundary"
                ]
                if b_feats:
                    boundary_fc = {"type": "FeatureCollection", "features": b_feats}

            if len(downloaded_assets) > 1:
                by_key: Dict[str, List[Dict[str, Any]]] = {}
                for item in downloaded_assets:
                    if str(item.get("path") or "").lower().endswith((".tif", ".tiff")):
                        k = str(item.get("asset_key") or "raster").upper()
                        by_key.setdefault(k, []).append(item)
                mosaicked_assets: List[Dict[str, Any]] = []
                for k, group in by_key.items():
                    if len(group) > 1:
                        try:
                            m = mosaic_raster_assets(
                                project_id,
                                group,
                                filename=f"{col.replace('/', '_')}_{k}_mosaic.tif",
                                metadata={"collection": col, "asset_key": k, "bbox": bbox, "tile_count": len(group)},
                            )
                            if boundary_fc:
                                m = clip_raster_to_boundary(project_id, m, boundary_fc, filename=f"{col.replace('/', '_')}_{k}_clipped.tif")
                            mosaicked_assets.append(m)
                        except Exception as m_exc:
                            ctx.log(f"Mosaic warning for {k}: {m_exc}")
                if mosaicked_assets:
                    downloaded_assets.extend(mosaicked_assets)
                    raster_layers = [layer for m in mosaicked_assets if (layer := self._raster_layer_from_download(m))]
                    mosaic_layer = raster_layers[0] if raster_layers else None
            elif boundary_fc and len(downloaded_assets) == 1:
                single = downloaded_assets[0]
                if str(single.get("path") or "").lower().endswith((".tif", ".tiff")):
                    try:
                        clipped = clip_raster_to_boundary(project_id, single, boundary_fc)
                        downloaded_assets[0] = clipped
                        cl = self._raster_layer_from_download(clipped)
                        if cl:
                            raster_layers = [cl]
                            mosaic_layer = cl
                    except Exception as c_exc:
                        ctx.log(f"Boundary clip warning: {c_exc}")

            if raster_layers:
                fc["raster_layer"] = mosaic_layer or raster_layers[0]
                fc["raster_layers"] = raster_layers
            if mosaic_layer:
                fc["mosaic_layer"] = mosaic_layer
            if downloaded_assets:
                fc["downloaded_assets"] = downloaded_assets
                fc["raster_assets"] = {str(item.get("asset_key")).upper(): item for item in downloaded_assets if item.get("asset_key")}
                first_feature = features[0].get("properties", {}) if features else {}
                fc["scene_id"] = first_feature.get("id")
                fc["scene_metadata"] = {
                    "asset_id": downloaded_assets[0].get("asset_id"),
                    "acquisition_date": first_feature.get("datetime"),
                    "source_url": downloaded_assets[0].get("source_url"),
                }
            dedup_key = f"{source}:{features[0]['id']}" if features else f"{source}:empty"
            return NodeResult(
                status="success",
                outputs={"data": fc, "dedup_key": dedup_key, "source": source, "downloaded_assets": downloaded_assets, "raster_layer": mosaic_layer or (raster_layers[0] if raster_layers else None)},
                preview={"type": "geojson", "geojson": fc, "raster_layer": mosaic_layer or (raster_layers[0] if raster_layers else None)},
                metrics={
                    "items_fetched": len(features),
                    "source": source,
                    "real_data": True,
                    "assets_available": sum(bool(f.get("properties", {}).get("assets")) for f in features),
                    "assets_downloaded": len(downloaded_assets),
                    "downloaded_bytes": sum(int(item.get("size_bytes") or 0) for item in downloaded_assets),
                    "raster_layers": len(raster_layers),
                },
                summary=f"{source}: {len(features)} scenes; downloaded {len(downloaded_assets)} raster asset(s)",
            )

        if source == "usgs_feeds":
            global_feeds = {
                "all_hour", "all_day", "m1.0_day", "m2.5_day", "m4.5_day", "significant_day",
                "all_week", "m2.5_week", "m4.5_week", "all_month",
            }
            if collection in global_feeds:
                usgs_col = collection
            elif collection == "bbox_query":
                usgs_col = "bbox_query"
            else:
                usgs_col = "bbox_query" if bbox is not None else "all_day"

            if usgs_col != "bbox_query":
                feed_slug = usgs_col[1:] if usgs_col.startswith("m") else usgs_col
                usgs_url = f"https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/{feed_slug}.geojson"
                usgs = self._http_json(usgs_url)
            else:
                assert bbox is not None
                min_lon, min_lat, max_lon, max_lat = bbox
                min_mag = float(config.get("min_magnitude") or 2.0)
                fdsn_url = (
                    "https://earthquake.usgs.gov/fdsnws/event/1/query?format=geojson"
                    f"&minlatitude={max(-90.0, min_lat - 3.0):.3f}&maxlatitude={min(90.0, max_lat + 3.0):.3f}"
                    f"&minlongitude={max(-180.0, min_lon - 3.0):.3f}&maxlongitude={min(180.0, max_lon + 3.0):.3f}"
                    f"&minmagnitude={min_mag}&limit={max(limit, 10)}"
                )
                try:
                    usgs = self._http_json(fdsn_url)
                except Exception as exc:
                    raise RuntimeError(f"USGS bbox query failed for {bbox}: {exc}") from exc

            features = []
            for raw_feature in (usgs.get("features", []) or []):
                if not isinstance(raw_feature, dict):
                    continue
                if bbox is not None and usgs_col != "bbox_query":
                    coords = ((raw_feature.get("geometry") or {}).get("coordinates")) or []
                    if len(coords) >= 2:
                        lon_v, lat_v = float(coords[0]), float(coords[1])
                        if not (bbox[0] <= lon_v <= bbox[2] and bbox[1] <= lat_v <= bbox[3]):
                            continue
                feature = dict(raw_feature)
                properties = dict(feature.get("properties") or {})
                properties.setdefault("source", source)
                properties.setdefault("collection", usgs_col)
                feature["properties"] = properties
                features.append(feature)
                if len(features) >= limit:
                    break
            mags = [float(f["properties"]["mag"]) for f in features if isinstance((f.get("properties") or {}).get("mag"), (int, float))]
            metrics = {
                "earthquakes": len(features),
                "feature_count": len(features),
                **({"max_magnitude": round(max(mags), 2), "mean_magnitude": round(sum(mags) / len(mags), 2)} if mags else {}),
            }
            fc = {"type": "FeatureCollection", "features": features, "metrics": metrics}
            top_id = features[0].get("id") if features else "none"
            scope_lbl = f"bbox {bbox}" if bbox is not None else f"global ({usgs_col})"
            return NodeResult(
                status="success",
                outputs={"data": fc, "dedup_key": f"usgs:{usgs_col}:{top_id}", "source": source},
                preview={"type": "geojson", "geojson": fc},
                metrics=metrics,
                summary=f"USGS ({scope_lbl}): {len(features)} earthquake event(s)",
            )

        if source == "nasa_eonet":
            eonet_url = f"https://eonet.gsfc.nasa.gov/api/v3/events?status=open&limit={max(limit, 25)}&days=30"
            if bbox is not None:
                # EONET bbox param order is minLon,maxLat,maxLon,minLat; we also verify client-side.
                pass
            eonet = self._http_json(eonet_url)
            wanted = str(collection or "all").strip().lower()
            features = []
            for event in (eonet.get("events", []) or []):
                if not isinstance(event, dict):
                    continue
                categories = event.get("categories") or []
                category_names = [str(c.get("title") or c.get("id") or "").strip() for c in categories if isinstance(c, dict)]
                if wanted not in ("", "all") and not any(wanted in c.lower() for c in category_names):
                    continue
                geometries = event.get("geometry") or []
                point = None
                timestamp = None
                if geometries and isinstance(geometries[-1], dict):
                    point = geometries[-1].get("coordinates")
                    timestamp = geometries[-1].get("date")
                if not isinstance(point, list) or len(point) < 2 or not isinstance(point[0], (int, float)):
                    continue
                lon, lat = float(point[0]), float(point[1])
                if bbox is not None and not (bbox[0] <= lon <= bbox[2] and bbox[1] <= lat <= bbox[3]):
                    continue
                features.append({
                    "type": "Feature",
                    "id": event.get("id"),
                    "geometry": {"type": "Point", "coordinates": [lon, lat]},
                    "properties": {
                        "title": event.get("title"),
                        "source": source,
                        "collection": ", ".join(category_names) or wanted,
                        "categories": category_names,
                        "datetime": timestamp,
                        "link": event.get("link"),
                    },
                })
                if len(features) >= limit:
                    break
            fc = {"type": "FeatureCollection", "features": features}
            return NodeResult(
                status="success",
                outputs={"data": fc, "source": source},
                preview={"type": "geojson", "geojson": fc},
                metrics={"events_count": len(features), "feature_count": len(features)},
                summary=f"NASA EONET ({'bbox' if bbox is not None else 'global'}): {len(features)} active event(s)",
            )

        if source == "openstreetmap":
            raw_cols = [c.strip().lower() for c in str(collection or "amenity").split(",") if c.strip()] or ["amenity"]
            osm_limit = max(int(limit or 5), 100)
            wants_boundary = any(c in ("boundary", "boundaries", "border", "admin") for c in raw_cols)
            overpass_cols = [c for c in raw_cols if c not in ("boundary", "boundaries", "border", "admin")]
            features = []
            if wants_boundary:
                place_name = str(config.get("place_name") or "").strip()
                nom_urls = []
                if place_name:
                    nom_urls.append(
                        f"https://nominatim.openstreetmap.org/search?q={urllib.parse.quote(place_name)}&format=geojson&polygon_geojson=1&limit=5"
                    )
                if bbox is not None:
                    c_lat = (bbox[1] + bbox[3]) / 2.0
                    c_lon = (bbox[0] + bbox[2]) / 2.0
                    nom_urls.append(
                        f"https://nominatim.openstreetmap.org/reverse?lat={c_lat:.5f}&lon={c_lon:.5f}&format=geojson&polygon_geojson=1&zoom=10"
                    )
                for b_url in nom_urls:
                    try:
                        b_fc = self._http_json(b_url, timeout=15)
                        b_feats = [
                            bf for bf in (b_fc.get("features", []) if isinstance(b_fc, dict) else [])
                            if isinstance(bf, dict) and (bf.get("geometry") or {}).get("type") in ("Polygon", "MultiPolygon")
                        ]
                        if b_feats:
                            bf0 = b_feats[0]
                            bf0.setdefault("properties", {})["layer_type"] = "boundary"
                            bf0["properties"].setdefault("source", source)
                            features.append(bf0)
                            break
                    except Exception:
                        continue

            if overpass_cols:
                if bbox is None:
                    return NodeResult(status="failed", error="OpenStreetMap feature layers require a verified bounding box.")
                min_lon, min_lat, max_lon, max_lat = bbox
                per_limit = max(8, osm_limit // max(1, len(overpass_cols)))
                lon_span = max(0.001, max_lon - min_lon)
                lat_span = max(0.001, max_lat - min_lat)
                grid_n = 3 if (lon_span * lat_span) > 0.2 else (2 if (lon_span * lat_span) > 0.04 else 1)
                seen_osm_ids = set()
                osm_elements = []
                tile_limit = max(120, per_limit)
                for gx in range(grid_n):
                    for gy in range(grid_n):
                        t_min_lon = min_lon + (lon_span * gx) / grid_n
                        t_max_lon = min_lon + (lon_span * (gx + 1)) / grid_n
                        t_min_lat = min_lat + (lat_span * gy) / grid_n
                        t_max_lat = min_lat + (lat_span * (gy + 1)) / grid_n
                        tile_queries = []
                        for col_tag in overpass_cols:
                            osm_elem = "nwr"
                            if "=" in col_tag:
                                k, v = col_tag.split("=", 1)
                                tag_filter = f'["{k}"="{v}"]'
                            elif col_tag in ("water", "waterway"):
                                tag_filter = '["natural"="water"]'
                            elif col_tag in ("park", "parks", "green"):
                                tag_filter = '["leisure"="park"]'
                                osm_elem = "way"
                            elif col_tag in ("building", "buildings"):
                                tag_filter = '["building"]'
                                osm_elem = "way"
                            elif col_tag in ("road", "roads", "highway", "street", "streets"):
                                tag_filter = '["highway"]'
                                osm_elem = "way"
                            else:
                                tag_filter = f'["{col_tag}"]'
                            tile_queries.append(f"{osm_elem}{tag_filter}({t_min_lat:.5f},{t_min_lon:.5f},{t_max_lat:.5f},{t_max_lon:.5f});out geom {tile_limit};")
                        q = "[out:json][timeout:18];" + "".join(tile_queries)
                        for mirror in (
                            "https://overpass-api.de/api/interpreter?data=",
                            "https://overpass.kumi.systems/api/interpreter?data=",
                            "https://maps.mail.ru/osm/tools/overpass/api/interpreter?data=",
                        ):
                            try:
                                tile_osm = self._http_json(mirror + urllib.parse.quote(q), timeout=18)
                                if tile_osm and tile_osm.get("elements"):
                                    for el in tile_osm["elements"]:
                                        ek = (el.get("type"), el.get("id"))
                                        if ek not in seen_osm_ids:
                                            seen_osm_ids.add(ek)
                                            osm_elements.append(el)
                                    break
                            except Exception:
                                continue
                if osm_elements:
                    polygon_tags = {"building", "landuse", "natural", "leisure", "amenity", "boundary"}
                    for el in osm_elements:
                        tags = dict(el.get("tags", {}) or {})
                        tags.setdefault("source", source)
                        geom_obj = None
                        if el.get("type") == "node" and "lon" in el and "lat" in el:
                            geom_obj = {"type": "Point", "coordinates": [el["lon"], el["lat"]]}
                        elif isinstance(el.get("geometry"), list) and len(el["geometry"]) >= 2:
                            coords = [[pt["lon"], pt["lat"]] for pt in el["geometry"] if "lon" in pt and "lat" in pt]
                            if len(coords) >= 2:
                                is_closed = (coords[0] == coords[-1]) and len(coords) >= 4
                                wants_poly = any(k in tags for k in polygon_tags) and "highway" not in tags and "waterway" not in tags
                                if is_closed and wants_poly:
                                    geom_obj = {"type": "Polygon", "coordinates": [coords]}
                                elif len(coords) >= 3 and wants_poly:
                                    geom_obj = {"type": "Polygon", "coordinates": [coords + [coords[0]]]}
                                else:
                                    geom_obj = {"type": "LineString", "coordinates": coords}
                        elif isinstance(el.get("center"), dict):
                            c = el["center"]
                            geom_obj = {"type": "Point", "coordinates": [c["lon"], c["lat"]]}
                        if geom_obj:
                            features.append({"type": "Feature", "id": str(el.get("id")), "geometry": geom_obj, "properties": tags})

            fc = {"type": "FeatureCollection", "features": features}
            poly_cnt = sum(1 for f in features if (f.get("geometry") or {}).get("type") in ("Polygon", "MultiPolygon"))
            line_cnt = sum(1 for f in features if (f.get("geometry") or {}).get("type") in ("LineString", "MultiLineString"))
            pt_cnt = sum(1 for f in features if (f.get("geometry") or {}).get("type") == "Point")
            return NodeResult(
                status="success",
                outputs={"data": fc, "dedup_key": f"osm:{','.join(raw_cols)}:{len(features)}:{bbox}", "source": source},
                preview={"type": "geojson", "geojson": fc},
                metrics={"osm_features": len(features), "feature_count": len(features), "polygons": poly_cnt, "lines": line_cnt, "points": pt_cnt},
                summary=f"OSM ({','.join(raw_cols)}): {len(features)} features ({poly_cnt} polygons, {line_cnt} lines, {pt_cnt} points)",
            )

        if source == "open_meteo":
            assert bbox is not None
            lat = (bbox[1] + bbox[3]) / 2.0
            lon = (bbox[0] + bbox[2]) / 2.0
            url = (
                f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
                "&current=temperature_2m,relative_humidity_2m,apparent_temperature,precipitation,rain,weather_code,wind_speed_10m,wind_direction_10m,wind_gusts_10m"
                "&hourly=temperature_2m,precipitation,rain,weather_code,wind_speed_10m,wind_direction_10m&forecast_days=1"
            )
            meteo = self._http_json(url)
            current = meteo.get("current", {}) or {}
            hourly = meteo.get("hourly", {})
            times = hourly.get("time", [])[:12]
            temps = hourly.get("temperature_2m", [])[:12]
            rain = hourly.get("rain", [])[:12]
            wind = hourly.get("wind_speed_10m", [])[:12]
            weather_codes = hourly.get("weather_code", [])[:12]
            current_temp = current.get("temperature_2m", temps[0] if temps else None)
            current_rain = current.get("rain", current.get("precipitation", rain[0] if rain else None))
            current_wind = current.get("wind_speed_10m", wind[0] if wind else None)
            current_code = current.get("weather_code", weather_codes[0] if weather_codes else None)
            code_names = {0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast", 45: "Fog", 48: "Depositing rime fog", 51: "Light drizzle", 53: "Drizzle", 55: "Dense drizzle", 61: "Light rain", 63: "Rain", 65: "Heavy rain", 71: "Light snow", 73: "Snow", 75: "Heavy snow", 80: "Rain showers", 81: "Rain showers", 82: "Heavy rain showers", 95: "Thunderstorm", 96: "Thunderstorm with hail", 99: "Thunderstorm with hail"}
            fc = {
                "type": "FeatureCollection",
                "features": [{
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [lon, lat]},
                    "properties": {
                        "source": "open_meteo",
                        "collection": "forecast",
                        "latitude": lat,
                        "longitude": lon,
                        "latest_temp_c": current_temp,
                        "latest_rain_mm": current_rain,
                        "latest_wind_speed_kmh": current_wind,
                        "latest_wind_direction_deg": current.get("wind_direction_10m"),
                        "latest_wind_gusts_kmh": current.get("wind_gusts_10m"),
                        "weather_code": current_code,
                        "weather_condition": code_names.get(current_code, "Unknown") if current_code is not None else None,
                        "current_humidity_pct": current.get("relative_humidity_2m"),
                        "apparent_temperature_c": current.get("apparent_temperature"),
                        "times": times,
                        "temperatures": temps,
                        "rain": rain,
                        "wind_speed": wind,
                        "weather_codes": weather_codes,
                    },
                }],
            }
            dedup_key = f"open_meteo:{lat:.2f},{lon:.2f}:{times[0] if times else 'now'}"
            return NodeResult(
                status="success",
                outputs={"data": fc, "dedup_key": dedup_key, "source": source},
                preview={"type": "geojson", "geojson": fc},
                metrics={"current_temp_c": current_temp, "current_rain_mm": current_rain, "wind_speed_kmh": current_wind, "weather_code": current_code, "weather_condition": code_names.get(current_code, "Unknown") if current_code is not None else None},
                summary=f"Open-Meteo: {current_temp if current_temp is not None else '?'}°C, {code_names.get(current_code, 'Unknown') if current_code is not None else 'Unknown'}",
            )

        if source in ("open_meteo_aqi", "open_meteo_air_quality"):
            assert bbox is not None
            lat = (bbox[1] + bbox[3]) / 2.0
            lon = (bbox[0] + bbox[2]) / 2.0
            url = f"https://air-quality-api.open-meteo.com/v1/air-quality?latitude={lat:.4f}&longitude={lon:.4f}&hourly=pm10,pm2_5,us_aqi&forecast_days=1"
            aqi = self._http_json(url, timeout=15)
            hourly = aqi.get("hourly", {})
            times = [str(t).split("T")[-1] for t in (hourly.get("time") or [])[:24]]
            us_aqi = [float(v) if v is not None else 0.0 for v in (hourly.get("us_aqi") or [])[:len(times)]]
            pm25 = [float(v) if v is not None else 0.0 for v in (hourly.get("pm2_5") or [])[:len(times)]]
            latest_aqi = us_aqi[-1] if us_aqi else None
            latest_pm25 = pm25[-1] if pm25 else None
            fc = {"type": "FeatureCollection", "features": [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]}, "properties": {"source": source, "us_aqi": latest_aqi, "pm2_5": latest_pm25, "times": times, "us_aqi_series": us_aqi}}]}
            metrics = {"us_aqi": latest_aqi, "pm2_5": latest_pm25, "max_aqi": max(us_aqi) if us_aqi else None, "feature_count": 1}
            return NodeResult(
                status="success",
                outputs={"data": fc, "chart": {"label": "US AQI", "labels": times, "values": us_aqi}, "metrics": metrics, "dedup_key": f"aqi:{lat:.3f},{lon:.3f}:{times[-1] if times else ''}", "source": source},
                preview={"type": "geojson", "geojson": fc},
                metrics=metrics,
                summary=f"Open-Meteo AQI: US AQI={latest_aqi}, PM2.5={latest_pm25}",
            )

        if source in ("open_meteo_flood", "glofas"):
            assert bbox is not None
            lat = (bbox[1] + bbox[3]) / 2.0
            lon = (bbox[0] + bbox[2]) / 2.0
            url = f"https://flood-api.open-meteo.com/v1/flood?latitude={lat:.4f}&longitude={lon:.4f}&daily=river_discharge&forecast_days=7"
            flood = self._http_json(url)
            daily = flood.get("daily", {})
            dates = daily.get("time", [])[:7]
            discharge = [float(v or 0) for v in (daily.get("river_discharge") or [])[:7]]
            peak_q = round(max(discharge) if discharge else 0.0, 2)
            fc = {
                "type": "FeatureCollection",
                "features": [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]}, "properties": {"title": f"River Discharge ({peak_q} m³/s)", "source": "open_meteo_flood", "peak_discharge_m3s": peak_q}}],
            }
            return NodeResult(
                status="success",
                outputs={
                    "data": {"geojson": fc, "chart": {"label": "River Discharge (m³/s)", "labels": dates, "values": discharge}, "metrics": {"peak_discharge_m3s": peak_q, "days": len(dates)}},
                    "dedup_key": f"flood:{lat:.2f},{lon:.2f}:{dates[0] if dates else 'now'}",
                    "source": source,
                },
                preview={"type": "geojson", "geojson": fc},
                metrics={"peak_discharge_m3s": peak_q},
                summary=f"Flood API: peak {peak_q} m³/s",
            )

        if source == "esri_world_imagery":
            assert bbox is not None
            import numpy as np
            import rasterio
            from PIL import Image
            from rasterio.transform import from_bounds as transform_from_bounds
            from core.data_lake import lake_root, save_manifest

            project_id = str(ctx.metadata.get("project_id") or config.get("project_id") or "").strip()
            if not project_id:
                raise ValueError("A project_id is required to save Esri World Imagery GeoTIFF.")
            c_lon = (bbox[0] + bbox[2]) / 2.0
            c_lat = (bbox[1] + bbox[3]) / 2.0
            zoom = 18 if "z18" in str(collection or "").lower() else 17

            def _deg2num(lat_deg: float, lon_deg: float, z: int):
                lat_rad = math.radians(lat_deg)
                x = int((lon_deg + 180.0) / 360.0 * (2 ** z))
                y = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * (2 ** z))
                return x, y

            def _tile_bounds_3857(z: int, tx: int, ty: int):
                origin = 20037508.342789244
                res = (2.0 * origin) / (2 ** z)
                left = -origin + tx * res
                right = left + res
                top = origin - ty * res
                bottom = top - res
                return left, bottom, right, top

            x0, y1 = _deg2num(bbox[1], bbox[0], zoom)
            x1, y0 = _deg2num(bbox[3], bbox[2], zoom)
            while zoom > 13 and ((x1 - x0 + 1) * (y1 - y0 + 1)) > 220:
                zoom -= 1
                x0, y1 = _deg2num(bbox[1], bbox[0], zoom)
                x1, y0 = _deg2num(bbox[3], bbox[2], zoom)
            xs = list(range(x0, x1 + 1))
            ys = list(range(y0, y1 + 1))
            cx, cy = xs[len(xs) // 2], ys[len(ys) // 2]

            def _fetch_tile(tx_ty):
                tx, ty = tx_ty
                url = f"https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{zoom}/{ty}/{tx}"
                req = urllib.request.Request(url, headers={"User-Agent": "Caldrexa/2.0"})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    img = Image.open(io.BytesIO(resp.read())).convert("RGB")
                return tx, ty, np.asarray(img, dtype=np.uint8)

            canvas = np.zeros((len(ys) * 256, len(xs) * 256, 3), dtype=np.uint8)
            pairs = [(tx, ty) for ty in ys for tx in xs]
            with ThreadPoolExecutor(max_workers=8) as pool:
                for tx, ty, arr in pool.map(_fetch_tile, pairs):
                    canvas[ys.index(ty) * 256:(ys.index(ty) + 1) * 256, xs.index(tx) * 256:(xs.index(tx) + 1) * 256] = arr

            left, _, _, top = _tile_bounds_3857(zoom, xs[0], ys[0])
            _, bottom, right, _ = _tile_bounds_3857(zoom, xs[-1], ys[-1])
            h, w, _ = canvas.shape
            transform = transform_from_bounds(left, bottom, right, top, w, h)
            raw_dir = os.path.join(lake_root(project_id), "raw")
            os.makedirs(raw_dir, exist_ok=True)
            tif_name = f"esri_world_imagery_z{zoom}_{cx}_{cy}.tif"
            tif_path = os.path.join(raw_dir, tif_name)
            with rasterio.open(
                tif_path, "w", driver="GTiff", height=h, width=w, count=3,
                dtype="uint8", crs="EPSG:3857", transform=transform, compress="deflate",
            ) as dst:
                for b_idx in range(3):
                    dst.write(canvas[:, :, b_idx], b_idx + 1)
            downloaded = save_manifest(project_id, {
                "filename": tif_name,
                "path": tif_path,
                "source_url": f"https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{zoom}/{cy}/{cx}",
                "media_type": "image/tiff",
                "size_bytes": os.path.getsize(tif_path),
                "status": "verified",
                "asset_key": "visual",
                "crs": "EPSG:3857",
            })
            raster_layer = self._raster_layer_from_download(downloaded, time.strftime("%Y-%m-%d"))
            if not raster_layer:
                raise RuntimeError("Failed to build georeferenced raster layer from Esri World Imagery.")
            minx, miny, maxx, maxy = raster_layer["bounds_4326"]
            fc = {
                "type": "FeatureCollection",
                "features": [{
                    "type": "Feature",
                    "id": f"esri_z{zoom}_{cx}_{cy}",
                    "geometry": {"type": "Polygon", "coordinates": [[[minx, miny], [maxx, miny], [maxx, maxy], [minx, maxy], [minx, miny]]]},
                    "properties": {"source": "Esri World Imagery", "zoom": zoom, "acquisition_date": time.strftime("%Y-%m-%d"), "center_lat": c_lat, "center_lon": c_lon},
                }],
                "raster_layer": raster_layer,
                "raster_layers": [raster_layer],
                "downloaded_assets": [downloaded],
            }
            return NodeResult(
                status="success",
                outputs={"data": fc, "downloaded_assets": [downloaded], "raster_layer": raster_layer, "raster_layers": [raster_layer], "dedup_key": f"esri_z{zoom}:{cx},{cy}", "source": source},
                preview={"type": "geojson", "geojson": fc, "raster_layer": raster_layer},
                metrics={"zoom_level": zoom, "width_px": w, "height_px": h, "acquisition_date": time.strftime("%Y-%m-%d"), "features": 1},
                summary=f"Esri World Imagery z{zoom} ({w}x{h}px) georeferenced at ({c_lat:.4f}, {c_lon:.4f})",
            )

        if source == "wikipedia_geo":
            assert bbox is not None
            lat = (bbox[1] + bbox[3]) / 2.0
            lon = (bbox[0] + bbox[2]) / 2.0
            rad = 5000 if collection == "radius_5km" else (25000 if collection == "radius_25km" else 10000)
            url = f"https://en.wikipedia.org/w/api.php?action=query&list=geosearch&gscoord={lat:.4f}|{lon:.4f}&gsradius={rad}&gslimit={limit}&format=json"
            wiki = self._http_json(url)
            items = wiki.get("query", {}).get("geosearch", [])
            features, labels, values = [], [], []
            for it in items:
                features.append({
                    "type": "Feature",
                    "id": str(it.get("pageid")),
                    "geometry": {"type": "Point", "coordinates": [it["lon"], it["lat"]]},
                    "properties": {"title": it.get("title"), "dist_m": it.get("dist"), "source": "wikipedia_geo"},
                })
                labels.append(str(it.get("title", ""))[:15])
                values.append(float(it.get("dist") or 0))
            fc = {"type": "FeatureCollection", "features": features}
            return NodeResult(
                status="success",
                outputs={"data": {"geojson": fc, "chart": {"label": "Distance (m)", "labels": labels, "values": values}, "metrics": {"landmarks": len(features)}}, "dedup_key": f"wiki:{lat:.2f},{lon:.2f}:{len(features)}", "source": source},
                preview={"type": "geojson", "geojson": fc},
                metrics={"landmarks": len(features)},
                summary=f"Wikipedia Geo: {len(features)} places",
            )

        if source == "gee":
            from core.gee_auth import initialize_gee
            try:
                initialize_gee(raise_errors=True)
            except RuntimeError as exc:
                return NodeResult(status="failed", error=str(exc))
            return NodeResult(
                status="success",
                outputs={"data": {"type": "FeatureCollection", "features": [], "bbox": bbox, "collection": collection}, "dedup_key": f"gee:{collection}:{bbox}"},
                summary=f"GEE configured for {collection}",
            )

        from core.universal_data_engine import run_extended_catalog_provider
        ext_cat = run_extended_catalog_provider(source, collection, bbox, limit, config, ctx)
        if ext_cat is not None:
            return ext_cat

        return NodeResult(status="failed", error=f"Unsupported data source '{source}'.")


# ============================================================
# 3. UNIVERSAL PROCESSING NODE
# ============================================================
@register_node
class ProcessingNode(BaseNode):
    node_type = "processing"
    title = "Processing"
    category = "process"
    description = "Universal compute & AI engine: Python, GIS, remote sensing, AI/LLM reasoning, external ML/vision models (SAM3, Replicate), and custom algorithms."
    icon = "cpu"
    worker_tag = "default"
    capabilities = ["python", "gis", "remote_sensing", "ai", "ml", "external_model", "sam3", "gas_agent"]
    inputs = [
        NodePort(name="data", port_type=PortType.ANY, required=False, description="Input dataset, GeoJSON, raster metadata, or table"),
    ]
    outputs = [
        NodePort(name="result", port_type=PortType.ANY, description="Processed result (geojson, raster_layer, chart, table, metrics)"),
    ]
    config_schema = [
        NodeConfigField(
            name="engine",
            label="Processing Engine",
            field_type="select",
            default="python",
            options=["python", "ai_llm", "external_model", "gas_agent"],
            description="Choose Python/GIS code, AI/LLM prompt, External Vision/ML Model, or GAS Agent.",
        ),
        # Python / GIS / Scientific fields
        NodeConfigField(
            name="code",
            label="Python & GIS Processing Code",
            field_type="code",
            default=DEFAULT_PYTHON_CODE,
            show_when={"engine": ["python"]},
        ),
        NodeConfigField(
            name="scientific_mode",
            label="Enable Scientific GIS/ML Libraries (numpy, rasterio, geopandas, shapely, scipy, sklearn)",
            field_type="boolean",
            default=False,
            show_when={"engine": ["python"]},
        ),
        NodeConfigField(
            name="allowed_imports",
            label="Approved Additional Python Imports",
            field_type="text",
            default="",
            show_when={"engine": ["python"]},
        ),
        NodeConfigField(
            name="timeout_seconds",
            label="Execution Timeout (seconds)",
            field_type="number",
            default=30,
        ),
        # AI / LLM reasoning fields
        NodeConfigField(
            name="output_mode",
            label="AI Output Mode",
            field_type="select",
            default="text",
            options=["text", "json", "python_code"],
            show_when={"engine": ["ai_llm"]},
        ),
        NodeConfigField(
            name="system_prompt",
            label="System Prompt",
            field_type="text",
            default="You are a concise scientific geospatial analyst.",
            show_when={"engine": ["ai_llm"]},
        ),
        NodeConfigField(
            name="user_prompt",
            label="User Prompt (supports {{input}})",
            field_type="code",
            default="Summarize key findings from:\n{{input}}",
            show_when={"engine": ["ai_llm"]},
        ),
        # External AI/ML Model (SAM3 / Replicate / Custom) fields
        NodeConfigField(
            name="model_provider",
            label="External Model Provider",
            field_type="select",
            default="replicate",
            options=["replicate"],
            show_when={"engine": ["external_model"]},
        ),
        NodeConfigField(
            name="model_id",
            label="External Model ID / Version",
            field_type="text",
            default=DEFAULT_REPLICATE_SAM3_MODEL,
            show_when={"engine": ["external_model"]},
        ),
        NodeConfigField(
            name="prompt",
            label="Model Segmentation / Detection Prompt",
            field_type="text",
            default="",
            placeholder="e.g. solar panels, buildings, ships",
            show_when={"engine": ["external_model"]},
        ),
        NodeConfigField(
            name="threshold",
            label="Confidence Threshold",
            field_type="number",
            default=0.5,
            show_when={"engine": ["external_model"]},
        ),
        NodeConfigField(
            name="replicate_secret_name",
            label="Vault Secret Name for Model Token",
            field_type="text",
            default="REPLICATE_API_TOKEN",
            show_when={"engine": ["external_model"]},
        ),
        # GAS Agent fields
        NodeConfigField(
            name="agent_id",
            label="Geospatial Agent ID",
            field_type="text",
            default="",
            show_when={"engine": ["gas_agent"]},
        ),
        NodeConfigField(
            name="instructions",
            label="Agent Task Instructions",
            field_type="code",
            default="",
            show_when={"engine": ["gas_agent"]},
        ),
    ]

    @staticmethod
    def _infer_engine(cfg: Dict[str, Any]) -> str:
        explicit = str(cfg.get("engine") or "").strip().lower()
        if explicit in {"python", "ai_llm", "external_model", "gas_agent"}:
            return explicit
        if cfg.get("agent_id") or cfg.get("gas_agent"):
            return "gas_agent"
        if (cfg.get("model_id") or cfg.get("replicate_secret_name") or cfg.get("model_provider")) and cfg.get("prompt") and not cfg.get("code"):
            return "external_model"
        if cfg.get("user_prompt") and not cfg.get("code"):
            return "ai_llm"
        return "python"

    def _run_ai_llm(self, inputs: Dict[str, Any], cfg: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        from core.ai_router import AIRouterClient

        client = AIRouterClient()
        upstream = inputs.get("data") or inputs.get("result") or {}
        mode = str(cfg.get("output_mode") or "text").strip()
        u_prompt = str(cfg.get("user_prompt") or "Summarize {{input}}").replace("{{input}}", json.dumps(upstream, default=str)[:3000])
        s_prompt = str(cfg.get("system_prompt") or "You are a helpful geospatial analyst.")
        if mode == "python_code":
            s_prompt += " Output ONLY clean runnable Python code with `def run(inputs, config, ctx):` and no markdown explanation."
        elif mode == "json":
            s_prompt += " Output ONLY valid JSON."
        fallback_used = False
        try:
            reply = client.chat_completion(
                [{"role": "system", "content": s_prompt}, {"role": "user", "content": u_prompt}],
                max_tokens=1500,
                temperature=0.2,
            )
        except Exception as exc:
            if mode != "text" or str(cfg.get("allow_provider_fallback", "true")).lower() in {"0", "false", "no"}:
                raise
            fallback_used = True
            metrics = upstream.get("metrics") if isinstance(upstream, dict) and isinstance(upstream.get("metrics"), dict) else {}
            facts = [f"{k}={metrics[k]}" for k in ("feature_count", "events_count", "earthquakes", "mapped_features", "max_magnitude", "mean_ndvi", "latest_value") if metrics.get(k) is not None]
            source = upstream.get("source") if isinstance(upstream, dict) else None
            reply = "AI provider unavailable; deterministic verified-data summary:" + (" " + ", ".join(facts) if facts else " no numeric metrics") + (f" source={source}." if source else ".")
            ctx.log(f"AI provider unavailable; used deterministic fallback ({type(exc).__name__})")
        cleaned = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", str(reply or "").strip(), flags=re.DOTALL).strip()
        up_metrics = dict(upstream.get("metrics") or {}) if isinstance(upstream, dict) else {}
        up_metrics["ai_chars"] = len(cleaned)
        up_metrics["ai_summary"] = cleaned[:80]
        if fallback_used:
            up_metrics["ai_fallback"] = True
        out_obj: Dict[str, Any] = {"ai_text": cleaned, "upstream": upstream, "metrics": up_metrics}
        if isinstance(upstream, dict):
            for pass_key in ("geojson", "chart", "chart_type", "table", "raster_layer", "source_raster_layer", "raster_layers"):
                if upstream.get(pass_key) is not None:
                    out_obj[pass_key] = upstream[pass_key]
            if not out_obj.get("geojson") and upstream.get("type") == "FeatureCollection":
                out_obj["geojson"] = upstream
        if mode == "python_code":
            out_obj["python_code"] = cleaned
        elif mode == "json":
            try:
                out_obj["parsed_json"] = json.loads(cleaned)
            except Exception:
                pass
        ctx.log(f"AI ({mode}) reply ({len(cleaned)} chars)")
        return NodeResult(status="success", outputs={"result": out_obj}, metrics=up_metrics, summary=f"AI ({mode}): {len(cleaned)} chars")

    def _run_gas_agent(self, inputs: Dict[str, Any], cfg: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        from core.gas_bridge import CaldrexaGasBridge

        aid = str(cfg.get("agent_id") or cfg.get("gas_agent") or "").strip()
        if not aid:
            return NodeResult(status="failed", error="Processing (gas_agent) requires 'agent_id'.")
        instructions = str(cfg.get("instructions") or cfg.get("title") or "Execute geospatial task").strip()
        res = CaldrexaGasBridge().execute_gas_task(aid, instructions, {**cfg, "inputs": inputs})
        if res.get("status") != "success":
            return NodeResult(status="failed", error=str(res.get("message") or res.get("error") or "GAS execution failed"))
        return NodeResult(status="success", outputs={"result": res}, summary=str(res.get("summary") or f"GAS Agent '{aid}' executed"))

    def run(self, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        from core.code_sandbox import execute_isolated_python, validate_user_code
        from core.secrets_vault import resolve_secrets

        resolved_cfg = resolve_secrets(config or {})
        engine = self._infer_engine(resolved_cfg)

        if engine == "ai_llm":
            return self._run_ai_llm(inputs, resolved_cfg, ctx)
        if engine == "external_model":
            return ExternalModelEngine.run(inputs, resolved_cfg, ctx)
        if engine == "gas_agent":
            return self._run_gas_agent(inputs, resolved_cfg, ctx)

        # Default engine: isolated Python & GIS sandbox
        code = resolved_cfg.get("code") or resolved_cfg.get("generated_code") or DEFAULT_PYTHON_CODE
        allowed_imports = [item.strip() for item in str(resolved_cfg.get("allowed_imports") or "").split(",") if item.strip()]
        package_paths = [item.strip() for item in str(resolved_cfg.get("package_paths") or "").split(",") if item.strip()]
        scientific_mode = bool(resolved_cfg.get("scientific_mode", False))
        validate_user_code(code, allowed_imports=allowed_imports or None, scientific_mode=scientific_mode)
        try:
            isolated = execute_isolated_python(
                code,
                inputs=inputs,
                config=resolved_cfg,
                timeout_seconds=resolved_cfg.get("timeout_seconds", 30),
                work_dir=getattr(ctx, "work_dir", None),
                allowed_imports=allowed_imports or None,
                package_paths=package_paths or None,
                scientific_mode=scientific_mode,
                user_files=resolved_cfg.get("user_files") if isinstance(resolved_cfg.get("user_files"), list) else None,
            )
        except Exception as exc:
            for entry in getattr(exc, "logs", []) or []:
                msg = entry.get("message", "") if isinstance(entry, dict) else str(entry)
                lvl = entry.get("level", "info") if isinstance(entry, dict) else "info"
                try:
                    ctx.log(msg, lvl)
                except TypeError:
                    ctx.log(msg)
            err_type = getattr(exc, "error_type", "")
            if err_type:
                try:
                    ctx.log(f"{err_type}: {exc}", "error")
                except TypeError:
                    ctx.log(f"{err_type}: {exc}")
            raise
        for entry in isolated.get("logs", []):
            try:
                ctx.log(entry.get("message", ""), entry.get("level", "info"))
            except TypeError:
                ctx.log(entry.get("message", ""))
        raw = isolated.get("result")

        if isinstance(raw, NodeResult):
            return raw
        if isinstance(raw, dict) and "outputs" in raw:
            return NodeResult(
                status=raw.get("status", "success"),
                outputs=raw.get("outputs", {}),
                preview=raw.get("preview"),
                metrics=raw.get("metrics", {}),
                summary=raw.get("summary", "Python processing completed"),
                error=raw.get("error"),
            )
        if not isinstance(raw, dict):
            raw = {"value": raw}
        return NodeResult(
            status="success",
            outputs={"result": raw},
            metrics=raw.get("metrics", {}) if isinstance(raw.get("metrics"), dict) else {},
            summary=raw.get("summary", "Python processing completed") if isinstance(raw, dict) else "Python processing completed",
        )


# ============================================================
# 4. UNIVERSAL LOGIC NODE
# ============================================================
@register_node
class LogicNode(BaseNode):
    node_type = "logic"
    title = "Logic"
    category = "control"
    description = "Conditions (If/Else), multi-way switch routing, bounded loops, fan-in merging, durable wait/pause, and reusable subworkflows."
    icon = "git-branch"
    worker_tag = "default"
    capabilities = ["condition", "branching", "switch", "loop", "iteration", "merge", "wait", "subworkflow"]
    inputs = [
        NodePort(name="data", port_type=PortType.ANY, required=False, description="Primary payload to evaluate, route, merge, or iterate"),
        NodePort(name="input_a", port_type=PortType.ANY, required=False, description="Optional branch A input for merge"),
        NodePort(name="input_b", port_type=PortType.ANY, required=False, description="Optional branch B input for merge"),
        NodePort(name="items", port_type=PortType.ANY, required=False, description="Optional collection input for loop"),
    ]
    outputs = [
        NodePort(name="result", port_type=PortType.ANY, required=False, description="Primary logic output"),
        NodePort(name="true_out", port_type=PortType.ANY, required=False, description="Emitted when condition is True"),
        NodePort(name="false_out", port_type=PortType.ANY, required=False, description="Emitted when condition is False"),
        NodePort(name="case_0", port_type=PortType.ANY, required=False, description="Switch branch 0"),
        NodePort(name="case_1", port_type=PortType.ANY, required=False, description="Switch branch 1"),
        NodePort(name="case_2", port_type=PortType.ANY, required=False, description="Switch branch 2"),
        NodePort(name="case_3", port_type=PortType.ANY, required=False, description="Switch branch 3"),
        NodePort(name="default_out", port_type=PortType.ANY, required=False, description="Switch fallback branch"),
        NodePort(name="item", port_type=PortType.ANY, required=False, description="Iterated loop items"),
        NodePort(name="done", port_type=PortType.JSON, required=False, description="Loop completion summary"),
        NodePort(name="merged", port_type=PortType.ANY, required=False, description="Merged fan-in dataset"),
    ]
    config_schema = [
        NodeConfigField(
            name="operation",
            label="Logic Operation",
            field_type="select",
            default="condition",
            options=["condition", "switch", "loop", "merge", "wait", "subworkflow"],
        ),
        # Condition fields
        NodeConfigField(
            name="preset",
            label="Condition Preset",
            field_type="select",
            default="Custom expression",
            options=list(CONDITION_PRESETS.keys()),
            show_when={"operation": ["condition"]},
        ),
        NodeConfigField(
            name="expression",
            label="Boolean Condition Expression",
            field_type="text",
            default="True",
            placeholder="float(metrics.get('earthquakes', 0)) >= 5",
            show_when={"operation": ["condition"]},
        ),
        # Switch fields
        NodeConfigField(
            name="rules",
            label="Switch Rules (JSON list of {expression, output})",
            field_type="json",
            default=[],
            show_when={"operation": ["switch"]},
        ),
        NodeConfigField(
            name="route_all_matches",
            label="Route to All Matching Branches",
            field_type="boolean",
            default=False,
            show_when={"operation": ["switch"]},
        ),
        # Loop fields
        NodeConfigField(
            name="max_iterations",
            label="Maximum Iterations",
            field_type="number",
            default=1000,
            show_when={"operation": ["loop"]},
        ),
        # Merge fields
        NodeConfigField(
            name="mode",
            label="Merge / Wait Mode",
            field_type="select",
            default="append",
            options=["append", "combine_by_key", "zip", "wait_all", "wait_any", "timed", "approval"],
            show_when={"operation": ["merge", "wait"]},
        ),
        NodeConfigField(
            name="join_key",
            label="Join Key (for combine_by_key)",
            field_type="text",
            default="id",
            show_when={"operation": ["merge"]},
        ),
        # Wait fields
        NodeConfigField(
            name="resume_after_seconds",
            label="Timed Delay (seconds)",
            field_type="number",
            default=0,
            show_when={"operation": ["wait"]},
        ),
        NodeConfigField(
            name="message",
            label="Wait / Pause Message",
            field_type="text",
            default="Waiting to resume.",
            show_when={"operation": ["wait"]},
        ),
        # Subworkflow fields
        NodeConfigField(
            name="workflow_id",
            label="Saved Project / Workflow ID",
            field_type="text",
            default="",
            show_when={"operation": ["subworkflow"]},
        ),
        NodeConfigField(
            name="max_depth",
            label="Maximum Nesting Depth",
            field_type="number",
            default=3,
            show_when={"operation": ["subworkflow"]},
        ),
    ]

    @staticmethod
    def validate_condition_expr(expr: str) -> None:
        tree = ast.parse(expr, mode="eval")
        allowed_funcs = {"float", "int", "str", "len", "max", "min", "abs", "bool"}
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom, ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.Pow)):
                raise ValueError(f"Unsupported syntax in condition expression: {type(node).__name__}")
            if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
                raise ValueError("Dunder attribute access is forbidden in condition expressions.")
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and node.func.id in allowed_funcs:
                    continue
                if isinstance(node.func, ast.Attribute) and node.func.attr == "get":
                    continue
                raise ValueError("Only basic type/math helpers and .get() are allowed in condition expressions.")

    def run(self, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        op = str(config.get("operation") or "condition").strip().lower()
        safe_builtins = {"float": float, "int": int, "str": str, "len": len, "max": max, "min": min, "abs": abs, "bool": bool}

        if op == "condition":
            data = inputs.get("data") or inputs.get("result") or {}
            metrics = data.get("metrics", {}) if isinstance(data, dict) else {}
            preset = config.get("preset")
            expr = str(config.get("expression") or "").strip() if preset in (None, "", "Custom expression") else CONDITION_PRESETS.get(str(preset), "True")
            expr = expr or "True"
            self.validate_condition_expr(expr)
            env = {"data": data, "metrics": metrics, "inputs": inputs}
            passed = bool(eval(compile(expr, "<condition>", "eval"), {"__builtins__": safe_builtins}, env))
            ctx.log(f"Condition `{expr}` -> {passed}")
            outputs = {"true_out": data} if passed else {"false_out": data}
            return NodeResult(status="success", outputs=outputs, metrics={"condition_passed": 1 if passed else 0}, summary=f"Condition: {passed}")

        if op == "switch":
            data = inputs.get("data") or inputs.get("result") or {}
            metrics = data.get("metrics", {}) if isinstance(data, dict) else {}
            rules = config.get("rules") or []
            if isinstance(rules, str):
                rules = json.loads(rules)
            # Support shorthand field + case_0..case_3 config as well as explicit rules list
            if not rules and config.get("field"):
                fld = str(config["field"]).strip()
                for idx in range(4):
                    ck = f"case_{idx}"
                    if ck in config and config[ck] is not None:
                        rules.append({"expression": f"str(data.get({fld!r}, metrics.get({fld!r}, ''))) == {str(config[ck])!r}", "output": ck})
            route_all = bool(config.get("route_all_matches", False))
            outputs = {}
            matched_ports: List[str] = []
            env = {"data": data, "metrics": metrics, "inputs": inputs}
            for idx, rule in enumerate(rules):
                if not isinstance(rule, dict):
                    continue
                expr = str(rule.get("expression") or "").strip()
                port = str(rule.get("output") or f"case_{idx}").strip()
                if not expr:
                    continue
                self.validate_condition_expr(expr)
                if bool(eval(compile(expr, "<switch_rule>", "eval"), {"__builtins__": safe_builtins}, env)):
                    outputs[port] = data
                    matched_ports.append(port)
                    if not route_all:
                        break
            if not outputs:
                outputs["default_out"] = data
                matched_ports.append("default_out")
            ctx.log(f"Switch routed to: {', '.join(matched_ports)}")
            return NodeResult(status="success", outputs=outputs, metrics={"matched_branches": len(matched_ports)}, summary=f"Routed to {', '.join(matched_ports)}")

        if op == "loop":
            value = inputs.get("items") if inputs.get("items") is not None else inputs.get("data")
            if isinstance(value, dict) and isinstance(value.get("features"), list) and inputs.get("items") is None:
                values = value["features"]
            else:
                values = value if isinstance(value, list) else ([] if value is None else [value])
            limit = max(0, min(int(config.get("max_iterations") or 1000), 100000))
            selected = values[:limit]
            done_summary = {"count": len(selected), "truncated": len(values) > len(selected)}
            ctx.log(f"Loop emitted {len(selected)} of {len(values)} item(s)")
            return NodeResult(
                status="success",
                outputs={"item": selected, "done": done_summary, "result": selected},
                items=selected if all(isinstance(it, dict) for it in selected) else [],
                items_by_output={"item": selected if all(isinstance(it, dict) for it in selected) else []},
                metrics={"iterated_count": len(selected)},
                summary=f"Iterated over {len(selected)} item(s)",
            )

        if op == "merge":
            mode = str(config.get("mode") or "append").strip().lower()
            if mode == "combine":
                mode = "append"
            join_key = str(config.get("join_key") or "id").strip()
            sources: List[Any] = []
            for k in ("data", "input_a", "input_b"):
                val = inputs.get(k)
                if val is None:
                    continue
                if isinstance(val, dict) and isinstance(val.get("_caldrexa_datasets"), list):
                    sources.extend(val["_caldrexa_datasets"])
                else:
                    sources.append(val)

            if mode == "wait_any":
                chosen = next((s for s in sources if s is not None), {})
                return NodeResult(status="success", outputs={"merged": chosen, "result": chosen}, metrics={"source_count": len(sources)}, summary=f"Merge (wait_any): {len(sources)} source(s)")

            if mode == "combine_by_key":
                index: Dict[str, Dict[str, Any]] = {}
                for src in sources:
                    rows = src.get("features") if isinstance(src, dict) and isinstance(src.get("features"), list) else (src if isinstance(src, list) else [src])
                    for row in rows:
                        if not isinstance(row, dict):
                            continue
                        key_src = row.get("properties") if isinstance(row.get("properties"), dict) else row
                        kval = key_src.get(join_key)
                        if kval is not None:
                            index.setdefault(str(kval), {}).update(row)
                merged_list = list(index.values())
                return NodeResult(status="success", outputs={"merged": merged_list, "result": merged_list}, metrics={"source_count": len(sources), "record_count": len(merged_list)}, summary=f"Merge (combine_by_key={join_key}): {len(merged_list)} record(s)")

            if mode == "zip":
                lists = [s if isinstance(s, list) else [s] for s in sources]
                zipped = [list(group) for group in zip(*lists)] if lists else []
                return NodeResult(status="success", outputs={"merged": zipped, "result": zipped}, metrics={"source_count": len(sources), "record_count": len(zipped)}, summary=f"Merge (zip): {len(zipped)} tuple(s)")

            features: List[Any] = []
            all_fc = bool(sources) and all(isinstance(s, dict) and s.get("type") == "FeatureCollection" for s in sources)
            if all_fc:
                for s in sources:
                    features.extend(s.get("features") or [])
                merged_obj: Any = {"type": "FeatureCollection", "features": features}
                count = len(features)
            else:
                merged_obj = {"datasets": sources, "count": len(sources)}
                count = len(sources)
            return NodeResult(status="success", outputs={"merged": merged_obj, "result": merged_obj}, metrics={"source_count": len(sources), "record_count": count}, summary=f"Merge ({mode}): {len(sources)} source(s), {count} item(s)")

        if op == "wait":
            if inputs.get("_resume_requested"):
                payload = {"resumed": True, "data": inputs.get("data"), "run_id": ctx.run_id}
                return NodeResult(status="success", outputs={"result": payload}, summary="Wait resumed")
            w_mode = str(config.get("mode") or "approval").lower()
            delay = max(0.0, min(float(config.get("resume_after_seconds") or 0), 86400.0))
            wait_payload: Dict[str, Any] = {"mode": "timed" if w_mode == "timed" else "approval", "message": str(config.get("message") or "Approval is required to continue.")}
            if delay > 0 and w_mode == "timed":
                wait_payload["resume_after_seconds"] = delay
            return NodeResult(status="waiting", outputs={"wait": wait_payload, "data": inputs.get("data")}, summary="Workflow is waiting for resume")

        if op == "subworkflow":
            workflow_id = str(config.get("workflow_id") or config.get("project_id") or "").strip()
            if not workflow_id:
                return NodeResult(status="failed", error="workflow_id is required for Logic (subworkflow)")
            depth = int(ctx.metadata.get("subworkflow_depth", 0) or 0)
            maximum = max(0, min(int(config.get("max_depth") or 3), 8))
            if depth >= maximum:
                return NodeResult(status="failed", error=f"Sub-workflow nesting limit {maximum} reached")
            from core.pipeline_engine import CaldrexaPipelineExecutor
            from core.project_store import load_project_flow

            flow = load_project_flow(workflow_id)
            child_nodes, child_edges = flow.get("nodes") or [], flow.get("edges") or []
            if not child_nodes:
                return NodeResult(status="failed", error=f"Saved workflow '{workflow_id}' is empty")
            result = CaldrexaPipelineExecutor().execute_graph(
                child_nodes,
                child_edges,
                {**ctx.metadata, "run_id": f"{ctx.run_id}:sub:{workflow_id}", "subworkflow_depth": depth + 1, "inputs": inputs},
            )
            if result.get("status") != "success":
                return NodeResult(status="failed", error=f"Sub-workflow '{workflow_id}' failed: {result.get('logs', [])}")
            return NodeResult(status="success", outputs={"result": result}, summary=f"Executed reusable workflow '{workflow_id}'")

        return NodeResult(status="failed", error=f"Unsupported Logic operation '{op}'.")


# ============================================================
# 5. UNIVERSAL STORAGE NODE
# ============================================================
@register_node
class StorageNode(BaseNode):
    node_type = "storage"
    title = "Storage"
    category = "storage"
    description = "Local storage & deduplication, SQL/Supabase database persistence, cloud artifact storage, and dataset caching."
    icon = "hard-drive"
    worker_tag = "default"
    capabilities = ["local_storage", "deduplication", "database", "supabase", "sqlite", "cloud_storage", "cache"]
    inputs = [
        NodePort(name="data", port_type=PortType.ANY, required=True, description="Dataset or records to persist"),
    ]
    outputs = [
        NodePort(name="data", port_type=PortType.ANY, description="Persisted dataset with storage metadata"),
    ]
    config_schema = [
        NodeConfigField(
            name="backend",
            label="Storage Backend",
            field_type="select",
            default="local",
            options=["local", "database", "cloud", "cache"],
        ),
        NodeConfigField(
            name="collection",
            label="Collection / Cache Key",
            field_type="text",
            default="default_stream",
            show_when={"backend": ["local", "cloud", "cache"]},
        ),
        NodeConfigField(
            name="skip_if_duplicate",
            label="Skip Downstream if Duplicate",
            field_type="boolean",
            default=False,
            show_when={"backend": ["local"]},
        ),
        NodeConfigField(
            name="ttl_seconds",
            label="Cache TTL (seconds)",
            field_type="number",
            default=3600,
            show_when={"backend": ["cache"]},
        ),
        NodeConfigField(
            name="db_provider",
            label="Database Provider",
            field_type="select",
            default="sqlite",
            options=["sqlite", "supabase"],
            show_when={"backend": ["database"]},
        ),
        NodeConfigField(
            name="db_path",
            label="SQLite Database Filename",
            field_type="text",
            default="project.db",
            show_when={"backend": ["database"]},
        ),
        NodeConfigField(
            name="supabase_project_ref",
            label="Supabase Project Ref",
            field_type="text",
            default="",
            show_when={"backend": ["database"]},
        ),
        NodeConfigField(
            name="sql",
            label="SQL Statement",
            field_type="code",
            default="",
            show_when={"backend": ["database"]},
        ),
    ]

    def run(self, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        backend = str(config.get("backend") or "").strip().lower()
        if not backend:
            backend = "database" if (config.get("sql") or config.get("supabase_project_ref")) else "local"

        if backend == "database":
            return run_sql_database_operation(config, inputs, ctx, out_port="data")

        data = inputs.get("data") if inputs.get("data") is not None else inputs.get("result")
        if data is None:
            data = inputs.get("input")
        if data is None:
            return NodeResult(status="failed", error="Storage node received no input data.")

        storage_root = os.path.realpath(STORAGE_DIR)
        os.makedirs(storage_root, exist_ok=True)
        raw_col = str(config.get("collection") or "default_stream").strip()
        collection = re.sub(r"[^a-zA-Z0-9_-]", "_", raw_col).strip("_") or "default_stream"

        if backend == "cache":
            ttl = max(1, int(config.get("ttl_seconds") or 3600))
            cache_file = os.path.realpath(os.path.join(storage_root, f"cache_{collection}.json"))
            if os.path.commonpath([cache_file, storage_root]) != storage_root:
                return NodeResult(status="failed", error="Invalid cache key path.")
            entry = {"cached_at": time.time(), "expires_at": time.time() + ttl, "data": data}
            with open(cache_file, "w", encoding="utf-8") as fh:
                json.dump(entry, fh, default=str)
            return NodeResult(
                status="success",
                outputs={"data": data, "cache_path": cache_file, "ttl_seconds": ttl},
                metrics={"cached": True, "ttl_seconds": ttl},
                summary=f"Cached '{collection}' (TTL {ttl}s)",
            )

        if backend == "cloud":
            cloud_file = os.path.realpath(os.path.join(storage_root, f"cloud_{collection}_{ctx.run_id}.json"))
            if os.path.commonpath([cloud_file, storage_root]) != storage_root:
                return NodeResult(status="failed", error="Invalid cloud staging path.")
            raw_str = json.dumps(data, sort_keys=True, default=str)
            with open(cloud_file, "w", encoding="utf-8") as fh:
                fh.write(raw_str)
            uploaded_remote = False
            remote_ref = cloud_file
            try:
                from core.cloud_artifacts import cloud_storage_configured, upload_file
                if cloud_storage_configured():
                    pid = str((ctx.metadata or {}).get("project_id") or "default")
                    obj_path = f"projects/{pid}/storage/{collection}_{ctx.run_id}.json"
                    upload_file(cloud_file, obj_path, content_type="application/json")
                    uploaded_remote = True
                    remote_ref = obj_path
            except Exception as exc:
                ctx.log(f"Cloud bucket not configured or unavailable ({exc}); staged locally at {cloud_file}")
            return NodeResult(
                status="success",
                outputs={"data": data, "storage_path": remote_ref, "cloud_uploaded": uploaded_remote},
                metrics={"cloud_uploaded": uploaded_remote, "bytes": len(raw_str)},
                summary=f"Stored '{collection}' ({'cloud bucket' if uploaded_remote else 'local cloud-stage'})",
            )

        # Default backend: local content-addressed storage with deduplication
        index_file = os.path.realpath(os.path.join(storage_root, f"{collection}_index.json"))
        latest_file = os.path.realpath(os.path.join(storage_root, f"{collection}_latest.geojson"))
        if os.path.commonpath([index_file, storage_root]) != storage_root or os.path.commonpath([latest_file, storage_root]) != storage_root:
            return NodeResult(status="failed", error="Invalid storage collection path.")

        raw_str = json.dumps(data, sort_keys=True, default=str)
        content_hash = hashlib.sha256(raw_str.encode("utf-8")).hexdigest()[:16]

        seen_hashes: List[str] = []
        if os.path.exists(index_file):
            try:
                with open(index_file, "r", encoding="utf-8") as f:
                    seen_hashes = json.load(f)
            except Exception:
                seen_hashes = []

        is_new = content_hash not in seen_hashes
        if is_new:
            seen_hashes.append(content_hash)
            with open(index_file, "w", encoding="utf-8") as f:
                json.dump(seen_hashes[-500:], f)
            with open(latest_file, "w", encoding="utf-8") as f:
                f.write(raw_str)
            ctx.log(f"Saved new record ({content_hash}) to {latest_file}")
        else:
            ctx.log(f"Data already stored ({content_hash})")
            if config.get("skip_if_duplicate"):
                return NodeResult(
                    status="skipped",
                    outputs={"data": data, "storage_path": latest_file, "is_new": False, "hash": content_hash},
                    metrics={"is_new": False, "total_records": len(seen_hashes)},
                    summary="Duplicate data skipped (no new data).",
                )

        return NodeResult(
            status="success",
            outputs={"data": data, "storage_path": latest_file, "is_new": is_new, "hash": content_hash},
            metrics={"is_new": is_new, "total_records": len(seen_hashes)},
            summary=f"Stored {'NEW' if is_new else 'existing'} ({len(seen_hashes)} total)",
        )


# ============================================================
# 6. UNIVERSAL OUTPUT NODE
# ============================================================
@register_node
class OutputNode(BaseNode):
    node_type = "output"
    title = "Output"
    category = "output"
    description = "Dynamic live dashboards, interactive maps, charts, tables, scientific reports, multi-channel alerts, and data exports."
    icon = "layout-dashboard"
    worker_tag = "default"
    capabilities = ["dashboard", "map", "chart", "table", "report", "alert", "export"]
    inputs = [
        NodePort(name="data", port_type=PortType.ANY, required=False, description="Dataset or processed result to visualize, alert, or export"),
        NodePort(name="result", port_type=PortType.ANY, required=False, description="Processed result alias"),
    ]
    outputs = [
        NodePort(name="output", port_type=PortType.JSON, description="Unified output summary (dashboard, alert, report, or export)"),
        NodePort(name="dashboard", port_type=PortType.JSON, required=False, description="Live dashboard snapshot"),
        NodePort(name="alert", port_type=PortType.JSON, required=False, description="Alert evaluation & delivery status"),
    ]
    config_schema = [
        NodeConfigField(
            name="output_mode",
            label="Output Mode",
            field_type="select",
            default="dashboard",
            options=["dashboard", "alert", "dashboard_and_alert", "report", "export"],
        ),
        NodeConfigField(name="project_id", label="Project ID", field_type="text", default=""),
        NodeConfigField(
            name="title",
            label="Dashboard / Report Title",
            field_type="text",
            default="Caldrexa Live Telemetry",
            show_when={"output_mode": ["dashboard", "dashboard_and_alert", "report"]},
        ),
        NodeConfigField(
            name="render_mode",
            label="Dashboard Renderer",
            field_type="select",
            default="ai_generated",
            options=["ai_generated", "instant_no_ai", "custom_html"],
            show_when={"output_mode": ["dashboard", "dashboard_and_alert"]},
        ),
        NodeConfigField(
            name="theme",
            label="Dashboard Theme",
            field_type="select",
            default="dark_ops",
            options=["dark_ops", "light_clean", "navy_pro", "amber_tactical", "emerald_forest"],
            show_when={"output_mode": ["dashboard", "dashboard_and_alert"]},
        ),
        NodeConfigField(
            name="chart_type",
            label="Chart Visualization",
            field_type="text",
            default="auto",
            show_when={"output_mode": ["dashboard", "dashboard_and_alert"]},
        ),
        NodeConfigField(
            name="custom_html",
            label="Custom Dashboard HTML (optional)",
            field_type="code",
            default="",
            show_when={"output_mode": ["dashboard", "dashboard_and_alert"]},
        ),
        # Alert configuration
        NodeConfigField(
            name="condition",
            label="Alert Condition",
            field_type="select",
            default="always",
            options=["always", "gt", "gte", "lt", "lte", "eq"],
            show_when={"output_mode": ["alert", "dashboard_and_alert"]},
        ),
        NodeConfigField(
            name="metric_key",
            label="Alert Metric Key",
            field_type="text",
            default="",
            show_when={"output_mode": ["alert", "dashboard_and_alert"]},
        ),
        NodeConfigField(
            name="threshold",
            label="Alert Threshold Value",
            field_type="number",
            default=0,
            show_when={"output_mode": ["alert", "dashboard_and_alert"]},
        ),
        NodeConfigField(
            name="message",
            label="Alert Message",
            field_type="text",
            default="New geospatial data processed!",
            show_when={"output_mode": ["alert", "dashboard_and_alert"]},
        ),
        NodeConfigField(
            name="webhook_url",
            label="Webhook URL (Discord / Slack / Custom)",
            field_type="text",
            default="",
            show_when={"output_mode": ["alert", "dashboard_and_alert"]},
        ),
        # Export configuration
        NodeConfigField(
            name="export_format",
            label="Export Format",
            field_type="select",
            default="geojson",
            options=["geojson", "csv", "json"],
            show_when={"output_mode": ["export"]},
        ),
    ]

    def _build_dashboard_snapshot(self, res: Dict[str, Any], inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext, project_id: str) -> Dict[str, Any]:
        def find_raster_layer(value: Any) -> Optional[Dict[str, Any]]:
            if isinstance(value, dict):
                cand = value.get("raster_layer")
                if isinstance(cand, dict) and (cand.get("url") or cand.get("tile_url")):
                    return cand
                for child in value.values():
                    found = find_raster_layer(child)
                    if found:
                        return found
            elif isinstance(value, list):
                for child in value:
                    found = find_raster_layer(child)
                    if found:
                        return found
            return None

        def find_geojson(value: Any) -> Optional[Dict[str, Any]]:
            if isinstance(value, dict):
                cand = value.get("geojson")
                if isinstance(cand, dict) and cand.get("type") == "FeatureCollection" and cand.get("features"):
                    return cand
                if value.get("type") == "FeatureCollection" and value.get("features"):
                    return value
                for child in value.values():
                    found = find_geojson(child)
                    if found:
                        return found
            elif isinstance(value, list):
                merged_feats = []
                for child in value:
                    found = find_geojson(child)
                    if found and isinstance(found.get("features"), list):
                        merged_feats.extend(found["features"])
                if merged_feats:
                    return {"type": "FeatureCollection", "features": merged_feats}
            return None

        upstream_raster = find_raster_layer(inputs.get("_upstream"))
        raster_layer = res.get("raster_layer") or upstream_raster
        source_raster_layer = res.get("source_raster_layer") if isinstance(res.get("source_raster_layer"), dict) else None
        raster_layers = res.get("raster_layers") if isinstance(res.get("raster_layers"), list) else []
        if not raster_layers:
            raster_layers = [layer for layer in (source_raster_layer, raster_layer) if isinstance(layer, dict)]

        geojson = res.get("geojson") or (res if res.get("type") == "FeatureCollection" else None)
        if not isinstance(geojson, dict) or not (geojson.get("features") or []):
            upstream_geo = find_geojson(inputs.get("_upstream"))
            if upstream_geo:
                geojson = upstream_geo
        metrics = dict(res.get("metrics") or {})
        chart = res.get("chart") if isinstance(res.get("chart"), dict) else None

        if isinstance(geojson, dict):
            feats = geojson.get("features", []) or []
            poly_cnt = sum(1 for f in feats if (f.get("geometry") or {}).get("type") in ("Polygon", "MultiPolygon"))
            line_cnt = sum(1 for f in feats if (f.get("geometry") or {}).get("type") in ("LineString", "MultiLineString"))
            pt_cnt = sum(1 for f in feats if (f.get("geometry") or {}).get("type") == "Point")
            if poly_cnt or line_cnt:
                metrics.setdefault("polygons", poly_cnt)
                metrics.setdefault("lines", line_cnt)
                metrics.setdefault("points", pt_cnt)
                if not chart:
                    chart = {"label": "Geometry Types", "labels": ["Polygons", "Lines", "Points"], "values": [poly_cnt, line_cnt, pt_cnt]}
            if "features" not in metrics:
                metrics["features"] = len(feats)

        if not chart:
            if isinstance(geojson, dict):
                chart = {"label": "Feature count", "labels": ["Features"], "values": [len(geojson.get("features", []))]}
            else:
                chart = {"label": "Value", "labels": [], "values": []}

        from core.visualization_registry import VisualizationRegistry

        visual_choice = VisualizationRegistry.choose({"geojson": geojson, "chart": chart, "metrics": metrics, "table": res.get("table") or []}, str(config.get("chart_type") or ""))
        title = str(config.get("title") or "Caldrexa Live Telemetry")
        provenance = []
        if isinstance(geojson, dict):
            seen_prov = set()
            for feature in geojson.get("features", []) or []:
                props = feature.get("properties") or {} if isinstance(feature, dict) else {}
                src = str(props.get("source") or props.get("provider") or "").strip()
                col = str(props.get("collection") or props.get("dataset") or "").strip()
                key = (src, col)
                if (src or col) and key not in seen_prov:
                    seen_prov.add(key)
                    provenance.append({"source": src or "unknown", "collection": col or "live output"})
                if len(provenance) >= 12:
                    break

        snapshot = {
            "project_id": project_id,
            "run_id": ctx.run_id,
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "title": title,
            "chart_type": visual_choice.get("chart_type") or res.get("chart_type") or "none",
            "visualization_components": visual_choice.get("components", []),
            "geojson": geojson,
            "raster_layer": raster_layer,
            "source_raster_layer": source_raster_layer,
            "raster_layers": raster_layers,
            "raster_meta": res.get("raster_meta"),
            "chart": chart,
            "table": res.get("table") or [],
            "metrics": metrics,
            "provenance": provenance,
            "analysis_summary": str(res.get("summary") or "Live outputs combined from verified workflow result."),
            "analysis_method": str(res.get("analysis_method") or config.get("analysis") or "source-aware live analysis"),
            "url": f"/{project_id}/dashboard",
        }

        os.makedirs(os.path.dirname(LIVE_DASHBOARD_FILE), exist_ok=True)
        with open(LIVE_DASHBOARD_FILE, "w", encoding="utf-8") as f:
            json.dump(snapshot, f, indent=2)

        from core.dashboard_synthesizer import _inject_bridge, dashboard_contains_unverified_data, get_project_dir, synthesize_project_dashboard

        proj_dir = get_project_dir(project_id)
        os.makedirs(proj_dir, exist_ok=True)
        with open(os.path.join(proj_dir, "live_data.json"), "w", encoding="utf-8") as f:
            json.dump(snapshot, f, indent=2)

        dash_dir = os.path.join(proj_dir, "dashboard")
        os.makedirs(dash_dir, exist_ok=True)
        dash_html = os.path.join(dash_dir, "index.html")
        spec_file = os.path.join(dash_dir, "spec.json")
        render_mode = str(config.get("render_mode") or "ai_generated").strip()
        custom_html = str(config.get("custom_html") or "").strip()

        if custom_html or render_mode == "custom_html":
            if custom_html:
                build_id = str(time.time_ns())
                with open(dash_html, "w", encoding="utf-8") as f:
                    f.write(_inject_bridge(custom_html, project_id, build_id))
                with open(spec_file, "w", encoding="utf-8") as f:
                    json.dump({"project_id": project_id, "title": title, "generator": "custom_html", "build_id": build_id}, f, indent=2)
        elif render_mode == "ai_generated":
            existing_generator = None
            if os.path.exists(spec_file):
                try:
                    with open(spec_file, "r", encoding="utf-8") as f:
                        existing_generator = json.load(f).get("generator")
                except (OSError, ValueError):
                    existing_generator = None
            if not os.path.exists(dash_html) or existing_generator == "verified_live_fallback":
                try:
                    import threading

                    workflow_prompt = title
                    workflow_flow = None
                    flow_file = os.path.join(proj_dir, "flow.json")
                    try:
                        with open(flow_file, "r", encoding="utf-8") as f:
                            workflow_flow = json.load(f)
                        workflow_prompt = workflow_flow.get("prompt") or title
                    except (OSError, ValueError):
                        pass
                    _dash_box: Dict[str, Any] = {}

                    def _run_dash_synth() -> None:
                        try:
                            _dash_box["res"] = synthesize_project_dashboard(
                                project_id=project_id,
                                title=title,
                                prompt=workflow_prompt,
                                sample_data=snapshot,
                                flow=workflow_flow,
                            )
                        except Exception as _exc:
                            _dash_box["err"] = _exc

                    _dash_thread = threading.Thread(target=_run_dash_synth, daemon=True)
                    _dash_thread.start()
                    _dash_thread.join(timeout=25)
                    if _dash_thread.is_alive():
                        raise TimeoutError("AI dashboard synthesis timed out after 25s")
                    if "err" in _dash_box:
                        raise _dash_box["err"]
                except Exception as exc:
                    ctx.log(f"AI dashboard synthesis unavailable; using live-data renderer: {exc}")
                    build_id = str(time.time_ns())
                    raw_html = _build_instant_manual_dashboard(project_id, title, snapshot.get("chart_type", "bar"), builder_cfg=config)
                    with open(dash_html, "w", encoding="utf-8") as f:
                        f.write(_inject_bridge(raw_html, project_id, build_id))
                    with open(spec_file, "w", encoding="utf-8") as f:
                        json.dump({"project_id": project_id, "title": title, "generator": "instant_no_ai", "build_id": build_id}, f, indent=2)
        else:
            existing_gen = None
            if os.path.exists(spec_file):
                try:
                    with open(spec_file, "r", encoding="utf-8") as f:
                        existing_gen = json.load(f).get("generator")
                except Exception:
                    existing_gen = None
            if existing_gen == "ai_html" and os.path.exists(dash_html):
                try:
                    with open(dash_html, "r", encoding="utf-8") as f:
                        if dashboard_contains_unverified_data(f.read()):
                            existing_gen = "instant_no_ai"
                except OSError:
                    existing_gen = "instant_no_ai"
            if not os.path.exists(dash_html) or existing_gen == "instant_no_ai":
                build_id = str(time.time_ns())
                raw_html = _build_instant_manual_dashboard(project_id, title, snapshot.get("chart_type", "bar"), builder_cfg=config)
                with open(dash_html, "w", encoding="utf-8") as f:
                    f.write(_inject_bridge(raw_html, project_id, build_id))
                with open(spec_file, "w", encoding="utf-8") as f:
                    json.dump({"project_id": project_id, "title": title, "generator": "instant_no_ai", "build_id": build_id}, f, indent=2)

        ctx.log(f"Updated live dashboard /{project_id}/dashboard")
        return snapshot

    def run(self, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        res = inputs.get("result") if inputs.get("result") is not None else inputs.get("data")
        if res is None:
            res = inputs.get("input") or {}
        if not isinstance(res, dict):
            res = {"value": res}

        mode = str(config.get("output_mode") or "dashboard").strip().lower()
        project_id = str(
            config.get("project_id")
            or (ctx.metadata or {}).get("project_id")
            or (f"run_{ctx.run_id}" if getattr(ctx, "run_id", None) else "")
        ).strip()

        if mode == "alert":
            alert_res = AlertDeliveryEngine.evaluate_and_send(res, config, ctx)
            return NodeResult(
                status="success",
                outputs={"output": alert_res, "alert": alert_res},
                metrics={"triggered": alert_res["triggered"], "channels_count": len(alert_res["channels"])},
                summary=f"ALERT ({','.join(alert_res['channels'])}): {alert_res['message']}" if alert_res["triggered"] else "No alert",
            )

        if mode == "export":
            from core.project_store import get_project_subdir

            pid = project_id or "default"
            export_dir = get_project_subdir(pid, "exports")
            fmt = str(config.get("export_format") or "geojson").strip().lower()
            stamp = int(time.time())
            if fmt == "csv":
                rows = res.get("table") or res.get("rows") or [
                    (f.get("properties") or {}) for f in ((res.get("geojson") or res).get("features") or []) if isinstance(f, dict)
                ]
                out_path = os.path.join(export_dir, f"export_{stamp}.csv")
                fieldnames = sorted({k for r in rows if isinstance(r, dict) for k in r.keys()})
                with open(out_path, "w", encoding="utf-8", newline="") as fh:
                    if fieldnames:
                        writer = csv.DictWriter(fh, fieldnames=fieldnames)
                        writer.writeheader()
                        for r in rows:
                            if isinstance(r, dict):
                                writer.writerow(r)
            elif fmt == "geojson":
                geo = res.get("geojson") or (res if res.get("type") == "FeatureCollection" else {"type": "FeatureCollection", "features": []})
                out_path = os.path.join(export_dir, f"export_{stamp}.geojson")
                with open(out_path, "w", encoding="utf-8") as fh:
                    json.dump(geo, fh, indent=2)
            else:
                out_path = os.path.join(export_dir, f"export_{stamp}.json")
                with open(out_path, "w", encoding="utf-8") as fh:
                    json.dump(res, fh, indent=2, default=str)
            payload = {"export_path": out_path, "format": fmt, "size_bytes": os.path.getsize(out_path)}
            ctx.log(f"Exported {fmt.upper()} artifact to {out_path}")
            return NodeResult(
                status="success",
                outputs={"output": payload},
                metrics={"export_bytes": payload["size_bytes"]},
                summary=f"Exported {os.path.basename(out_path)}",
            )

        if mode == "report":
            from core.project_store import get_project_subdir, load_project_flow
            from core.report_generator import DynamicReportGenerator

            pid = project_id or "default"
            rep_dir = get_project_subdir(pid, "reports")
            title = str(config.get("title") or f"Scientific Report • {pid}")
            flow_obj = load_project_flow(pid)
            dossier = DynamicReportGenerator(exports_dir=rep_dir).generate_report(
                project_id=pid,
                flow=flow_obj,
                run_results={ctx.node_id: {"status": "completed", "metrics": res.get("metrics") or {}, "outputs": res}},
                title=title,
                out_dir=rep_dir,
            )
            return NodeResult(
                status="success",
                outputs={"output": dossier, "report_path": dossier.get("report_markdown")},
                metrics={"report_generated": True, "metrics_count": dossier.get("metrics_count", 0)},
                summary=f"Generated scientific report ({os.path.basename(str(dossier.get('report_markdown') or 'report.md'))})",
            )

        if not project_id:
            return NodeResult(status="failed", error="Output dashboard requires a project_id assigned by the workflow runtime.")

        snapshot = self._build_dashboard_snapshot(res, inputs, config, ctx, project_id)
        outputs: Dict[str, Any] = {"output": snapshot, "dashboard": snapshot, "url": f"/{project_id}/dashboard"}
        summary = f"Live app: /{project_id}/dashboard"
        if mode == "dashboard_and_alert":
            alert_res = AlertDeliveryEngine.evaluate_and_send(snapshot, {**config, "project_id": project_id}, ctx)
            outputs["alert"] = alert_res
            if alert_res["triggered"]:
                summary += f" | ALERT: {alert_res['message']}"

        geojson = snapshot.get("geojson")
        raster_layer = snapshot.get("raster_layer")
        raster_layers = snapshot.get("raster_layers")
        return NodeResult(
            status="success",
            outputs=outputs,
            preview={"type": "geojson", "geojson": geojson, "raster_layer": raster_layer, "raster_layers": raster_layers} if (geojson or raster_layer) else None,
            metrics=snapshot.get("metrics") or {},
            summary=summary,
        )


# Compatibility exports for applications that imported pre-unification classes
# directly. They are deliberately not registered: workflow_model normalizes
# persisted legacy types and the Studio catalog only exposes six core nodes.
class DataSourceNode(DataNode):
    """Deprecated direct-call adapter for migrated Data node workflows."""

    @staticmethod
    def _parse_bbox(inputs, config):
        from core.data_source_registry import parse_and_validate_bbox

        bbox = parse_and_validate_bbox((config or {}).get("bbox")) if (config or {}).get("bbox") else None
        if bbox is None:
            bbox, error = DataSourceRegistry.resolve_available_bbox(inputs or {}, config or {})
            if error:
                raise ValueError(error)
        if bbox is None and (config or {}).get("require_explicit_bbox"):
            raise ValueError("An explicit bounding box is required unless an upstream input provides one.")
        return bbox


class LocalDataRasterNode(DataNode):
    """Deprecated direct-call adapter for the local Data adapter."""

    def run(self, inputs, config, ctx):
        return super().run(inputs, {"adapter": "local", **(config or {})}, ctx)


class HttpRequestNode(DataNode):
    """Deprecated direct-call adapter for the API Data adapter."""

    def run(self, inputs, config, ctx):
        return super().run(inputs, {"adapter": "api", **(config or {})}, ctx)


class SupabaseDatabaseNode(StorageNode):
    """Deprecated direct-call adapter for database Storage."""

    def run(self, inputs, config, ctx):
        return super().run(inputs, {"backend": "database", "db_provider": "supabase", **(config or {})}, ctx)


class PythonProcessNode(ProcessingNode):
    """Deprecated direct-call adapter for Python Processing."""

    def run(self, inputs, config, ctx):
        return super().run(inputs, {"engine": "python", **(config or {})}, ctx)


class AiPromptNode(ProcessingNode):
    """Deprecated import adapter; not part of the node registry or Studio catalog."""

    def run(self, inputs, config, ctx):
        return super().run(inputs, {"engine": "ai_llm", **(config or {})}, ctx)


ConditionNode = LogicNode
SwitchNode = LogicNode


class ConditionBranchNode(LogicNode):
    """Deprecated direct-call adapter for condition behavior."""

    def run(self, inputs, config, ctx):
        return super().run(inputs, {"operation": "condition", **(config or {})}, ctx)


class LoopNode(LogicNode):
    """Deprecated direct-call adapter for bounded loop behavior."""

    def run(self, inputs, config, ctx):
        return super().run(inputs, {"operation": "loop", **(config or {})}, ctx)


class MergeNode(LogicNode):
    """Deprecated direct-call adapter for merge behavior."""

    def run(self, inputs, config, ctx):
        return super().run(inputs, {"operation": "merge", **(config or {})}, ctx)


class WaitNode(LogicNode):
    """Deprecated import adapter for direct wait-node callers."""

    def run(self, inputs, config, ctx):
        return super().run(inputs, {"operation": "wait", **(config or {})}, ctx)


class HumanApprovalNode(WaitNode):
    """Deprecated import adapter for direct approval-node callers."""


OutputDashboardNode = OutputNode


class DataStorageNode(StorageNode):
    """Deprecated direct-call adapter for local storage behavior."""

    def run(self, inputs, config, ctx):
        return super().run(inputs, {"backend": "local", **(config or {})}, ctx)


class AlertNode(OutputNode):
    """Compatibility direct-call adapter for Output alert mode."""

    node_type = "alert"
    title = "Alerts"
    category = "output"
    description = "Evaluate threshold or event conditions on verified metrics and deliver alerts via Desktop, Email, Telegram, and Webhooks."
    icon = "bell-ring"
    worker_tag = "default"
    capabilities = ["alert", "notification", "threshold", "webhook", "email", "telegram"]
    inputs = [
        NodePort(name="data", port_type=PortType.ANY, required=False, description="Processed metrics or dataset to evaluate"),
        NodePort(name="result", port_type=PortType.ANY, required=False, description="Processed result alias"),
    ]
    outputs = [
        NodePort(name="alert", port_type=PortType.JSON, description="Alert evaluation & delivery status"),
        NodePort(name="output", port_type=PortType.JSON, required=False, description="Unified output summary alias"),
    ]
    config_schema = [
        NodeConfigField(name="project_id", label="Project ID", field_type="text", default=""),
        NodeConfigField(
            name="condition",
            label="Alert Condition",
            field_type="select",
            default="always",
            options=["always", "gt", "gte", "lt", "lte", "eq"],
        ),
        NodeConfigField(
            name="metric_key",
            label="Alert Metric Key",
            field_type="text",
            default="",
            placeholder="e.g. max_magnitude, mean_ndvi, feature_count",
        ),
        NodeConfigField(
            name="threshold",
            label="Alert Threshold Value",
            field_type="number",
            default=0,
        ),
        NodeConfigField(
            name="message",
            label="Alert Message",
            field_type="text",
            default="Geospatial threshold alert triggered!",
        ),
        NodeConfigField(
            name="webhook_url",
            label="Webhook URL (Discord / Slack / Custom)",
            field_type="text",
            default="",
        ),
    ]

    @staticmethod
    def _send_gmail(*args, **kwargs):
        return AlertDeliveryEngine.send_gmail(*args, **kwargs)

    @staticmethod
    def _send_telegram(*args, **kwargs):
        return AlertDeliveryEngine.send_telegram(*args, **kwargs)

    @staticmethod
    def _send_webhook(*args, **kwargs):
        return AlertDeliveryEngine.send_webhook(*args, **kwargs)

    def run(self, inputs, config, ctx):
        return super().run(inputs, {**(config or {}), "output_mode": "alert"}, ctx)


class ReplicateSam3Node(ExternalModelEngine):
    """Deprecated direct-call adapter; never registered or shown in the Studio catalog."""

    @staticmethod
    def _request(url, token, payload=None, method="GET"):
        return ExternalModelEngine.request_replicate(url, token, payload, method)

    @classmethod
    def request_replicate(cls, url, token, payload=None, method="GET"):
        return cls._request(url, token, payload, method)

    @staticmethod
    def _download_artifact(url, path, ctx, max_bytes=256 * 1024 * 1024):
        return ExternalModelEngine.download_artifact(url, path, ctx, max_bytes)

    @classmethod
    def download_artifact(cls, url, path, ctx, max_bytes=256 * 1024 * 1024):
        if max_bytes == 256 * 1024 * 1024:
            return cls._download_artifact(url, path, ctx)
        return cls._download_artifact(url, path, ctx, max_bytes)

    @staticmethod
    def _georeference_masks(mask_files, source, output_path, prompt):
        return ExternalModelEngine.georeference_masks(mask_files, source, output_path, prompt)

    @classmethod
    def georeference_masks(cls, mask_files, source, output_path, prompt):
        return cls._georeference_masks(mask_files, source, output_path, prompt)

    @staticmethod
    def _find_image(value):
        return ExternalModelEngine.find_image(value)

    @classmethod
    def find_image(cls, value):
        return cls._find_image(value)
