# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Production-grade Universal Data Integration Engine for Caldrexa AI.

Provides one unified connector & discovery layer behind the single Universal
`data` node, covering:
- Satellite, GIS/vector, climate/monitoring, and commercial satellite providers
- Local formats: GeoTIFF, COG, SHP, GeoJSON, GPKG, KML/KMZ, CSV, NetCDF, HDF5, GeoParquet, LAS/LAZ
- Databases & Cloud Object Storage: PostgreSQL, PostGIS, MySQL, SQLite, MongoDB, Supabase, AWS S3, Azure Blob, GCS, MinIO
- Protocols: REST, STAC, WMS, WFS, WCS, WMTS, OGC API, ArcGIS REST, WebSocket, Custom/Private APIs
- Autonomous discovery, live collection discovery, dynamic schema inspection,
  scientific band selection, and capability detection.
"""
from __future__ import annotations

import asyncio
import base64
import csv
import hashlib
import itertools
import io
import json
import logging
import math
import os
import re
import struct
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple

from core.api_client import ApiRequestError, request_json, validate_url
from core.data_source_registry import DataSourceRegistry, parse_and_validate_bbox
from core.nodes.base import ExecutionContext, NodeResult
from core.secrets_vault import get_secret, resolve_secrets

logger = logging.getLogger(__name__)


def _resolve_credential(config: Dict[str, Any], *secret_keys: str) -> str:
    """Resolve credential from explicit config field, Secrets Vault, or environment."""
    for key in secret_keys:
        val = str(config.get(key) or config.get(key.lower()) or "").strip()
        if val and not val.startswith("{{"):
            return val
    secret_name = str(config.get("secret_name") or "").strip().upper()
    if secret_name:
        val = (get_secret(secret_name) or os.environ.get(secret_name) or "").strip()
        if val:
            return val
    for key in secret_keys:
        val = (get_secret(key) or os.environ.get(key) or "").strip()
        if val:
            return val
    return ""


def _http_get_text(
    url: str,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 20.0,
    max_bytes: int = 12 * 1024 * 1024,
) -> Tuple[int, str, str]:
    """Bounded SSRF-safe HTTP GET returning `(status_code, content_type, text)`."""
    validate_url(url)
    hdrs = {"User-Agent": "CaldrexaUniversalData/3.0"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs, method="GET")
    try:
        retries = min(max(int(os.environ.get("CALDREXA_API_RETRIES", "2")), 0), 5)
    except (TypeError, ValueError):
        retries = 2
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                ctype = str(resp.headers.get("Content-Type") or "")
                raw = resp.read(max_bytes + 1)
                if len(raw) > max_bytes:
                    raise RuntimeError(f"Response from {url} exceeded {max_bytes} bytes safety limit.")
                return int(resp.status), ctype, raw.decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            retryable = exc.code in {408, 425, 429} or 500 <= exc.code <= 599
            if not retryable or attempt >= retries:
                raise
            exc.close()
        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt >= retries:
                raise
        time.sleep(min(0.25 * (2 ** attempt), 2.0))
    raise RuntimeError(f"GET request failed after {retries + 1} attempts: {url}")


def _http_get_bytes(
    url: str,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 30.0,
    max_bytes: int = 35 * 1024 * 1024,
) -> Tuple[int, str, bytes]:
    """Bounded SSRF-safe HTTP GET returning `(status_code, content_type, bytes)`."""
    validate_url(url)
    hdrs = {"User-Agent": "CaldrexaUniversalData/3.0"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        ctype = str(resp.headers.get("Content-Type") or "")
        raw = resp.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise RuntimeError(f"Binary response from {url} exceeded {max_bytes} bytes safety limit.")
        return int(resp.status), ctype, raw


# ============================================================
# DYNAMIC SCIENTIFIC BAND SELECTION
# ============================================================

_SPECTRAL_ROLE_ALIASES: Dict[str, List[str]] = {
    "red": ["B04", "red", "SR_B4", "B4", "band_4", "b04"],
    "green": ["B03", "green", "SR_B3", "B3", "band_3", "b03"],
    "blue": ["B02", "blue", "SR_B2", "B2", "band_2", "b02"],
    "nir": ["B08", "nir08", "nir", "B8A", "SR_B5", "B5", "band_5", "b08"],
    "swir1": ["B11", "swir16", "SR_B6", "B6", "swir1"],
    "swir2": ["B12", "swir22", "SR_B7", "B7", "swir2"],
    "thermal": ["ST_B10", "lwir11", "B10", "B11", "thermal", "lst"],
    "scl": ["SCL", "qa_pixel", "QA_PIXEL", "cloud_mask"],
    "sar_vv": ["vv", "VV", "sigma0_vv"],
    "sar_vh": ["vh", "VH", "sigma0_vh"],
    "dem": ["data", "dem", "elevation", "DEM"],
}


def select_bands_dynamically(available_assets: Dict[str, Any], objective: str = "") -> Dict[str, Any]:
    """Dynamically select scientifically appropriate bands/assets from discovered asset keys."""
    avail_keys = list((available_assets or {}).keys())
    lower_map = {k.lower(): k for k in avail_keys}

    def _pick(roles: List[str]) -> Dict[str, str]:
        chosen: Dict[str, str] = {}
        for role in roles:
            for candidate in _SPECTRAL_ROLE_ALIASES.get(role, [role]):
                if candidate in avail_keys:
                    chosen[role] = candidate
                    break
                if candidate.lower() in lower_map:
                    chosen[role] = lower_map[candidate.lower()]
                    break
        return chosen

    obj = (objective or "").lower()
    if any(k in obj for k in ("ndvi", "vegetation", "crop", "forest", "biomass", "evi", "savi")):
        roles = ["red", "nir", "blue", "scl"]
    elif any(k in obj for k in ("ndwi", "water", "flood", "moisture", "wetland")):
        roles = ["green", "nir", "swir1", "scl"]
    elif any(k in obj for k in ("burn", "fire", "nbr", "severity")):
        roles = ["nir", "swir2", "red", "scl"]
    elif any(k in obj for k in ("urban", "built", "ndbi")):
        roles = ["swir1", "nir", "red", "scl"]
    elif any(k in obj for k in ("thermal", "heat", "temperature", "lst", "uhi")):
        roles = ["thermal", "red", "nir", "scl"]
    elif any(k in obj for k in ("sar", "radar", "backscatter", "sentinel-1", "iceye", "capella")):
        roles = ["sar_vv", "sar_vh"]
    elif any(k in obj for k in ("dem", "elevation", "slope", "terrain", "watershed", "topography")):
        roles = ["dem"]
    else:
        roles = ["red", "green", "blue", "nir", "dem", "sar_vv"]

    selected = _pick(roles)
    if not selected and avail_keys:
        # Pick the first non-thumbnail raster/data asset
        preferred = [k for k in avail_keys if k.lower() not in {"thumbnail", "rendered_preview", "tilejson", "info"}]
        if preferred:
            selected["primary"] = preferred[0]
    return {
        "objective": objective or "general",
        "available_assets": avail_keys,
        "selected_mapping": selected,
        "asset_keys": list(dict.fromkeys(selected.values())),
    }


# ============================================================
# EXTENDED LOCAL FILE LOADERS (NetCDF, HDF5, GeoParquet, LAS/LAZ)
# ============================================================

def load_extended_local_file(fp: str, ext: str, config: Dict[str, Any], ctx: ExecutionContext) -> Optional[NodeResult]:
    """Load NetCDF (.nc/.nc4), HDF5 (.h5/.hdf5/.he5), GeoParquet (.parquet/.geoparquet), or LiDAR (.las/.laz)."""
    ext = ext.lower()

    # 1. GeoParquet / Parquet
    if ext in {".geoparquet", ".parquet"}:
        bbox_filter = None
        bbox_filter_source = None
        if config.get("bbox") is not None and str(config.get("bbox")).strip():
            try:
                bbox_filter = parse_and_validate_bbox(config.get("bbox"))
            except ValueError as exc:
                return NodeResult(status="failed", error=f"Invalid GeoParquet AOI: {exc}")
        if bbox_filter:
            try:
                import pyarrow.parquet as pq
                parquet_metadata = pq.ParquetFile(fp).metadata.metadata or {}
            except Exception as exc:
                return NodeResult(
                    status="failed",
                    error=f"Could not inspect GeoParquet metadata for AOI filtering: {type(exc).__name__}",
                )
            if b"geo" not in parquet_metadata:
                if ext != ".geoparquet":
                    return None
                return NodeResult(status="failed", error="GeoParquet AOI filtering requires valid geospatial metadata.")
            try:
                geo_metadata = json.loads(parquet_metadata[b"geo"].decode("utf-8"))
                geometry_metadata = geo_metadata["columns"][geo_metadata["primary_column"]]
                source_crs_value = geometry_metadata.get("crs")
                from pyproj import CRS, Transformer
                source_crs = (
                    CRS.from_json_dict(source_crs_value)
                    if isinstance(source_crs_value, dict)
                    else CRS.from_user_input(source_crs_value or "OGC:CRS84")
                )
                transformer = Transformer.from_crs("OGC:CRS84", source_crs, always_xy=True)
                bbox_filter_source = transformer.transform_bounds(*bbox_filter, densify_pts=21)
                if not all(math.isfinite(float(value)) for value in bbox_filter_source):
                    raise ValueError("transformed AOI contains non-finite coordinates")
            except Exception as exc:
                return NodeResult(
                    status="failed",
                    error=f"Could not transform the WGS84 AOI to the GeoParquet CRS: {type(exc).__name__}",
                )
        try:
            import geopandas as gpd
            if bbox_filter:
                gdf = gpd.read_parquet(fp, bbox=tuple(bbox_filter_source))
            else:
                gdf = gpd.read_parquet(fp)
            if gdf.crs and gdf.crs.to_epsg() != 4326:
                gdf = gdf.to_crs(epsg=4326)
            if bbox_filter:
                from shapely.geometry import box
                gdf = gdf.clip(box(*bbox_filter))
            total = len(gdf)
            gdf_prev = gdf.head(2500)
            fc = json.loads(gdf_prev.to_json())
            metrics = {"feature_count": int(total), "columns": len(gdf.columns), "format": "geoparquet"}
            if bbox_filter:
                metrics["aoi_bbox"] = bbox_filter
                metrics["aoi_bbox_source_crs"] = [float(value) for value in bbox_filter_source]
            out = {
                "type": "FeatureCollection",
                "features": fc.get("features") or [],
                "file_path": fp,
                "geojson": fc,
                "columns": [str(c) for c in gdf.columns],
                "crs": "EPSG:4326",
                "metrics": metrics,
            }
            ctx.log(f"Loaded GeoParquet {os.path.basename(fp)} ({total} features)")
            return NodeResult(
                status="success",
                outputs={"data": out},
                preview={"type": "geojson", "geojson": fc},
                metrics=metrics,
                summary=f"GeoParquet: {os.path.basename(fp)} ({total} features)",
            )
        except Exception as exc:
            if bbox_filter:
                return NodeResult(
                    status="failed",
                    error=(
                        "GeoParquet AOI filtering could not be honored; refusing to load the full file. "
                        f"{type(exc).__name__}"
                    ),
                )
            # Non-spatial Parquet -> fallback to pandas tabular loader
            return None

    # 2. NetCDF (.nc, .nc4)
    if ext in {".nc", ".nc4"}:
        var_requested = str(config.get("variable") or "").strip()
        ds_info: Dict[str, Any] = {"file_path": fp, "format": "netcdf", "variables": {}, "dimensions": {}, "metrics": {}}
        try:
            import xarray as xr
            with xr.open_dataset(fp) as ds:
                ds_info["dimensions"] = {str(k): int(v) for k, v in ds.sizes.items()}
                for vname, da in ds.data_vars.items():
                    ds_info["variables"][str(vname)] = {
                        "dims": [str(d) for d in da.dims],
                        "shape": [int(s) for s in da.shape],
                        "dtype": str(da.dtype),
                    }
                target_var = var_requested if var_requested in ds.data_vars else next(iter(ds.data_vars), None)
                if target_var is not None:
                    arr = ds[target_var].values
                    import numpy as np
                    valid = arr[np.isfinite(arr)] if np.issubdtype(arr.dtype, np.number) else arr
                    if len(valid) > 0 and np.issubdtype(arr.dtype, np.number):
                        ds_info["metrics"] = {
                            "variable": str(target_var),
                            "variable_count": len(ds.data_vars),
                            "min": float(np.min(valid)),
                            "max": float(np.max(valid)),
                            "mean": float(np.mean(valid)),
                        }
                        ds_info["summary_stats"] = ds_info["metrics"]
        except Exception:
            try:
                from scipy.io import netcdf_file
                with netcdf_file(fp, "r", mmap=False) as nf:
                    ds_info["dimensions"] = {str(k): int(v) for k, v in nf.dimensions.items()}
                    for vname, var in nf.variables.items():
                        ds_info["variables"][str(vname)] = {"dims": list(var.dimensions), "shape": list(var.shape)}
                    ds_info["metrics"] = {"variable_count": len(nf.variables)}
            except Exception:
                import h5py
                with h5py.File(fp, "r") as hf:
                    for k in hf.keys():
                        obj = hf[k]
                        ds_info["variables"][str(k)] = {"shape": list(getattr(obj, "shape", [])), "dtype": str(getattr(obj, "dtype", "group"))}
                    ds_info["metrics"] = {"variable_count": len(ds_info["variables"])}
        ds_info["metrics"].setdefault("variable_count", len(ds_info["variables"]))
        ctx.log(f"Loaded NetCDF {os.path.basename(fp)} ({len(ds_info['variables'])} variables)")
        return NodeResult(
            status="success",
            outputs={"data": ds_info},
            metrics=ds_info["metrics"],
            summary=f"NetCDF: {os.path.basename(fp)} ({len(ds_info['variables'])} variables)",
        )

    # 3. HDF5 (.h5, .hdf5, .he5)
    if ext in {".h5", ".hdf5", ".he5"}:
        import h5py
        import numpy as np
        datasets: Dict[str, Any] = {}
        first_stats: Dict[str, Any] = {}
        req_var = str(config.get("variable") or "").strip()

        def _visit(name: str, obj: Any) -> None:
            if isinstance(obj, h5py.Dataset):
                datasets[name] = {"shape": [int(s) for s in obj.shape], "dtype": str(obj.dtype)}
                if (not first_stats or name == req_var) and np.issubdtype(obj.dtype, np.number) and obj.size <= 5_000_000:
                    arr = obj[()]
                    valid = arr[np.isfinite(arr)]
                    if valid.size > 0:
                        first_stats.update({
                            "dataset": name,
                            "min": float(np.min(valid)),
                            "max": float(np.max(valid)),
                            "mean": float(np.mean(valid)),
                        })

        with h5py.File(fp, "r") as hf:
            hf.visititems(_visit)
        metrics = {"dataset_count": len(datasets), **first_stats}
        out = {"file_path": fp, "format": "hdf5", "datasets": datasets, "metrics": metrics}
        ctx.log(f"Loaded HDF5 {os.path.basename(fp)} ({len(datasets)} datasets)")
        return NodeResult(
            status="success",
            outputs={"data": out},
            metrics=metrics,
            summary=f"HDF5: {os.path.basename(fp)} ({len(datasets)} datasets)",
        )

    # 4. LiDAR (.las, .laz)
    if ext in {".las", ".laz"}:
        try:
            import laspy
            with laspy.open(fp) as lf:
                hdr = lf.header
                n_pts = int(hdr.point_count)
                bounds = [float(hdr.mins[0]), float(hdr.mins[1]), float(hdr.maxs[0]), float(hdr.maxs[1])]
                z_min, z_max = float(hdr.mins[2]), float(hdr.maxs[2])
                sample_las = lf.read_points(min(n_pts, 1000))
                pts = [
                    {"x": float(sample_las.x[i]), "y": float(sample_las.y[i]), "z": float(sample_las.z[i])}
                    for i in range(len(sample_las))
                ]
        except ImportError:
            if ext == ".laz":
                return NodeResult(
                    status="failed",
                    error="LAZ compressed LiDAR requires 'laspy' + 'lazrs' (pip install laspy lazrs). Uncompressed .las works natively.",
                )
            # Native binary LAS 1.2–1.4 header + point reader
            with open(fp, "rb") as f:
                sig = f.read(4)
                if sig != b"LASF":
                    return NodeResult(status="failed", error="Invalid LAS signature (expected 'LASF').")
                f.seek(96)
                offset_to_pts, _v_rec, fmt_id, rec_len, legacy_count = struct.unpack("<IIBBH", f.read(12))
                f.seek(107)
                legacy_count = struct.unpack("<I", f.read(4))[0]
                f.seek(131)
                xs, ys, zs, xo, yo, zo, max_x, min_x, max_y, min_y, max_z, min_z = struct.unpack("<12d", f.read(96))
                n_pts = legacy_count
                bounds = [min_x, min_y, max_x, max_y]
                z_min, z_max = min_z, max_z
                pts = []
                f.seek(offset_to_pts)
                for _ in range(min(n_pts, 500)):
                    rec = f.read(rec_len)
                    if len(rec) < 12:
                        break
                    xi, yi, zi = struct.unpack("<iii", rec[:12])
                    pts.append({"x": xi * xs + xo, "y": yi * ys + yo, "z": zi * zs + zo})

        feats = []
        if -180 <= bounds[0] <= 180 and -90 <= bounds[1] <= 90 and -180 <= bounds[2] <= 180 and -90 <= bounds[3] <= 90:
            for p in pts[:250]:
                feats.append({
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [p["x"], p["y"], p["z"]]},
                    "properties": {"z": p["z"]},
                })
        fc = {"type": "FeatureCollection", "features": feats} if feats else None
        metrics = {"point_count": n_pts, "z_min": round(z_min, 3), "z_max": round(z_max, 3)}
        out = {
            "file_path": fp,
            "format": ext.lstrip("."),
            "point_count": n_pts,
            "bounds": bounds,
            "z_range": [z_min, z_max],
            "sample_points": pts[:100],
            "geojson": fc,
            "metrics": metrics,
        }
        ctx.log(f"Loaded LiDAR {os.path.basename(fp)} ({n_pts} points, Z=[{z_min:.2f}, {z_max:.2f}])")
        return NodeResult(
            status="success",
            outputs={"data": out},
            preview={"type": "geojson", "geojson": fc} if fc else None,
            metrics=metrics,
            summary=f"LiDAR: {os.path.basename(fp)} ({n_pts} points)",
        )

    return None


# ============================================================
# EXTENDED DATABASES & CLOUD OBJECT STORAGE
# ============================================================

def _validate_read_only_sql(sql: str) -> str:
    """Reject non-query and stacked statements before opening a Data-node DB connection.

    Database-side read-only transactions remain the enforcement boundary, since SQL
    grammar (especially WITH clauses) cannot be safely classified with a regex.
    """
    query = str(sql or "").strip()
    if not query:
        raise ValueError("A read-only SQL query is required.")
    # Count statement separators outside quoted strings, identifiers, and comments.
    i = 0
    state = "normal"
    separators = 0
    while i < len(query):
        ch = query[i]
        nxt = query[i + 1] if i + 1 < len(query) else ""
        if state == "line_comment":
            if ch in "\r\n":
                state = "normal"
        elif state == "block_comment":
            if ch == "*" and nxt == "/":
                state = "normal"
                i += 1
        elif state in {"single", "double", "backtick"}:
            quote = {"single": "'", "double": '"', "backtick": "`"}[state]
            if ch == "\\" and state == "single": i += 1
            elif ch == quote:
                if nxt == quote: i += 1
                else: state = "normal"
        else:
            if ch == "-" and nxt == "-":
                state = "line_comment"
                i += 1
            elif ch == "/" and nxt == "*":
                state = "block_comment"
                i += 1
            elif ch == "'": state = "single"
            elif ch == '"': state = "double"
            elif ch == "`": state = "backtick"
            elif ch == ";": separators += 1
        i += 1
    # A single final semicolon is harmless; comments/whitespace after it are fine.
    if separators > 1 or (
        separators == 1
        and not re.search(r";\s*(?:(?:--[^\r\n]*)|(?:/\*.*?\*/\s*))*$", query, re.S)
    ):
        raise ValueError("Only one read-only SQL statement is allowed.")
    stripped = re.sub(r"(?s)/\*.*?\*/|--[^\r\n]*", " ", query).strip()
    if not re.match(r"(?is)^(SELECT|WITH|SHOW|DESCRIBE|DESC|EXPLAIN)\b", stripped):
        raise ValueError("Data-node database queries must be read-only (SELECT/WITH/SHOW/DESCRIBE/EXPLAIN).")
    return query

def run_extended_database(config: Dict[str, Any], ctx: ExecutionContext, out_port: str = "data") -> NodeResult:
    """Execute queries against PostgreSQL, PostGIS, MySQL, MongoDB (while SQLite/Supabase are handled cleanly)."""
    cfg = resolve_secrets(config)
    provider = str(cfg.get("db_provider") or "sqlite").strip().lower()
    sql = str(cfg.get("sql") or "").strip()

    if provider in {"postgresql", "postgis"}:
        try:
            sql = _validate_read_only_sql(sql)
        except ValueError as exc:
            return NodeResult(status="failed", error=str(exc))
        conn_str = _resolve_credential(cfg, "POSTGRES_URL", "DATABASE_URL", "POSTGIS_URL")
        if not conn_str:
            return NodeResult(status="failed", error="PostgreSQL/PostGIS requires POSTGRES_URL or DATABASE_URL in Secrets Vault.")
        try:
            import psycopg2
            import psycopg2.extras
        except ImportError:
            return NodeResult(status="failed", error="Missing driver 'psycopg2'. Install 'psycopg2-binary' in Caldrexa Packages.")
        with psycopg2.connect(conn_str, options="-c statement_timeout=30000") as conn:
            conn.set_session(readonly=True, autocommit=False)
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql)
                rows = [dict(r) for r in cur.fetchmany(2000)] if cur.description else []
            conn.rollback()
        feats = []
        for r in rows:
            for gkey in ("geojson", "geom_geojson", "geometry"):
                gv = r.get(gkey)
                if isinstance(gv, str) and gv.strip().startswith("{"):
                    try:
                        gv = json.loads(gv)
                    except Exception:
                        gv = None
                if isinstance(gv, dict) and gv.get("type") and gv.get("coordinates"):
                    props = {k: v for k, v in r.items() if k != gkey and isinstance(v, (str, int, float, bool))}
                    feats.append({"type": "Feature", "geometry": gv, "properties": props})
                    break
        fc = {"type": "FeatureCollection", "features": feats} if feats else None
        out = {"provider": provider, "rows": rows, "geojson": fc, "metrics": {"row_count": len(rows), "feature_count": len(feats)}}
        return NodeResult(status="success", outputs={out_port: out}, preview={"type": "geojson", "geojson": fc} if fc else None, metrics=out["metrics"], summary=f"{provider}: {len(rows)} rows")

    if provider == "mysql":
        try:
            sql = _validate_read_only_sql(sql)
        except ValueError as exc:
            return NodeResult(status="failed", error=str(exc))
        conn_url = _resolve_credential(cfg, "MYSQL_URL", "MYSQL_CONNECTION_STRING")
        if not conn_url:
            return NodeResult(status="failed", error="MySQL requires MYSQL_URL (mysql://user:pass@host:port/db) in Secrets Vault.")
        try:
            import pymysql
        except ImportError:
            return NodeResult(status="failed", error="Missing driver 'pymysql'. Install 'pymysql' in Caldrexa Packages.")
        parsed = urllib.parse.urlparse(conn_url)
        conn = pymysql.connect(
            host=parsed.hostname or "localhost",
            port=parsed.port or 3306,
            user=parsed.username or "root",
            password=parsed.password or "",
            database=parsed.path.lstrip("/"),
            cursorclass=pymysql.cursors.DictCursor,
            connect_timeout=8,
            read_timeout=30,
            write_timeout=8,
        )
        try:
            with conn.cursor() as cur:
                cur.execute("START TRANSACTION READ ONLY")
                cur.execute(sql)
                rows = list(cur.fetchmany(2000)) if cur.description else []
            conn.rollback()
        finally:
            conn.close()
        out = {"provider": "mysql", "rows": rows, "metrics": {"row_count": len(rows)}}
        return NodeResult(status="success", outputs={out_port: out}, metrics=out["metrics"], summary=f"MySQL: {len(rows)} rows")

    if provider == "mongodb":
        mongo_uri = _resolve_credential(cfg, "MONGODB_URI", "MONGO_URL")
        if not mongo_uri:
            return NodeResult(status="failed", error="MongoDB requires MONGODB_URI in Secrets Vault.")
        try:
            import pymongo
        except ImportError:
            return NodeResult(status="failed", error="Missing driver 'pymongo'. Install 'pymongo' in Caldrexa Packages.")
        db_name = str(cfg.get("mongo_database") or urllib.parse.urlparse(mongo_uri).path.lstrip("/") or "caldrexa")
        coll_name = str(cfg.get("mongo_collection") or "").strip()
        if not coll_name:
            return NodeResult(status="failed", error="MongoDB requires 'mongo_collection'.")
        flt = json.loads(cfg.get("mongo_filter_json") or "{}") if isinstance(cfg.get("mongo_filter_json"), str) else (cfg.get("mongo_filter_json") or {})
        client = pymongo.MongoClient(mongo_uri, serverSelectionTimeoutMS=8000)
        try:
            docs = list(client[db_name][coll_name].find(flt).limit(int(cfg.get("limit") or 500)))
        finally:
            client.close()
        for d in docs:
            if "_id" in d:
                d["_id"] = str(d["_id"])
        feats = []
        for d in docs:
            g = d.get("geometry") or d.get("location")
            if isinstance(g, dict) and g.get("type") and g.get("coordinates"):
                feats.append({"type": "Feature", "geometry": g, "properties": {k: v for k, v in d.items() if k not in {"geometry", "location"} and isinstance(v, (str, int, float, bool))}})
        fc = {"type": "FeatureCollection", "features": feats} if feats else None
        out = {"provider": "mongodb", "collection": coll_name, "rows": docs, "geojson": fc, "metrics": {"row_count": len(docs), "feature_count": len(feats)}}
        return NodeResult(status="success", outputs={out_port: out}, preview={"type": "geojson", "geojson": fc} if fc else None, metrics=out["metrics"], summary=f"MongoDB: {len(docs)} docs")

    return NodeResult(status="failed", error=f"Unsupported database provider '{provider}'.")


def _cloud_download_budget(ctx: ExecutionContext, requested_bytes: int, *, approved_bytes: int = 0) -> None:
    """Check a bounded cloud-object transfer against download and project disk limits."""
    from core.data_lake import ResourceBudgetExceeded, _budget_limits, _project_disk_usage_bytes

    limits = _budget_limits()
    project_id = str(ctx.metadata.get("project_id") or "").strip()
    used_disk = _project_disk_usage_bytes(project_id) if project_id else 0
    allowed_bytes = max(0, int(approved_bytes or 0))
    if allowed_bytes and requested_bytes > allowed_bytes:
        raise ResourceBudgetExceeded(
            "Cloud object size changed after approval; a new approval is required.",
            {"requested_bytes": requested_bytes, "approved_bytes": allowed_bytes, "budget": "approved_transfer_size"},
        )
    download_over = not allowed_bytes and requested_bytes > limits["max_download_bytes"]
    disk_over = not allowed_bytes and used_disk + requested_bytes > limits["max_project_disk_bytes"]
    if download_over or disk_over:
        budget = "download_size" if download_over else "project_disk"
        limit = limits["max_download_bytes"] if download_over else limits["max_project_disk_bytes"] - used_disk
        raise ResourceBudgetExceeded(
            f"Cloud object size ({requested_bytes} bytes) exceeds the {budget.replace('_', ' ')} budget ({max(0, limit)} bytes); explicit approval required.",
            {
                "requested_bytes": requested_bytes,
                "limit_bytes": max(0, limit),
                "used_disk_bytes": used_disk,
                "project_id": project_id,
                "budget": budget,
            },
        )


def _save_cloud_chunks(chunks: Any, dest: str, ctx: ExecutionContext, *, expected_bytes: Optional[int] = None,
                       approved_bytes: int = 0) -> int:
    """Stream an object to a project-scoped temp file with enforced byte budgets."""
    from core.data_lake import ResourceBudgetExceeded, _budget_limits, _project_disk_usage_bytes

    os.makedirs(os.path.dirname(dest), exist_ok=True)
    project_id = str(ctx.metadata.get("project_id") or "").strip()
    limits = _budget_limits()
    used_disk = _project_disk_usage_bytes(project_id) if project_id else 0
    if expected_bytes is not None:
        _cloud_download_budget(ctx, int(expected_bytes), approved_bytes=approved_bytes)
    fd, partial = tempfile.mkstemp(prefix=".cloud-download-", suffix=".part", dir=os.path.dirname(dest))
    size = 0
    try:
        with os.fdopen(fd, "wb") as output:
            for chunk in chunks:
                if not chunk:
                    continue
                next_size = size + len(chunk)
                projected_disk = used_disk + next_size
                if approved_bytes and next_size > approved_bytes:
                    raise ResourceBudgetExceeded(
                        "Cloud object exceeded the byte count shown for approval; a new approval is required.",
                        {"requested_bytes": next_size, "approved_bytes": approved_bytes, "budget": "approved_transfer_size"},
                    )
                if not approved_bytes and next_size > limits["max_download_bytes"]:
                    raise ResourceBudgetExceeded(
                        f"Cloud object exceeded the download budget ({limits['max_download_bytes']} bytes); explicit approval required.",
                        {"requested_bytes": next_size, "limit_bytes": limits["max_download_bytes"], "budget": "download_size"},
                    )
                if not approved_bytes and projected_disk > limits["max_project_disk_bytes"]:
                    raise ResourceBudgetExceeded(
                        f"Cloud object would exceed the project disk budget ({limits['max_project_disk_bytes']} bytes); explicit approval required.",
                        {"requested_bytes": next_size, "used_disk_bytes": used_disk, "limit_bytes": limits["max_project_disk_bytes"], "budget": "project_disk"},
                    )
                output.write(chunk)
                size = next_size
        if expected_bytes is not None and size != int(expected_bytes):
            raise IOError(f"Incomplete cloud object: expected {expected_bytes} bytes, received {size}.")
        if size <= 0:
            raise IOError("Cloud object is empty.")
        os.replace(partial, dest)
        return size
    except Exception:
        try:
            os.unlink(partial)
        except FileNotFoundError:
            pass
        raise


def run_cloud_storage(config: Dict[str, Any], ctx: ExecutionContext, out_port: str = "data", *,
                      approved_bytes: int = 0) -> NodeResult:
    """List or read objects from AWS S3, MinIO, Google Cloud Storage, or Azure Blob Storage."""
    cfg = resolve_secrets(config)
    provider = str(cfg.get("storage_provider") or "aws_s3").strip().lower()
    bucket = str(cfg.get("bucket") or "").strip()
    object_key = str(cfg.get("object_key") or "").strip()
    prefix = str(cfg.get("prefix") or "").strip()
    listing_limit = max(1, min(int(cfg.get("limit") or 100), 1000))
    if not bucket:
        return NodeResult(status="failed", error="Cloud Storage adapter requires 'bucket'.")
    project_id = str(ctx.metadata.get("project_id") or "").strip()
    if object_key and not project_id:
        return NodeResult(status="failed", error="Cloud object downloads require a project_id for isolated storage and disk budgeting.")
    approval = ctx.metadata.get("_resource_budget_approval")
    if not isinstance(approval, dict) or any((
        str(approval.get("project_id") or "") != project_id,
        str(approval.get("provider") or "") != provider,
        str(approval.get("bucket") or "") != bucket,
        str(approval.get("object_key") or "") != object_key,
    )):
        approval = {}
    approved_bytes = max(0, int(approval.get("requested_bytes") or 0))
    dest_dir = ""
    if object_key:
        from core.project_store import get_project_subdir
        project_data_dir = get_project_subdir(project_id, "data")
        dest_dir = os.path.join(project_data_dir, "cloud_objects")
        os.makedirs(dest_dir, exist_ok=True)
    safe_object_name = ""
    if object_key:
        digest = hashlib.sha256(f"{bucket}\0{object_key}".encode("utf-8")).hexdigest()[:16]
        safe_object_name = f"{digest}_{os.path.basename(object_key)}"

    if provider in {"aws_s3", "minio"}:
        try:
            import boto3
        except ImportError:
            return NodeResult(status="failed", error="Missing 'boto3' package for S3/MinIO.")
        endpoint = str(cfg.get("endpoint_url") or "").strip() or None
        ak = _resolve_credential(cfg, "MINIO_ACCESS_KEY" if provider == "minio" else "AWS_ACCESS_KEY_ID")
        sk = _resolve_credential(cfg, "MINIO_SECRET_KEY" if provider == "minio" else "AWS_SECRET_ACCESS_KEY")
        if provider == "minio" and not endpoint:
            return NodeResult(status="failed", error="MinIO requires 'endpoint_url'.")
        if not ak or not sk:
            need = "MINIO_ACCESS_KEY / MINIO_SECRET_KEY" if provider == "minio" else "AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY"
            return NodeResult(status="failed", error=f"{provider.upper()} requires {need} in Secrets Vault.")
        s3 = boto3.client("s3", endpoint_url=endpoint, aws_access_key_id=ak, aws_secret_access_key=sk)
        if object_key:
            head = s3.head_object(Bucket=bucket, Key=object_key)
            expected_bytes = int(head.get("ContentLength") or 0) or None
            if expected_bytes is not None:
                _cloud_download_budget(ctx, expected_bytes, approved_bytes=approved_bytes)
            response = s3.get_object(Bucket=bucket, Key=object_key)
            body = response["Body"]
            try:
                dest = os.path.join(dest_dir, safe_object_name)
                size_bytes = _save_cloud_chunks(body.iter_chunks(chunk_size=1024 * 1024), dest, ctx,
                                                expected_bytes=expected_bytes, approved_bytes=approved_bytes)
            finally:
                body.close()
            out = {"provider": provider, "bucket": bucket, "object_key": object_key, "file_path": dest, "metrics": {"size_bytes": size_bytes, "transferred_bytes": size_bytes}}
            return NodeResult(status="success", outputs={out_port: out}, metrics=out["metrics"], summary=f"Downloaded {provider}://{bucket}/{object_key}")
        resp = s3.list_objects_v2(Bucket=bucket, Prefix=prefix, MaxKeys=listing_limit)
        objs = [{"key": o["Key"], "size": o["Size"], "last_modified": str(o["LastModified"])} for o in resp.get("Contents", [])]
        out = {"provider": provider, "bucket": bucket, "objects": objs, "metrics": {"object_count": len(objs)}}
        return NodeResult(status="success", outputs={out_port: out}, metrics=out["metrics"], summary=f"{provider.upper()}: {len(objs)} objects in {bucket}")

    if provider == "gcs":
        try:
            from google.cloud import storage
        except ImportError:
            return NodeResult(status="failed", error="Missing 'google-cloud-storage' package.")
        creds_json = _resolve_credential(cfg, "GCP_SERVICE_ACCOUNT_JSON", "GOOGLE_APPLICATION_CREDENTIALS")
        if not creds_json:
            return NodeResult(status="failed", error="GCS requires GCP_SERVICE_ACCOUNT_JSON or GOOGLE_APPLICATION_CREDENTIALS in Secrets Vault.")
        client = storage.Client.from_service_account_info(json.loads(creds_json)) if creds_json.strip().startswith("{") else storage.Client()
        bkt = client.bucket(bucket)
        if object_key:
            blob = bkt.blob(object_key)
            blob.reload()
            expected_bytes = int(blob.size or 0) or None
            if expected_bytes is not None:
                _cloud_download_budget(ctx, expected_bytes, approved_bytes=approved_bytes)
            dest = os.path.join(dest_dir, safe_object_name)
            with blob.open("rb") as stream:
                size_bytes = _save_cloud_chunks(iter(lambda: stream.read(1024 * 1024), b""), dest, ctx,
                                                expected_bytes=expected_bytes, approved_bytes=approved_bytes)
            out = {"provider": "gcs", "bucket": bucket, "object_key": object_key, "file_path": dest, "metrics": {"size_bytes": size_bytes, "transferred_bytes": size_bytes}}
            return NodeResult(status="success", outputs={out_port: out}, metrics=out["metrics"], summary=f"Downloaded gs://{bucket}/{object_key}")
        blobs = [{"key": b.name, "size": b.size} for b in itertools.islice(client.list_blobs(bucket, prefix=prefix, max_results=listing_limit), listing_limit)]
        out = {"provider": "gcs", "bucket": bucket, "objects": blobs, "metrics": {"object_count": len(blobs)}}
        return NodeResult(status="success", outputs={out_port: out}, metrics=out["metrics"], summary=f"GCS: {len(blobs)} blobs in {bucket}")

    if provider == "azure_blob":
        try:
            from azure.storage.blob import BlobServiceClient
        except ImportError:
            return NodeResult(status="failed", error="Missing 'azure-storage-blob' driver. Install it in Caldrexa Packages.")
        conn_str = _resolve_credential(cfg, "AZURE_STORAGE_CONNECTION_STRING")
        if not conn_str:
            return NodeResult(status="failed", error="Azure Blob requires AZURE_STORAGE_CONNECTION_STRING in Secrets Vault.")
        svc = BlobServiceClient.from_connection_string(conn_str)
        container = svc.get_container_client(bucket)
        if object_key:
            blob = container.get_blob_client(object_key)
            expected_bytes = int(blob.get_blob_properties().size or 0) or None
            if expected_bytes is not None:
                _cloud_download_budget(ctx, expected_bytes, approved_bytes=approved_bytes)
            dest = os.path.join(dest_dir, safe_object_name)
            size_bytes = _save_cloud_chunks(blob.download_blob().chunks(), dest, ctx,
                                            expected_bytes=expected_bytes, approved_bytes=approved_bytes)
            out = {"provider": "azure_blob", "bucket": bucket, "object_key": object_key, "file_path": dest, "metrics": {"size_bytes": size_bytes, "transferred_bytes": size_bytes}}
            return NodeResult(status="success", outputs={out_port: out}, metrics=out["metrics"], summary=f"Downloaded azure://{bucket}/{object_key}")
        blobs = [{"key": b.name, "size": b.size} for b in itertools.islice(
            container.list_blobs(name_starts_with=prefix or None, results_per_page=listing_limit), listing_limit
        )]
        out = {"provider": "azure_blob", "bucket": bucket, "objects": blobs, "metrics": {"object_count": len(blobs)}}
        return NodeResult(status="success", outputs={out_port: out}, metrics=out["metrics"], summary=f"Azure Blob: {len(blobs)} blobs")

    return NodeResult(status="failed", error=f"Unsupported cloud storage provider '{provider}'.")


# ============================================================
# GEOSPATIAL & STREAMING PROTOCOL CONNECTORS
# ============================================================

def _parse_ogc_capabilities_layers(xml_text: str) -> List[Dict[str, str]]:
    layers: List[Dict[str, str]] = []
    try:
        root = ET.fromstring(xml_text)
        for elem in root.iter():
            tag = elem.tag.split("}")[-1]
            if tag in {"Layer", "FeatureType", "CoverageSummary"}:
                name_el = next((c for c in elem if c.tag.split("}")[-1] in {"Name", "Identifier", "CoverageId"} and (c.text or "").strip()), None)
                title_el = next((c for c in elem if c.tag.split("}")[-1] == "Title" and (c.text or "").strip()), None)
                if name_el is not None:
                    layers.append({"id": name_el.text.strip(), "title": (title_el.text.strip() if title_el is not None else name_el.text.strip())})
    except Exception:
        pass
    seen = set()
    uniq = []
    for lyr in layers:
        if lyr["id"] not in seen:
            seen.add(lyr["id"])
            uniq.append(lyr)
    return uniq[:100]


def run_protocol_connector(protocol: str, url: str, config: Dict[str, Any], ctx: ExecutionContext) -> Optional[NodeResult]:
    """Handle specialized geospatial/streaming protocols: STAC, WMS, WFS, WCS, WMTS, OGC API, ArcGIS REST, WebSocket."""
    proto = protocol.lower().strip()
    if proto in {"rest", "custom_api", "private_server", "auto", ""}:
        if url.lower().startswith(("ws://", "wss://")):
            proto = "websocket"
        else:
            return None

    limit = max(1, min(int(config.get("limit") or 25), 500))
    bbox = parse_and_validate_bbox(config.get("bbox")) if config.get("bbox") else None

    if proto == "websocket":
        try:
            import websockets
        except ImportError:
            return NodeResult(status="failed", error="WebSocket connector requires 'websockets' package.")
        max_msgs = max(1, min(int(config.get("ws_max_messages") or 5), 50))
        ws_timeout = max(1.0, min(float(config.get("timeout_seconds") or 8.0), 30.0))

        async def _collect() -> List[Any]:
            collected = []
            async with websockets.connect(url, open_timeout=ws_timeout, close_timeout=2.0) as ws:
                sub = str(config.get("ws_subscribe_message") or "").strip()
                if sub:
                    await ws.send(sub)
                for _ in range(max_msgs):
                    try:
                        msg = await asyncio.wait_for(ws.recv(), timeout=ws_timeout)
                        try:
                            collected.append(json.loads(msg))
                        except Exception:
                            collected.append(msg)
                    except asyncio.TimeoutError:
                        break
            return collected

        msgs = asyncio.run(_collect())
        out = {"protocol": "websocket", "url": url, "messages": msgs, "metrics": {"message_count": len(msgs)}}
        return NodeResult(status="success", outputs={"data": out, "result": out}, metrics=out["metrics"], summary=f"WebSocket: {len(msgs)} messages")

    if proto == "stac":
        base = url.rstrip("/")
        col = str(config.get("collection") or "").strip()
        search_url = base if base.endswith("/search") else f"{base}/search"
        payload: Dict[str, Any] = {"limit": limit}
        if col:
            payload["collections"] = [col]
        if bbox:
            payload["bbox"] = bbox
        if config.get("datetime"):
            payload["datetime"] = str(config["datetime"])
        res = request_json(search_url, method="POST", body=payload, timeout=20.0)
        fc = res.get("data") if isinstance(res.get("data"), dict) else {"type": "FeatureCollection", "features": []}
        feats = fc.get("features") or []
        out = {"protocol": "stac", "geojson": fc, "features": feats, "metrics": {"feature_count": len(feats)}}
        return NodeResult(status="success", outputs={"data": out, "result": out}, preview={"type": "geojson", "geojson": fc}, metrics=out["metrics"], summary=f"STAC: {len(feats)} items")

    if proto == "ogc_api":
        base = url.rstrip("/")
        col = str(config.get("collection") or config.get("layer") or "").strip()
        if col and "/collections/" not in base:
            target = f"{base}/collections/{urllib.parse.quote(col)}/items?limit={limit}"
        elif "/items" in base:
            target = base
        else:
            target = f"{base}/collections"
        if bbox and "/items" in target:
            target += f"&bbox={','.join(str(x) for x in bbox)}"
        res = request_json(target, method="GET", timeout=20.0)
        data = res.get("data") or {}
        if isinstance(data, dict) and isinstance(data.get("features"), list):
            out = {"protocol": "ogc_api", "geojson": data, "features": data["features"], "metrics": {"feature_count": len(data["features"])}}
            return NodeResult(status="success", outputs={"data": out, "result": out}, preview={"type": "geojson", "geojson": data}, metrics=out["metrics"], summary=f"OGC API: {len(data['features'])} features")
        cols = data.get("collections") or [] if isinstance(data, dict) else []
        out = {"protocol": "ogc_api", "collections": cols, "metrics": {"collection_count": len(cols)}}
        return NodeResult(status="success", outputs={"data": out, "result": out}, metrics=out["metrics"], summary=f"OGC API: {len(cols)} collections")

    if proto == "arcgis_rest":
        base = url.rstrip("/")
        if not base.endswith("/query"):
            meta_url = f"{base}?f=json"
            meta = request_json(meta_url, method="GET", timeout=15.0).get("data") or {}
            layer_id = str(config.get("layer") or "").strip()
            if isinstance(meta.get("layers"), list) and meta["layers"]:
                chosen_id = layer_id or str(meta["layers"][0].get("id", 0))
                query_url = f"{base}/{chosen_id}/query"
            else:
                query_url = f"{base}/query"
        else:
            query_url = base
        params = {"where": str(config.get("where") or "1=1"), "outFields": "*", "f": "geojson", "resultRecordCount": str(limit)}
        if bbox:
            params["geometry"] = ",".join(str(x) for x in bbox)
            params["geometryType"] = "esriGeometryEnvelope"
            params["inSR"] = "4326"
            params["spatialRel"] = "esriSpatialRelIntersects"
        full_url = f"{query_url}?{urllib.parse.urlencode(params)}"
        fc = request_json(full_url, method="GET", timeout=25.0).get("data") or {"type": "FeatureCollection", "features": []}
        feats = fc.get("features") or []
        out = {"protocol": "arcgis_rest", "geojson": fc, "features": feats, "metrics": {"feature_count": len(feats)}}
        return NodeResult(status="success", outputs={"data": out, "result": out}, preview={"type": "geojson", "geojson": fc}, metrics=out["metrics"], summary=f"ArcGIS REST: {len(feats)} features")

    if proto == "wfs":
        layer = str(config.get("layer") or config.get("collection") or "").strip()
        if not layer:
            _, _, xml_txt = _http_get_text(f"{url.split('?')[0]}?service=WFS&request=GetCapabilities")
            layers = _parse_ogc_capabilities_layers(xml_txt)
            if not layers:
                return NodeResult(status="failed", error="WFS GetCapabilities returned no FeatureTypes.")
            layer = layers[0]["id"]
        params = {
            "service": "WFS", "version": "2.0.0", "request": "GetFeature",
            "typeNames": layer, "outputFormat": "application/json", "count": str(limit),
        }
        if bbox:
            params["bbox"] = f"{','.join(str(x) for x in bbox)},EPSG:4326"
        fc = request_json(f"{url.split('?')[0]}?{urllib.parse.urlencode(params)}", timeout=25.0).get("data") or {"type": "FeatureCollection", "features": []}
        feats = fc.get("features") or []
        out = {"protocol": "wfs", "layer": layer, "geojson": fc, "features": feats, "metrics": {"feature_count": len(feats)}}
        return NodeResult(status="success", outputs={"data": out, "result": out}, preview={"type": "geojson", "geojson": fc}, metrics=out["metrics"], summary=f"WFS ({layer}): {len(feats)} features")

    if proto in {"wms", "wcs", "wmts"}:
        base = url.split("?")[0]
        svc = proto.upper()
        _, _, xml_txt = _http_get_text(f"{base}?service={svc}&request=GetCapabilities")
        layers = _parse_ogc_capabilities_layers(xml_txt)
        layer = str(config.get("layer") or config.get("collection") or (layers[0]["id"] if layers else "")).strip()
        if proto == "wms" and bbox and layer:
            params = {
                "service": "WMS", "version": "1.1.1", "request": "GetMap",
                "layers": layer, "bbox": ",".join(str(x) for x in bbox),
                "srs": "EPSG:4326", "width": "512", "height": "512", "format": "image/png",
            }
            _, _, img_bytes = _http_get_bytes(f"{base}?{urllib.parse.urlencode(params)}")
            dest = os.path.join(ctx.work_dir, f"wms_{re.sub(r'[^a-zA-Z0-9_]', '_', layer)}.png")
            with open(dest, "wb") as f:
                f.write(img_bytes)
            out = {"protocol": "wms", "layer": layer, "layers": layers, "file_path": dest, "bbox": bbox, "metrics": {"layer_count": len(layers), "image_bytes": len(img_bytes)}}
            return NodeResult(status="success", outputs={"data": out, "result": out}, metrics=out["metrics"], summary=f"WMS GetMap ({layer}): {len(img_bytes)} bytes")
        if proto == "wcs" and bbox and layer:
            params = {
                "service": "WCS", "version": "2.0.1", "request": "GetCoverage",
                "coverageId": layer, "format": "image/tiff",
                "subset": [f"Long({bbox[0]},{bbox[2]})", f"Lat({bbox[1]},{bbox[3]})"],
            }
            _, _, tif_bytes = _http_get_bytes(f"{base}?{urllib.parse.urlencode(params, doseq=True)}")
            dest = os.path.join(ctx.work_dir, f"wcs_{re.sub(r'[^a-zA-Z0-9_]', '_', layer)}.tif")
            with open(dest, "wb") as f:
                f.write(tif_bytes)
            out = {"protocol": "wcs", "layer": layer, "layers": layers, "file_path": dest, "bbox": bbox, "metrics": {"layer_count": len(layers), "coverage_bytes": len(tif_bytes)}}
            return NodeResult(status="success", outputs={"data": out, "result": out}, metrics=out["metrics"], summary=f"WCS Coverage ({layer}): {len(tif_bytes)} bytes")
        out = {"protocol": proto, "layer": layer, "layers": layers, "metrics": {"layer_count": len(layers)}}
        return NodeResult(status="success", outputs={"data": out, "result": out}, metrics=out["metrics"], summary=f"{svc} Capabilities: {len(layers)} layers")

    return None


# ============================================================
# EXTENDED CATALOG PROVIDER CONNECTORS
# ============================================================

def _select_nasa_power_parameters(objective: str, community: str) -> Tuple[List[str], Dict[str, Dict[str, Any]]]:
    """Select NASA POWER variables from its live metadata for the stated objective."""
    objective = str(objective or "").strip()
    if not objective:
        raise ValueError("NASA POWER needs a scientific objective or explicit parameter IDs; no default variable set is applied.")
    community = str(community or "RE").strip().upper()
    temporal = "DAILY"
    catalog_url = "https://power.larc.nasa.gov/api/system/manager/parameters?" + urllib.parse.urlencode({
        "community": community,
        "temporal": temporal,
        "metadata": "true",
        "user": "caldrexa",
    })
    raw_catalog = request_json(catalog_url, timeout=20.0, max_response_bytes=8 * 1024 * 1024).get("data") or {}
    if not isinstance(raw_catalog, dict) or not raw_catalog:
        raise RuntimeError("NASA POWER returned no parameter metadata for this community and temporal level.")

    stop_words = {"and", "for", "the", "with", "from", "daily", "data", "series", "average", "values", "value", "nasa", "power"}
    terms = [term.lower() for term in re.findall(r"[A-Za-z][A-Za-z0-9_-]+", objective) if len(term) > 2 and term.lower() not in stop_words]
    if not terms:
        raise ValueError("NASA POWER could not derive a parameter search from the scientific objective.")

    selected: Dict[str, Dict[str, Any]] = {}
    for term in dict.fromkeys(terms):
        best_key = ""
        best_score = 0
        for key, info in raw_catalog.items():
            if not isinstance(info, dict):
                continue
            name = str(info.get("name") or "").lower()
            aliases = info.get("search_aliases") or ""
            alias_text = " ".join(str(x) for x in aliases) if isinstance(aliases, list) else str(aliases)
            definition = str(info.get("definition") or "").lower()
            if term in name or term in alias_text.lower():
                score = 5
            elif term in definition:
                score = 1
            else:
                continue
            if score > best_score:
                best_key, best_score = str(key), score
        if best_key:
            selected[best_key] = raw_catalog[best_key]
    if not selected:
        raise ValueError(f"NASA POWER parameter metadata has no match for objective: {objective[:160]}")
    return list(selected), selected

def run_extended_catalog_provider(
    source: str,
    collection: str,
    bbox: Optional[List[float]],
    limit: int,
    config: Dict[str, Any],
    ctx: ExecutionContext,
) -> Optional[NodeResult]:
    """Execute extended satellite, GIS/vector, climate/monitoring, and commercial satellite connectors."""

    # --- SATELLITE ---
    if source == "copernicus_dataspace":
        assert bbox is not None
        cdse_alias = {
            "SENTINEL-2": "sentinel-2-l2a",
            "SENTINEL-1": "sentinel-1-grd",
            "SENTINEL-3": "sentinel-3-olci-2-lfr-ntc",
            "SENTINEL-5P": "sentinel-5p-l2-no2-offl",
        }
        col = cdse_alias.get(str(collection or "").upper(), collection or "sentinel-2-l2a")
        payload: Dict[str, Any] = {"bbox": bbox, "limit": limit, "collections": [col]}
        if config.get("datetime"):
            payload["datetime"] = str(config["datetime"])
        gateway_required = bool(ctx.metadata.get("gateway_required")) or os.environ.get("AUTH_MODE", "").strip().lower() == "supabase"
        gateway_session = bool(ctx.metadata.get("gateway_session"))
        if gateway_required and not gateway_session:
            raise RuntimeError("Copernicus Data Space catalog access requires a signed Supabase gateway session.")
        if gateway_session:
            from core.provider_gateway import request_provider
            res = request_provider(ctx.metadata, "copernicus_dataspace", "/stac/search", method="POST", payload=payload)
        else:
            res = request_json("https://catalogue.dataspace.copernicus.eu/stac/search", method="POST", body=payload, timeout=25.0)
        fc = res.get("data") if isinstance(res.get("data"), dict) else {"type": "FeatureCollection", "features": []}
        feats = fc.get("features") or []
        out = {"type": "FeatureCollection", "features": feats, "geojson": fc, "metrics": {"scene_count": len(feats), "feature_count": len(feats)}}
        return NodeResult(status="success", outputs={"data": out}, preview={"type": "geojson", "geojson": fc}, metrics=out["metrics"], summary=f"Copernicus Data Space: {len(feats)} scenes")

    if source == "nasa_earthdata":
        params = {"page_size": str(limit)}
        if collection:
            params["short_name"] = collection
        if bbox:
            params["bounding_box"] = ",".join(str(x) for x in bbox)
        if config.get("keyword"):
            params["keyword"] = str(config["keyword"])
        gateway_required = bool(ctx.metadata.get("gateway_required")) or os.environ.get("AUTH_MODE", "").strip().lower() == "supabase"
        gateway_session = bool(ctx.metadata.get("gateway_session"))
        if gateway_required and not gateway_session:
            raise RuntimeError("NASA Earthdata access requires a signed Supabase gateway session.")
        if gateway_session:
            from core.provider_gateway import request_provider
            data = request_provider(ctx.metadata, "earthdata", "/search/granules.json", query=params)
        else:
            url = f"https://cmr.earthdata.nasa.gov/search/granules.json?{urllib.parse.urlencode(params)}"
            data = request_json(url, timeout=25.0).get("data") or {}
        entries = (data.get("feed") or {}).get("entry") or []
        feats = []
        for e in entries:
            boxes = e.get("boxes") or []
            geom = None
            if boxes:
                parts = [float(x) for x in str(boxes[0]).split()]
                if len(parts) == 4:
                    s, w, n, ea = parts
                    geom = {"type": "Polygon", "coordinates": [[[w, s], [ea, s], [ea, n], [w, n], [w, s]]]}
            if geom is None:
                geom = {"type": "Point", "coordinates": [0.0, 0.0]}
            feats.append({"type": "Feature", "geometry": geom, "properties": {"id": e.get("id"), "title": e.get("title"), "time_start": e.get("time_start"), "source": "nasa_earthdata"}})
        fc = {"type": "FeatureCollection", "features": feats}
        out = {"type": "FeatureCollection", "features": feats, "geojson": fc, "granules": entries, "metrics": {"granule_count": len(entries), "feature_count": len(feats)}}
        return NodeResult(status="success", outputs={"data": out}, preview={"type": "geojson", "geojson": fc}, metrics=out["metrics"], summary=f"NASA Earthdata CMR: {len(entries)} granules")

    if source == "opentopography":
        assert bbox is not None
        gateway_required = bool(ctx.metadata.get("gateway_required")) or os.environ.get("AUTH_MODE", "").strip().lower() == "supabase"
        gateway_session = bool(ctx.metadata.get("gateway_session"))
        if gateway_required and not gateway_session:
            raise RuntimeError("OpenTopography retrieval requires a signed Supabase gateway session.")
        dem_type = collection or "COP30"
        params = {
            "demtype": dem_type,
            "west": bbox[0], "south": bbox[1], "east": bbox[2], "north": bbox[3],
            "outputFormat": "GTiff",
        }
        if gateway_session:
            from core.provider_gateway import request_provider_bytes
            _, _, tif_bytes = request_provider_bytes(
                ctx.metadata, "opentopography", "/API/globaldem",
                query={key: str(value) for key, value in params.items()},
            )
        else:
            api_key = _resolve_credential(config, "OPENTOPOGRAPHY_API_KEY")
            if not api_key:
                return NodeResult(status="failed", error="OPENTOPOGRAPHY_API_KEY is missing. Save it in Secrets Vault to download OpenTopography DEMs.")
            params["API_Key"] = api_key
            _, _, tif_bytes = _http_get_bytes(f"https://portal.opentopography.org/API/globaldem?{urllib.parse.urlencode(params)}", timeout=45.0)
        safe_dem_type = re.sub(r"[^A-Za-z0-9_-]", "_", str(dem_type))[:64] or "COP30"
        dest = os.path.join(ctx.work_dir, f"opentopo_{safe_dem_type}.tif")
        with open(dest, "wb") as f:
            f.write(tif_bytes)
        from core.nodes.engines import raster_layer_from_download
        rl = raster_layer_from_download(dest)
        w, s, e, n = bbox
        fc = {"type": "FeatureCollection", "features": [{"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}, "properties": {"demtype": dem_type, "file_path": dest}}]}
        out = {"type": "FeatureCollection", "features": fc["features"], "geojson": fc, "file_path": dest, "raster_layer": rl, "metrics": {"size_bytes": len(tif_bytes), "feature_count": 1}}
        return NodeResult(status="success", outputs={"data": out}, preview={"type": "geojson", "geojson": fc, "raster_layer": rl}, metrics=out["metrics"], summary=f"OpenTopography {dem_type}: {len(tif_bytes)} bytes")

    if source == "sentinel_hub":
        gateway_required = bool(ctx.metadata.get("gateway_required")) or os.environ.get("AUTH_MODE", "").strip().lower() == "supabase"
        gateway_session = bool(ctx.metadata.get("gateway_session"))
        if gateway_required and not gateway_session:
            raise RuntimeError("Sentinel Hub access requires a signed Supabase gateway session.")
        payload = {"collections": [collection or "sentinel-2-l2a"], "bbox": bbox, "limit": limit}
        if gateway_session:
            from core.provider_gateway import request_provider
            fc = request_provider(
                ctx.metadata, "sentinelhub", "/api/v1/catalog/1.0.0/search", method="POST", payload=payload,
            )
        else:
            cid = _resolve_credential(config, "SENTINEL_HUB_CLIENT_ID")
            csec = _resolve_credential(config, "SENTINEL_HUB_CLIENT_SECRET")
            if not cid or not csec:
                return NodeResult(status="failed", error="SENTINEL_HUB_CLIENT_ID and SENTINEL_HUB_CLIENT_SECRET are required in Secrets Vault.")
            tok_body = urllib.parse.urlencode({"grant_type": "client_credentials", "client_id": cid, "client_secret": csec}).encode("utf-8")
            req = urllib.request.Request("https://services.sentinel-hub.com/auth/realms/main/protocol/openid-connect/token", data=tok_body, headers={"Content-Type": "application/x-www-form-urlencoded"}, method="POST")
            with urllib.request.urlopen(req, timeout=20.0) as resp:
                token = json.loads(resp.read().decode("utf-8")).get("access_token")
            fc = request_json("https://services.sentinel-hub.com/api/v1/catalog/1.0.0/search", method="POST", headers={"Authorization": f"Bearer {token}"}, body=payload).get("data") or {"type": "FeatureCollection", "features": []}
        feats = fc.get("features") or []
        out = {"type": "FeatureCollection", "features": feats, "geojson": fc, "metrics": {"scene_count": len(feats)}}
        return NodeResult(status="success", outputs={"data": out}, preview={"type": "geojson", "geojson": fc}, metrics=out["metrics"], summary=f"Sentinel Hub: {len(feats)} scenes")

    if source == "usgs_earthexplorer":
        if bbox is None:
            raise ValueError("USGS EarthExplorer requires an AOI bounding box.")
        gateway_required = bool(ctx.metadata.get("gateway_required")) or os.environ.get("AUTH_MODE", "").strip().lower() == "supabase"
        gateway_session = bool(ctx.metadata.get("gateway_session"))
        if gateway_required and not gateway_session:
            raise RuntimeError("USGS EarthExplorer access requires a signed Supabase gateway session.")
        search_body = {
            "datasetName": collection or "landsat_ot_c2_l2",
            "maxResults": limit,
            "sceneFilter": {"spatialFilter": {"filterType": "mbr", "lowerLeft": {"latitude": bbox[1], "longitude": bbox[0]}, "upperRight": {"latitude": bbox[3], "longitude": bbox[2]}}},
        }
        if gateway_session:
            from core.provider_gateway import request_provider
            s_res = request_provider(ctx.metadata, "usgs_m2m", "/api/api/json/stable/scene-search", method="POST", payload=search_body)
        else:
            user = _resolve_credential(config, "USGS_M2M_USERNAME")
            tok = _resolve_credential(config, "USGS_M2M_TOKEN")
            if not user or not tok:
                return NodeResult(status="failed", error="USGS_M2M_USERNAME and USGS_M2M_TOKEN are required in Secrets Vault for USGS EarthExplorer.")
            login_res = request_json("https://m2m.cr.usgs.gov/api/api/json/stable/login-token", method="POST", body={"username": user, "token": tok}).get("data") or {}
            api_key = login_res.get("data")
            if not api_key:
                return NodeResult(status="failed", error="USGS EarthExplorer M2M authentication failed.")
            s_res = request_json("https://m2m.cr.usgs.gov/api/api/json/stable/scene-search", method="POST", headers={"X-Auth-Token": api_key}, body=search_body).get("data") or {}
        results = (s_res.get("data") or {}).get("results") or []
        feats = []
        for item in results:
            sb = item.get("spatialBounds") or {}
            coords = sb.get("coordinates")
            if coords:
                feats.append({"type": "Feature", "geometry": {"type": "Polygon", "coordinates": coords}, "properties": {"entityId": item.get("entityId"), "displayId": item.get("displayId")}})
        fc = {"type": "FeatureCollection", "features": feats}
        out = {"type": "FeatureCollection", "features": feats, "geojson": fc, "metrics": {"scene_count": len(results)}}
        return NodeResult(status="success", outputs={"data": out}, preview={"type": "geojson", "geojson": fc}, metrics=out["metrics"], summary=f"USGS EarthExplorer: {len(results)} scenes")

    # --- GIS & VECTOR ---
    if source == "overture_maps":
        cat = request_json("https://stac.overturemaps.org/catalog.json", timeout=20.0).get("data") or {}
        links = [lk for lk in (cat.get("links") or []) if lk.get("rel") == "child"]
        col_low = (collection or "").lower()
        if col_low:
            links = [lk for lk in links if col_low in str(lk.get("href") or "").lower() or col_low in str(lk.get("title") or "").lower()] or links
        out = {"catalog": cat.get("id", "Overture Maps"), "collections": links[:limit], "metrics": {"collection_count": len(links)}}
        return NodeResult(status="success", outputs={"data": out}, metrics=out["metrics"], summary=f"Overture Maps: {len(links)} themes discovered")

    if source == "geoboundaries":
        iso3 = str(config.get("iso3") or "").strip().upper()
        if not iso3:
            place = str(config.get("place_name") or "").strip()
            if place:
                # Resolve ISO3 / country code via Nominatim if a place name was given
                nom = request_json(f"https://nominatim.openstreetmap.org/search?{urllib.parse.urlencode({'q': place, 'format': 'json', 'addressdetails': 1, 'limit': 1})}", timeout=15.0).get("data") or []
                cc = ((nom[0].get("address") or {}).get("country_code") or "").upper() if isinstance(nom, list) and nom else ""
                if len(cc) == 2:
                    rc = request_json(f"https://restcountries.com/v3.1/alpha/{cc}?fields=cca3", timeout=10.0).get("data") or {}
                    iso3 = str(rc.get("cca3") or "").upper()
        iso_part = iso3 or "ALL"
        adm = collection if collection in {"ADM0", "ADM1", "ADM2"} else "ADM0"
        meta = request_json(f"https://www.geoboundaries.org/api/current/gbOpen/{iso_part}/{adm}/", timeout=20.0).get("data")
        items = meta if isinstance(meta, list) else ([meta] if isinstance(meta, dict) else [])
        fc = {"type": "FeatureCollection", "features": []}
        if iso3 and items and items[0].get("simplifiedGeometryGeoJSON"):
            gj = request_json(items[0]["simplifiedGeometryGeoJSON"], timeout=25.0).get("data")
            if isinstance(gj, dict) and gj.get("features"):
                fc = gj
        feats = fc.get("features") or []
        out = {"type": "FeatureCollection", "features": feats, "geojson": fc, "datasets": items[:limit], "metrics": {"feature_count": len(feats), "dataset_count": len(items)}}
        return NodeResult(status="success", outputs={"data": out}, preview={"type": "geojson", "geojson": fc} if feats else None, metrics=out["metrics"], summary=f"geoBoundaries ({iso_part}/{adm}): {len(feats) or len(items)} records")

    if source == "natural_earth":
        col_map = {
            "admin_0_countries": "ne_110m_admin_0_countries.geojson",
            "populated_places": "ne_110m_populated_places_simple.geojson",
            "coastline": "ne_110m_coastline.geojson",
            "rivers_lake_centerlines": "ne_110m_rivers_lake_centerlines.geojson",
            "lakes": "ne_110m_lakes.geojson",
        }
        rel = col_map.get(collection or "admin_0_countries", col_map["admin_0_countries"])
        url = f"https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/{rel}"
        fc = request_json(url, timeout=25.0, max_response_bytes=25 * 1024 * 1024).get("data") or {"type": "FeatureCollection", "features": []}
        feats = (fc.get("features") or [])[:limit]
        fc_out = {"type": "FeatureCollection", "features": feats}
        out = {"type": "FeatureCollection", "features": feats, "geojson": fc_out, "metrics": {"feature_count": len(feats)}}
        return NodeResult(status="success", outputs={"data": out}, preview={"type": "geojson", "geojson": fc_out}, metrics=out["metrics"], summary=f"Natural Earth ({collection or 'admin_0_countries'}): {len(feats)} features")

    if source == "hydrosheds":
        assert bbox is not None
        svc_url = "https://services5.arcgis.com/8823532531154829/arcgis/rest/services/HydroBASINS_lev06/FeatureServer/0"
        return run_protocol_connector("arcgis_rest", svc_url, {**config, "limit": limit}, ctx)

    if source == "worldpop":
        col = collection if collection in {"pop", "agesex", "urban_change"} else "pop"
        data = request_json(f"https://www.worldpop.org/rest/data/{col}", timeout=20.0).get("data") or {}
        records = (data.get("data") or [])[:limit]
        out = {"datasets": records, "metrics": {"dataset_count": len(records)}}
        return NodeResult(status="success", outputs={"data": out}, metrics=out["metrics"], summary=f"WorldPop ({col}): {len(records)} datasets")

    if source == "geofabrik":
        fc = request_json("https://download.geofabrik.de/index-v1.json", timeout=25.0, max_response_bytes=25 * 1024 * 1024).get("data") or {"type": "FeatureCollection", "features": []}
        feats = fc.get("features") or []
        place = str(config.get("place_name") or "").strip().lower()
        if place:
            feats = [f for f in feats if place in json.dumps(f.get("properties") or {}).lower()]
        elif collection and collection != "all":
            feats = [f for f in feats if collection.lower() in str((f.get("properties") or {}).get("id") or "").lower() or collection.lower() in str((f.get("properties") or {}).get("parent") or "").lower()]
        feats = feats[:limit]
        fc_out = {"type": "FeatureCollection", "features": feats}
        out = {"type": "FeatureCollection", "features": feats, "geojson": fc_out, "metrics": {"extract_count": len(feats), "feature_count": len(feats)}}
        return NodeResult(status="success", outputs={"data": out}, preview={"type": "geojson", "geojson": fc_out}, metrics=out["metrics"], summary=f"Geofabrik: {len(feats)} extracts")

    # --- CLIMATE & MONITORING ---
    if source == "nasa_firms":
        gateway_required = bool(ctx.metadata.get("gateway_required")) or os.environ.get("AUTH_MODE", "").strip().lower() == "supabase"
        gateway_session = bool(ctx.metadata.get("gateway_session"))
        if gateway_required and not gateway_session:
            raise RuntimeError("NASA FIRMS access requires a signed Supabase gateway session.")
        area = ",".join(str(x) for x in bbox) if bbox else "world"
        days = max(1, min(int(config.get("days") or 1), 10))
        src_col = collection or "VIIRS_SNPP_NRT"
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(src_col)):
            raise ValueError("NASA FIRMS source must be a valid collection identifier.")
        if gateway_session:
            from core.provider_gateway import request_provider_bytes
            safe_area = urllib.parse.quote(area, safe=",")
            path = f"/api/area/csv/__CALDREXA_CREDENTIAL__/{urllib.parse.quote(str(src_col), safe='')}/{safe_area}/{days}"
            _, _, csv_bytes = request_provider_bytes(ctx.metadata, "nasa_firms", path)
            csv_txt = csv_bytes.decode("utf-8-sig", errors="replace")
        else:
            map_key = _resolve_credential(config, "NASA_FIRMS_MAP_KEY")
            if not map_key:
                return NodeResult(status="failed", error="NASA_FIRMS_MAP_KEY is missing. Save your free FIRMS MAP_KEY in Secrets Vault.")
            _, _, csv_txt = _http_get_text(f"https://firms.modaps.eosdis.nasa.gov/api/area/csv/{map_key}/{src_col}/{area}/{days}", timeout=25.0)
        reader = csv.DictReader(io.StringIO(csv_txt))
        csv_fields = {str(field or "").strip().lower() for field in (reader.fieldnames or [])}
        if not {"latitude", "longitude"}.issubset(csv_fields):
            raise RuntimeError("NASA FIRMS returned an unexpected response instead of its detection CSV schema.")
        feats = []
        for row in reader:
            try:
                lat, lon = float(row["latitude"]), float(row["longitude"])
                feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]}, "properties": row})
                if len(feats) >= limit:
                    break
            except Exception:
                continue
        fc = {"type": "FeatureCollection", "features": feats}
        out = {"type": "FeatureCollection", "features": feats, "geojson": fc, "metrics": {"fire_count": len(feats), "feature_count": len(feats)}}
        return NodeResult(status="success", outputs={"data": out}, preview={"type": "geojson", "geojson": fc}, metrics=out["metrics"], summary=f"NASA FIRMS ({src_col}): {len(feats)} fire detections")

    if source == "ecmwf":
        _, _, listing = _http_get_text("https://data.ecmwf.int/forecasts/", timeout=20.0)
        dates = sorted(set(re.findall(r"(\d{8})/", listing)), reverse=True)[:limit]
        out = {"provider": "ecmwf", "available_forecast_dates": dates, "base_url": "https://data.ecmwf.int/forecasts/", "metrics": {"date_count": len(dates)}}
        return NodeResult(status="success", outputs={"data": out}, metrics=out["metrics"], summary=f"ECMWF Open Data: {len(dates)} forecast runs available")

    if source == "noaa":
        if collection == "point_forecast" and bbox:
            clat = (bbox[1] + bbox[3]) / 2.0
            clon = (bbox[0] + bbox[2]) / 2.0
            pts = request_json(f"https://api.weather.gov/points/{clat:.4f},{clon:.4f}", timeout=20.0).get("data") or {}
            fc_url = ((pts.get("properties") or {}).get("forecast") or "").strip()
            forecast = request_json(fc_url, timeout=20.0).get("data") if fc_url else {}
            out = {"point": pts, "forecast": forecast, "metrics": {"period_count": len(((forecast or {}).get("properties") or {}).get("periods") or [])}}
            return NodeResult(status="success", outputs={"data": out}, metrics=out["metrics"], summary=f"NOAA Point Forecast: {out['metrics']['period_count']} periods")
        url = "https://api.weather.gov/alerts/active"
        if bbox:
            clat, clon = (bbox[1] + bbox[3]) / 2.0, (bbox[0] + bbox[2]) / 2.0
            url = f"https://api.weather.gov/alerts/active?point={clat:.4f},{clon:.4f}"
        fc = request_json(url, timeout=20.0).get("data") or {"type": "FeatureCollection", "features": []}
        feats = (fc.get("features") or [])[:limit]
        fc_out = {"type": "FeatureCollection", "features": feats}
        out = {"type": "FeatureCollection", "features": feats, "geojson": fc_out, "metrics": {"alert_count": len(feats), "feature_count": len(feats)}}
        return NodeResult(status="success", outputs={"data": out}, preview={"type": "geojson", "geojson": fc_out}, metrics=out["metrics"], summary=f"NOAA Active Alerts: {len(feats)} events")

    if source == "openaq":
        gateway_session = bool(ctx.metadata.get("gateway_session"))
        gateway_required = bool(ctx.metadata.get("gateway_required")) or os.environ.get("AUTH_MODE", "").strip().lower() == "supabase"
        if gateway_required and not gateway_session:
            raise RuntimeError("OpenAQ access requires a signed Supabase session and provider gateway context.")
        api_key = _resolve_credential(config, "OPENAQ_API_KEY") if not gateway_session else ""
        if not api_key and not gateway_session:
            return NodeResult(status="failed", error="OPENAQ_API_KEY is required for OpenAQ v3 API. Save it in Secrets Vault.")
        params = {"limit": str(limit)}
        if bbox:
            params["bbox"] = ",".join(str(x) for x in bbox)
        if ctx.metadata.get("gateway_session"):
            from core.provider_gateway import request_provider
            data = request_provider(
                ctx.metadata, "openaq", "/v3/locations", query=params, credential=api_key or None,
            )
        else:
            data = request_json(f"https://api.openaq.org/v3/locations?{urllib.parse.urlencode(params)}", headers={"X-API-Key": api_key}, timeout=20.0).get("data") or {}
        results = data.get("results") or []
        feats = []
        for loc in results:
            c = loc.get("coordinates") or {}
            if c.get("latitude") is not None and c.get("longitude") is not None:
                feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [c["longitude"], c["latitude"]]}, "properties": {"id": loc.get("id"), "name": loc.get("name"), "locality": loc.get("locality")}})
        fc = {"type": "FeatureCollection", "features": feats}
        out = {"type": "FeatureCollection", "features": feats, "geojson": fc, "metrics": {"station_count": len(feats)}}
        return NodeResult(status="success", outputs={"data": out}, preview={"type": "geojson", "geojson": fc}, metrics=out["metrics"], summary=f"OpenAQ: {len(feats)} stations")

    if source == "nasa_power":
        assert bbox is not None
        clat = (bbox[1] + bbox[3]) / 2.0
        clon = (bbox[0] + bbox[2]) / 2.0
        requested_parameters = config.get("parameters")
        selection_metadata: Dict[str, Any] = {}
        if isinstance(requested_parameters, (list, tuple)):
            parameter_ids = [str(value).strip() for value in requested_parameters if str(value).strip()]
        elif requested_parameters:
            parameter_ids = [value.strip() for value in str(requested_parameters).split(",") if value.strip()]
        else:
            community = str(config.get("community") or collection or "RE").strip().upper()
            parameter_ids, selected_metadata = _select_nasa_power_parameters(
                str(config.get("objective") or config.get("intent") or config.get("query") or ""),
                community,
            )
            selection_metadata = {
                "objective": str(config.get("objective") or config.get("intent") or config.get("query") or "").strip(),
                "community": community,
                "temporal": "DAILY",
                "method": "live_nasa_power_parameter_metadata",
                "selected": selected_metadata,
            }
        if not parameter_ids:
            raise ValueError("NASA POWER requires at least one parameter ID or a scientific objective.")
        if not selection_metadata:
            selection_metadata = {
                "method": "explicit_parameter_ids",
                "selected_ids": parameter_ids,
            }
        params_str = ",".join(parameter_ids)
        community = str(config.get("community") or collection or "RE").strip().upper()

        def _normalize_power_date(value: Any, field: str, fallback: str) -> str:
            raw = str(value or "").strip()
            if not raw:
                return fallback
            for date_format in ("%Y%m%d", "%Y-%m-%d"):
                try:
                    return time.strftime("%Y%m%d", time.strptime(raw, date_format))
                except ValueError:
                    pass
            raise ValueError(f"NASA POWER {field} must be YYYY-MM-DD or YYYYMMDD.")

        end_d = _normalize_power_date(config.get("end") or config.get("end_date"), "end date", time.strftime("%Y%m%d", time.gmtime(time.time() - 86400 * 3)))
        start_d = _normalize_power_date(config.get("start") or config.get("start_date"), "start date", time.strftime("%Y%m%d", time.gmtime(time.time() - 86400 * 10)))
        if start_d > end_d:
            raise ValueError("NASA POWER start date must not be after the end date.")
        selection_metadata.update({
            "community": community,
            "temporal": "DAILY",
            "start_date": start_d,
            "end_date": end_d,
        })
        url = (
            f"https://power.larc.nasa.gov/api/temporal/daily/point?"
            f"parameters={urllib.parse.quote(params_str)}&community={urllib.parse.quote(community)}"
            f"&longitude={clon:.4f}&latitude={clat:.4f}&start={start_d}&end={end_d}&format=JSON"
        )
        data = request_json(url, timeout=25.0).get("data") or {}
        props_param = (data.get("properties") or {}).get("parameter") or {}
        first_p = next(iter(props_param.values()), {})
        dates = sorted(first_p.keys())
        chart = {"label": next(iter(props_param.keys()), "T2M"), "labels": dates, "values": [first_p[d] for d in dates]} if dates else None
        fc = {"type": "FeatureCollection", "features": [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [clon, clat]}, "properties": {"source": "nasa_power", "parameters": list(props_param.keys())}}]}
        metrics = {"parameter_count": len(props_param), "day_count": len(dates), "feature_count": 1}
        out = {
            "type": "FeatureCollection",
            "features": fc["features"],
            "geojson": fc,
            "parameters": props_param,
            "parameter_selection": selection_metadata,
            "retrieval_metadata": {
                "provider": "NASA POWER",
                "community": community,
                "temporal": "DAILY",
                "start_date": start_d,
                "end_date": end_d,
                "parameter_ids": parameter_ids,
            },
            "chart": chart,
            "metrics": metrics,
        }
        return NodeResult(status="success", outputs={"data": out}, preview={"type": "geojson", "geojson": fc}, metrics=metrics, summary=f"NASA POWER: {len(props_param)} climate variables ({len(dates)} days)")

    # --- COMMERCIAL SATELLITE PROVIDERS (Credential-gated) ---
    commercial_specs = {
        "planet": ("PLANET_API_KEY", "https://api.planet.com/data/v1/quick-search", "POST"),
        "maxar": ("MAXAR_API_KEY", "https://api.maxar.com/discovery/v1/search", "GET"),
        "airbus": ("AIRBUS_API_KEY", "https://search.foundation.api.oneatlas.airbus.com/api/v2/opensearch", "GET"),
        "iceye": ("ICEYE_OAUTH_CREDENTIALS", "https://platform.iceye.com/api/catalog/v1/items", "GET"),
        "capella_space": ("CAPELLA_API_KEY", "https://api.capellaspace.com/catalog/search", "POST"),
        "blacksky": ("BLACKSKY_API_KEY", "https://api.blacksky.com/v1/catalog/search", "POST"),
    }
    if source in commercial_specs:
        secret_key, endpoint, method = commercial_specs[source]
        gateway_required = bool(ctx.metadata.get("gateway_required")) or os.environ.get("AUTH_MODE", "").strip().lower() == "supabase"
        gateway_session = bool(ctx.metadata.get("gateway_session"))
        if gateway_required and not gateway_session:
            raise RuntimeError(f"Commercial provider '{source}' requires a signed Supabase gateway session.")
        if gateway_required and source not in {"planet", "maxar", "airbus", "iceye", "capella_space"}:
            raise RuntimeError(f"Commercial provider '{source}' is not enabled on the authenticated gateway yet; direct credential use is disabled.")
        if source == "planet" and gateway_session:
            w, s, e, n = bbox
            body = {
                "item_types": [collection or "PSScene"],
                "filter": {"type": "GeometryFilter", "field_name": "geometry", "config": {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]] }},
            }
            from core.provider_gateway import request_provider
            res = request_provider(ctx.metadata, "planet", "/data/v1/quick-search", method="POST", payload=body)
            feats = res.get("features") or []
            fc = {"type": "FeatureCollection", "features": feats[:limit]}
            out = {"type": "FeatureCollection", "features": fc["features"], "geojson": fc, "metrics": {"scene_count": len(fc["features"])}}
            return NodeResult(status="success", outputs={"data": out}, preview={"type": "geojson", "geojson": fc}, metrics=out["metrics"], summary=f"planet: {len(fc['features'])} commercial scenes via authenticated gateway")
        if gateway_required:
            from core.provider_gateway import request_provider
            if source == "maxar":
                params = {"bbox": ",".join(str(v) for v in bbox), "limit": str(limit)}
                if collection:
                    params["collections"] = collection
                res = request_provider(ctx.metadata, "maxar", "/discovery/v1/search", query=params)
            elif source == "iceye":
                params = {"bbox": ",".join(str(v) for v in bbox), "limit": str(limit)}
                if collection:
                    params["collections"] = collection
                res = request_provider(ctx.metadata, "iceye", "/api/catalog/v1/items", query=params)
            elif source == "airbus":
                params = {"bbox": ",".join(str(v) for v in bbox), "itemsPerPage": str(limit), "startPage": "1", "workspace": "public"}
                constellation = {"pneo": "PNEO", "phr": "PHR", "spot": "SPOT"}.get(str(collection or "").lower())
                if constellation:
                    params["constellation"] = constellation
                res = request_provider(ctx.metadata, "airbus", "/api/v2/opensearch", query=params)
            else:
                payload = {"bbox": bbox, "limit": limit}
                if collection:
                    payload["collections"] = [collection]
                res = request_provider(ctx.metadata, "capella_space", "/catalog/search", method="POST", payload=payload)
            feats = res.get("features") or res.get("data") or []
            if not isinstance(feats, list):
                feats = []
            fc = {"type": "FeatureCollection", "features": feats[:limit]}
            out = {"type": "FeatureCollection", "features": fc["features"], "geojson": fc, "metrics": {"scene_count": len(fc["features"])}}
            return NodeResult(status="success", outputs={"data": out}, preview={"type": "geojson", "geojson": fc}, metrics=out["metrics"], summary=f"{source}: {len(fc['features'])} commercial scenes via authenticated gateway")
        token = _resolve_credential(config, secret_key)
        if not token:
            return NodeResult(
                status="failed",
                error=f"{secret_key} is required to query commercial provider '{source}'. Add your authorized credential in Secrets Vault.",
            )
        headers = {"Authorization": f"api-key {token}" if source == "planet" else f"Bearer {token}"}
        if source == "airbus":
            try:
                token_result = request_json(
                    "https://authenticate.foundation.api.oneatlas.airbus.com/auth/realms/IDP/protocol/openid-connect/token",
                    method="POST", headers={"Cache-Control": "no-cache", "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
                    body=urllib.parse.urlencode({"apikey": token, "grant_type": "api_key", "client_id": "IDP"}),
                    timeout=15.0, retries=0, max_response_bytes=32_768,
                ).get("data") or {}
                access_token = token_result.get("access_token") if isinstance(token_result, dict) else None
                if not access_token:
                    raise RuntimeError("Airbus OneAtlas authentication returned no access token")
                headers = {"Authorization": f"Bearer {access_token}"}
            except Exception as exc:
                return NodeResult(status="failed", error=f"Airbus OneAtlas authentication failed: {str(exc)[:200]}")
        if source == "iceye":
            try:
                iceye_credentials = json.loads(token)
                client_id = str(iceye_credentials.get("client_id") or "")
                client_secret = str(iceye_credentials.get("client_secret") or "")
                token_url = str(iceye_credentials.get("token_url") or "")
                if not (client_id and client_secret and token_url):
                    raise ValueError
                encoded = base64.b64encode(f"{client_id}:{client_secret}".encode("utf-8")).decode("ascii")
                token_result = request_json(
                    token_url, method="POST",
                    headers={"Authorization": f"Basic {encoded}", "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
                    body="grant_type=client_credentials", timeout=15.0, retries=0, max_response_bytes=32_768,
                ).get("data") or {}
                access_token = token_result.get("access_token") if isinstance(token_result, dict) else None
                if not access_token:
                    raise RuntimeError("ICEYE OAuth token response did not include an access token")
                headers = {"Authorization": f"Bearer {access_token}"}
            except Exception as exc:
                return NodeResult(status="failed", error=f"ICEYE OAuth authentication failed: {str(exc)[:200]}")
        body = None
        if method == "POST":
            if source == "planet":
                w, s, e, n = bbox
                body = {
                    "item_types": [collection or "PSScene"],
                    "filter": {"type": "GeometryFilter", "field_name": "geometry", "config": {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}},
                }
            else:
                body = {"bbox": bbox, "collections": [collection] if collection else None, "limit": limit}
        if source == "airbus":
            params = {"bbox": ",".join(str(v) for v in bbox), "itemsPerPage": str(limit), "startPage": "1", "workspace": "public"}
            constellation = {"pneo": "PNEO", "phr": "PHR", "spot": "SPOT"}.get(str(collection or "").lower())
            if constellation:
                params["constellation"] = constellation
            endpoint = f"{endpoint}?{urllib.parse.urlencode(params)}"
        res = request_json(endpoint, method=method, headers=headers, body=body, timeout=25.0).get("data") or {}
        feats = res.get("features") or res.get("data") or []
        fc = {"type": "FeatureCollection", "features": feats[:limit]}
        out = {"type": "FeatureCollection", "features": fc["features"], "geojson": fc, "metrics": {"scene_count": len(fc["features"])}}
        return NodeResult(status="success", outputs={"data": out}, preview={"type": "geojson", "geojson": fc}, metrics=out["metrics"], summary=f"{source}: {len(fc['features'])} commercial scenes")

    return None


# ============================================================
# AUTONOMOUS DISCOVERY, COLLECTION DISCOVERY & SCHEMA INSPECTION
# ============================================================

class UniversalDataEngine:
    """Facade exposing autonomous discovery, collection discovery, schema inspection, band selection, and protocol detection."""

    def __init__(self) -> None:
        self.registry = DataSourceRegistry()

    def discover_sources(self, intent: str, top_k: int = 6) -> Dict[str, Any]:
        ranked = self.registry.select_sources_for_intent(intent, top_k=top_k)
        return {
            "intent": intent,
            "recommended_sources": ranked,
            "total_catalog_providers": len(self.registry.discover_catalog_sources()),
        }

    def detect_protocol(self, url: str) -> Dict[str, Any]:
        u = (url or "").strip()
        low = u.lower()
        if low.startswith(("ws://", "wss://")):
            return {"url": u, "protocol": "websocket", "detected": True}
        if "service=wms" in low:
            return {"url": u, "protocol": "wms", "detected": True}
        if "service=wfs" in low:
            return {"url": u, "protocol": "wfs", "detected": True}
        if "service=wcs" in low:
            return {"url": u, "protocol": "wcs", "detected": True}
        if "service=wmts" in low:
            return {"url": u, "protocol": "wmts", "detected": True}
        if "mapserver" in low or "featureserver" in low:
            return {"url": u, "protocol": "arcgis_rest", "detected": True}
        try:
            probe = request_json(u, timeout=10.0, retries=1, max_response_bytes=512 * 1024).get("data")
            if isinstance(probe, dict):
                if probe.get("stac_version"):
                    return {"url": u, "protocol": "stac", "stac_version": probe.get("stac_version"), "detected": True}
                if isinstance(probe.get("collections"), list) and any(isinstance(lk, dict) and lk.get("rel") in {"self", "data"} for lk in (probe.get("links") or [])):
                    return {"url": u, "protocol": "ogc_api", "detected": True}
                if "layers" in probe or "mapName" in probe or "serviceDescription" in probe:
                    return {"url": u, "protocol": "arcgis_rest", "detected": True}
        except Exception:
            pass
        return {"url": u, "protocol": "rest", "detected": True}

    def discover_collections(self, source_or_url: str, protocol: str = "auto", config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        cfg = dict(config or {})
        src = (source_or_url or "").strip()
        cap = self.registry.get_capability(src)
        if cap:
            live_cols: List[Any] = list(cap.get("collections") or [])
            try:
                if src == "planetary_computer":
                    d = request_json("https://planetarycomputer.microsoft.com/api/stac/v1/collections", timeout=12.0).get("data") or {}
                    live_cols = [c.get("id") for c in (d.get("collections") or []) if c.get("id")][:60]
                elif src == "aws_earth_search":
                    d = request_json("https://earth-search.aws.element84.com/v1/collections", timeout=12.0).get("data") or {}
                    live_cols = [c.get("id") for c in (d.get("collections") or []) if c.get("id")][:60]
                elif src == "copernicus_dataspace":
                    d = request_json("https://catalogue.dataspace.copernicus.eu/stac/collections", timeout=12.0).get("data") or {}
                    live_cols = [c.get("id") for c in (d.get("collections") or []) if c.get("id")][:60]
                elif src == "overture_maps":
                    d = request_json("https://stac.overturemaps.org/catalog.json", timeout=12.0).get("data") or {}
                    live_cols = [lk.get("title") or lk.get("href") for lk in (d.get("links") or []) if lk.get("rel") == "child"]
            except Exception:
                pass
            return {"source": src, "collections": live_cols, "spatial_mode": cap.get("spatial_mode"), "credential_status": self.registry.credential_status(src)}

        if src.startswith(("http://", "https://")):
            proto = protocol if protocol != "auto" else self.detect_protocol(src)["protocol"]
            if proto in {"stac", "ogc_api"}:
                base = src.rstrip("/")
                d = request_json(f"{base}/collections" if not base.endswith("/collections") else base, timeout=15.0).get("data") or {}
                cols = [c.get("id") for c in (d.get("collections") or []) if c.get("id")]
                return {"url": src, "protocol": proto, "collections": cols}
            if proto in {"wms", "wfs", "wcs", "wmts"}:
                _, _, xml_txt = _http_get_text(f"{src.split('?')[0]}?service={proto.upper()}&request=GetCapabilities", timeout=15.0)
                return {"url": src, "protocol": proto, "collections": _parse_ogc_capabilities_layers(xml_txt)}
            if proto == "arcgis_rest":
                d = request_json(f"{src.rstrip('/')}?f=json", timeout=15.0).get("data") or {}
                return {"url": src, "protocol": proto, "collections": d.get("layers") or []}
        return {"source": src, "collections": []}

    def inspect_schema(self, config: Dict[str, Any]) -> Dict[str, Any]:
        adapter = self.registry.infer_adapter(config)
        if adapter == "local":
            fp = str(config.get("file_path") or "").strip()
            if not fp or not os.path.exists(fp):
                return {"valid": False, "error": f"File not found: {fp}"}
            ext = os.path.splitext(fp)[1].lower()
            if ext in {".tif", ".tiff", ".img", ".jp2", ".vrt"}:
                from core.raster_renderer import inspect_raster_lightweight
                info = inspect_raster_lightweight(fp)
                return {"adapter": "local", "format": "raster", "schema": info["raster_meta"]}
            if ext in {".geojson", ".json"}:
                with open(fp, "r", encoding="utf-8") as f:
                    gj = json.load(f)
                feats = gj.get("features") or []
                props = list((feats[0].get("properties") or {}).keys()) if feats else []
                return {"adapter": "local", "format": "geojson", "feature_count": len(feats), "fields": props}
            if ext in {".csv", ".tsv"}:
                with open(fp, "r", encoding="utf-8", errors="replace") as f:
                    reader = csv.reader(f, delimiter="\t" if ext == ".tsv" else ",")
                    header = next(reader, [])
                return {"adapter": "local", "format": ext.lstrip("."), "fields": header}
            return {"adapter": "local", "format": ext.lstrip("."), "file_path": fp, "size_bytes": os.path.getsize(fp)}

        if adapter == "catalog":
            src = str(config.get("source") or "").strip()
            col = str(config.get("collection") or "").strip()
            cap = self.registry.get_capability(src, col)
            return {
                "adapter": "catalog",
                "source": src,
                "collection": col,
                "capability": cap,
                "credential_status": self.registry.credential_status(src),
                "validation": self.registry.validate_config(config, strict_runtime=False),
            }

        if adapter == "api":
            url = str(config.get("url") or "").strip()
            det = self.detect_protocol(url) if url else {}
            return {"adapter": "api", **det, "validation": self.registry.validate_config(config, strict_runtime=False)}

        return {"adapter": adapter, "validation": self.registry.validate_config(config, strict_runtime=False)}
