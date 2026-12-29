# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Dynamic execution engines powering Caldrexa's six universal core nodes.

Provides:
- External AI/ML & vision model inference + source-raster CRS georeferencing (including Replicate / SAM3 / custom endpoints)
- SQL Database execution engine (SQLite, PostgreSQL, Supabase via encrypted vault)
- Multi-channel Alert evaluation & delivery engine (Desktop, Gmail, Telegram, Webhooks)
- Data-driven live GIS WebApp renderer (zero fake/hardcoded data; polls /api/apps/<id>/live)
"""
from __future__ import annotations

import base64
import io
import json
import logging
import mimetypes
import os
import re
import shutil
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from typing import Any, Dict, List, Optional, Tuple

from core.nodes.base import ExecutionContext, NodeResult

logger = logging.getLogger(__name__)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

DEFAULT_REPLICATE_SAM3_MODEL = "mattsays/sam3-image:d73db077226443ba4fafd34e233b3626b552eac2a433f90c7c32a9ac89bd9e72"

_DASHBOARD_THEMES = {
    "dark_ops": {"bg": "#09090b", "panel": "#18181b", "card": "#09090b", "border": "#27272a", "text": "#f4f4f5", "muted": "#a1a1aa", "accent": "#10b981"},
    "navy_pro": {"bg": "#0b1320", "panel": "#111c2e", "card": "#0d1626", "border": "#1e3a5f", "text": "#f8fafc", "muted": "#94a3b8", "accent": "#38bdf8"},
    "light_clean": {"bg": "#f8fafc", "panel": "#ffffff", "card": "#f1f5f9", "border": "#e2e8f0", "text": "#0f172a", "muted": "#64748b", "accent": "#0284c7"},
    "amber_tactical": {"bg": "#0c0a09", "panel": "#1c1917", "card": "#0c0a09", "border": "#44403c", "text": "#fafaf9", "muted": "#a8a29e", "accent": "#f59e0b"},
    "emerald_forest": {"bg": "#02140e", "panel": "#052e16", "card": "#02140e", "border": "#14532d", "text": "#ecfdf5", "muted": "#86efac", "accent": "#34d399"},
}


def raster_layer_from_download(downloaded: Dict[str, Any], acquisition_date: Any = None) -> Optional[Dict[str, Any]]:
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


class ExternalModelEngine:
    """Dynamic external AI/ML & vision segmentation engine (integrated into universal ProcessingNode)."""

    @staticmethod
    def raster_to_model_data_uri(path: str, max_bytes: int = 8 * 1024 * 1024) -> str:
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

        for dimension in (max_dimension, 1536, 1024):
            if dimension != max_dimension:
                ratio = min(1.0, dimension / max(out_width, out_height))
                target = Image.fromarray(rgb, mode="RGB").resize(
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
        raise ValueError("Unable to encode the real raster below external model input-size limit.")

    @classmethod
    def find_image(cls, value: Any) -> str:
        if isinstance(value, str):
            if value.startswith(("https://", "http://", "data:image/")):
                return value
            if os.path.isfile(value):
                mime = mimetypes.guess_type(value)[0] or "application/octet-stream"
                size = os.path.getsize(value)
                if size > 12 * 1024 * 1024:
                    if value.lower().endswith((".tif", ".tiff")):
                        return cls.raster_to_model_data_uri(value)
                    raise ValueError("Local image exceeds 12 MB; configure a public or signed image URL.")
                with open(value, "rb") as handle:
                    encoded = base64.b64encode(handle.read()).decode("ascii")
                return f"data:{mime};base64,{encoded}"
            return ""
        if isinstance(value, dict):
            for key in ("image_url", "file_url", "preview_url", "href"):
                found = cls.find_image(value.get(key))
                if found:
                    return found
            for key in ("downloaded_asset", "downloaded_assets", "raster_assets", "assets", "data", "geojson", "features"):
                found = cls.find_image(value.get(key))
                if found:
                    return found
            for child in value.values():
                found = cls.find_image(child)
                if found:
                    return found
        elif isinstance(value, list):
            for child in value:
                found = cls.find_image(child)
                if found:
                    return found
        return ""

    @staticmethod
    def find_source_raster(value: Any) -> Optional[Dict[str, Any]]:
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
    def request_replicate(url: str, token: str, payload: Optional[Dict[str, Any]] = None, method: str = "GET") -> Dict[str, Any]:
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            url,
            data=body,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "User-Agent": "Caldrexa/2.0 ExternalModelEngine",
            },
            method=method,
        )
        last_error: Optional[Exception] = None
        for attempt in range(6):
            try:
                with urllib.request.urlopen(request, timeout=45) as response:
                    parsed = json.loads(response.read().decode("utf-8"))
                if not isinstance(parsed, dict):
                    raise RuntimeError("External model provider returned a non-object response.")
                return parsed
            except urllib.error.HTTPError as exc:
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
    def download_artifact(url: str, path: str, ctx: ExecutionContext, max_bytes: int = 256 * 1024 * 1024) -> int:
        from core.api_client import validate_url
        validate_url(url)
        request = urllib.request.Request(url, headers={"User-Agent": "Caldrexa/2.0 model artifact downloader"})
        total = 0
        with urllib.request.urlopen(request, timeout=60) as response, open(path, "wb") as output:
            while True:
                if ctx.is_cancelled():
                    raise RuntimeError("Model artifact download cancelled.")
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError("Model artifact exceeds the 256 MB safety limit.")
                output.write(chunk)
        if total == 0:
            raise RuntimeError("External model returned an empty artifact.")
        return total

    @staticmethod
    def extract_mask_files(artifact_path: str, extract_dir: str, mask_only: bool) -> List[str]:
        os.makedirs(extract_dir, exist_ok=True)
        if zipfile.is_zipfile(artifact_path):
            with zipfile.ZipFile(artifact_path) as archive:
                root = os.path.realpath(extract_dir)
                for member in archive.infolist():
                    target = os.path.realpath(os.path.join(extract_dir, member.filename))
                    if not target.startswith(root + os.sep) and target != root:
                        raise ValueError("Model ZIP contains an unsafe path.")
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
                return []
            raise RuntimeError("Model ZIP contained no individual mask artifact; refusing to polygonize an overlay image.")
        if mask_only and artifact_path.lower().endswith((".png", ".jpg", ".jpeg", ".tif", ".tiff")):
            return [artifact_path]
        raise RuntimeError("External segmentation model returned a rendered image rather than a mask. Set mask_only=true or return_zip=true.")

    @staticmethod
    def georeference_masks(mask_files: List[str], source: Dict[str, Any], output_path: str, prompt: str) -> Dict[str, Any]:
        import numpy as np
        import rasterio
        import rasterio.features
        from PIL import Image
        from rasterio.warp import transform_bounds, transform_geom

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

    @classmethod
    def run(cls, inputs: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> NodeResult:
        from core.data_lake import lake_root, save_manifest
        from core.secrets_vault import get_secret, resolve_secrets

        cfg = resolve_secrets(config or {})
        token_name = str(cfg.get("replicate_secret_name") or cfg.get("model_secret_name") or "REPLICATE_API_TOKEN").strip().upper()
        token = str(get_secret(token_name) or os.environ.get(token_name) or "").strip()
        if not token:
            raise ValueError(
                f"External model token ({token_name}) is missing. "
                f"Save '{token_name}' in Caldrexa Secrets Vault before running external model inference."
            )

        model_version = str(cfg.get("model_id") or cfg.get("model_version") or DEFAULT_REPLICATE_SAM3_MODEL).strip()
        if ":" in model_version and "/" in model_version:
            version_hash = model_version.split(":", 1)[1]
        else:
            version_hash = model_version

        upstream_value = inputs.get("data") or inputs.get("input") or inputs
        source_raster = cls.find_source_raster(upstream_value)
        if not source_raster:
            raise ValueError("Georeferenced external model segmentation requires a downloaded georeferenced source raster.")
        image = str(cfg.get("image_url") or "").strip() or cls.find_image(upstream_value)
        if not image:
            raise ValueError("External vision model requires a real image URL or downloaded upstream raster asset.")
        threshold = max(0.0, min(1.0, float(cfg.get("threshold", 0.5))))
        raw_prompt = str(cfg.get("prompt") or "").strip()
        if not raw_prompt:
            raise ValueError("External segmentation model requires an explicit 'prompt' in node config.")

        custom_labels = cfg.get("labels")
        if isinstance(custom_labels, list) and custom_labels:
            sub_prompts = [(str(lbl).strip().lower().replace(" ", "_"), str(lbl).strip()) for lbl in custom_labels if str(lbl).strip()]
        else:
            primary_label = re.sub(r"[^a-z0-9]+", "_", raw_prompt.lower()).strip("_")[:32] or "object"
            sub_prompts = [(primary_label, raw_prompt)]

        project_id = str(ctx.metadata.get("project_id") or cfg.get("project_id") or "").strip()
        if not project_id:
            raise ValueError("Georeferenced model execution requires a project_id so source CRS and output rasters can be persisted.")
        processed_dir = os.path.join(lake_root(project_id), "processed", "external_model")
        os.makedirs(processed_dir, exist_ok=True)

        all_features: List[Dict[str, Any]] = []
        all_mask_files: List[str] = []
        last_prediction_id = ""
        last_status = "succeeded"
        last_output_url = ""
        last_artifact_url = ""
        cleanup_dirs: List[str] = []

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
                        cols, rows, ov = 2, 2, 64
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
                            built_tiles.append((cls.raster_to_model_data_uri(t_tif), {"path": t_tif, "filename": os.path.basename(t_tif)}, (x0, y0, x1, y1)))
                        if built_tiles:
                            tile_inputs = built_tiles
            except Exception as tile_exc:
                ctx.log(f"Tile split skipped, using full raster: {tile_exc}")

        for cls_label, cls_prompt in sub_prompts:
            for tidx, (tile_uri, tile_src, _) in enumerate(tile_inputs):
                payload = {
                    "version": version_hash if ":" not in model_version else model_version,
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
                ctx.log(f"Submitting tile {tidx + 1}/{len(tile_inputs)} to external model '{model_version}' for '{cls_prompt}'.")
                prediction = cls.request_replicate("https://api.replicate.com/v1/predictions", token, payload, method="POST")
                prediction_id = str(prediction.get("id") or "")
                status = str(prediction.get("status") or "")
                deadline = time.time() + max(10, min(int(cfg.get("timeout_seconds") or 180), 600))
                while prediction_id and status not in {"succeeded", "failed", "canceled", "cancelled"} and time.time() < deadline:
                    time.sleep(2.0)
                    prediction = cls.request_replicate(f"https://api.replicate.com/v1/predictions/{prediction_id}", token)
                    status = str(prediction.get("status") or "")
                    ctx.log(f"Prediction {prediction_id} ({cls_label} tile {tidx + 1}): {status}")
                if status not in {"succeeded", "failed", "canceled", "cancelled"}:
                    raise TimeoutError(f"External model prediction {prediction_id or 'unknown'} timed out.")
                if status != "succeeded":
                    raise RuntimeError(f"External model prediction failed: {prediction.get('error') or status}")
                output = prediction.get("output")
                output_url = output if isinstance(output, str) else (output[0] if isinstance(output, list) and output and isinstance(output[0], str) else None)
                if not output_url:
                    raise RuntimeError("External model succeeded but returned no output URI.")

                artifact_path = os.path.join(processed_dir, f"{prediction_id or int(time.time())}_{cls_label}_t{tidx}_output")
                artifact_bytes = cls.download_artifact(output_url, artifact_path, ctx)
                artifact_manifest = save_manifest(project_id, {
                    "filename": os.path.basename(artifact_path),
                    "path": artifact_path,
                    "source_url": output_url,
                    "media_type": "application/zip" if zipfile.is_zipfile(artifact_path) else "image/png",
                    "size_bytes": artifact_bytes,
                    "status": "verified",
                    "prediction_id": prediction_id,
                    "model": model_version,
                })
                extract_dir = os.path.join(processed_dir, f"{prediction_id or int(time.time())}_{cls_label}_t{tidx}_masks")
                cleanup_dirs.append(extract_dir)
                cls_masks = cls.extract_mask_files(artifact_path, extract_dir, bool(cfg.get("mask_only", False)))
                cls_mask_tif = os.path.join(processed_dir, f"{prediction_id or int(time.time())}_{cls_label}_t{tidx}_mask.tif")
                cls_georef = cls.georeference_masks(cls_masks, tile_src, cls_mask_tif, cls_prompt)
                for feat in cls_georef["geojson"].get("features", []):
                    feat.setdefault("properties", {})["label"] = cls_label
                    feat["properties"]["layer_type"] = cls_label
                    all_features.append(feat)
                all_mask_files.extend(cls_masks)
                last_prediction_id = prediction_id
                last_status = status
                last_output_url = output_url
                last_artifact_url = artifact_manifest.get("file_url") or ""

        mask_path = os.path.join(processed_dir, f"{last_prediction_id or int(time.time())}_mask.tif")
        try:
            if len(tile_inputs) > 1 and all_features:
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
                georef = cls.georeference_masks(all_mask_files, source_raster, mask_path, raw_prompt)
                georef["geojson"]["features"] = all_features
                georef["polygon_count"] = len(all_features)
        finally:
            for d_path in cleanup_dirs:
                shutil.rmtree(d_path, ignore_errors=True)

        mask_asset = save_manifest(project_id, {
            "filename": os.path.basename(mask_path),
            "path": mask_path,
            "source_url": last_output_url,
            "media_type": "image/tiff",
            "size_bytes": os.path.getsize(mask_path),
            "status": "verified",
            "prediction_id": last_prediction_id,
            "asset_key": "MODEL_MASK",
            "source_crs": georef["source_crs"],
            "source_raster": source_raster.get("filename") or os.path.basename(str(source_raster.get("path") or "")),
        })
        mask_layer = raster_layer_from_download(mask_asset, None)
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
            "prediction_id": last_prediction_id,
            "status": last_status,
            "output_url": last_output_url,
            "artifact_url": last_artifact_url,
            "model": model_version,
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
            status="success",
            outputs={"result": result},
            preview={"type": "geojson", "geojson": georef["geojson"], "raster_layer": mask_layer, "source_raster_layer": source_layer},
            metrics={
                "real_data": True,
                "prediction_status": last_status,
                "prediction_id": last_prediction_id,
                "mask_count": georef["mask_count"],
                "polygon_count": georef["polygon_count"],
                "label_counts": label_counts,
                "acquisition_date": acq_date,
                "detected_at": detected_at,
                "source_crs": georef["source_crs"],
            },
            summary=f"External model completed: {georef['polygon_count']} segmented polygons across {len(label_counts)} label(s)",
        )


def run_sql_database_operation(config: Dict[str, Any], inputs: Dict[str, Any], ctx: ExecutionContext, out_port: str = "data") -> NodeResult:
    """Execute SQL against local SQLite or remote Supabase/PostgreSQL (integrated into Data & Storage nodes)."""
    from core.secrets_vault import get_secret, resolve_secrets

    cfg = resolve_secrets(config or {})
    sql = str(cfg.get("sql") or "").strip()
    if not sql:
        return NodeResult(status="failed", error="SQL statement is required for database operation.")

    provider = str(cfg.get("db_provider") or "").strip().lower()
    if not provider:
        if cfg.get("supabase_project_ref") or cfg.get("supabase_access_token"):
            provider = "supabase"
        else:
            provider = "sqlite"

    if provider == "supabase":
        from core.cloud_deployer import CloudDeploymentError, _run_supabase_sql

        token = str(cfg.get("supabase_access_token") or get_secret("SUPABASE_ACCESS_TOKEN") or os.environ.get("SUPABASE_ACCESS_TOKEN") or "").strip()
        project_ref = str(cfg.get("supabase_project_ref") or get_secret("SUPABASE_PROJECT_REF") or os.environ.get("SUPABASE_PROJECT_REF") or "").strip().lower()
        if not token:
            return NodeResult(status="failed", error="Supabase Management Token is required. Save SUPABASE_ACCESS_TOKEN in Secrets Vault.")
        if not project_ref or not re.fullmatch(r"[a-z0-9]{5,32}", project_ref):
            return NodeResult(status="failed", error="Supabase project ref must be 5–32 lowercase letters or numbers.")
        try:
            ctx.log(f"Database (Supabase): executing SQL on project {project_ref}")
            response = _run_supabase_sql(project_ref, token, sql)
            safe_response = response if isinstance(response, (dict, list)) else {"value": response}
            payload = {"provider": "supabase", "project_ref": project_ref, "operation": "run_sql", "response": safe_response, "upstream": inputs.get("data")}
            return NodeResult(
                status="success",
                outputs={out_port: payload, "result": payload, "data": payload},
                metrics={"provider": "supabase", "operation": "run_sql"},
                summary="Supabase SQL completed",
            )
        except (CloudDeploymentError, OSError, ValueError) as exc:
            return NodeResult(status="failed", error=str(exc))
        except Exception as exc:
            return NodeResult(status="failed", error=f"Supabase SQL failed: {exc}")

    # Local SQLite database inside explicit existing file, ctx.work_dir, or data/databases/
    raw_db = str(cfg.get("db_path") or "project.db").strip()
    db_root = os.path.realpath(os.path.join(PROJECT_ROOT, "data", "databases"))
    os.makedirs(db_root, exist_ok=True)
    if os.path.isabs(raw_db) and os.path.isfile(raw_db):
        db_file = os.path.realpath(raw_db)
    else:
        safe_name = os.path.basename(raw_db)
        if not safe_name.endswith((".db", ".sqlite", ".sqlite3")):
            safe_name += ".db"
        db_file = os.path.realpath(os.path.join(db_root, safe_name))
        if os.path.commonpath([db_file, db_root]) != db_root:
            return NodeResult(status="failed", error="Invalid SQLite database path.")
    try:
        with sqlite3.connect(db_file, timeout=15) as conn:
            conn.row_factory = sqlite3.Row
            cur = conn.execute(sql)
            rows = [dict(r) for r in cur.fetchall()] if cur.description else []
            conn.commit()
        payload = {
            "provider": "sqlite",
            "db_path": db_file,
            "rows": rows,
            "table": rows[:100],
            "metrics": {"row_count": len(rows)},
        }
        return NodeResult(
            status="success",
            outputs={out_port: payload, "result": payload, "data": payload},
            metrics={"provider": "sqlite", "row_count": len(rows)},
            summary=f"SQLite SQL completed ({len(rows)} row(s))",
        )
    except sqlite3.Error as exc:
        return NodeResult(status="failed", error=f"SQLite error: {exc}")


class AlertDeliveryEngine:
    """Threshold evaluation & multi-channel alert delivery (Desktop, Gmail, Telegram, Webhook)."""

    OP_MAP = {
        "always": "always",
        "gt": "gt", ">": "gt",
        "gte": "gte", ">=": "gte",
        "lt": "lt", "<": "lt",
        "lte": "lte", "<=": "lte",
        "eq": "eq", "==": "eq", "=": "eq",
    }

    @staticmethod
    def load_saved_connections() -> Dict[str, Any]:
        conn_file = os.path.join(PROJECT_ROOT, "data", "user_connections.json")
        if os.path.exists(conn_file):
            try:
                with open(conn_file, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        return {}

    @staticmethod
    def send_gmail(gmail_user: str, app_password: str, to_email: str, subject: str, body: str) -> None:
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

    @staticmethod
    def send_telegram(bot_token: str, chat_id: str, text: str) -> None:
        url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        req = urllib.request.Request(
            url,
            data=json.dumps({"chat_id": chat_id, "text": text}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8):
            pass

    @staticmethod
    def send_webhook(webhook_url: str, text: str, payload: Dict[str, Any]) -> None:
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

    @classmethod
    def evaluate_and_send(cls, res: Dict[str, Any], config: Dict[str, Any], ctx: ExecutionContext) -> Dict[str, Any]:
        metrics = res.get("metrics", {}) if isinstance(res, dict) else {}
        raw_cond = str(config.get("condition") or "always").strip().lower()
        cond = cls.OP_MAP.get(raw_cond)
        if not cond:
            raise ValueError(f"Unsupported alert condition: {config.get('condition')}")
        key = str(config.get("metric_key") or "").strip()
        threshold = float(config.get("threshold") or 0)
        if cond != "always" and not key:
            raise ValueError("Alert metric_key is required for a conditional alert")
        val = metrics.get(key) if key else None
        if cond != "always" and val is None:
            raise ValueError(f"Alert metric '{key}' is missing from the upstream result (observed metrics: {sorted(metrics.keys())})")

        triggered = False
        if cond == "always":
            triggered = True
        elif val is not None:
            num_val = float(val)
            triggered = {
                "gt": num_val > threshold,
                "gte": num_val >= threshold,
                "lt": num_val < threshold,
                "lte": num_val <= threshold,
                "eq": num_val == threshold,
            }[cond]

        msg = str(config.get("message") or "New data processed")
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
            pid = str(config.get("project_id") or (ctx.metadata or {}).get("project_id") or "").strip()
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
            saved = cls.load_saved_connections()

            gmail_user = str(config.get("gmail_user") or saved.get("gmail_user") or os.environ.get("GMAIL_USER", "")).strip()
            gmail_pass = str(config.get("gmail_app_password") or saved.get("gmail_app_password") or os.environ.get("GMAIL_APP_PASSWORD", "")).strip()
            to_email = str(config.get("alert_to_email") or saved.get("alert_to_email") or os.environ.get("ALERT_TO_EMAIL", "") or gmail_user).strip()
            if gmail_user and gmail_pass and to_email:
                try:
                    cls.send_gmail(gmail_user, gmail_pass, to_email, f"Caldrexa Alert: {msg}", f"{msg}\n\nRun: {ctx.run_id}\n{key}: {val}\nMetrics: {json.dumps(metrics)}")
                    channels_sent.append("gmail")
                    ctx.log(f"Gmail alert sent to {to_email}")
                except Exception as exc:
                    ctx.log(f"Gmail delivery warning: {exc}", "error")

            tg_token = str(config.get("telegram_bot_token") or saved.get("telegram_bot_token") or os.environ.get("TELEGRAM_BOT_TOKEN", "")).strip()
            tg_chat = str(config.get("telegram_chat_id") or saved.get("telegram_chat_id") or os.environ.get("TELEGRAM_CHAT_ID", "")).strip()
            if tg_token and tg_chat:
                try:
                    cls.send_telegram(tg_token, tg_chat, f"Caldrexa Alert: {msg}\n{key}={val} (Run {ctx.run_id})")
                    channels_sent.append("telegram")
                    ctx.log(f"Telegram alert sent to {tg_chat}")
                except Exception as exc:
                    ctx.log(f"Telegram delivery warning: {exc}", "error")

            webhook = str(config.get("webhook_url") or saved.get("alert_webhook_url") or os.environ.get("ALERT_WEBHOOK_URL", "")).strip()
            if webhook:
                try:
                    cls.send_webhook(webhook, f"Caldrexa Alert: {msg} ({key}={val})", {"alert": msg, "metric": key, "value": val, "run_id": ctx.run_id})
                    channels_sent.append("webhook")
                    ctx.log("Webhook alert delivered")
                except Exception as exc:
                    ctx.log(f"Webhook delivery warning: {exc}", "error")
        else:
            ctx.log(f"Alert condition not met ({key}={val}, cond={cond} {threshold})")

        return {
            "triggered": triggered,
            "message": msg,
            "metric": key,
            "value": val,
            "channels": channels_sent,
        }


def build_live_data_dashboard_html(
    project_id: str,
    title: str,
    chart_type: str = "bar",
    builder_cfg: Optional[Dict[str, Any]] = None,
) -> str:
    """Data-bound live GIS WebApp renderer (zero hardcoded datasets or mock metrics; binds strictly to /api/apps/<id>/live)."""
    import html as _html
    cfg = builder_cfg or {}
    safe_title = _html.escape(title or f"Project {project_id}")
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
    _bbox = str(cfg.get("bbox") or "").strip()
    try:
        _min_lon, _min_lat, _max_lon, _max_lat = [float(v.strip()) for v in _bbox.split(",")]
        _map_center = [round((_min_lat + _max_lat) / 2, 6), round((_min_lon + _max_lon) / 2, 6)]
        _span = max(abs(_max_lon - _min_lon), abs(_max_lat - _min_lat))
        _map_zoom = 6 if _span > 8 else (8 if _span > 3 else (10 if _span > 1 else 12))
    except (TypeError, ValueError):
        _map_center, _map_zoom = [20.0, 0.0], 2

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
    fs_kpis = '<div id="kpi-grid" class="grid grid-cols-2 gap-2"></div>' if show_kpis else '<div id="kpi-grid" class="hidden"></div>'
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
        + ('<div id="alerts-list" class="space-y-1.5 mb-2"></div>' if show_alerts else '<div id="alerts-list" class="hidden"></div>')
        + ('<div id="records-list" class="space-y-1.5"></div>' if show_table else "")
        + "</div></div>"
    )
    fs_map_div = '<div id="map" class="fixed inset-0 z-0"></div>' if show_map else '<div id="map" class="hidden"></div>'
    fullscreen_body = f"""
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
        else '<div id="map" class="hidden"></div>'
    )
    docked_chart_inner = '<div class="min-h-0 h-full"><canvas id="main-chart"></canvas></div>' if show_chart else ""
    docked_side_inner = (
        '<div class="min-h-0 overflow-y-auto space-y-2">'
        + ('<div id="alerts-list" class="space-y-1 text-xs"></div>' if show_alerts else '<div id="alerts-list" class="hidden"></div>')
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
    <div class="flex items-center gap-2.5 min-w-0"><h1 class="text-sm font-bold truncate">{safe_title}</h1></div>
    <div class="flex items-center gap-2 shrink-0"><span id="coord-readout" class="hidden sm:inline text-[11px] font-mono" style="color:var(--muted)">Lat --, Lon --</span></div>
  </header>
  <div class="flex-1 min-h-0 flex {'flex-col' if (is_split or is_grid) else 'flex-row'} overflow-hidden">
    <aside class="esri-panel {'w-full p-3 border-b shrink-0' if (is_split or is_grid) else 'w-[340px] shrink-0 border-r h-full overflow-y-auto p-4'} flex flex-col gap-3">
      {'<div id="kpi-grid" class="hidden"></div>' if not show_kpis else '<div id="kpi-grid" class="grid ' + ("grid-cols-4" if (is_split or is_grid) else "grid-cols-2") + ' gap-2"></div>'}
      {"" if (is_split or is_grid) else ('<div><div class="text-[10px] font-mono uppercase mb-1" style="color:var(--muted)">Alerts</div><div id="alerts-list" class="space-y-1.5 text-xs"></div></div>' if show_alerts else '<div id="alerts-list" class="hidden"></div>')}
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
          const rKey = JSON.stringify(validRasters.map(rl => [rl.tile_url || rl.url, rl.bounds || [], rl.overlay_role || '']));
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
              try {{ map.fitBounds(fitLfBounds, {{ padding: [25, 25], maxZoom: 14 }}); didFit = true; }} catch (_) {{}}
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
