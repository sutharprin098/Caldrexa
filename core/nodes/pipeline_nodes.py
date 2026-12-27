# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import ast
import base64
import hashlib
import json
import mimetypes
import os
import re
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import logging
from typing import Any, Dict, List, Optional, Tuple

from core.nodes.base import (
    BaseNode,
    ExecutionContext,
    NodeConfigField,
    NodePort,
    NodeResult,
    PortType,
    register_node,
)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STORAGE_DIR = os.path.join(PROJECT_ROOT, "data", "storage")
LIVE_DASHBOARD_FILE = os.path.join(PROJECT_ROOT, "data", "live_dashboard.json")
_API_CIRCUITS: Dict[str, Any] = {}
logger = logging.getLogger(__name__)


def _api_circuit_for(url: str):
    """Share a bounded circuit across API nodes targeting one host."""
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
        import pyogrio
    except (ImportError, OSError) as exc:
        raise RuntimeError(
            "Reading Shapefile, GeoPackage, or KML files requires the Pyogrio/GDAL GIS libraries. "
            "For a source install, run `python -m pip install -r requirements.txt`; "
            "for the standalone app, install a build that includes the GIS libraries."
        ) from exc
    return gpd.read_file(fp, engine="pyogrio")


# ============================================================
# 1. TRIGGER NODE (Fires only on new data / webhook / event)
# ============================================================
@register_node
class TriggerNode(BaseNode):
    node_type = "trigger"
    title = "Trigger"
    category = "input"
    description = "Starts pipeline when new data arrives (Webhook, File Watch, or Smart Dedup Poll)."
    icon = "zap"
    worker_tag = "default"
    inputs = []
    outputs = [
        NodePort(name="event", port_type=PortType.JSON, description="Trigger event & timestamp payload"),
    ]
    config_schema = [
        NodeConfigField(
            name="mode",
            label="Trigger Mode",
            field_type="select",
            default="schedule",
            options=["manual", "schedule", "webhook", "file_watch"],
        ),
        NodeConfigField(
            name="schedule_interval",
            label="Schedule Interval (Time)",
            field_type="select",
            default="every_1_min",
            options=[
                "none (manual)",
                "every_10_sec",
                "every_30_sec",
                "every_1_min",
                "every_5_min",
                "every_15_min",
                "every_1_hour",
                "daily_at_time",
            ],
        ),
        NodeConfigField(
            name="run_at_time",
            label="Daily Time (HH:MM, 24h)",
            field_type="text",
            default="09:00",
            placeholder="09:00",
        ),
        NodeConfigField(
            name="event_key",
            label="Dedup Event Key (auto if empty)",
            field_type="text",
            default="",
        ),
    ]

    def run(self, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        mode = config.get("mode") or "manual"
        interval = config.get("schedule_interval") or "none (manual)"
        run_at = (config.get("run_at_time") or "").strip()
        event_key = (config.get("event_key") or "").strip() or f"{mode}_{int(time.time())}"
        payload = {
            "mode": mode,
            "schedule_interval": interval,
            "run_at_time": run_at,
            "event_key": event_key,
            "triggered_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "webhook_payload": inputs.get("webhook_payload") or config.get("webhook_payload") or {},
        }
        ctx.log(f"Trigger fired (mode={mode}, schedule={interval}, key={event_key})")
        return NodeResult(
            status="success",
            outputs={"event": payload},
            metrics={"mode": mode, "schedule": interval},
            summary=f"Triggered ({interval if mode == 'schedule' else mode})",
        )


@register_node
class WaitNode(BaseNode):
    """Durable timed or human-controlled pause backed by the job queue."""
    node_type = "wait"
    title = "Wait / Approval"
    category = "control"
    description = "Pause a run until a duration elapses or an authorized resume action is received."
    icon = "pause-circle"
    inputs = [NodePort(name="data", port_type=PortType.ANY, required=False, description="Payload preserved while waiting")]
    outputs = [NodePort(name="result", port_type=PortType.JSON, description="Resumed payload")]
    config_schema = [
        NodeConfigField(name="mode", label="Wait mode", field_type="select", default="approval", options=["approval", "timed"]),
        NodeConfigField(name="resume_after_seconds", label="Timed delay (seconds)", field_type="number", default=0),
        NodeConfigField(name="message", label="Approval message", field_type="text", default="Approval is required to continue."),
    ]

    def run(self, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        if inputs.get("_resume_requested"):
            return NodeResult(status="success", outputs={"result": {"resumed": True, "data": inputs.get("data"), "run_id": ctx.run_id}}, summary="Wait resumed")
        mode = str(config.get("mode") or "approval").lower()
        delay = max(0.0, min(float(config.get("resume_after_seconds") or 0), 86400.0))
        wait_payload = {"mode": "timed" if mode == "timed" else "approval", "message": str(config.get("message") or "Approval is required to continue.")}
        if delay > 0 and mode == "timed":
            wait_payload["resume_after_seconds"] = delay
        return NodeResult(status="waiting", outputs={"wait": wait_payload, "data": inputs.get("data")}, summary="Workflow is waiting for resume")


@register_node
class HumanApprovalNode(WaitNode):
    node_type = "human_approval"
    title = "Human Approval"
    description = "Pause execution until an authorized operator resumes the run."


@register_node
class LoopNode(BaseNode):
    """Bounded collection iterator for fan-out workflows.

    The graph remains acyclic while the node exposes each input item on a
    named output. This gives the planner a safe loop/iteration capability
    without allowing unbounded graph cycles.
    """
    node_type = "loop"
    title = "Loop / Iterate"
    category = "control"
    description = "Iterate over an input collection with a bounded item limit."
    icon = "repeat-2"
    capabilities = ["iteration", "fan_out", "bounded_execution"]
    inputs = [NodePort(name="items", port_type=PortType.ANY, required=False, description="Collection or single value to iterate")]
    outputs = [
        NodePort(name="item", port_type=PortType.ANY, required=False, description="Each input item"),
        NodePort(name="done", port_type=PortType.JSON, required=True, description="Iteration summary"),
    ]
    config_schema = [
        NodeConfigField(name="max_iterations", label="Maximum Iterations", field_type="number", default=1000),
    ]

    def run(self, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        value = inputs.get("items")
        values = value if isinstance(value, list) else ([] if value is None else [value])
        limit = max(0, min(int(config.get("max_iterations") or 1000), 100000))
        selected = values[:limit]
        ctx.log(f"Loop emitted {len(selected)} of {len(values)} item(s)")
        return NodeResult(
            status="success",
            outputs={"item": selected, "done": {"count": len(selected), "truncated": len(values) > len(selected)}},
            items=selected if all(isinstance(item, dict) for item in selected) else [],
            items_by_output={"item": selected if all(isinstance(item, dict) for item in selected) else []},
            summary=f"Iterated over {len(selected)} item(s)",
        )


@register_node
class SubworkflowNode(BaseNode):
    """Invoke a saved workflow as a bounded, validated child run."""
    node_type = "subworkflow"
    title = "Reusable Sub-workflow"
    category = "control"
    description = "Execute a saved project workflow with inherited input and bounded nesting depth."
    icon = "workflow"
    capabilities = ["reusable_workflow", "composition", "nested_execution"]
    inputs = [NodePort(name="data", port_type=PortType.ANY, required=False, description="Input passed to the child workflow")]
    outputs = [NodePort(name="result", port_type=PortType.JSON, description="Child workflow result")]
    config_schema = [
        NodeConfigField(name="workflow_id", label="Saved Workflow ID", field_type="text", default=""),
        NodeConfigField(name="max_depth", label="Maximum Nesting Depth", field_type="number", default=3),
    ]

    def run(self, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        workflow_id = str(config.get("workflow_id") or "").strip()
        if not workflow_id:
            return NodeResult(status="failed", error="workflow_id is required for a sub-workflow")
        depth = int(ctx.metadata.get("subworkflow_depth", 0) or 0)
        maximum = max(0, min(int(config.get("max_depth") or 3), 8))
        if depth >= maximum:
            return NodeResult(status="failed", error=f"Sub-workflow nesting limit {maximum} reached")
        from core.project_store import load_project_flow
        flow = load_project_flow(workflow_id)
        child_nodes, child_edges = flow.get("nodes") or [], flow.get("edges") or []
        if not child_nodes:
            return NodeResult(status="failed", error=f"Saved workflow '{workflow_id}' is empty")
        from core.pipeline_engine import CaldrexaPipelineExecutor
        result = CaldrexaPipelineExecutor().execute_graph(child_nodes, child_edges, {**ctx.metadata, "run_id": f"{ctx.run_id}:sub:{workflow_id}", "subworkflow_depth": depth + 1, "inputs": inputs})
        if result.get("status") != "success":
            return NodeResult(status="failed", error=f"Sub-workflow '{workflow_id}' failed: {result.get('logs', [])}")
        return NodeResult(status="success", outputs={"result": result}, summary=f"Executed reusable workflow '{workflow_id}'")


# ============================================================
# 2. DATA SOURCE NODE (7 Built-in Geospatial & Live Feeds)
# ============================================================
@register_node
class DataSourceNode(BaseNode):
    node_type = "data_source"
    title = "Data"
    category = "input"
    description = "Runtime-discovered external, catalog, local-file, and geospatial data source adapter."
    icon = "database"
    worker_tag = "gis"
    inputs = [
        NodePort(name="event", port_type=PortType.ANY, required=False, description="Optional trigger event"),
    ]
    outputs = [
        NodePort(name="data", port_type=PortType.ANY, description="Fetched GeoJSON / JSON dataset"),
    ]
    config_schema = [
        NodeConfigField(
            name="source",
            label="Data Source (Select Feed)",
            field_type="text",
            default="",
            description="Registered adapter or user-discovered source identifier.",
        ),
        NodeConfigField(
            name="collection",
            label="Dataset / Layer / Type",
            field_type="text",
            default="",
            description="Collection/layer discovered from the selected source.",
        ),
        NodeConfigField(name="bbox", label="Coordinates BBox [minLon,minLat,maxLon,maxLat]", field_type="text", default=""),
        NodeConfigField(name="file_path", label="GeoJSON / SHP / KMZ / KML File", field_type="file", default=""),
        NodeConfigField(name="limit", label="Max Items", field_type="select", default="10", options=["5", "10", "20", "50"]),
        NodeConfigField(
            name="download_assets",
            label="Download real raster assets",
            field_type="boolean",
            default=True,
            description="Download the selected STAC asset into the project data lake instead of returning metadata only.",
        ),
        NodeConfigField(
            name="asset_key",
            label="Satellite asset to download",
            field_type="select",
            default="",
            description="Asset key discovered from the selected source (optional).",
        ),
        NodeConfigField(
            name="asset_keys",
            label="Multiple satellite assets (comma-separated)",
            field_type="text",
            default="",
            placeholder="B04,B08,SCL",
            description="Download multiple assets from the same verified scene. Required for spectral indices such as NDVI.",
        ),
        NodeConfigField(
            name="required_asset_keys",
            label="Required assets (comma-separated)",
            field_type="text",
            default="",
            placeholder="B04,B08,SCL",
            description="Fail with the real error when any required raster is missing; never fall back to metadata or thumbnails.",
        ),
        NodeConfigField(
            name="clip_to_bbox",
            label="Download only AOI raster window",
            field_type="boolean",
            default=True,
            description="Read a real cloud-optimized GeoTIFF window for the AOI while preserving its native CRS and resolution.",
        ),
        NodeConfigField(name="max_downloads", label="Max raster downloads", field_type="select", default="all", options=["all", "1", "2", "5", "10", "25", "50"]),
    ]

    def _load_geo_file(self, fp: str) -> Dict[str, Any]:
        ext = os.path.splitext(fp)[1].lower()
        if ext in (".geojson", ".json"):
            with open(fp, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {"type": "FeatureCollection", "features": []}
        if ext in (".shp", ".zip"):
            gdf = _read_vector_file(fp)
            if gdf.crs and gdf.crs.to_epsg() != 4326:
                gdf = gdf.to_crs(epsg=4326)
            return json.loads(gdf.to_json())
        if ext in (".kmz", ".kml"):
            import zipfile
            import xml.etree.ElementTree as ET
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
                geom = (
                    {"type": "Polygon", "coordinates": [pts]}
                    if is_poly and len(pts) >= 3
                    else ({"type": "LineString", "coordinates": pts} if len(pts) > 1 else {"type": "Point", "coordinates": pts[0]})
                )
                features.append({"type": "Feature", "geometry": geom, "properties": {"title": name or "KML Feature"}})
            return {"type": "FeatureCollection", "features": features}
        if ext == ".csv":
            import csv
            with open(fp, "r", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            return {"rows": rows, "metrics": {"rows": len(rows)}}
        return {"file_path": fp}

    def _bbox_from_geojson(self, fc: Dict[str, Any]) -> Optional[List[float]]:
        lons, lats = [], []
        def _walk(coords):
            if isinstance(coords, (list, tuple)) and coords:
                if isinstance(coords[0], (int, float)) and len(coords) >= 2:
                    lons.append(float(coords[0]))
                    lats.append(float(coords[1]))
                else:
                    for c in coords:
                        _walk(c)
        for feat in fc.get("features", []) or []:
            _walk((feat.get("geometry") or {}).get("coordinates"))
        if lons and lats:
            return [min(lons), min(lats), max(lons), max(lats)]
        return None

    def _parse_bbox(self, inputs: Dict[str, Any], config: Dict[str, Any]) -> List[float]:
        ev = inputs.get("event") or inputs.get("input")
        if isinstance(ev, dict) and isinstance(ev.get("bbox"), list) and len(ev["bbox"]) == 4:
            return [float(x) for x in ev["bbox"]]
        fp = (config.get("file_path") or "").strip()
        if fp and os.path.exists(fp):
            try:
                bb = self._bbox_from_geojson(self._load_geo_file(fp))
                if bb:
                    return bb
            except Exception as exc:
                logger.warning("Unable to derive bbox from local file %s: %s", fp, exc)
        bbox = config.get("bbox")
        if not str(bbox or "").strip():
            raise ValueError("No verified bounding box was provided by the workflow input, file, or configuration.")
        raw = bbox
        if isinstance(raw, list) and len(raw) == 4:
            return [float(x) for x in raw]
        return [float(x.strip()) for x in str(raw).split(",")]

    @staticmethod
    def _raster_layer_from_download(downloaded: Dict[str, Any], acquisition_date: Any = None) -> Optional[Dict[str, Any]]:
        """Build a real map overlay descriptor from a verified GeoTIFF."""
        path = str(downloaded.get("path") or "")
        if not path.lower().endswith((".tif", ".tiff")) or not os.path.exists(path):
            return None
        try:
            import rasterio
            from rasterio.warp import transform_bounds

            with rasterio.open(path) as raster:
                native_bounds = tuple(float(value) for value in raster.bounds)
                if raster.crs:
                    minx, miny, maxx, maxy = transform_bounds(raster.crs, "EPSG:4326", *native_bounds, densify_pts=21)
                else:
                    minx, miny, maxx, maxy = native_bounds
                q_path = urllib.parse.quote(path, safe="")
                return {
                    "type": "raster",
                    "url": f"/api/raster/preview?path={q_path}&band=1&cmap=viridis&max_dim=1024",
                    "tile_url": f"/api/raster/tiles/{{z}}/{{x}}/{{y}}.png?path={q_path}&band=1&cmap=viridis",
                    "bounds": [[minx, miny], [maxx, maxy]],
                    "bounds_4326": [minx, miny, maxx, maxy],
                    "native_bounds": list(native_bounds),
                    "width": int(raster.width),
                    "height": int(raster.height),
                    "bands": int(raster.count),
                    "crs": str(raster.crs) if raster.crs else None,
                    "resolution": [float(value) for value in raster.res[:2]],
                    "filename": downloaded.get("filename") or os.path.basename(path),
                    "file_size_mb": round(int(downloaded.get("size_bytes") or os.path.getsize(path)) / (1024 * 1024), 2),
                    "asset_id": downloaded.get("asset_id"),
                    "asset_key": downloaded.get("asset_key"),
                    "acquisition_date": acquisition_date,
                    "source_url": downloaded.get("source_url"),
                    "verified": downloaded.get("status") == "verified",
                }
        except Exception:
            return None

    def _http_json(self, url: str, payload: Any = None, timeout: int = 15) -> Any:
        from core.api_client import validate_url
        validate_url(url)
        data_bytes = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"User-Agent": "Caldrexa/2.0 (local data connector)"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data_bytes, headers=headers, method="POST" if payload is not None else "GET")
        last_error = None
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    body = resp.read().decode("utf-8")
                    result = json.loads(body)
                    if not isinstance(result, dict):
                        raise ValueError("Remote data source returned a non-object response.")
                    return result
            except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ConnectionError, json.JSONDecodeError) as exc:
                last_error = exc
                if attempt < 2:
                    time.sleep(0.75 * (attempt + 1))
        raise RuntimeError(f"Remote data source unavailable after 3 attempts: {last_error}") from last_error

    def run(self, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        source = str(config.get("source") or "").strip()
        if not source:
            return NodeResult(status="failed", error="Data source is required; discover or configure a source before execution.")
        collection = str(config.get("collection") or "").strip()
        # A boundary request is geometry-first: Nominatim resolves the named
        # place and returns its polygon, so a caller-supplied bbox is not a
        # substitute for the requested boundary. Other source modes still
        # require a verified bbox through the normal parser.
        if source == "openstreetmap" and collection.lower() in {"boundary", "boundaries", "admin", "border"} and not (config.get("bbox") or inputs.get("bbox")):
            bbox = [0.0, 0.0, 0.0, 0.0]
        else:
            bbox = self._parse_bbox(inputs, config)
        if source in ("planetary_computer", "aws_earth_search") and not collection:
            return NodeResult(status="failed", error="A collection is required for the selected catalog source.")
        limit = int(config.get("limit") or 20)
        # A DEM AOI can span many Copernicus 1° tiles. The user-supplied
        # boundary must therefore drive a complete search, not the UI's small
        # scene-preview limit.
        if "dem" in collection.lower() or collection.lower() in {"nasadem", "alos-dem"}:
            limit = 100
        ctx.log(f"Fetching data from '{source}' for bbox={bbox}")

        if source in ("planetary_computer", "aws_earth_search"):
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
                        "Sentinel-2 data source failed at both Planetary Computer and AWS Earth Search. "
                        "Check internet access or provide local pre/post-fire rasters."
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
            # Bound work for tiled DEMs, but never silently return a partial
            # boundary as a complete elevation dataset.
            is_dem_collection = "dem" in col.lower() or col.lower() in {"nasadem", "alos-dem"}
            if raw_max_downloads in {"all", "0", "*"}:
                max_downloads = 4 if is_dem_collection else max(6, 4 * max(1, len(requested_asset_keys)))
            else:
                max_downloads = max(1, min(int(raw_max_downloads), 50))
            if is_dem_collection and raw_max_downloads == "1":
                ctx.log("DEM boundary mode: downloading up to 4 intersecting tiles instead of a single tile.")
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
                # Metadata XML and SAFE manifests are not raster assets.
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
                    # DEM/STAC assets are usually named data/elevation rather
                    # than preview. Never select a thumbnail for terrain.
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
                        f"Scene '{f.get('id')}' is missing required raster asset(s): {', '.join(missing_required)}. "
                        "The workflow stopped before analysis; metadata is not a substitute for raster data."
                    )
                downloaded_for_scene = []
                if download_assets and chosen_assets:
                    from core.data_lake import download_asset, download_asset_window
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

                        ctx.log(f"Waiting for verified raster download '{chosen['key']}' before downstream nodes.")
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
                        # Reuse a verified project-scoped raster for scheduled
                        # refreshes. Real-time updates should re-fetch changing
                        # feeds, but must not redownload an immutable DEM tile
                        # every 30 seconds.
                        asset_path = urllib.parse.urlsplit(chosen["href"]).path.lower()
                        clip_raster = config.get("clip_to_bbox") and ("tif" in media_type or asset_path.endswith((".tif", ".tiff")))
                        if clip_raster:
                            from core.data_lake import list_manifests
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
                        raster_layer = self._raster_layer_from_download(downloaded, props.get("datetime"))
                        if raster_layer:
                            raster_layers.append(raster_layer)
                        ctx.log(f"Downloaded real raster asset '{chosen['key']}' ({downloaded['size_bytes']} bytes)")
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
                        "assets": {
                            key: value.get("href")
                            for key, value in (f.get("assets") or {}).items()
                            if isinstance(value, dict) and value.get("href")
                        },
                        "asset_details": asset_records,
                        "downloaded_asset": downloaded,
                        "downloaded_assets": downloaded_for_scene,
                    },
                })
            fc = {"type": "FeatureCollection", "features": features}
            mosaic_layer = None
            from core.data_lake import mosaic_raster_assets, clip_raster_to_boundary
            # Detect optional upstream boundary polygon for strict boundary clipping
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

            # Mosaic multi-tile GeoTIFFs per discovered asset key.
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
                            ctx.log(f"Created verified {k} mosaic from {len(group)} tiles")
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
                        ctx.log("Clipped raster strictly to upstream boundary polygon")
                    except Exception as c_exc:
                        ctx.log(f"Boundary clip warning: {c_exc}")
            if raster_layers:
                # Keep the GeoJSON contract intact while carrying the verified
                # raster artifact to the next node in the same data port.
                fc["raster_layer"] = mosaic_layer or raster_layers[0]
                fc["raster_layers"] = raster_layers
            if mosaic_layer:
                fc["mosaic_layer"] = mosaic_layer
            if downloaded_assets:
                fc["downloaded_assets"] = downloaded_assets
                fc["raster_assets"] = {
                    str(item.get("asset_key")).upper(): item
                    for item in downloaded_assets
                    if item.get("asset_key")
                }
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

        if source == "open_meteo":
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
                        "latitude": lat, "longitude": lon,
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

        if source == "usgs_feeds":
            min_lon, min_lat, max_lon, max_lat = bbox
            usgs_col = collection if collection in (
                "all_day", "m1.0_day", "m2.5_day", "m4.5_day", "significant_day",
                "all_week", "m2.5_week", "m4.5_week", "all_month",
            ) else "bbox_query"
            if usgs_col != "bbox_query":
                feed_slug = usgs_col[1:] if usgs_col.startswith("m") else usgs_col
                usgs_url = f"https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/{feed_slug}.geojson"
                usgs = self._http_json(usgs_url)
            else:
                fdsn_url = (
                    "https://earthquake.usgs.gov/fdsnws/event/1/query?format=geojson"
                    f"&minlatitude={min_lat - 3.0:.3f}&maxlatitude={max_lat + 3.0:.3f}"
                    f"&minlongitude={min_lon - 3.0:.3f}&maxlongitude={max_lon + 3.0:.3f}"
                    f"&minmagnitude=2.0&limit={max(limit, 10)}"
                )
                try:
                    usgs = self._http_json(fdsn_url)
                except Exception as exc:
                    # Never replace a location-scoped query with the global
                    # feed: that silently changes the meaning of the user's
                    # bbox. Surface the provider error instead.
                    raise RuntimeError(f"USGS bbox query failed for {bbox}: {exc}") from exc
            features = []
            for raw_feature in (usgs.get("features", []) or []):
                if not isinstance(raw_feature, dict):
                    continue
                feature = dict(raw_feature)
                properties = dict(feature.get("properties") or {})
                properties.setdefault("source", source)
                feature["properties"] = properties
                features.append(feature)
                if len(features) >= limit:
                    break
            fc = {"type": "FeatureCollection", "features": features}
            top_id = features[0].get("id") if features else "none"
            return NodeResult(
                status="success",
                outputs={"data": fc, "dedup_key": f"usgs:{top_id}", "source": source},
                preview={"type": "geojson", "geojson": fc},
                metrics={"earthquakes": len(features)},
                summary=f"USGS Feed: {len(features)} events",
            )

        if source == "nasa_eonet":
            # NASA EONET is a real-time event catalogue. Keep the query
            # location-scoped and preserve the provider/category metadata so
            # multi-source fan-in and the dashboard can explain the result.
            min_lon, min_lat, max_lon, max_lat = bbox
            eonet_url = (
                "https://eonet.gsfc.nasa.gov/api/v3/events"
                f"?status=open&limit={max(limit, 10)}&days=30"
            )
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
                if not isinstance(point, list) or len(point) < 2:
                    continue
                lon, lat = float(point[0]), float(point[1])
                if not (min_lon <= lon <= max_lon and min_lat <= lat <= max_lat):
                    continue
                features.append({
                    "type": "Feature",
                    "id": event.get("id"),
                    "geometry": {"type": "Point", "coordinates": [lon, lat]},
                    "properties": {
                        "title": event.get("title"), "source": source,
                        "collection": ", ".join(category_names) or wanted,
                        "categories": category_names, "datetime": timestamp,
                        "link": event.get("link"),
                    },
                })
                if len(features) >= limit:
                    break
            fc = {"type": "FeatureCollection", "features": features}
            return NodeResult(
                status="success", outputs={"data": fc, "source": source},
                preview={"type": "geojson", "geojson": fc},
                metrics={"events_count": len(features), "feature_count": len(features)},
                summary=f"NASA EONET: {len(features)} events in bbox",
            )

        if source == "esri_world_imagery":
            import math
            import io
            import numpy as np
            import rasterio
            from rasterio.transform import from_bounds as transform_from_bounds
            from PIL import Image
            from concurrent.futures import ThreadPoolExecutor
            from core.data_lake import lake_root, save_manifest

            project_id = str(ctx.metadata.get("project_id") or config.get("project_id") or "").strip()
            if not project_id:
                raise ValueError("A project_id is required to save Esri World Imagery GeoTIFF.")
            c_lon = (bbox[0] + bbox[2]) / 2.0
            c_lat = (bbox[1] + bbox[3]) / 2.0
            zoom = 18 if "z18" in str(collection or "").lower() else 17
            n_tiles = 2 ** zoom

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
                    ix = xs.index(tx)
                    iy = ys.index(ty)
                    canvas[iy * 256:(iy + 1) * 256, ix * 256:(ix + 1) * 256] = arr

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
                outputs={
                    "data": fc,
                    "downloaded_assets": [downloaded],
                    "raster_layer": raster_layer,
                    "raster_layers": [raster_layer],
                    "dedup_key": f"esri_z{zoom}:{cx},{cy}",
                    "source": source,
                },
                preview={"type": "geojson", "geojson": fc, "raster_layer": raster_layer},
                metrics={"zoom_level": zoom, "width_px": w, "height_px": h, "acquisition_date": time.strftime("%Y-%m-%d"), "features": 1},
                summary=f"Esri World Imagery z{zoom} ({w}x{h}px) georeferenced at ({c_lat:.4f}, {c_lon:.4f})",
            )

        if source == "openstreetmap":
            min_lon, min_lat, max_lon, max_lat = bbox
            raw_cols = [c.strip().lower() for c in str(collection or "amenity").split(",") if c.strip()]
            if not raw_cols:
                raw_cols = ["amenity"]
            # OSM building/road layers are intentionally data-dense. Keep a
            # useful feature batch instead of collapsing a city request to a
            # handful of fallback records; the AOI and Overpass timeout still
            # bound the request.
            osm_limit = max(int(limit or 5), 100)
            wants_boundary = any(c in ("boundary", "boundaries", "border", "admin") for c in raw_cols)
            overpass_cols = [c for c in raw_cols if c not in ("boundary", "boundaries", "border", "admin")]
            per_limit = max(8, osm_limit // max(1, len(overpass_cols)))
            query_parts = []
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
                query_parts.append(f"{osm_elem}{tag_filter}({min_lat},{min_lon},{max_lat},{max_lon});out geom {per_limit};")

            features = []
            if wants_boundary:
                place_name = str(config.get("place_name") or "").strip()
                c_lat = (min_lat + max_lat) / 2.0
                c_lon = (min_lon + max_lon) / 2.0
                nom_urls = []
                if place_name:
                    nom_urls.append(
                        f"https://nominatim.openstreetmap.org/search?q={urllib.parse.quote(place_name)}&format=geojson&polygon_geojson=1&limit=5"
                    )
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
                            features.append(bf0)
                            break
                    except Exception:
                        continue

            osm_elements = []
            if query_parts:
                # Split large areas into smaller grid tiles so Overpass doesn't
                # time out or return only a tiny subset of features.
                lon_span = max(0.001, max_lon - min_lon)
                lat_span = max(0.001, max_lat - min_lat)
                grid_n = 3 if (lon_span * lat_span) > 0.2 else (2 if (lon_span * lat_span) > 0.04 else 1)
                seen_osm_ids = set()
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
                boundary_shape = None
                boundary_feats = [f for f in features if (f.get("properties") or {}).get("layer_type") == "boundary"]
                if boundary_feats:
                    try:
                        from shapely.geometry import shape as _shp_shape
                        from shapely.ops import unary_union as _shp_union
                        boundary_shape = _shp_union([_shp_shape(bf["geometry"]) for bf in boundary_feats if bf.get("geometry")])
                    except Exception:
                        boundary_shape = None
                polygon_tags = {"building", "landuse", "natural", "leisure", "amenity", "boundary"}
                for el in osm_elements:
                    tags = dict(el.get("tags", {}) or {})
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
                        if boundary_shape is not None:
                            try:
                                from shapely.geometry import shape as _shp_shape
                                if not _shp_shape(geom_obj).intersects(boundary_shape):
                                    continue
                            except Exception:
                                pass
                        features.append({
                            "type": "Feature",
                            "id": str(el.get("id")),
                            "geometry": geom_obj,
                            "properties": tags,
                        })
            elif overpass_cols:
                for col_tag in overpass_cols:
                    nom_q = "administrative" if col_tag in ("boundary", "boundaries", "border", "admin") else col_tag.split("=")[-1]
                    nom_url = (
                        f"https://nominatim.openstreetmap.org/search?format=geojson&bounded=1&polygon_geojson=1"
                        f"&viewbox={min_lon},{max_lat},{max_lon},{min_lat}&q={urllib.parse.quote(nom_q)}&limit={per_limit}"
                    )
                    try:
                        nom_fc = self._http_json(nom_url, timeout=15)
                        for nf in (nom_fc.get("features", []) if isinstance(nom_fc, dict) else [])[:per_limit]:
                            if isinstance(nf, dict) and nf.get("geometry"):
                                nf.setdefault("properties", {})["layer_type"] = col_tag
                                features.append(nf)
                    except Exception:
                        pass

            fc = {"type": "FeatureCollection", "features": features}
            poly_cnt = sum(1 for f in features if (f.get("geometry") or {}).get("type") in ("Polygon", "MultiPolygon"))
            line_cnt = sum(1 for f in features if (f.get("geometry") or {}).get("type") in ("LineString", "MultiLineString"))
            pt_cnt = sum(1 for f in features if (f.get("geometry") or {}).get("type") == "Point")
            return NodeResult(
                status="success",
                outputs={"data": fc, "dedup_key": f"osm:{','.join(raw_cols)}:{len(features)}:{bbox}", "source": source},
                preview={"type": "geojson", "geojson": fc},
                metrics={"osm_features": len(features), "polygons": poly_cnt, "lines": line_cnt, "points": pt_cnt},
                summary=f"OSM ({','.join(raw_cols)}): {len(features)} features ({poly_cnt} polygons, {line_cnt} lines, {pt_cnt} points)",
            )

        if source == "open_meteo_aqi":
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
            fc = {"type": "FeatureCollection", "features": [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]}, "properties": {"source": "open_meteo_aqi", "us_aqi": latest_aqi, "pm2_5": latest_pm25, "times": times, "us_aqi_series": us_aqi}}]}
            metrics = {"us_aqi": latest_aqi, "pm2_5": latest_pm25, "max_aqi": max(us_aqi) if us_aqi else None, "feature_count": 1}
            return NodeResult(
                status="success",
                outputs={"data": fc, "chart": {"label": "US AQI", "labels": times, "values": us_aqi}, "metrics": metrics, "dedup_key": f"aqi:{lat:.3f},{lon:.3f}:{times[-1] if times else ''}", "source": source},
                preview={"type": "geojson", "geojson": fc},
                metrics=metrics,
                summary=f"Open-Meteo AQI: US AQI={latest_aqi}, PM2.5={latest_pm25}",
            )

        if source == "open_meteo_flood":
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
                "features": [{
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [lon, lat]},
                    "properties": {"title": f"River Discharge ({peak_q} m³/s)", "source": "open_meteo_flood", "peak_discharge_m3s": peak_q},
                }],
            }
            return NodeResult(
                status="success",
                outputs={
                    "data": {
                        "geojson": fc,
                        "chart": {"label": "River Discharge (m³/s)", "labels": dates, "values": discharge},
                        "metrics": {"peak_discharge_m3s": peak_q, "days": len(dates)},
                    },
                    "dedup_key": f"flood:{lat:.2f},{lon:.2f}:{dates[0] if dates else 'now'}",
                    "source": source,
                },
                preview={"type": "geojson", "geojson": fc},
                metrics={"peak_discharge_m3s": peak_q},
                summary=f"Flood API: peak {peak_q} m³/s",
            )

        if source == "open_meteo_air_quality":
            lat = (bbox[1] + bbox[3]) / 2.0
            lon = (bbox[0] + bbox[2]) / 2.0
            url = f"https://air-quality-api.open-meteo.com/v1/air-quality?latitude={lat:.4f}&longitude={lon:.4f}&hourly=pm10,pm2_5,us_aqi&forecast_days=1"
            aq = self._http_json(url)
            hourly = aq.get("hourly", {})
            times = [str(t)[-5:] for t in (hourly.get("time") or [])[:12]]
            pm25 = [float(v or 0) for v in (hourly.get("pm2_5") or [])[:12]]
            aqi = [float(v or 0) for v in (hourly.get("us_aqi") or [])[:12]]
            cur_aqi = round(aqi[0] if aqi else 0.0, 1)
            cur_pm25 = round(pm25[0] if pm25 else 0.0, 1)
            fc = {
                "type": "FeatureCollection",
                "features": [{
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [lon, lat]},
                    "properties": {"title": f"Air Quality US AQI {cur_aqi}", "pm2_5": cur_pm25, "us_aqi": cur_aqi},
                }],
            }
            return NodeResult(
                status="success",
                outputs={
                    "data": {
                        "geojson": fc,
                        "chart": {"label": "PM2.5 (µg/m³)", "labels": times, "values": pm25},
                        "metrics": {"us_aqi": cur_aqi, "pm2_5": cur_pm25},
                    },
                    "dedup_key": f"aq:{lat:.2f},{lon:.2f}:{times[0] if times else 'now'}",
                    "source": source,
                },
                preview={"type": "geojson", "geojson": fc},
                metrics={"us_aqi": cur_aqi, "pm2_5": cur_pm25},
                summary=f"Air Quality: AQI {cur_aqi}, PM2.5 {cur_pm25}",
            )

        if source == "wikipedia_geo":
            lat = (bbox[1] + bbox[3]) / 2.0
            lon = (bbox[0] + bbox[2]) / 2.0
            rad = 5000 if collection == "radius_5km" else (25000 if collection == "radius_25km" else 10000)
            url = f"https://en.wikipedia.org/w/api.php?action=query&list=geosearch&gscoord={lat:.4f}|{lon:.4f}&gsradius={rad}&gslimit={limit}&format=json"
            wiki = self._http_json(url)
            items = wiki.get("query", {}).get("geosearch", [])
            features = []
            labels, values = [], []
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
                outputs={
                    "data": {"geojson": fc, "chart": {"label": "Distance (m)", "labels": labels, "values": values}, "metrics": {"landmarks": len(features)}},
                    "dedup_key": f"wiki:{lat:.2f},{lon:.2f}:{len(features)}",
                    "source": source,
                },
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

        if source == "local_files":
            fp = (config.get("file_path") or "").strip()
            if not fp or not os.path.exists(fp):
                return NodeResult(status="failed", error=f"Local file not found: {fp}")
            data = self._load_geo_file(fp)
            h = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:12]
            is_fc = isinstance(data, dict) and data.get("type") == "FeatureCollection"
            feat_cnt = len(data.get("features", [])) if is_fc else 0
            return NodeResult(
                status="success",
                outputs={"data": data, "dedup_key": f"file:{os.path.basename(fp)}:{h}", "source": source},
                preview={"type": "geojson", "geojson": data} if is_fc else None,
                metrics={"file": os.path.basename(fp), "features": feat_cnt},
                summary=f"Loaded {os.path.basename(fp)} ({feat_cnt} features)",
            )

        return NodeResult(status="failed", error=f"Unknown data source: {source}")


# ============================================================
# 3. DATA STORAGE LOCAL NODE (Persist + Deduplicate)
# ============================================================
@register_node
class DataStorageNode(BaseNode):
    node_type = "data_storage"
    title = "Data Storage Local"
    category = "process"
    description = "Saves incoming data locally and checks dedup_key so duplicate data is skipped."
    icon = "hard-drive"
    worker_tag = "default"
    inputs = [
        NodePort(name="data", port_type=PortType.ANY, required=True, description="Incoming dataset"),
    ]
    outputs = [
        NodePort(name="data", port_type=PortType.ANY, description="Stored dataset with storage metadata"),
    ]
    config_schema = [
        NodeConfigField(name="collection", label="Local Collection Name", field_type="text", default="default_stream"),
        NodeConfigField(name="skip_if_duplicate", label="Skip Downstream if Duplicate", field_type="boolean", default=False),
    ]

    def run(self, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        data = inputs.get("data") or inputs.get("input")
        if data is None:
            return NodeResult(status="failed", error="DataStorageNode received no input data.")

        storage_root = os.path.realpath(STORAGE_DIR)
        os.makedirs(storage_root, exist_ok=True)
        raw_col = (config.get("collection") or "default_stream").strip()
        collection = re.sub(r"[^a-zA-Z0-9_-]", "_", raw_col).strip("_") or "default_stream"
        index_file = os.path.realpath(os.path.join(storage_root, f"{collection}_index.json"))
        latest_file = os.path.realpath(os.path.join(storage_root, f"{collection}_latest.geojson"))
        if os.path.commonpath([index_file, storage_root]) != storage_root or os.path.commonpath([latest_file, storage_root]) != storage_root:
            return NodeResult(status="failed", error="Invalid storage collection path.")

        raw_str = json.dumps(data, sort_keys=True)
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
# 4. GEOSPATIAL & AI PROCESSING (PYTHON NODE)
# ============================================================
DEFAULT_PYTHON_CODE = '''def run(inputs, config, ctx):
    """Process upstream inputs and return structured outputs, metrics, and previews."""
    data = inputs.get("data") or inputs.get("input") or {}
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


@register_node
class PythonProcessNode(BaseNode):
    node_type = "python_process"
    title = "Geospatial & AI Python"
    category = "process"
    description = "Runs Python code for Geospatial & AI processing (auto-wired to Map, Chart & Alert)."
    icon = "code-2"
    worker_tag = "default"
    inputs = [
        NodePort(name="data", port_type=PortType.ANY, required=False, description="Input data from Data or Storage"),
    ]
    outputs = [
        NodePort(name="result", port_type=PortType.ANY, description="Processed result (geojson, chart, metrics)"),
    ]
    config_schema = [
        NodeConfigField(name="code", label="Python Code", field_type="code", default=DEFAULT_PYTHON_CODE),
        NodeConfigField(name="allowed_imports", label="Approved Python Imports", field_type="text", default="", description="Comma-separated dependencies already installed in the controlled environment."),
        NodeConfigField(name="package_paths", label="Approved Package Paths", field_type="text", default="", description="Managed package directories; paths are not writable by the node."),
        NodeConfigField(name="timeout_seconds", label="Execution Timeout (seconds)", field_type="number", default=20),
    ]

    def run(self, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        from core.secrets_vault import resolve_secrets
        from core.code_sandbox import execute_isolated_python, validate_user_code

        resolved_cfg = resolve_secrets(config or {})
        code = resolved_cfg.get("code") or resolved_cfg.get("generated_code") or DEFAULT_PYTHON_CODE
        allowed_imports = [
            item.strip()
            for item in str(resolved_cfg.get("allowed_imports") or "").split(",")
            if item.strip()
        ]
        package_paths = [
            item.strip()
            for item in str(resolved_cfg.get("package_paths") or "").split(",")
            if item.strip()
        ]
        scientific_mode = bool(resolved_cfg.get("scientific_mode", False))
        # Validate with the same allowed_imports profile used at runtime.
        validate_user_code(
            code,
            allowed_imports=allowed_imports or None,
            scientific_mode=scientific_mode,
        )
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
                if isinstance(entry, dict):
                    msg = entry.get("message", "")
                    lvl = entry.get("level", "info")
                else:
                    msg = str(entry)
                    lvl = "info"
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
            msg = entry.get("message", "")
            lvl = entry.get("level", "info")
            try:
                ctx.log(msg, lvl)
            except TypeError:
                ctx.log(msg)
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
            summary="Python processing completed",
        )


_DASHBOARD_THEMES = {
    "dark_ops": {"bg": "#09090b", "panel": "#18181b", "card": "#09090b", "border": "#27272a", "text": "#f4f4f5", "muted": "#a1a1aa", "accent": "#10b981"},
    "navy_pro": {"bg": "#0b1320", "panel": "#111c2e", "card": "#0d1626", "border": "#1e3a5f", "text": "#f8fafc", "muted": "#94a3b8", "accent": "#38bdf8"},
    "light_clean": {"bg": "#f8fafc", "panel": "#ffffff", "card": "#f1f5f9", "border": "#e2e8f0", "text": "#0f172a", "muted": "#64748b", "accent": "#0284c7"},
    "amber_tactical": {"bg": "#0c0a09", "panel": "#1c1917", "card": "#0c0a09", "border": "#44403c", "text": "#fafaf9", "muted": "#a8a29e", "accent": "#f59e0b"},
    "emerald_forest": {"bg": "#02140e", "panel": "#052e16", "card": "#02140e", "border": "#14532d", "text": "#ecfdf5", "muted": "#86efac", "accent": "#34d399"},
}


def _build_instant_manual_dashboard(
    project_id: str,
    title: str,
    chart_type: str = "bar",
    builder_cfg: Optional[Dict[str, Any]] = None,
) -> str:
    """Zero-AI customizable live GIS WebApp builder."""
    import html as _html
    cfg = builder_cfg or {}
    safe_title = _html.escape(title or f"Project {project_id}")
    safe_pid = _html.escape(project_id)
    ctype = str(chart_type or cfg.get("chart_type") or "none").lower()
    if ctype not in ("bar", "line", "doughnut"):
        ctype = "none"
    theme_key = cfg.get("theme") or "dark_ops"
    if theme_key == "esri_navy":
        theme_key = "navy_pro"
    th = _DASHBOARD_THEMES.get(theme_key, _DASHBOARD_THEMES["dark_ops"])
    layout = cfg.get("layout") or "fullscreen_map_overlay"
    default_basemap = cfg.get("basemap") or "satellite"
    bm_alias = {"esri_dark_gray": "dark_gray", "esri_imagery": "satellite", "esri_topo": "terrain", "esri_street": "street"}
    default_basemap = bm_alias.get(default_basemap, default_basemap)
    marker_color = cfg.get("marker_color") or th["accent"]
    # Never fall back to a remembered city coordinate. Prefer the workflow AOI
    # so a zero-AI dashboard still opens on the actual project geography.
    _bbox = str(cfg.get("bbox") or "").strip()
    try:
        _min_lon, _min_lat, _max_lon, _max_lat = [float(v.strip()) for v in _bbox.split(",")]
        _map_center = [round((_min_lat + _max_lat) / 2, 6), round((_min_lon + _max_lon) / 2, 6)]
        _span = max(abs(_max_lon - _min_lon), abs(_max_lat - _min_lat))
        _map_zoom = 6 if _span > 8 else (8 if _span > 3 else (10 if _span > 1 else 12))
    except (TypeError, ValueError):
        _map_center, _map_zoom = [20.0, 0.0], 3

    def _b(key: str, default: bool = True) -> bool:
        v = cfg.get(key)
        if v is None:
            return default
        if isinstance(v, bool):
            return v
        return str(v).lower() not in ("false", "0", "no")

    show_kpis = _b("show_kpis", True)
    show_map = _b("show_map", True)
    show_chart = _b("show_chart", ctype != "none") and ctype != "none"
    show_table = _b("show_table", True)
    show_alerts = _b("show_alerts", True)

    is_fullscreen = layout == "fullscreen_map_overlay"
    is_split = layout == "split_map_table"
    is_grid = layout == "analytics_grid"

    basemap_pills = (
        '<div class="esri-panel border rounded-full px-1.5 py-1 flex items-center gap-1 text-[11px] font-medium">'
        '<button onclick="setBasemap(\'satellite\')" class="px-2.5 py-1 rounded-full hover:opacity-80 cursor-pointer">Satellite</button>'
        '<button onclick="setBasemap(\'dark_gray\')" class="px-2.5 py-1 rounded-full hover:opacity-80 cursor-pointer">Dark</button>'
        '<button onclick="setBasemap(\'terrain\')" class="px-2.5 py-1 rounded-full hover:opacity-80 cursor-pointer">Terrain</button>'
        '<button onclick="setBasemap(\'street\')" class="px-2.5 py-1 rounded-full hover:opacity-80 cursor-pointer">Street</button>'
        '</div>'
        if show_map
        else ""
    )
    fs_kpis = '<div id="kpi-grid" class="grid grid-cols-2 gap-2"></div>' if show_kpis else ""
    fs_chart = (
        '<div class="esri-card border rounded-xl p-2.5 flex flex-col">'
        '<div class="text-[10px] font-mono uppercase mb-1" style="color:var(--muted)">Distribution</div>'
        '<div class="h-[130px]"><canvas id="main-chart"></canvas></div></div>'
        if show_chart
        else ""
    )
    fs_feed = (
        '<div class="esri-card border rounded-xl p-2.5 flex-1 min-h-0 flex flex-col">'
        '<div class="text-[10px] font-mono uppercase mb-1.5" style="color:var(--muted)">Sources &amp; Observations</div>'
        '<div class="flex-1 overflow-y-auto space-y-1.5 text-xs pr-1">'
        '<div id="provenance-list" class="space-y-1 mb-2"></div>'
        + ('<div id="alerts-list" class="space-y-1.5 mb-2"></div>' if show_alerts else "")
        + ('<div id="records-list" class="space-y-1.5"></div>' if show_table else "")
        + "</div></div>"
        if (show_alerts or show_table)
        else ""
    )
    fs_map_div = '<div id="map" class="fixed inset-0 z-0"></div>' if show_map else ""
    fullscreen_body = f"""
  <!-- FULLSCREEN TACTICAL MAP + FLOATING GLASSMORPHIC HUD -->
  <div class="relative flex-1 w-full h-full overflow-hidden">
    {fs_map_div}
    <header class="fixed top-4 left-4 z-[500] flex flex-wrap items-center gap-2.5 max-w-[calc(100vw-390px)]">
      <div class="esri-panel border rounded-full px-4 py-2 flex items-center gap-2.5">
        <span class="w-2 h-2 rounded-full animate-pulse" style="background:var(--accent)"></span>
        <h1 class="text-xs sm:text-sm font-extrabold tracking-wide truncate max-w-[240px]">{safe_title}</h1>
        <span id="coord-readout" class="hidden md:inline text-[10px] font-mono pl-2 border-l" style="border-color:var(--border);color:var(--muted)">Lat --, Lon --</span>
        <span id="freshness-readout" class="text-[10px] font-mono pl-2 border-l" style="border-color:var(--border);color:var(--muted)">Waiting for live data</span>
      </div>
      {basemap_pills}
    </header>
    <aside class="fixed left-4 top-1/2 -translate-y-1/2 z-[500] rounded-2xl p-1.5 shadow-xl flex flex-col gap-1.5 text-white" style="background:var(--accent)">
      <button onclick="if(map&&geoLayer&&geoLayer.getBounds().isValid())map.fitBounds(geoLayer.getBounds(),{{padding:[30,30],maxZoom:16}})" title="Fit Data Bounds" class="w-9 h-9 rounded-xl bg-white/20 flex items-center justify-center hover:bg-white/35 transition cursor-pointer">
        <svg class="w-4 h-4" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7"/></svg>
      </button>
      <button onclick="if(map&&geoLayer){{if(map.hasLayer(geoLayer))map.removeLayer(geoLayer);else geoLayer.addTo(map);}}" title="Toggle Vector Layer" class="w-9 h-9 rounded-xl flex items-center justify-center hover:bg-white/25 transition cursor-pointer">
        <svg class="w-4 h-4" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="3"/></svg>
      </button>
      <button onclick="document.getElementById('right-hud-panel').classList.toggle('hidden')" title="Toggle Analytics Panel" class="w-9 h-9 rounded-xl flex items-center justify-center hover:bg-white/25 transition cursor-pointer">
        <svg class="w-4 h-4" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><path d="M18 20V10M12 20V4M6 20v-6"/></svg>
      </button>
    </aside>
    <section id="right-hud-panel" class="fixed right-4 top-4 bottom-16 z-[500] w-[345px] max-w-[90vw] esri-panel border rounded-2xl p-4 flex flex-col gap-3">
      <div class="flex items-center justify-between">
        <div class="text-[11px] font-bold tracking-wider uppercase" style="color:var(--accent)">Telemetry &bull; Analytics</div>
        <button onclick="document.getElementById('right-hud-panel').classList.add('hidden')" class="text-sm opacity-70 hover:opacity-100 px-1.5 cursor-pointer">&times;</button>
      </div>
      {fs_kpis}
      {fs_chart}
      {fs_feed}
    </section>
  </div>
"""

    docked_map_block = (
        f'<div class="relative {"flex-1 min-h-0" if not is_grid else "h-[55%]"}">'
        '<div id="map" class="w-full h-full"></div>'
        '<div class="esri-panel absolute top-3 right-3 z-[1000] flex gap-1 border rounded-lg p-1 text-[11px] shadow">'
        '<button onclick="setBasemap(\'dark_gray\')" class="px-2 py-1 rounded hover:opacity-80 cursor-pointer">Dark</button>'
        '<button onclick="setBasemap(\'satellite\')" class="px-2 py-1 rounded hover:opacity-80 cursor-pointer">Satellite</button>'
        '<button onclick="setBasemap(\'terrain\')" class="px-2 py-1 rounded hover:opacity-80 cursor-pointer">Terrain</button>'
        '<button onclick="setBasemap(\'street\')" class="px-2 py-1 rounded hover:opacity-80 cursor-pointer">Street</button>'
        '</div></div>'
        if show_map
        else ""
    )
    docked_chart_inner = '<div class="min-h-0 h-full"><canvas id="main-chart"></canvas></div>' if show_chart else ""
    docked_side_inner = (
        '<div class="min-h-0 overflow-y-auto space-y-2">'
        + ('<div id="alerts-list" class="space-y-1 text-xs"></div>' if show_alerts else "")
        + ('<div id="records-list" class="space-y-1 text-xs"></div>' if show_table else "")
        + "</div>"
        if (is_split or is_grid)
        else ""
    )
    docked_chart_block = (
        f'<div class="esri-panel {"flex-1 min-h-0 grid grid-cols-1 md:grid-cols-2 gap-3 p-3 border-t" if (is_split or is_grid) else "h-52 shrink-0 border-t p-3"}">'
        f"{docked_chart_inner}{docked_side_inner}</div>"
        if (show_chart or is_split or is_grid)
        else ""
    )
    docked_body = f"""
  <header class="esri-panel h-12 px-4 border-b flex items-center justify-between gap-3 shrink-0 z-30">
    <div class="flex items-center gap-2.5 min-w-0">
      <h1 class="text-sm font-bold truncate">{safe_title}</h1>
    </div>
    <div class="flex items-center gap-2 shrink-0">
      <span id="coord-readout" class="hidden sm:inline text-[11px] font-mono" style="color:var(--muted)">Lat --, Lon --</span>
    </div>
  </header>
  <div class="flex-1 min-h-0 flex {'flex-col' if (is_split or is_grid) else 'flex-row'} overflow-hidden">
    <aside class="esri-panel {'w-full p-3 border-b shrink-0' if (is_split or is_grid) else 'w-[340px] shrink-0 border-r h-full overflow-y-auto p-4'} flex flex-col gap-3">
      {"" if not show_kpis else '<div id="kpi-grid" class="grid ' + ("grid-cols-4" if (is_split or is_grid) else "grid-cols-2") + ' gap-2"></div>'}
      {"" if (is_split or is_grid or not show_alerts) else '<div><div class="text-[10px] font-mono uppercase mb-1" style="color:var(--muted)">Alerts</div><div id="alerts-list" class="space-y-1.5 text-xs"></div></div>'}
      {"" if (is_split or is_grid or not show_table) else '<div class="flex-1 min-h-0"><div class="text-[10px] font-mono uppercase mb-1" style="color:var(--muted)">Records</div><div id="records-list" class="space-y-1.5 text-xs"></div></div>'}
    </aside>
    <main class="flex-1 flex flex-col min-w-0 min-h-0">
      {docked_map_block}
      {docked_chart_block}
    </main>
  </div>
"""

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{safe_title}</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" />
  <script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
  <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>
  <style>
    :root {{
      --bg: {th["bg"]}; --panel: {th["panel"]}; --card: {th["card"]};
      --border: {th["border"]}; --text: {th["text"]}; --muted: {th["muted"]};
      --accent: {th["accent"]}; --marker: {marker_color};
    }}
    html, body {{ height: 100%; margin: 0; background: var(--bg); color: var(--text); }}
    .esri-panel {{ background: var(--panel); border-color: var(--border); backdrop-filter: blur(14px); -webkit-backdrop-filter: blur(14px); box-shadow: 0 20px 50px rgba(0, 0, 0, 0.45); }}
    .esri-card {{ background: var(--card); border-color: var(--border); }}
    .leaflet-container {{ background: var(--bg); }}
  </style>
</head>
<body class="h-screen w-screen overflow-hidden flex flex-col font-sans">
  {fullscreen_body if is_fullscreen else docked_body}

  <script>
    const PID = {json.dumps(project_id)};
    const DEFAULT_BM = {json.dumps(default_basemap)};
    const MARKER_COLOR = {json.dumps(marker_color)};
    const HAS_MAP = {json.dumps(show_map)};
    const HAS_CHART = {json.dumps(show_chart)};

    let map = null, geoLayer = null, activeTile = null, didFit = false;
    const tiles = {{
      dark_gray: L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{{z}}/{{y}}/{{x}}', {{ attribution: 'Esri Dark Gray' }}),
      satellite: L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{{z}}/{{y}}/{{x}}', {{ attribution: 'Esri World Imagery' }}),
      terrain: L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{{z}}/{{y}}/{{x}}', {{ attribution: 'Esri World Topo' }}),
      street: L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{{z}}/{{y}}/{{x}}', {{ attribution: 'Esri World Street' }})
    }};
    if (HAS_MAP && document.getElementById('map')) {{
      map = L.map('map', {{ center: [{_map_center[0]}, {_map_center[1]}], zoom: {_map_zoom} }});
      activeTile = (tiles[DEFAULT_BM] || tiles.street).addTo(map);
      map.on('mousemove', (e) => {{
        const el = document.getElementById('coord-readout');
        if (el) el.textContent = `Lat ${{e.latlng.lat.toFixed(4)}}, Lon ${{e.latlng.lng.toFixed(4)}}`;
      }});
      geoLayer = L.geoJSON(null, {{
        style: (feature) => {{
          const gtype = feature && feature.geometry ? feature.geometry.type : '';
          const hasRaster = rasterLayers && rasterLayers.length > 0;
          if (gtype === 'Polygon' || gtype === 'MultiPolygon') {{
            return {{ color: MARKER_COLOR, fillColor: MARKER_COLOR, fillOpacity: hasRaster ? 0.04 : 0.32, weight: hasRaster ? 1.5 : 2, dashArray: hasRaster ? '4 4' : null }};
          }}
          if (gtype === 'LineString' || gtype === 'MultiLineString') {{
            return {{ color: MARKER_COLOR, weight: 3.5, opacity: 0.88 }};
          }}
          return {{ color: MARKER_COLOR, weight: 2 }};
        }},
        pointToLayer: (feature, latlng) => {{
          const src = String((feature.properties || {{}}).source || '').toLowerCase();
          const ptColor = src.includes('eonet') ? '#EF4444' : (src.includes('usgs') ? '#F59E0B' : (src.includes('aqi') ? '#10B981' : MARKER_COLOR));
          return L.circleMarker(latlng, {{ radius: 7, color: ptColor, fillColor: ptColor, fillOpacity: 0.7, weight: 2 }});
        }},
        onEachFeature: (f, layer) => layer.bindPopup(`<pre class="text-xs max-w-xs overflow-auto">${{JSON.stringify(f.properties || {{}}, null, 2)}}</pre>`)
      }}).addTo(map);
    }}
    let rasterLayers = [];
    let lastRasterKey = '';
    window.setBasemap = (k) => {{ if (map && tiles[k]) {{ map.removeLayer(activeTile); activeTile = tiles[k].addTo(map); }} }};

    let chart = null;
    if (HAS_CHART && document.getElementById('main-chart')) {{
      const chartType = {json.dumps(ctype)};
      const showScales = !['doughnut', 'pie', 'radar'].includes(chartType);
      chart = new Chart(document.getElementById('main-chart'), {{
        type: chartType,
        data: {{ labels: [], datasets: [{{ label: 'Telemetry', data: [], borderColor: MARKER_COLOR, backgroundColor: MARKER_COLOR + '55', borderWidth: 2 }}] }},
        options: {{ responsive: true, maintainAspectRatio: false, scales: showScales ? {{ x: {{ ticks: {{ color: {json.dumps(th["muted"])} }}, grid: {{ color: {json.dumps(th["border"])} }} }}, y: {{ ticks: {{ color: {json.dumps(th["muted"])} }}, grid: {{ color: {json.dumps(th["border"])} }} }} }} : {{}}, plugins: {{ legend: {{ labels: {{ color: {json.dumps(th["text"])} }} }} }} }}
      }});
    }}

    async function refresh() {{
      try {{
        const r = await fetch(`/api/apps/${{PID}}/live`, {{ cache: 'no-store' }});
        if (!r.ok) return;
        const payload = await r.json();
        const d = payload.dashboard || {{}};
        const freshnessEl = document.getElementById('freshness-readout');
        if (freshnessEl) {{
          const stamp = d.updated_at || d.timestamp || '';
          freshnessEl.textContent = stamp ? `Updated ${{stamp}}` : 'Live data unavailable';
          freshnessEl.style.color = stamp ? 'var(--muted)' : '#f59e0b';
        }}
        const kpiEl = document.getElementById('kpi-grid');
        if (kpiEl) {{
          const hiddenKpiKeys = new Set(['output_path', 'output_file_url', 'output_manifest_url']);
          const metricsObj = d.metrics || {{}};
          if (metricsObj.total_events !== undefined || metricsObj.feature_count !== undefined) hiddenKpiKeys.add('features');
          const visibleMetrics = Object.entries(metricsObj).filter(([k, v]) => !hiddenKpiKeys.has(String(k).toLowerCase()) && String(v ?? '').length < 48);
          kpiEl.innerHTML = visibleMetrics.slice(0, 8).map(([k, v]) => `
            <div class="esri-card border rounded-xl p-2.5 min-w-[110px] max-w-[200px] overflow-hidden">
              <div class="text-[10px] font-mono uppercase truncate" style="color:var(--muted)">${{k.replace(/_feature_count$/i, '').replace(/_/g, ' ')}}</div>
              <div class="text-sm font-bold mt-0.5 truncate" style="color:var(--accent)" title="${{String(v)}}">${{typeof v === 'number' ? Number(v.toFixed(3)) : v}}</div>
          </div>`).join('') || '<div class="text-xs" style="color:var(--muted)">No live observations available yet.</div>';
        }}
        const alEl = document.getElementById('alerts-list');
        if (alEl) {{
          const alerts = payload.alerts || [];
          alEl.innerHTML = alerts.slice(0, 6).map(a => `
            <div class="p-2 rounded-lg bg-rose-500/10 border border-rose-500/40">
              <div class="font-semibold text-rose-400">${{a.title || a.severity || 'Alert'}}</div>
              <div>${{a.message || ''}}</div>
            </div>`).join('') || '<div style="color:var(--muted)">No active alerts</div>';
        }}
        const provEl = document.getElementById('provenance-list');
        if (provEl) {{
          const provenance = Array.isArray(d.provenance) ? d.provenance : [];
          provEl.innerHTML = provenance.map(item => `
            <div class="p-1.5 rounded-lg border" style="border-color:var(--border)">
              <div class="font-semibold truncate">${{item.source || 'Unknown source'}}</div>
              <div class="text-[10px] truncate" style="color:var(--muted)">${{item.collection || 'Live output'}}</div>
            </div>`).join('') || '<div class="text-[10px]" style="color:var(--muted)">Source metadata unavailable</div>';
        }}
        if (chart && d.chart && Array.isArray(d.chart.labels)) {{
          chart.data.labels = d.chart.labels;
          chart.data.datasets[0].label = d.chart.label || 'Telemetry';
          chart.data.datasets[0].data = d.chart.values || [];
          chart.update('none');
        }}
        const recEl = document.getElementById('records-list');
        const liveRasterLayers = Array.isArray(d.raster_layers) && d.raster_layers.length
          ? d.raster_layers
          : (d.raster_layer ? [d.raster_layer] : []);
        const toLeafletBounds = (rl) => {{
          if (!rl) return null;
          if (Array.isArray(rl.bounds_4326) && rl.bounds_4326.length === 4) {{
            const [minx, miny, maxx, maxy] = rl.bounds_4326.map(Number);
            if ([minx, miny, maxx, maxy].every(Number.isFinite)) return [[miny, minx], [maxy, maxx]];
          }}
          if (Array.isArray(rl.bounds) && rl.bounds.length === 2 && Array.isArray(rl.bounds[0]) && Array.isArray(rl.bounds[1])) {{
            const [a, b] = rl.bounds[0].map(Number);
            const [c, d] = rl.bounds[1].map(Number);
            if ([a, b, c, d].every(Number.isFinite)) return [[b, a], [d, c]];
          }}
          return null;
        }};
        if (map && liveRasterLayers.length) {{
          const validRasters = liveRasterLayers.filter(rl => rl && (rl.url || rl.tile_url));
          const rKey = JSON.stringify(validRasters.map(rl => [rl.tile_url || rl.url, rl.bounds || [], rl.overlay_role || '']))
          if (rKey !== lastRasterKey) {{
            lastRasterKey = rKey;
            rasterLayers.forEach(layer => {{ try {{ map.removeLayer(layer); }} catch (_) {{}} }});
            rasterLayers = [];
            validRasters.forEach((rl, index) => {{
              const opacity = rl.opacity || (rl.overlay_role === 'segmentation_mask' ? 0.72 : (index === 0 && validRasters.length > 1 ? 0.55 : 0.85));
              const useTiles = rl.tile_url && ((rl.width || 0) * (rl.height || 0) > 4000000);
              const lfBounds = toLeafletBounds(rl);
              const layer = useTiles
                ? L.tileLayer(rl.tile_url, {{ opacity, maxZoom: 20 }}).addTo(map)
                : (rl.url && lfBounds ? L.imageOverlay(rl.url, lfBounds, {{ opacity }}).addTo(map) : null);
              if (layer) {{
                if (typeof layer.bringToFront === 'function') layer.bringToFront();
                rasterLayers.push(layer);
              }}
            }});
            const fitRaster = validRasters.find(rl => toLeafletBounds(rl));
            const fitLfBounds = toLeafletBounds(fitRaster);
            if (!didFit && fitLfBounds) {{
              try {{
                map.fitBounds(fitLfBounds, {{ padding: [25, 25], maxZoom: 14 }});
                if (typeof bufferLayer !== 'undefined' && bufferLayer) {{
                  const bc = L.latLngBounds(fitLfBounds).getCenter();
                  bufferLayer.setLatLng(bc);
                }}
                didFit = true;
              }} catch (_) {{}}
            }}
          }}
        }}
        if (d.geojson && Array.isArray(d.geojson.features)) {{
          if (geoLayer) {{
            geoLayer.clearLayers();
            geoLayer.addData(d.geojson);
            if (!didFit && d.geojson.features.length) {{
              try {{ map.fitBounds(geoLayer.getBounds(), {{ padding: [30, 30], maxZoom: 12 }}); didFit = true; }} catch (_) {{}}
            }}
          }}
          if (recEl) {{
            recEl.innerHTML = d.geojson.features.slice(0, 20).map((f, i) => {{
              const p = f.properties || {{}};
              const title = p.title || p.place || p.name || p.highway || p.building || p.amenity || p.layer_type || ('Feature ' + (i + 1));
              const sub = [p.category, p.mag ? ('M ' + p.mag) : '', p.source].filter(Boolean).join(' • ');
              return `
              <div class="esri-card p-2 rounded-lg border cursor-pointer" onclick="if(geoLayer){{const c=geoLayer.getLayers()[${{i}}];if(c){{map.setView(c.getLatLng?c.getLatLng():c.getBounds().getCenter(),10);c.openPopup();}}}}">
                <div class="font-medium truncate">${{title}}</div>
                ${{sub ? `<div class="text-[10px] font-mono truncate mt-0.5" style="color:var(--muted)">${{sub}}</div>` : ''}}
              </div>`;
            }}).join('');
          }}
        }}
      }} catch (_) {{}}
    }}
    refresh();
    setInterval(refresh, 3000);
  </script>
</body>
</html>"""


# ============================================================
# 5. OUTPUT -> REAL-TIME DASHBOARD (NO-CODE ESRI BUILDER + CUSTOM HTML + AI)
# ============================================================
@register_node
class OutputDashboardNode(BaseNode):
    node_type = "output_dashboard"
    title = "Output Dashboard (Map + Chart)"
    category = "output"
    description = "No-code GIS WebApp Builder (Themes, Layouts, Basemaps, Widgets) + Visual Designer + Custom HTML."
    icon = "layout-dashboard"
    worker_tag = "default"
    inputs = [
        NodePort(name="result", port_type=PortType.ANY, required=True, description="Processed result from Python or Data"),
    ]
    outputs = [
        NodePort(name="dashboard", port_type=PortType.JSON, description="Live dashboard snapshot"),
    ]
    config_schema = [
        NodeConfigField(name="project_id", label="Project ID (URL: /<id>/dashboard)", field_type="text", default=""),
        NodeConfigField(name="title", label="WebApp Title", field_type="text", default="Caldrexa Live Telemetry"),
        NodeConfigField(name="render_mode", label="Dashboard Mode", field_type="select", default="ai_generated", options=["ai_generated", "instant_no_ai", "custom_html"]),
        NodeConfigField(name="layout", label="Dashboard Layout (auto or registered component)", field_type="text", default="auto"),
        NodeConfigField(name="theme", label="Dashboard Theme (auto or registered theme)", field_type="text", default="auto"),
        NodeConfigField(name="basemap", label="Map Style (auto or registered basemap)", field_type="text", default="auto"),
        NodeConfigField(name="chart_type", label="Visualization (auto or registered component)", field_type="text", default="auto"),
        NodeConfigField(name="marker_color", label="Map Marker Color", field_type="text", default=""),
        NodeConfigField(name="show_kpis", label="Show KPI Cards", field_type="boolean", default=True),
        NodeConfigField(name="show_map", label="Show Interactive Map", field_type="boolean", default=True),
        NodeConfigField(name="show_chart", label="Show Chart Panel", field_type="boolean", default=True),
        NodeConfigField(name="show_table", label="Show Records List", field_type="boolean", default=True),
        NodeConfigField(name="show_alerts", label="Show Live Alerts Feed", field_type="boolean", default=True),
        NodeConfigField(name="custom_html", label="Custom HTML/JS (for custom_html mode)", field_type="code", default=""),
    ]

    def run(self, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        res = inputs.get("result") or inputs.get("data") or inputs.get("input") or {}
        if not isinstance(res, dict):
            res = {"value": res}

        def find_raster_layer(value: Any) -> Optional[Dict[str, Any]]:
            if isinstance(value, dict):
                candidate = value.get("raster_layer")
                if isinstance(candidate, dict) and (candidate.get("url") or candidate.get("tile_url")):
                    return candidate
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

        # Older AI-generated Python nodes may pass through only the scene
        # footprints. Recover the verified raster descriptor from the raw
        # upstream outputs so existing projects also render the real image.
        upstream_raster = find_raster_layer(inputs.get("_upstream"))
        raster_layer = res.get("raster_layer") or upstream_raster
        source_raster_layer = res.get("source_raster_layer") if isinstance(res.get("source_raster_layer"), dict) else None
        raster_layers = res.get("raster_layers") if isinstance(res.get("raster_layers"), list) else []
        if not raster_layers:
            raster_layers = [layer for layer in (source_raster_layer, raster_layer) if isinstance(layer, dict)]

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

        project_id = str(
            config.get("project_id")
            or (ctx.metadata or {}).get("project_id")
            or (f"run_{ctx.run_id}" if getattr(ctx, "run_id", None) else "")
        ).strip()
        if not project_id:
            return NodeResult(status="failed", error="Dashboard project_id must be assigned by the workflow infrastructure.")
        geojson = res.get("geojson") or (res if res.get("type") == "FeatureCollection" else None)
        if not isinstance(geojson, dict) or not (geojson.get("features") or []):
            upstream_geo = find_geojson(inputs.get("_upstream"))
            if upstream_geo:
                geojson = upstream_geo
        metrics = dict(res.get("metrics") or {})
        chart = res.get("chart") if isinstance(res.get("chart"), dict) else None

        # Derive structural geometry counts generically for any FeatureCollection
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
                    chart = {
                        "label": "Geometry Types",
                        "labels": ["Polygons", "Lines", "Points"],
                        "values": [poly_cnt, line_cnt, pt_cnt],
                    }
            if "features" not in metrics:
                metrics["features"] = len(feats)

        if not chart:
            if isinstance(geojson, dict):
                chart = {"label": "Feature count", "labels": ["Features"], "values": [len(geojson.get("features", []))]}
            else:
                chart = {"label": "Value", "labels": [], "values": []}

        from core.visualization_registry import VisualizationRegistry
        visual_choice = VisualizationRegistry.choose({"geojson": geojson, "chart": chart, "metrics": metrics, "table": res.get("table") or []}, str(config.get("chart_type") or ""))

        title = config.get("title") or "Caldrexa Live Telemetry"
        provenance = []
        if isinstance(geojson, dict):
            seen_provenance = set()
            for feature in geojson.get("features", []) or []:
                props = feature.get("properties") or {} if isinstance(feature, dict) else {}
                source = str(props.get("source") or props.get("provider") or "").strip()
                collection = str(props.get("collection") or props.get("dataset") or "").strip()
                key = (source, collection)
                if (source or collection) and key not in seen_provenance:
                    seen_provenance.add(key)
                    provenance.append({"source": source or "unknown", "collection": collection or "live output"})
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
            "analysis_summary": str(res.get("summary") or "Live outputs combined from the verified workflow result."),
            "analysis_method": str(res.get("analysis_method") or config.get("analysis") or "source-aware live analysis"),
            "url": f"/{project_id}/dashboard",
        }

        os.makedirs(os.path.dirname(LIVE_DASHBOARD_FILE), exist_ok=True)
        with open(LIVE_DASHBOARD_FILE, "w", encoding="utf-8") as f:
            json.dump(snapshot, f, indent=2)

        from core.dashboard_synthesizer import get_project_dir, synthesize_project_dashboard, _inject_bridge, dashboard_contains_unverified_data
        proj_dir = get_project_dir(project_id)
        os.makedirs(proj_dir, exist_ok=True)
        with open(os.path.join(proj_dir, "live_data.json"), "w", encoding="utf-8") as f:
            json.dump(snapshot, f, indent=2)

        dash_dir = os.path.join(proj_dir, "dashboard")
        os.makedirs(dash_dir, exist_ok=True)
        dash_html = os.path.join(dash_dir, "index.html")
        spec_file = os.path.join(dash_dir, "spec.json")
        # AI synthesis is the product default. The deterministic builder is a
        # deliberate fallback (or an explicit `instant_no_ai` choice), not the
        # normal published experience.
        render_mode = (config.get("render_mode") or "ai_generated").strip()
        custom_html = (config.get("custom_html") or "").strip()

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
            # The dashboard is a live shell: its map/KPIs poll the latest
            # snapshot. Do not regenerate HTML on every scheduled data run;
            # that turns a fast refresh into a long AI request and can leave
            # the run perpetually marked as running. A missing artifact is
            # the only reason to synthesize it here; invalid artifacts are
            # repaired when the dashboard route validates them.
            if not os.path.exists(dash_html) or existing_generator == "verified_live_fallback":
                try:
                    # Rehydrate the original user objective and graph so the
                    # post-run dashboard model knows the intended analysis,
                    # not only the output node's short title.
                    workflow_prompt = title
                    workflow_flow = None
                    flow_file = os.path.join(proj_dir, "flow.json")
                    try:
                        with open(flow_file, "r", encoding="utf-8") as f:
                            workflow_flow = json.load(f)
                        workflow_prompt = workflow_flow.get("prompt") or title
                    except (OSError, ValueError):
                        pass
                    import threading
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
                    # Keep the pipeline usable when the AI gateway is offline;
                    # the validated live-data builder remains the safe fallback.
                    ctx.log(f"AI dashboard synthesis unavailable; using live-data fallback: {exc}")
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
            # Older AI-generated dashboards could contain hard-coded demo
            # detections even though the live bridge was present. Replace such
            # a file with the verified live-data dashboard on the next run.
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
                html_doc = _inject_bridge(raw_html, project_id, build_id)
                with open(dash_html, "w", encoding="utf-8") as f:
                    f.write(html_doc)
                with open(spec_file, "w", encoding="utf-8") as f:
                    json.dump({"project_id": project_id, "title": title, "generator": "instant_no_ai", "build_id": build_id}, f, indent=2)

        ctx.log(f"Updated live dashboard /{project_id}/dashboard")
        return NodeResult(
            status="success",
            outputs={"dashboard": snapshot, "url": f"/{project_id}/dashboard"},
            preview={"type": "geojson", "geojson": geojson, "raster_layer": raster_layer, "raster_layers": raster_layers} if (geojson or raster_layer) else None,
            metrics=metrics,
            summary=f"Live app: /{project_id}/dashboard",
        )


# ============================================================
# 6. ALERT NODE (Free: Desktop + Gmail SMTP + Telegram + Discord/Slack Webhook)
# ============================================================
@register_node
class AlertNode(BaseNode):
    node_type = "alert"
    title = "Alert"
    category = "output"
    description = "Fires real-time Desktop, Gmail, Telegram, and Discord/Slack Webhook alerts."
    icon = "bell-ring"
    worker_tag = "default"
    inputs = [
        NodePort(name="result", port_type=PortType.ANY, required=True, description="Processed result to evaluate"),
    ]
    outputs = [
        NodePort(name="alert", port_type=PortType.JSON, description="Alert status and delivery channels"),
    ]
    config_schema = [
        NodeConfigField(name="condition", label="Condition", field_type="select", default="always", options=["always", "gt", "gte", "lt", "lte"]),
        NodeConfigField(name="metric_key", label="Metric Key", field_type="text", default=""),
        NodeConfigField(name="threshold", label="Threshold Value", field_type="number", default=0),
        NodeConfigField(name="message", label="Alert Message", field_type="text", default="New geospatial data processed!"),
        NodeConfigField(name="gmail_user", label="Gmail Sender (Free SMTP)", field_type="text", default=""),
        NodeConfigField(name="gmail_app_password", label="Gmail App Password", field_type="text", default=""),
        NodeConfigField(name="alert_to_email", label="Gmail Recipient", field_type="text", default=""),
        NodeConfigField(name="telegram_bot_token", label="Telegram Bot Token (Free)", field_type="text", default=""),
        NodeConfigField(name="telegram_chat_id", label="Telegram Chat ID", field_type="text", default=""),
        NodeConfigField(name="webhook_url", label="Discord / Slack / Webhook URL", field_type="text", default=""),
    ]

    def _load_saved_connections(self) -> Dict[str, Any]:
        conn_file = os.path.join(PROJECT_ROOT, "data", "user_connections.json")
        if os.path.exists(conn_file):
            try:
                with open(conn_file, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        return {}

    def _send_gmail(self, gmail_user: str, app_password: str, to_email: str, subject: str, body: str) -> None:
        import smtplib
        from email.message import EmailMessage

        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = gmail_user
        msg["To"] = to_email
        msg.set_content(body)
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=10) as smtp:
            smtp.login(gmail_user, app_password)
            smtp.send_message(msg)

    def _send_telegram(self, bot_token: str, chat_id: str, text: str) -> None:
        url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        req = urllib.request.Request(
            url,
            data=json.dumps({"chat_id": chat_id, "text": text}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8):
            pass

    def _send_webhook(self, webhook_url: str, text: str, payload: Dict[str, Any]) -> None:
        from core.api_client import validate_url
        validate_url(webhook_url)
        body = {"content": text, "text": text, **payload} if ("discord.com" in webhook_url or "hooks.slack.com" in webhook_url) else payload
        req = urllib.request.Request(
            webhook_url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "Caldrexa/2.0"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8):
            pass

    def run(self, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        res = inputs.get("result") or inputs.get("data") or inputs.get("input") or {}
        metrics = res.get("metrics", {}) if isinstance(res, dict) else {}
        cond = config.get("condition") or "always"
        key = str(config.get("metric_key") or "").strip()
        threshold = float(config.get("threshold") or 0)
        if cond != "always" and not key:
            raise ValueError("Alert metric_key is required for a conditional alert")
        val = metrics.get(key) if key else None

        if cond not in {"always", "gt", "gte", "lt", "lte"}:
            raise ValueError(f"Unsupported alert condition: {cond}")
        if cond != "always" and val is None:
            raise ValueError(f"Alert metric '{key}' is missing from the upstream result")
        triggered = False
        if cond == "always":
            triggered = True
        elif val is not None:
            num_val = float(val)
            triggered = {"gt": num_val > threshold, "gte": num_val >= threshold,
                         "lt": num_val < threshold, "lte": num_val <= threshold}[cond]

        msg = config.get("message") or "New data processed"
        if isinstance(res, dict) and ("New data processed" in msg):
            if res.get("summary"):
                prefix = msg.split(":")[0].strip() if ":" in msg else "Alert"
                msg = f"{prefix}: {res['summary']}"
            elif isinstance(metrics, dict) and metrics:
                numeric = [(str(name), value) for name, value in metrics.items() if isinstance(value, (int, float)) and not isinstance(value, bool)]
                if numeric:
                    name, value = numeric[0]
                    msg = f"Alert: {name}={value}"
        channels_sent: List[str] = []

        if triggered:
            channels_sent.append("desktop")
            ctx.log(f"ALERT FIRED: {msg} ({key}={val})")
            pid = (config.get("project_id") or "").strip()
            if pid:
                try:
                    from core.project_store import append_project_alert
                    append_project_alert(pid, {
                        "message": msg,
                        "metric_key": key,
                        "metric_value": val,
                        "run_id": ctx.run_id,
                    })
                except Exception:
                    pass
            saved = self._load_saved_connections()

            # 1. Free Gmail SMTP
            gmail_user = (config.get("gmail_user") or saved.get("gmail_user") or os.environ.get("GMAIL_USER", "")).strip()
            gmail_pass = (config.get("gmail_app_password") or saved.get("gmail_app_password") or os.environ.get("GMAIL_APP_PASSWORD", "")).strip()
            to_email = (config.get("alert_to_email") or saved.get("alert_to_email") or os.environ.get("ALERT_TO_EMAIL", "") or gmail_user).strip()
            if gmail_user and gmail_pass and to_email:
                try:
                    self._send_gmail(gmail_user, gmail_pass, to_email, f"Caldrexa Alert: {msg}", f"{msg}\n\nRun: {ctx.run_id}\n{key}: {val}\nMetrics: {json.dumps(metrics)}")
                    channels_sent.append("gmail")
                    ctx.log(f"Gmail alert sent to {to_email}")
                except Exception as exc:
                    ctx.log(f"Gmail delivery warning: {exc}", "error")

            # 2. Free Telegram Bot
            tg_token = (config.get("telegram_bot_token") or saved.get("telegram_bot_token") or os.environ.get("TELEGRAM_BOT_TOKEN", "")).strip()
            tg_chat = (config.get("telegram_chat_id") or saved.get("telegram_chat_id") or os.environ.get("TELEGRAM_CHAT_ID", "")).strip()
            if tg_token and tg_chat:
                try:
                    self._send_telegram(tg_token, tg_chat, f"Caldrexa Alert: {msg}\n{key}={val} (Run {ctx.run_id})")
                    channels_sent.append("telegram")
                    ctx.log(f"Telegram alert sent to {tg_chat}")
                except Exception as exc:
                    ctx.log(f"Telegram delivery warning: {exc}", "error")

            # 3. Free Discord / Slack / Custom Webhook
            webhook = (config.get("webhook_url") or saved.get("alert_webhook_url") or os.environ.get("ALERT_WEBHOOK_URL", "")).strip()
            if webhook:
                try:
                    self._send_webhook(webhook, f"Caldrexa Alert: {msg} ({key}={val})", {"alert": msg, "metric": key, "value": val, "run_id": ctx.run_id})
                    channels_sent.append("webhook")
                    ctx.log("Webhook alert delivered")
                except Exception as exc:
                    ctx.log(f"Webhook delivery warning: {exc}", "error")
        else:
            ctx.log(f"Alert condition not met ({key}={val}, cond={cond} {threshold})")

        return NodeResult(
            status="success",
            outputs={"alert": {"triggered": triggered, "message": msg, "metric": key, "value": val, "channels": channels_sent}},
            metrics={"triggered": triggered, "channels_count": len(channels_sent)},
            summary=f"ALERT ({','.join(channels_sent)}): {msg}" if triggered else "No alert",
        )


# ============================================================
# 7. UNIVERSAL HTTP / REST API / WEBHOOK NODE
# ============================================================
@register_node
class HttpRequestNode(BaseNode):
    node_type = "http_request"
    title = "HTTP / REST API"
    category = "data"
    description = "Call a user-supplied or verified REST API/Webhook with bounded retries, pagination, and rate limiting."

    @staticmethod
    def _extract_generic_geojson(payload: Any, source_label: str = "api_request") -> Optional[Dict[str, Any]]:
        """Auto-extract real GeoJSON Point/Geometry features from common REST JSON shapes."""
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

        # 3. Generic list of records (items/results/records/data/stations/etc.)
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

        # 4. Single-point top-level object (e.g. Open-Meteo or single sensor)
        top_coords = _extract_lat_lon(payload)
        if top_coords is not None:
            props = {k: v for k, v in payload.items() if isinstance(v, (str, int, float, bool))}
            props.setdefault("source", source_label)
            return {
                "type": "FeatureCollection",
                "features": [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [top_coords[1], top_coords[0]]}, "properties": props}],
            }
        return None
    icon = "globe"
    worker_tag = "default"
    inputs = [
        NodePort(name="data", port_type=PortType.ANY, required=False, description="Optional upstream payload"),
    ]
    outputs = [
        NodePort(name="result", port_type=PortType.JSON, description="Parsed JSON or text response"),
    ]
    config_schema = [
        NodeConfigField(
            name="api_preset",
            label="Quick API Preset (No Typing)",
            field_type="select",
            default="Custom URL (use Endpoint URL)",
            options=["Custom URL (use Endpoint URL)"],
        ),
        NodeConfigField(name="method", label="HTTP Method", field_type="select", default="GET", options=["GET", "POST", "PUT", "PATCH", "DELETE"]),
        NodeConfigField(name="url", label="Custom Endpoint URL", field_type="text", default=""),
        NodeConfigField(name="headers_json", label="Headers (JSON)", field_type="code", default="{}"),
        NodeConfigField(name="body_json", label="Body (JSON for POST/PUT)", field_type="code", default=""),
        NodeConfigField(name="query_params_json", label="Query Parameters (JSON)", field_type="code", default="{}", description="Merged into the endpoint URL at runtime."),
        NodeConfigField(name="secret_name", label="Saved API Secret (optional)", field_type="text", default="", placeholder="e.g. WEATHER_API_KEY"),
        NodeConfigField(name="secret_auth", label="Saved Secret Auth", field_type="select", default="none", options=["none", "bearer", "api_key"]),
        NodeConfigField(name="secret_header", label="API-Key Header", field_type="text", default="X-API-Key"),
        NodeConfigField(name="response_path", label="Response Data Path (optional)", field_type="text", default="", placeholder="e.g. hourly.temperature_2m", description="Safe dotted path; no code execution."),
        NodeConfigField(name="next_url_path", label="Next-page URL Path (optional)", field_type="text", default="", placeholder="e.g. links.next or pagination.next"),
        NodeConfigField(name="max_pages", label="Maximum Pages", field_type="number", default=1, description="Follow a discovered next URL; bounded to protect the workflow."),
        NodeConfigField(name="rate_limit_delay_ms", label="Delay Between Pages (ms)", field_type="number", default=0),
        NodeConfigField(name="timeout_seconds", label="Timeout (seconds)", field_type="number", default=25),
        NodeConfigField(name="max_response_bytes", label="Maximum Response Bytes", field_type="number", default=10485760),
        NodeConfigField(name="retries", label="Retries", field_type="number", default=2),
    ]

    def run(self, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        from core.secrets_vault import resolve_secrets
        from core.api_client import ApiRequestError, extract_path, request_json
        cfg = resolve_secrets(config)
        preset = cfg.get("api_preset")
        url = (cfg.get("url") or "").strip()
        if not url:
            return NodeResult(status="failed", error="HTTP Request URL is required")
        method = (cfg.get("method") or "GET").upper()
        headers = {"User-Agent": "Caldrexa/1.0"}
        try:
            extra_h = json.loads(cfg.get("headers_json") or "{}")
            if isinstance(extra_h, dict):
                headers.update({str(k): str(v) for k, v in extra_h.items()})
        except Exception as exc:
            return NodeResult(status="failed", error=f"Invalid headers JSON: {exc}")

        # A saved vault secret can be attached to any REST node without ever
        # putting the credential into the workflow JSON or asking again.
        secret_name = (cfg.get("secret_name") or "").strip()
        if secret_name:
            from core.secrets_vault import get_secret
            secret = get_secret(secret_name)
            if not secret:
                return NodeResult(status="failed", error=f"Saved secret '{secret_name}' was not found")
            auth = (cfg.get("secret_auth") or "none").lower()
            if auth == "bearer":
                headers["Authorization"] = f"Bearer {secret}"
            elif auth == "api_key":
                headers[cfg.get("secret_header") or "X-API-Key"] = secret

        try:
            query = json.loads(cfg.get("query_params_json") or "{}")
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
        body_str = (cfg.get("body_json") or "").strip()
        if method in ("POST", "PUT", "PATCH"):
            if body_str:
                try:
                    body = json.loads(body_str)
                except json.JSONDecodeError as exc:
                    ctype_hdr = str((headers or {}).get("Content-Type") or (headers or {}).get("content-type") or "").lower()
                    if "application/json" in ctype_hdr:
                        return NodeResult(status="failed", error=f"Invalid body JSON: {exc}")
                    # Allow raw/form text bodies such as OverpassQL (`[out:json];...`)
                    body = body_str
            elif inputs:
                body = inputs.get("data") or inputs.get("result") or inputs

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
            outputs={"result": out, "raw": parsed},
            metrics={"http_status": response["status_code"], "response_bytes": response["bytes"]},
            summary=f"{method} {response['status_code']}",
        )


@register_node
class ApiRequestNode(HttpRequestNode):
    """Explicit catalog alias: API calls are first-class workflow nodes."""

    node_type = "api_request"
    title = "HTTP / API Request"
    description = "Unified HTTP / REST API node that fetches external JSON/GeoJSON/REST endpoints and chains into any node."


@register_node
class ReplicateSam3Node(BaseNode):
    """Run the real mattsays/sam3-image prediction without exposing a token.

    The model returns a URI (usually a ZIP or rendered image). The source
    raster supplies the georeferencing; this node never invents polygons or
    confidence values when the provider does not return them.
    """

    node_type = "replicate_sam3"
    title = "Replicate SAM 3 Segmentation"
    category = "ai"
    description = "Runs the official Replicate SAM 3 image segmentation model on a real upstream image."
    icon = "scan-search"
    worker_tag = "ai"
    inputs = [NodePort(name="data", port_type=PortType.JSON, required=False)]
    outputs = [NodePort(name="result", port_type=PortType.JSON)]
    config_schema = [
        NodeConfigField(name="image_url", label="Public image URL (optional)", field_type="text", default=""),
        NodeConfigField(name="prompt", label="Segmentation prompt", field_type="text", default=""),
        NodeConfigField(name="threshold", label="Threshold", field_type="number", default=0.5),
        NodeConfigField(name="mask_only", label="Mask only", field_type="boolean", default=False),
        NodeConfigField(name="return_zip", label="Return individual masks ZIP", field_type="boolean", default=True),
        NodeConfigField(name="mask_color", label="Mask color", field_type="select", default="cyan", options=["green", "red", "blue", "yellow", "cyan", "magenta"]),
        NodeConfigField(name="replicate_secret_name", label="Replicate token secret name", field_type="text", default="REPLICATE_API_TOKEN"),
        NodeConfigField(name="timeout_seconds", label="Prediction timeout", field_type="number", default=180),
    ]
    MODEL_VERSION = "mattsays/sam3-image:d73db077226443ba4fafd34e233b3626b552eac2a433f90c7c32a9ac89bd9e72"

    @staticmethod
    def _raster_to_model_data_uri(path: str, max_bytes: int = 8 * 1024 * 1024) -> str:
        """Encode the real raster for Replicate without upscaling it.

        The native GeoTIFF remains the authoritative source for bounds, CRS,
        and mask georeferencing. Replicate's request-size limit only applies
        to the transport copy, so a large raster is reduced in pixel size
        (never enlarged) and encoded as JPEG. Pixel values are contrast-scaled
        from the source bands; no synthetic pixels or detections are added.
        """
        import io
        import numpy as np
        import rasterio
        from PIL import Image

        with rasterio.open(path) as raster:
            if raster.count < 1:
                raise ValueError("The source raster contains no bands.")
            band_indexes = [1, 2, 3] if raster.count >= 3 else [1, 1, 1]
            max_dimension = 2048
            scale = min(1.0, max_dimension / max(int(raster.width), int(raster.height)))
            out_width = max(1, int(round(raster.width * scale)))
            out_height = max(1, int(round(raster.height * scale)))
            arrays = raster.read(
                band_indexes,
                out_shape=(len(band_indexes), out_height, out_width),
                resampling=rasterio.enums.Resampling.bilinear,
                masked=True,
            )

        rgb = np.zeros((out_height, out_width, 3), dtype=np.uint8)
        for index in range(3):
            # Cast the masked integer band before filling nodata with NaN;
            # filling a uint8 masked array directly cannot represent NaN.
            band = np.asarray(np.ma.asarray(arrays[index]).astype("float32").filled(np.nan), dtype="float32")
            valid = np.isfinite(band)
            if not valid.any():
                continue
            values = band[valid]
            low, high = np.percentile(values, [2, 98])
            if not np.isfinite(low) or not np.isfinite(high) or high <= low:
                low, high = float(values.min()), float(values.max())
            if high <= low:
                rgb[:, :, index] = np.uint8(np.clip(low, 0, 255))
            else:
                scaled = np.clip((band - low) / (high - low) * 255.0, 0, 255)
                rgb[:, :, index] = np.where(valid, scaled, 0).astype(np.uint8)

        # Try progressively smaller transport copies if the encoded image is
        # still too large. All sizes are <= the native source dimensions.
        for dimension in (max_dimension, 1536, 1024):
            if dimension != max_dimension:
                ratio = min(1.0, dimension / max(out_width, out_height))
                target = Image.fromarray(rgb, mode="RGB")
                target = target.resize(
                    (max(1, int(round(out_width * ratio))), max(1, int(round(out_height * ratio)))),
                    Image.Resampling.LANCZOS,
                )
            else:
                target = Image.fromarray(rgb, mode="RGB")
            encoded = io.BytesIO()
            target.save(encoded, format="JPEG", quality=85, optimize=True)
            raw = encoded.getvalue()
            if len(raw) <= max_bytes or dimension == 1024:
                return "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")
        raise ValueError("Unable to encode the real raster below Replicate's input-size limit.")

    @staticmethod
    def _find_image(value: Any) -> str:
        if isinstance(value, str):
            if value.startswith(("https://", "http://", "data:image/")):
                return value
            if os.path.isfile(value):
                mime = mimetypes.guess_type(value)[0] or "application/octet-stream"
                size = os.path.getsize(value)
                if size > 12 * 1024 * 1024:
                    if value.lower().endswith((".tif", ".tiff")):
                        return ReplicateSam3Node._raster_to_model_data_uri(value)
                    raise ValueError("Local image is larger than 12 MB; configure a public or signed image URL for Replicate.")
                with open(value, "rb") as handle:
                    encoded = base64.b64encode(handle.read()).decode("ascii")
                return f"data:{mime};base64,{encoded}"
            return ""
        if isinstance(value, dict):
            for key in ("image_url", "file_url", "preview_url", "href"):
                found = ReplicateSam3Node._find_image(value.get(key))
                if found:
                    return found
            for key in ("downloaded_asset", "downloaded_assets", "raster_assets", "assets", "data", "geojson", "features"):
                found = ReplicateSam3Node._find_image(value.get(key))
                if found:
                    return found
            for child in value.values():
                found = ReplicateSam3Node._find_image(child)
                if found:
                    return found
        elif isinstance(value, list):
            for child in value:
                found = ReplicateSam3Node._find_image(child)
                if found:
                    return found
        return ""

    @staticmethod
    def _request(url: str, token: str, payload: Optional[Dict[str, Any]] = None, method: str = "GET") -> Dict[str, Any]:
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            url,
            data=body,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "User-Agent": "python-requests/2.31.0",
            },
            method=method,
        )
        last_error: Optional[Exception] = None
        for attempt in range(6):
            try:
                with urllib.request.urlopen(request, timeout=45) as response:
                    parsed = json.loads(response.read().decode("utf-8"))
                if not isinstance(parsed, dict):
                    raise RuntimeError("Replicate returned a non-object response.")
                return parsed
            except urllib.error.HTTPError as exc:
                # Preserve the provider's actionable error in the run log,
                # but never echo the bearer token itself.
                raw = exc.read(4096).decode("utf-8", "replace").strip()
                try:
                    detail_obj = json.loads(raw) if raw else {}
                    detail = detail_obj.get("detail") or detail_obj.get("message") or detail_obj.get("error") or raw
                except (TypeError, ValueError, json.JSONDecodeError):
                    detail = raw
                detail = str(detail or "no provider detail").replace(token, "[REDACTED]")
                if exc.code not in {408, 409, 429, 500, 502, 503, 504} or attempt >= 5:
                    raise RuntimeError(f"Replicate API request failed ({exc.code}): {detail}") from exc
                last_error = exc
                if exc.code == 429:
                    m_reset = re.search(r"resets in ~?(\d+)s", detail, re.IGNORECASE)
                    wait_s = (int(m_reset.group(1)) + 2.0) if m_reset else 10.5
                    time.sleep(min(max(wait_s, 3.0), 15.0))
                else:
                    time.sleep(0.75 * (attempt + 1))
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                last_error = exc
                if attempt >= 5:
                    raise RuntimeError(f"Replicate API request failed after 6 attempts: {exc}") from exc
                time.sleep(0.75 * (attempt + 1))
        raise RuntimeError(f"Replicate API request failed: {last_error}") from last_error

    @staticmethod
    def _find_source_raster(value: Any) -> Optional[Dict[str, Any]]:
        """Find the verified georeferenced source raster from an upstream payload."""
        candidates: List[Dict[str, Any]] = []

        def walk(item: Any) -> None:
            if isinstance(item, dict):
                path = item.get("path")
                if isinstance(path, str) and path.lower().endswith((".tif", ".tiff")) and os.path.isfile(path):
                    candidates.append(item)
                for key in ("raster_layer", "downloaded_asset", "downloaded_assets", "raster_assets"):
                    walk(item.get(key))
            elif isinstance(item, list):
                for child in item:
                    walk(child)

        walk(value)
        return candidates[0] if candidates else None

    @staticmethod
    def _download_artifact(url: str, path: str, ctx: ExecutionContext, max_bytes: int = 256 * 1024 * 1024) -> int:
        from core.api_client import validate_url
        validate_url(url)
        request = urllib.request.Request(url, headers={"User-Agent": "Caldrexa/2.0 SAM3 artifact downloader"})
        total = 0
        with urllib.request.urlopen(request, timeout=60) as response, open(path, "wb") as output:
            while True:
                if ctx.is_cancelled():
                    raise RuntimeError("SAM3 artifact download cancelled.")
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError("Replicate artifact exceeds the 256 MB safety limit.")
                output.write(chunk)
        if total == 0:
            raise RuntimeError("Replicate returned an empty artifact.")
        return total

    @staticmethod
    def _extract_mask_files(artifact_path: str, extract_dir: str, mask_only: bool) -> List[str]:
        os.makedirs(extract_dir, exist_ok=True)
        if zipfile.is_zipfile(artifact_path):
            with zipfile.ZipFile(artifact_path) as archive:
                root = os.path.realpath(extract_dir)
                for member in archive.infolist():
                    target = os.path.realpath(os.path.join(extract_dir, member.filename))
                    if not target.startswith(root + os.sep) and target != root:
                        raise ValueError("Replicate ZIP contains an unsafe path.")
                archive.extractall(extract_dir)
            files = []
            for directory, _, names in os.walk(extract_dir):
                for name in names:
                    if name.lower().endswith((".png", ".jpg", ".jpeg", ".tif", ".tiff")):
                        files.append(os.path.join(directory, name))
            mask_files = [path for path in files if "mask" in os.path.basename(path).lower()]
            if mask_files:
                return sorted(mask_files)
            if mask_only and len(files) == 1:
                return files
            if not files:
                # Replicate returns an empty ZIP archive when 0 objects match.
                return []
            raise RuntimeError("Replicate ZIP contained no individual mask artifact; refusing to polygonize an overlay image.")
        if mask_only and artifact_path.lower().endswith((".png", ".jpg", ".jpeg", ".tif", ".tiff")):
            return [artifact_path]
        raise RuntimeError("SAM3 returned a rendered image rather than a mask. Set mask_only=true or enable return_zip for individual masks.")

    @staticmethod
    def _georeference_masks(mask_files: List[str], source: Dict[str, Any], output_path: str, prompt: str) -> Dict[str, Any]:
        """Rasterize model masks on the source grid and return GeoJSON + GeoTIFF."""
        import numpy as np
        import rasterio
        import rasterio.features
        from rasterio.warp import transform_geom
        from PIL import Image

        source_path = str(source.get("path") or "")
        if not source_path or not os.path.isfile(source_path):
            raise ValueError("The upstream source raster is no longer available for georeferencing.")
        with rasterio.open(source_path) as src:
            if not src.crs or not src.transform:
                raise ValueError("The source raster has no CRS/affine transform; georeferenced segmentation cannot continue.")
            width, height = int(src.width), int(src.height)
            combined = np.zeros((height, width), dtype="uint8")
            features: List[Dict[str, Any]] = []
            for mask_index, mask_path in enumerate(mask_files, start=1):
                with Image.open(mask_path) as image:
                    array = np.asarray(image.convert("L"), dtype="uint8")
                if array.shape != (height, width):
                    image = Image.fromarray(array, mode="L").resize((width, height), Image.Resampling.NEAREST)
                    array = np.asarray(image, dtype="uint8")
                mask = array > 0
                combined[mask] = 1
                for geometry, value in rasterio.features.shapes(array, mask=mask, transform=src.transform):
                    if int(value) != 0:
                        geom = geometry
                        if str(src.crs) != "EPSG:4326":
                            geom = transform_geom(src.crs, "EPSG:4326", geom, precision=7)
                        features.append({
                            "type": "Feature",
                            "geometry": geom,
                            "properties": {
                                "class_prompt": prompt,
                                "mask_index": mask_index,
                                "source_crs": str(src.crs),
                                "confidence_supported": False,
                            },
                        })
            profile = src.profile.copy()
            profile.update(driver="GTiff", count=1, dtype="uint8", nodata=0, compress="deflate")
            with rasterio.open(output_path, "w", **profile) as dst:
                dst.write(combined, 1)
            bounds = list(src.bounds)
            if str(src.crs) != "EPSG:4326":
                from rasterio.warp import transform_bounds
                bounds = list(transform_bounds(src.crs, "EPSG:4326", *src.bounds, densify_pts=21))
            return {
                "geojson": {"type": "FeatureCollection", "features": features},
                "mask_count": len(mask_files),
                "polygon_count": len(features),
                "source_crs": str(src.crs),
                "source_bounds_4326": bounds,
                "source_width": width,
                "source_height": height,
            }

    def run(self, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        from core.secrets_vault import get_secret, resolve_secrets

        cfg = resolve_secrets(config or {})
        token_name = str(cfg.get("replicate_secret_name") or "REPLICATE_API_TOKEN").strip().upper()
        token = str(get_secret(token_name) or os.environ.get(token_name) or "").strip()
        if not token:
            raise ValueError(
                f"Replicate token ({token_name}) is missing. "
                f"Get your token from https://replicate.com/account/api-tokens, "
                f"then click the Key (Secrets) icon in Caldrexa and save it as '{token_name}'."
            )

        upstream_value = inputs.get("data") or inputs.get("input") or inputs
        source_raster = self._find_source_raster(upstream_value)
        if not source_raster:
            raise ValueError("SAM3 requires a downloaded georeferenced source raster; metadata or an unrelated image URL cannot be used for GIS segmentation.")
        image = str(cfg.get("image_url") or "").strip() or self._find_image(upstream_value)
        if not image:
            raise ValueError("SAM 3 requires a real image URL or a downloaded upstream image asset; metadata alone is not an image.")
        threshold = max(0.0, min(1.0, float(cfg.get("threshold", 0.5))))
        # Remove preset/hardcoded domain keywords: prompt and labels come solely from config.
        raw_prompt = str(cfg.get("prompt") or "").strip()
        if not raw_prompt:
            raise ValueError("Replicate SAM3 requires an explicit segmentation prompt in node config.")
        custom_labels = cfg.get("labels")
        if isinstance(custom_labels, list) and custom_labels:
            sub_prompts = [(str(lbl).strip().lower().replace(" ", "_"), str(lbl).strip()) for lbl in custom_labels if str(lbl).strip()]
        else:
            primary_label = re.sub(r"[^a-z0-9]+", "_", raw_prompt.lower()).strip("_")[:32] or "object"
            sub_prompts = [(primary_label, raw_prompt)]

        project_id = str(ctx.metadata.get("project_id") or "").strip()
        if not project_id:
            raise ValueError("SAM3 georeferencing requires a project-scoped run so the source CRS and output raster can be persisted.")
        from core.data_lake import lake_root, save_manifest
        processed_dir = os.path.join(lake_root(project_id), "processed", "sam3")
        os.makedirs(processed_dir, exist_ok=True)

        all_features: List[Dict[str, Any]] = []
        all_mask_files: List[str] = []
        last_prediction_id = ""
        last_status = "succeeded"
        last_output_url = ""
        last_artifact_url = ""
        cleanup_dirs: List[str] = []

        # Build tile list: if source_raster > 1280px, split into 2x2 overlapping tiles so small aircraft/helicopters are resolved clearly
        tile_inputs: List[Tuple[str, Dict[str, Any], Optional[Tuple[int, int, int, int]]]] = [(image, source_raster, None)]
        src_path_str = str(source_raster.get("path") or "")
        if not cfg.get("image_url") and src_path_str and os.path.isfile(src_path_str):
            try:
                import rasterio
                from rasterio.windows import Window, transform as window_transform
                with rasterio.open(src_path_str) as src_ds:
                    sw, sh = int(src_ds.width), int(src_ds.height)
                    if sw > 1280 or sh > 1280:
                        tile_dir = os.path.join(processed_dir, "tiles")
                        os.makedirs(tile_dir, exist_ok=True)
                        cleanup_dirs.append(tile_dir)
                        cols = 2
                        rows = 2
                        ov = 64
                        boxes = []
                        for r_i in range(rows):
                            y0 = max(0, (r_i * sh) // rows - (ov if r_i > 0 else 0))
                            y1 = min(sh, ((r_i + 1) * sh) // rows + (ov if r_i < rows - 1 else 0))
                            for c_i in range(cols):
                                x0 = max(0, (c_i * sw) // cols - (ov if c_i > 0 else 0))
                                x1 = min(sw, ((c_i + 1) * sw) // cols + (ov if c_i < cols - 1 else 0))
                                boxes.append((x0, y0, x1, y1))
                        built_tiles = []
                        for tidx, (x0, y0, x1, y1) in enumerate(boxes):
                            win = Window(x0, y0, x1 - x0, y1 - y0)
                            w_tr = window_transform(win, src_ds.transform)
                            t_tif = os.path.join(tile_dir, f"tile_{tidx}.tif")
                            prof = src_ds.profile.copy()
                            prof.update(width=x1 - x0, height=y1 - y0, transform=w_tr)
                            with rasterio.open(t_tif, "w", **prof) as t_dst:
                                t_dst.write(src_ds.read(window=win))
                            t_meta = {"path": t_tif, "filename": os.path.basename(t_tif)}
                            t_uri = self._raster_to_model_data_uri(t_tif)
                            built_tiles.append((t_uri, t_meta, (x0, y0, x1, y1)))
                        if built_tiles:
                            tile_inputs = built_tiles
            except Exception as tile_exc:
                ctx.log(f"Tile split skipped, using full raster: {tile_exc}")

        for cls_label, cls_prompt in sub_prompts:
            for tidx, (tile_uri, tile_src, _) in enumerate(tile_inputs):
                payload = {
                    "version": self.MODEL_VERSION,
                    "input": {
                        "image": tile_uri,
                        "prompt": cls_prompt,
                        "mask_only": bool(cfg.get("mask_only", False)),
                        "threshold": threshold,
                        "mask_color": str(cfg.get("mask_color") or "cyan"),
                        "return_zip": bool(cfg.get("return_zip", True)),
                        "mask_opacity": max(0.0, min(1.0, float(cfg.get("mask_opacity", 0.5)))),
                        "save_overlay": bool(cfg.get("save_overlay", False)),
                    },
                }
                ctx.log(f"Submitting tile {tidx + 1}/{len(tile_inputs)} to Replicate SAM 3 for '{cls_prompt}'.")
                prediction = self._request("https://api.replicate.com/v1/predictions", token, payload, method="POST")
                prediction_id = str(prediction.get("id") or "")
                status = str(prediction.get("status") or "")
                deadline = time.time() + max(10, min(int(cfg.get("timeout_seconds") or 180), 600))
                while prediction_id and status not in {"succeeded", "failed", "canceled", "cancelled"} and time.time() < deadline:
                    time.sleep(2.0)
                    prediction = self._request(f"https://api.replicate.com/v1/predictions/{prediction_id}", token)
                    status = str(prediction.get("status") or "")
                    ctx.log(f"Replicate prediction {prediction_id} ({cls_label} tile {tidx + 1}): {status}")
                if status not in {"succeeded", "failed", "canceled", "cancelled"}:
                    raise TimeoutError(f"Replicate prediction {prediction_id or 'unknown'} did not finish before the timeout.")
                if status != "succeeded":
                    raise RuntimeError(f"Replicate prediction failed: {prediction.get('error') or status}")
                output = prediction.get("output")
                output_url = output if isinstance(output, str) else (output[0] if isinstance(output, list) and output and isinstance(output[0], str) else None)
                if not output_url:
                    raise RuntimeError("Replicate succeeded but returned no output URI.")

                artifact_path = os.path.join(processed_dir, f"{prediction_id or int(time.time())}_{cls_label}_t{tidx}_output")
                artifact_bytes = self._download_artifact(output_url, artifact_path, ctx)
                artifact_manifest = save_manifest(project_id, {
                    "filename": os.path.basename(artifact_path),
                    "path": artifact_path,
                    "source_url": output_url,
                    "media_type": "application/zip" if zipfile.is_zipfile(artifact_path) else "image/png",
                    "size_bytes": artifact_bytes,
                    "status": "verified",
                    "prediction_id": prediction_id,
                    "model": self.MODEL_VERSION,
                })
                extract_dir = os.path.join(processed_dir, f"{prediction_id or int(time.time())}_{cls_label}_t{tidx}_masks")
                cleanup_dirs.append(extract_dir)
                cls_masks = self._extract_mask_files(artifact_path, extract_dir, bool(cfg.get("mask_only", False)))
                cls_mask_tif = os.path.join(processed_dir, f"{prediction_id or int(time.time())}_{cls_label}_t{tidx}_mask.tif")
                cls_georef = self._georeference_masks(cls_masks, tile_src, cls_mask_tif, cls_prompt)
                for feat in cls_georef["geojson"].get("features", []):
                    feat.setdefault("properties", {})["label"] = cls_label
                    feat["properties"]["layer_type"] = cls_label
                    all_features.append(feat)
                all_mask_files.extend(cls_masks)
                last_prediction_id = prediction_id
                last_status = status
                last_output_url = output_url
                last_artifact_url = artifact_manifest.get("file_url") or ""

        prediction_id = last_prediction_id
        status = last_status
        output_url = last_output_url
        mask_path = os.path.join(processed_dir, f"{prediction_id or int(time.time())}_mask.tif")
        try:
            if len(tile_inputs) > 1 and all_features:
                # Rasterize merged georeferenced polygons across the full source raster extent
                import numpy as np
                import rasterio
                from rasterio.features import rasterize
                with rasterio.open(src_path_str) as src_ds:
                    meta = src_ds.meta.copy()
                    out_shape = (src_ds.height, src_ds.width)
                    out_transform = src_ds.transform
                    src_crs = str(src_ds.crs)
                shapes = [(f["geometry"], 1) for f in all_features if isinstance(f.get("geometry"), dict)]
                mask_arr = rasterize(shapes, out_shape=out_shape, transform=out_transform, fill=0, dtype="uint8") if shapes else np.zeros(out_shape, dtype="uint8")
                meta.update({"driver": "GTiff", "count": 1, "dtype": "uint8", "nodata": 0, "compress": "deflate", "tiled": True})
                with rasterio.open(mask_path, "w", **meta) as dst:
                    dst.write(mask_arr, 1)
                georef = {
                    "geojson": {"type": "FeatureCollection", "features": all_features},
                    "mask_count": len(all_mask_files),
                    "polygon_count": len(all_features),
                    "source_crs": src_crs,
                }
            else:
                georef = self._georeference_masks(all_mask_files, source_raster, mask_path, raw_prompt)
                georef["geojson"]["features"] = all_features
                georef["polygon_count"] = len(all_features)
        finally:
            for d_path in cleanup_dirs:
                shutil.rmtree(d_path, ignore_errors=True)
        mask_asset = save_manifest(project_id, {
            "filename": os.path.basename(mask_path),
            "path": mask_path,
            "source_url": output_url,
            "media_type": "image/tiff",
            "size_bytes": os.path.getsize(mask_path),
            "status": "verified",
            "prediction_id": prediction_id,
            "asset_key": "SAM3_MASK",
            "source_crs": georef["source_crs"],
            "source_raster": source_raster.get("filename") or os.path.basename(str(source_raster.get("path") or "")),
        })
        mask_layer = DataSourceNode._raster_layer_from_download(mask_asset, None)
        if mask_layer:
            mask_layer["overlay_role"] = "segmentation_mask"
        source_layer = None
        if isinstance(upstream_value, dict):
            candidate = upstream_value.get("raster_layer")
            if isinstance(candidate, dict) and (candidate.get("url") or candidate.get("tile_url")):
                source_layer = dict(candidate)
                source_layer["overlay_role"] = "source_imagery"
        label_counts: Dict[str, int] = {}
        for f in all_features:
            lbl = str((f.get("properties") or {}).get("label") or "object")
            label_counts[lbl] = label_counts.get(lbl, 0) + 1
        detected_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        acq_date = (source_layer or {}).get("acquisition_date") or time.strftime("%Y-%m-%d")
        result = {
            "prediction_id": prediction_id,
            "status": status,
            "output_url": output_url,
            "artifact_url": last_artifact_url,
            "model": self.MODEL_VERSION,
            "prompt": raw_prompt,
            "geojson": georef["geojson"],
            "raster_layer": mask_layer,
            "source_raster_layer": source_layer,
            "raster_layers": [layer for layer in (source_layer, mask_layer) if layer],
            "mask_count": georef["mask_count"],
            "polygon_count": georef["polygon_count"],
            "label_counts": label_counts,
            "detected_at": detected_at,
            "acquisition_date": acq_date,
            "source_crs": georef["source_crs"],
            "georeferencing": "source_raster_transform",
        }
        return NodeResult(
            outputs={"result": result},
            preview={"type": "geojson", "geojson": georef["geojson"], "raster_layer": mask_layer, "source_raster_layer": source_layer},
            metrics={
                "real_data": True,
                "prediction_status": status,
                "prediction_id": prediction_id,
                "mask_count": georef["mask_count"],
                "polygon_count": georef["polygon_count"],
                "label_counts": label_counts,
                "acquisition_date": acq_date,
                "detected_at": detected_at,
                "source_crs": georef["source_crs"],
            },
            summary=f"Replicate SAM 3 completed: {georef['polygon_count']} segmented polygons across {len(label_counts)} label(s)",
        )
# ============================================================
# 8. CONDITIONAL IF / ELSE, SWITCH ROUTER & MERGE NODES
# ============================================================
CONDITION_PRESETS: Dict[str, str] = {
    "Custom expression": "True",
    "Non-empty metrics": "len(metrics) > 0",
    "Metric value > 0": "float(metrics.get('value', 0)) > 0",
}


@register_node
class ConditionBranchNode(BaseNode):
    node_type = "condition_if"
    title = "Condition / Router (If)"
    category = "process"
    description = "Evaluate a safe Python expression to route to true_out or false_out."
    icon = "git-branch"
    worker_tag = "default"
    inputs = [
        NodePort(name="data", port_type=PortType.ANY, required=False, description="Input data to evaluate"),
    ]
    outputs = [
        NodePort(name="true_out", port_type=PortType.ANY, description="Emitted when condition is True"),
        NodePort(name="false_out", port_type=PortType.ANY, description="Emitted when condition is False"),
    ]
    config_schema = [
        NodeConfigField(
            name="preset",
            label="Condition Preset",
            field_type="select",
            default="Custom expression",
            options=list(CONDITION_PRESETS.keys()),
        ),
        NodeConfigField(name="expression", label="Custom Python Condition", field_type="text", default="True"),
    ]

    @staticmethod
    def _validate_condition_expr(expr: str) -> None:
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
        data = inputs.get("data") or inputs.get("result") or {}
        metrics = data.get("metrics", {}) if isinstance(data, dict) else {}
        preset = config.get("preset")
        expr = (config.get("expression") or "").strip() if preset in (None, "", "Custom expression") else CONDITION_PRESETS.get(preset, "True")
        expr = expr or "True"
        self._validate_condition_expr(expr)
        env = {"data": data, "metrics": metrics, "inputs": inputs}
        passed = bool(eval(compile(expr, "<condition>", "eval"), {"__builtins__": {"float": float, "int": int, "str": str, "len": len, "max": max, "min": min, "abs": abs, "bool": bool}}, env))
        ctx.log(f"Condition `{expr}` -> {passed}")
        outputs = {"true_out": data} if passed else {"false_out": data}
        return NodeResult(status="success", outputs=outputs, metrics={"condition_passed": 1 if passed else 0}, summary=f"Condition: {passed}")


@register_node
class SwitchRouterNode(BaseNode):
    node_type = "switch_router"
    title = "Switch Router"
    category = "control"
    description = "Multi-way conditional router emitting data to the first matching case_N port or default_out."
    icon = "split"
    worker_tag = "default"
    inputs = [
        NodePort(name="data", port_type=PortType.ANY, required=False, description="Input payload to route"),
    ]
    outputs = [
        NodePort(name="case_0", port_type=PortType.ANY, required=False, description="Branch 0 when rules[0] matches"),
        NodePort(name="case_1", port_type=PortType.ANY, required=False, description="Branch 1 when rules[1] matches"),
        NodePort(name="case_2", port_type=PortType.ANY, required=False, description="Branch 2 when rules[2] matches"),
        NodePort(name="case_3", port_type=PortType.ANY, required=False, description="Branch 3 when rules[3] matches"),
        NodePort(name="default_out", port_type=PortType.ANY, required=False, description="Fallback branch when no rule matches"),
    ]
    config_schema = [
        NodeConfigField(
            name="rules",
            label="Routing Rules (JSON list of {expression, output})",
            field_type="json",
            default=[],
            description="Ordered list of safe boolean expressions mapped to output port names (case_0..case_3).",
        ),
        NodeConfigField(name="route_all_matches", label="Route to all matching branches", field_type="boolean", default=False),
    ]

    def run(self, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        data = inputs.get("data") or inputs.get("result") or {}
        metrics = data.get("metrics", {}) if isinstance(data, dict) else {}
        rules = config.get("rules") or []
        if isinstance(rules, str):
            rules = json.loads(rules)
        route_all = bool(config.get("route_all_matches", False))
        outputs: Dict[str, Any] = {}
        matched_ports: List[str] = []
        safe_builtins = {"float": float, "int": int, "str": str, "len": len, "max": max, "min": min, "abs": abs, "bool": bool}
        env = {"data": data, "metrics": metrics, "inputs": inputs}
        for idx, rule in enumerate(rules):
            if not isinstance(rule, dict):
                continue
            expr = str(rule.get("expression") or "").strip()
            port = str(rule.get("output") or f"case_{idx}").strip()
            if not expr:
                continue
            ConditionBranchNode._validate_condition_expr(expr)
            if bool(eval(compile(expr, "<switch_rule>", "eval"), {"__builtins__": safe_builtins}, env)):
                outputs[port] = data
                matched_ports.append(port)
                if not route_all:
                    break
        if not outputs:
            outputs["default_out"] = data
            matched_ports.append("default_out")
        ctx.log(f"Switch routed to: {', '.join(matched_ports)}")
        return NodeResult(
            status="success",
            outputs=outputs,
            metrics={"matched_branches": len(matched_ports)},
            summary=f"Routed to {', '.join(matched_ports)}",
        )


@register_node
class MergeNode(BaseNode):
    node_type = "merge"
    title = "Merge Inputs"
    category = "control"
    description = "Explicit fan-in node supporting append, combine_by_key, zip, wait_all, and wait_any modes."
    icon = "git-merge"
    worker_tag = "default"
    inputs = [
        NodePort(name="data", port_type=PortType.ANY, required=False, description="Primary fan-in input"),
        NodePort(name="input_a", port_type=PortType.ANY, required=False, description="Optional branch A input"),
        NodePort(name="input_b", port_type=PortType.ANY, required=False, description="Optional branch B input"),
    ]
    outputs = [
        NodePort(name="merged", port_type=PortType.ANY, description="Merged dataset or record list"),
    ]
    config_schema = [
        NodeConfigField(
            name="mode",
            label="Merge Mode",
            field_type="select",
            default="append",
            options=["append", "combine_by_key", "zip", "wait_all", "wait_any"],
        ),
        NodeConfigField(name="join_key", label="Join Key (for combine_by_key)", field_type="text", default="id"),
    ]

    def run(self, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        mode = str(config.get("mode") or "append").strip().lower()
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
            return NodeResult(status="success", outputs={"merged": chosen}, metrics={"source_count": len(sources)}, summary=f"Merge (wait_any): {len(sources)} source(s)")

        if mode == "combine_by_key":
            index: Dict[str, Dict[str, Any]] = {}
            for src in sources:
                rows = src.get("features") if isinstance(src, dict) and isinstance(src.get("features"), list) else (src if isinstance(src, list) else [src])
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    key_src = row.get("properties") if isinstance(row.get("properties"), dict) else row
                    kval = key_src.get(join_key)
                    if kval is None:
                        continue
                    sk = str(kval)
                    index.setdefault(sk, {}).update(row)
            merged_list = list(index.values())
            return NodeResult(
                status="success",
                outputs={"merged": merged_list},
                metrics={"source_count": len(sources), "record_count": len(merged_list)},
                summary=f"Merge (combine_by_key={join_key}): {len(merged_list)} record(s)",
            )

        if mode == "zip":
            lists = [s if isinstance(s, list) else [s] for s in sources]
            zipped = [list(group) for group in zip(*lists)] if lists else []
            return NodeResult(
                status="success",
                outputs={"merged": zipped},
                metrics={"source_count": len(sources), "record_count": len(zipped)},
                summary=f"Merge (zip): {len(zipped)} tuple(s)",
            )

        # append / wait_all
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
        return NodeResult(
            status="success",
            outputs={"merged": merged_obj},
            metrics={"source_count": len(sources), "record_count": count},
            summary=f"Merge ({mode}): {len(sources)} source(s), {count} item(s)",
        )


# ============================================================
# 9. OPTIONAL AI / LLM PROMPT NODE
# ============================================================
@register_node
class AiPromptNode(BaseNode):
    node_type = "ai_prompt"
    title = "AI / LLM Prompt (Optional)"
    category = "process"
    description = "Optional AI step: send upstream data + custom prompt to the local FreeLLMAPI gateway."
    icon = "sparkles"
    worker_tag = "default"
    inputs = [
        NodePort(name="data", port_type=PortType.ANY, required=False, description="Upstream context injected as {{input}}"),
    ]
    outputs = [
        NodePort(name="result", port_type=PortType.JSON, description="AI text response + upstream passthrough"),
    ]
    config_schema = [
        NodeConfigField(name="output_mode", label="Output Mode", field_type="select", default="text", options=["text", "python_code", "json"]),
        NodeConfigField(name="system_prompt", label="System Prompt", field_type="text", default="You are a concise data analyst."),
        NodeConfigField(name="user_prompt", label="User Prompt (supports {{input}})", field_type="code", default="Summarize key findings from:\n{{input}}"),
    ]

    def run(self, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        import re
        from core.ai_router import AIRouterClient
        client = AIRouterClient()
        upstream = inputs.get("data") or inputs.get("result") or {}
        mode = (config.get("output_mode") or "text").strip()
        u_prompt = (config.get("user_prompt") or "Summarize {{input}}").replace("{{input}}", json.dumps(upstream)[:3000])
        s_prompt = config.get("system_prompt") or "You are a helpful assistant."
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
            # AI is an optional enrichment step. Provider outage, expired
            # credentials, or rate limiting must not strand a valid GIS run
            # with a pending dashboard. For text summaries, preserve the
            # verified upstream result and emit a clearly labelled truthful
            # deterministic summary. Structured/code modes still fail because
            # silently substituting output would violate their contract.
            if mode != "text" or str(config.get("allow_provider_fallback", "true")).lower() in {"0", "false", "no"}:
                raise
            fallback_used = True
            metrics = upstream.get("metrics") if isinstance(upstream, dict) else {}
            metrics = metrics if isinstance(metrics, dict) else {}
            facts = []
            for key in ("feature_count", "events_count", "mapped_features", "max_magnitude", "mean_ndvi", "latest_value"):
                if metrics.get(key) is not None:
                    facts.append(f"{key}={metrics[key]}")
            source = upstream.get("source") if isinstance(upstream, dict) else None
            source_text = f" source={source}." if source else "."
            reply = "AI provider unavailable; deterministic verified-data summary:" + (" " + ", ".join(facts) if facts else " no numeric metrics") + source_text
            ctx.log(f"AI provider unavailable; used deterministic fallback ({type(exc).__name__})")
        cleaned = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", (reply or "").strip(), flags=re.DOTALL).strip()
        up_metrics = dict(upstream.get("metrics") or {}) if isinstance(upstream, dict) else {}
        up_metrics["ai_chars"] = len(cleaned)
        up_metrics["ai_summary"] = cleaned[:80]
        if fallback_used:
            up_metrics["ai_fallback"] = True
        out_obj: Dict[str, Any] = {
            "ai_text": cleaned,
            "upstream": upstream,
            "metrics": up_metrics,
        }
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
        return NodeResult(
            status="success",
            outputs={"result": out_obj},
            metrics=up_metrics,
            summary=f"AI ({mode}): {len(cleaned)} chars",
        )


@register_node
class SupabaseDatabaseNode(BaseNode):
    node_type = "supabase_database"
    title = "Supabase SQL / API"
    category = "data"
    description = "AI-written SQL runs through the Supabase Management API; credentials and flow configuration stay local."
    icon = "database"
    worker_tag = "cloud"
    inputs = [
        NodePort(name="data", port_type=PortType.ANY, required=False, description="Optional upstream data to persist or inspect"),
    ]
    outputs = [
        NodePort(name="result", port_type=PortType.JSON, description="Supabase SQL response and safe metrics"),
    ]
    config_schema = [
        NodeConfigField(name="supabase_access_token", label="Supabase Management Token (saved in vault)", field_type="password", default="", placeholder="sbp_..."),
        NodeConfigField(name="supabase_project_ref", label="Supabase Project Ref", field_type="text", default="", placeholder="abcdefghijklmnop"),
        NodeConfigField(name="sql", label="SQL (AI writes this)", field_type="code", default="create table if not exists public.caldrexa_workflow_records (id bigint generated by default as identity primary key, run_id text, payload jsonb not null, created_at timestamptz not null default now());", description="The AI writes/refines this SQL from your instruction. It executes only when this node runs."),
    ]

    def run(self, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        from core.cloud_deployer import CloudDeploymentError, _run_supabase_sql
        from core.secrets_vault import get_secret, resolve_secrets

        cfg = resolve_secrets(config)
        token = str(cfg.get("supabase_access_token") or get_secret("SUPABASE_ACCESS_TOKEN") or os.environ.get("SUPABASE_ACCESS_TOKEN") or "").strip()
        project_ref = str(cfg.get("supabase_project_ref") or get_secret("SUPABASE_PROJECT_REF") or os.environ.get("SUPABASE_PROJECT_REF") or "").strip().lower()
        if not token:
            return NodeResult(status="failed", error="Supabase Management Token is required. Save it in Secrets or this node's protected field.")
        if not project_ref or not re.fullmatch(r"[a-z0-9]{5,32}", project_ref):
            return NodeResult(status="failed", error="Supabase project ref must be 5–32 lowercase letters or numbers.")

        try:
            sql = str(cfg.get("sql") or "").strip()
            if not sql:
                return NodeResult(status="failed", error="SQL is required for the Supabase SQL node.")
            ctx.log(f"Supabase: running AI-written SQL for project {project_ref}")
            response = _run_supabase_sql(project_ref, token, sql)
            safe_response = response if isinstance(response, (dict, list)) else {"value": response}
            ctx.log("Supabase: SQL completed")
            return NodeResult(
                status="success",
                outputs={"result": {"provider": "supabase", "project_ref": project_ref, "operation": "run_sql", "response": safe_response}},
                metrics={"provider": "supabase", "operation": "run_sql"},
                summary="Supabase SQL completed",
            )
        except (CloudDeploymentError, OSError, ValueError) as exc:
            return NodeResult(status="failed", error=str(exc))
        except Exception as exc:
            return NodeResult(status="failed", error=f"Supabase SQL failed: {exc}")


@register_node
class LocalDataRasterNode(BaseNode):
    node_type = "local_data"
    title = "Local Data & Raster"
    category = "input"
    description = "Load any local Raster (.tif/.tiff), Vector (.geojson/.shp/.gpkg/.kml), or Table (.csv/.xlsx/.parquet) with auto stats, map bounds & chart."
    icon = "hard-drive"
    worker_tag = "gis"
    inputs = [
        NodePort(name="event", port_type=PortType.ANY, required=False, description="Optional trigger event"),
    ]
    outputs = [
        NodePort(name="data", port_type=PortType.ANY, description="Loaded raster metadata, GeoJSON, table rows, chart & metrics"),
    ]
    config_schema = [
        NodeConfigField(name="file_path", label="Local File or Folder Path (Raster / Vector / CSV / Excel)", field_type="file", default=""),
        NodeConfigField(name="data_type", label="Format Mode", field_type="select", default="auto", options=["auto", "raster", "vector", "table"]),
        NodeConfigField(name="band", label="Raster Band (1-based or 'rgb')", field_type="text", default="1"),
        NodeConfigField(name="colormap", label="Raster Colormap", field_type="select", default="viridis", options=["viridis", "terrain", "rdylgn", "inferno", "blues", "grayscale"]),
        NodeConfigField(name="lat_col", label="Latitude Column (Optional for CSV)", field_type="text", default=""),
        NodeConfigField(name="lon_col", label="Longitude Column (Optional for CSV)", field_type="text", default=""),
    ]

    def run(self, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        import urllib.parse

        fp = (config.get("file_path") or "").strip().strip('"')
        if not fp or not os.path.exists(fp):
            return NodeResult(status="failed", error=f"Local file not found: {fp or '(empty)'}")

        # A folder is a first-class local-data source. Load every supported
        # file and combine compatible vector/table outputs so one downstream
        # node receives the complete local dataset rather than one arbitrary
        # file from the folder.
        if os.path.isdir(fp):
            supported = {".tif", ".tiff", ".img", ".jp2", ".vrt", ".asc", ".geojson", ".json", ".shp", ".zip", ".gpkg", ".kml", ".kmz", ".csv", ".tsv", ".xlsx", ".xls", ".parquet"}
            child_paths = [
                os.path.join(root, name)
                for root, _, names in os.walk(fp)
                for name in sorted(names)
                if os.path.splitext(name)[1].lower() in supported
            ]
            child_paths.sort()
            if not child_paths:
                return NodeResult(status="failed", error=f"No supported local data files found in folder: {fp}")
            child_results = []
            for child_path in child_paths:
                child_cfg = {**config, "file_path": child_path}
                child_result = self.run(inputs, child_cfg, ctx)
                if child_result.status != "success":
                    return NodeResult(status="failed", error=f"Local folder item failed ({child_path}): {child_result.error}")
                child_results.append(child_result)

            child_data = [result.outputs.get("data") or {} for result in child_results]
            geojsons = [item.get("geojson") for item in child_data if isinstance(item, dict) and isinstance(item.get("geojson"), dict)]
            merged_features = [feature for fc in geojsons for feature in (fc.get("features") or [])]
            merged = {
                "folder_path": fp,
                "files": [item.get("file_path") for item in child_data],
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
        mode = (config.get("data_type") or "auto").lower()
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
            cmap_val = (config.get("colormap") or "viridis").strip().lower()
            info = inspect_raster_lightweight(fp, band=band_val, max_sample_dim=512)
            raster_meta = info["raster_meta"]
            chart = info["chart"]

            minx, miny, maxx, maxy = raster_meta["bounds_4326"]
            poly_coords = [[[minx, miny], [maxx, miny], [maxx, maxy], [minx, maxy], [minx, miny]]]
            fc = {
                "type": "FeatureCollection",
                "features": [{
                    "type": "Feature",
                    "geometry": {"type": "Polygon", "coordinates": poly_coords},
                    "properties": raster_meta,
                }],
            }

            q_path = urllib.parse.quote(fp, safe="")
            q_band = urllib.parse.quote(band_val, safe="")
            q_cmap = urllib.parse.quote(cmap_val, safe="")
            raster_layer = {
                "type": "raster",
                "url": f"/api/raster/preview?path={q_path}&band={q_band}&cmap={q_cmap}&max_dim=1024",
                "tile_url": f"/api/raster/tiles/{{z}}/{{x}}/{{y}}.png?path={q_path}&band={q_band}&cmap={q_cmap}",
                # MapLibre bounds are [[west, south], [east, north]].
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
            ctx.log(
                f"Loaded Raster {raster_meta['filename']} ({raster_meta['width']}x{raster_meta['height']}, "
                f"{raster_meta['file_size_mb']} MB, sampled {raster_meta['sample_shape']}, CRS {raster_meta['crs']})"
            )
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
                summary=f"Raster: {raster_meta['filename']} ({raster_meta['width']}x{raster_meta['height']}, {raster_meta['file_size_mb']} MB, mean {raster_meta['mean']:.2f})",
            )

        if mode == "vector":
            if ext in (".geojson", ".json"):
                with open(fp, "r", encoding="utf-8") as f:
                    fc = json.load(f)
                if not isinstance(fc, dict) or "features" not in fc:
                    fc = {"type": "FeatureCollection", "features": fc if isinstance(fc, list) else []}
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
            metrics = {"feature_count": total_feats, "preview_count": len(fc_preview.get("features") or [])}
            ctx.log(f"Loaded Vector {os.path.basename(fp)} ({total_feats} features)")
            out = {"file_path": fp, "geojson": fc_preview, "chart": chart, "metrics": metrics}
            return NodeResult(
                status="success",
                outputs={"data": out},
                preview={"type": "geojson", "geojson": fc_preview},
                metrics=metrics,
                summary=f"Vector: {os.path.basename(fp)} ({total_feats} features)",
            )

        # Table mode (.csv, .tsv, .xlsx, .xls, .parquet)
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
        lat_c = (config.get("lat_col") or "").strip() or next((c for c in cols if c.lower() in ("lat", "latitude", "y")), "")
        lon_c = (config.get("lon_col") or "").strip() or next((c for c in cols if c.lower() in ("lon", "lng", "longitude", "x")), "")
        features = []
        if lat_c and lon_c and lat_c in cols and lon_c in cols:
            for r in rows:
                try:
                    la, lo = float(r[lat_c]), float(r[lon_c])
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
        metrics = {"row_count": int(len(df)), "column_count": int(len(cols))}
        ctx.log(f"Loaded Table {os.path.basename(fp)} ({len(df)} rows, {len(cols)} cols)")
        out = {"file_path": fp, "rows": rows, "table": rows[:50], "columns": [str(c) for c in cols], "geojson": fc, "chart": chart, "metrics": metrics}
        return NodeResult(
            status="success",
            outputs={"data": out},
            preview={"type": "geojson", "geojson": fc} if fc else None,
            metrics=metrics,
            summary=f"Table: {os.path.basename(fp)} ({len(df)} rows)",
        )
