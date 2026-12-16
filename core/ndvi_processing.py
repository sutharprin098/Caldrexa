"""Real Sentinel-2 NDVI processing for pipeline Python nodes.

This module intentionally works from verified local raster artifacts.  It does
not derive NDVI from STAC metadata or thumbnail imagery.  B04 and B08 are
aligned onto the B04 grid, the optional Sentinel-2 SCL mask is reprojected to
that same grid, and the result retains the source CRS and native resolution.
"""

from __future__ import annotations

import json
import hashlib
import os
import re
import time
from typing import Any, Dict, Optional, Tuple


def _asset_path(value: Any) -> Optional[str]:
    if isinstance(value, dict):
        path = value.get("path") or value.get("file_path")
        if path and os.path.exists(str(path)):
            return str(path)
    if isinstance(value, str) and os.path.exists(value):
        return value
    return None


def _normalise_assets(data: Dict[str, Any]) -> Dict[str, str]:
    assets: Dict[str, str] = {}
    for key, value in (data.get("raster_assets") or {}).items():
        path = _asset_path(value)
        if path:
            assets[str(key).upper()] = path
    for value in data.get("downloaded_assets") or []:
        if not isinstance(value, dict):
            continue
        key = str(value.get("asset_key") or "").upper()
        path = _asset_path(value)
        if key and path:
            assets[key] = path
    primary = data.get("downloaded_asset")
    if isinstance(primary, dict):
        key = str(primary.get("asset_key") or "").upper()
        path = _asset_path(primary)
        if key and path:
            assets[key] = path
    return assets


def _bbox_from_data(data: Dict[str, Any], config: Dict[str, Any]) -> Optional[Tuple[float, float, float, float]]:
    raw = config.get("bbox") or data.get("bbox")
    if isinstance(raw, str):
        try:
            raw = [float(v.strip()) for v in raw.split(",")]
        except ValueError:
            raw = None
    if isinstance(raw, (list, tuple)) and len(raw) == 4:
        values = tuple(float(v) for v in raw)
        if values[0] < values[2] and values[1] < values[3]:
            return values  # WGS84 order: min_lon, min_lat, max_lon, max_lat
    return None


def _safe_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("._")[:120] or "ndvi"


def _raster_descriptor(path: str, project_id: str, metadata: Dict[str, Any]) -> Dict[str, Any]:
    import urllib.parse
    import rasterio
    from rasterio.warp import transform_bounds

    with rasterio.open(path) as raster:
        if not raster.crs:
            raise ValueError(f"NDVI output has no CRS: {os.path.basename(path)}")
        native_bounds = tuple(float(v) for v in raster.bounds)
        bounds = transform_bounds(raster.crs, "EPSG:4326", *native_bounds, densify_pts=21)
        q_path = urllib.parse.quote(path, safe="")
        return {
            "type": "raster",
            "url": f"/api/raster/preview?path={q_path}&band=1&cmap=rdylgn&max_dim=1024",
            "tile_url": f"/api/raster/tiles/{{z}}/{{x}}/{{y}}.png?path={q_path}&band=1&cmap=rdylgn",
            "bounds": [[bounds[0], bounds[1]], [bounds[2], bounds[3]]],
            "bounds_4326": list(bounds),
            "native_bounds": list(native_bounds),
            "width": int(raster.width),
            "height": int(raster.height),
            "bands": int(raster.count),
            "crs": str(raster.crs),
            "resolution": [abs(float(v)) for v in raster.res[:2]],
            "filename": os.path.basename(path),
            "file_size_mb": round(os.path.getsize(path) / (1024 * 1024), 2),
            "file_url": f"/api/data/file/{project_id}/{metadata.get('asset_id', '')}" if metadata.get("asset_id") else None,
            "asset_key": "NDVI",
            "verified": True,
            "acquisition_date": metadata.get("acquisition_date"),
            "source_url": metadata.get("source_url"),
        }


def calculate_ndvi(data: Dict[str, Any], config: Dict[str, Any], ctx: Any) -> Dict[str, Any]:
    """Calculate NDVI from verified Sentinel-2 B04/B08 rasters."""
    import numpy as np
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.transform import array_bounds
    from rasterio.warp import reproject, transform_bounds
    from rasterio.windows import Window, from_bounds, intersection

    assets = _normalise_assets(data)
    missing = [key for key in ("B04", "B08") if key not in assets]
    if missing:
        raise ValueError("Real NDVI requires downloaded Sentinel-2 assets: " + ", ".join(missing))
    scl_path = assets.get("SCL")
    bbox = _bbox_from_data(data, config)
    project_id = str(ctx.metadata.get("project_id") or config.get("project_id") or "").strip()
    if not project_id:
        raise ValueError("project_id is required to save the verified NDVI GeoTIFF")

    with rasterio.open(assets["B04"]) as red, rasterio.open(assets["B08"]) as nir:
        if not red.crs or not nir.crs:
            raise ValueError("B04 and B08 must contain a valid CRS before NDVI processing")
        if red.crs != nir.crs:
            raise ValueError(f"B04/B08 CRS mismatch: {red.crs} vs {nir.crs}")
        if red.count < 1 or nir.count < 1:
            raise ValueError("B04 and B08 must each contain at least one raster band")
        source_crs = red.crs
        source_resolution = [abs(float(red.res[0])), abs(float(red.res[1]))]

        target_window = Window(0, 0, red.width, red.height)
        if bbox:
            native_bbox = transform_bounds("EPSG:4326", red.crs, *bbox, densify_pts=21)
            requested = from_bounds(*native_bbox, transform=red.transform)
            try:
                target_window = intersection(requested, Window(0, 0, red.width, red.height))
            except Exception as exc:
                raise ValueError("The requested WGS84 AOI does not intersect the B04 raster") from exc
            target_window = target_window.round_offsets().round_lengths()
        if target_window.width < 1 or target_window.height < 1:
            raise ValueError("The requested AOI produced an empty raster window")

        width, height = int(target_window.width), int(target_window.height)
        target_transform = red.window_transform(target_window)
        red_arr = red.read(1, window=target_window, masked=False).astype("float32")
        nir_arr = np.empty((height, width), dtype="float32")
        reproject(
            source=rasterio.band(nir, 1),
            destination=nir_arr,
            src_transform=nir.transform,
            src_crs=nir.crs,
            dst_transform=target_transform,
            dst_crs=red.crs,
            dst_width=width,
            dst_height=height,
            resampling=Resampling.bilinear,
        )

        valid = np.isfinite(red_arr) & np.isfinite(nir_arr) & ((red_arr + nir_arr) != 0)
        scl_arr = None
        if scl_path:
            with rasterio.open(scl_path) as scl:
                if not scl.crs:
                    raise ValueError("SCL raster has no CRS")
                scl_arr = np.empty((height, width), dtype="uint8")
                reproject(
                    source=rasterio.band(scl, 1),
                    destination=scl_arr,
                    src_transform=scl.transform,
                    src_crs=scl.crs,
                    dst_transform=target_transform,
                    dst_crs=red.crs,
                    dst_width=width,
                    dst_height=height,
                    resampling=Resampling.nearest,
                )
                # Sentinel-2 SCL classes: mask only nodata/saturated (0, 1) and
                # medium/high/cirrus clouds (8, 9, 10) so mountain snow/shadow (3, 11)
                # does not punch large transparent holes across the AOI raster.
                valid &= ~np.isin(scl_arr, [0, 1, 8, 9, 10])

        denominator = nir_arr + red_arr
        ndvi = np.full((height, width), -9999.0, dtype="float32")
        ndvi[valid] = (nir_arr[valid] - red_arr[valid]) / denominator[valid]
        valid &= np.isfinite(ndvi) & (ndvi >= -1.0) & (ndvi <= 1.0)
        ndvi[~valid] = -9999.0

        values = ndvi[valid]
        if values.size == 0:
            raise ValueError("No valid NDVI pixels remain after nodata and SCL masking")
        root = os.path.join(os.path.dirname(os.path.dirname(__file__)), "projects", project_id, "data", "processed")
        # The project store may be configured to a different root in tests or
        # deployments; use it when available instead of guessing the path.
        try:
            from core.project_store import get_project_root
            root = os.path.join(get_project_root(project_id), "data", "processed")
        except Exception:
            pass
        os.makedirs(root, exist_ok=True)
        scene_id = str(data.get("scene_id") or (data.get("features") or [{}])[0].get("id") or "scene")
        output_path = os.path.join(root, f"{_safe_name(scene_id)}_NDVI.tif")
        if os.path.exists(output_path):
            os.unlink(output_path)
        profile = red.profile.copy()
        profile.update(
            driver="GTiff",
            height=height,
            width=width,
            count=1,
            dtype="float32",
            crs=red.crs,
            transform=target_transform,
            nodata=-9999.0,
            compress="deflate",
            predictor=3,
            # Small AOIs cannot use tiled GeoTIFF blocks (GDAL requires block
            # dimensions to be multiples of 16); striped output is valid for
            # every raster size and still preserves the native grid.
            tiled=False,
        )
        with rasterio.open(output_path, "w", **profile) as dst:
            dst.write(ndvi, 1)
            dst.set_band_description(1, "NDVI")
            dst.update_tags(INDEX="NDVI", FORMULA="(B08-B04)/(B08+B04)", RED_BAND="B04", NIR_BAND="B08", MASK="SCL cloud classes 3,8,9,10,11")

    metadata = data.get("scene_metadata") if isinstance(data.get("scene_metadata"), dict) else {}
    digest = hashlib.sha256()
    with open(output_path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    from core.data_lake import save_manifest
    manifest = save_manifest(project_id, {
        "filename": os.path.basename(output_path),
        "path": output_path,
        "source_url": metadata.get("source_url"),
        "size_bytes": os.path.getsize(output_path),
        "sha256": digest.hexdigest(),
        "status": "verified",
        "media_type": "image/tiff; application=geotiff",
        "asset_key": "NDVI",
        "scene_id": scene_id,
        "acquisition_date": metadata.get("acquisition_date"),
        "crs": str(source_crs),
        "resolution": source_resolution,
        "download_mode": "derived_from_verified_rasters",
    })
    descriptor = _raster_descriptor(output_path, project_id, {**metadata, "asset_id": manifest["asset_id"]})
    descriptor["file_url"] = manifest["file_url"]
    descriptor["manifest_url"] = f"/api/data/manifest/{project_id}/{manifest['asset_id']}"
    mean = float(np.mean(values))
    metrics = {
        "index": "NDVI",
        "formula": "(B08 - B04) / (B08 + B04)",
        "mean_ndvi": round(mean, 6),
        "median_ndvi": round(float(np.median(values)), 6),
        "min_ndvi": round(float(np.min(values)), 6),
        "max_ndvi": round(float(np.max(values)), 6),
        "valid_pixel_count": int(values.size),
        "masked_pixel_count": int(ndvi.size - values.size),
        "valid_fraction_pct": round(float(values.size / ndvi.size * 100), 4),
        "crs": str(source_crs),
        "resolution_m": [round(source_resolution[0], 4), round(source_resolution[1], 4)],
        "width": width,
        "height": height,
        "real_data": True,
        "source": "Sentinel-2 Level-2A",
        "output_path": output_path,
        "output_file_url": manifest["file_url"],
        "output_manifest_url": f"/api/data/manifest/{project_id}/{manifest['asset_id']}",
    }
    chart = {
        "label": "NDVI mean",
        "labels": ["Minimum", "Mean", "Median", "Maximum"],
        "values": [metrics["min_ndvi"], metrics["mean_ndvi"], metrics["median_ndvi"], metrics["max_ndvi"]],
    }
    return {
        "geojson": {"type": "FeatureCollection", "features": data.get("features", [])},
        "raster_layer": descriptor,
        "raster_meta": {**metrics, "filename": os.path.basename(output_path), "path": output_path},
        "chart_type": "bar",
        "chart": chart,
        "table": [metrics],
        "metrics": metrics,
    }
