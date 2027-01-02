# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Project-scoped real-data storage, manifests, and verified downloads."""
import hashlib
import ctypes
import glob
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import urllib.request
import urllib.error
import urllib.parse
import uuid
from typing import Any, Callable, Dict, List, Optional

from core.project_store import get_project_root


class ResourceBudgetExceeded(RuntimeError):
    """Raised when a data download or window read exceeds configured resource budgets."""

    def __init__(self, message: str, budget_details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.needs_approval = True
        self.budget_details = budget_details or {}


_VSI_NETWORK_STATS_LOCK = threading.Lock()
_VSI_NETWORK_STATS_LIBRARY = None


def _vsi_network_stats_api():
    """Load GDAL's process-level /vsicurl byte counters when available.

    Rasterio wheels bundle GDAL, so locate that same library rather than
    importing a separately installed ``osgeo`` package. Older/system GDAL
    builds may not export the statistics API; callers then report that the
    network count is unavailable instead of treating output-file size as wire
    traffic.
    """
    global _VSI_NETWORK_STATS_LIBRARY
    if _VSI_NETWORK_STATS_LIBRARY is False:
        return None
    if _VSI_NETWORK_STATS_LIBRARY is not None:
        return _VSI_NETWORK_STATS_LIBRARY
    try:
        import rasterio
        package_dir = Path(rasterio.__file__).resolve().parent
        patterns = ("gdal*.dll", "libgdal*.so*", "libgdal*.dylib")
        candidates = []
        for pattern in patterns:
            candidates.extend(glob.glob(str(package_dir.parent / "rasterio.libs" / pattern)))
        # Some system installs expose the symbols from the already loaded
        # Rasterio extension rather than a separately bundled GDAL library.
        candidates.append(str(Path(rasterio._base.__file__).resolve()))
        for candidate in candidates:
            try:
                library = ctypes.CDLL(candidate)
                reset = library.VSINetworkStatsReset
                get_stats = library.VSINetworkStatsGetAsSerializedJSON
                free = library.VSIFree
                reset.argtypes = []
                reset.restype = None
                get_stats.argtypes = [ctypes.c_void_p]
                get_stats.restype = ctypes.c_void_p
                free.argtypes = [ctypes.c_void_p]
                free.restype = None
                _VSI_NETWORK_STATS_LIBRARY = (library, reset, get_stats, free)
                return _VSI_NETWORK_STATS_LIBRARY
            except (OSError, AttributeError):
                continue
    except (ImportError, OSError):
        pass
    _VSI_NETWORK_STATS_LIBRARY = False
    return None


def _vsi_downloaded_bytes(stats_api) -> Optional[int]:
    """Return GDAL's physical HTTP GET bytes for the current serialized read."""
    if not stats_api:
        return None
    _, _, get_stats, free = stats_api
    pointer = get_stats(None)
    if not pointer:
        return None
    try:
        payload = json.loads(ctypes.string_at(pointer).decode("utf-8"))
    finally:
        free(pointer)
    value = payload.get("methods", {}).get("GET", {}).get("downloaded_bytes")
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return None


def _budget_limits() -> Dict[str, int]:
    def _int_env(name: str, default: int) -> int:
        try:
            return max(1, int(os.environ.get(name, str(default))))
        except (TypeError, ValueError):
            return default

    return {
        "max_download_bytes": _int_env("CALDREXA_MAX_DOWNLOAD_MB", 250) * 1024 * 1024,
        "max_pixels": _int_env("CALDREXA_MAX_PIXELS", 64_000_000),
        "max_project_disk_bytes": _int_env("CALDREXA_MAX_PROJECT_DISK_MB", 2048) * 1024 * 1024,
    }


def _project_disk_usage_bytes(project_id: str) -> int:
    root = lake_root(project_id)
    total = 0
    for dirpath, _, filenames in os.walk(root):
        for fname in filenames:
            try:
                total += os.path.getsize(os.path.join(dirpath, fname))
            except OSError:
                pass
    return total


def search_stac(source: str, collection: str, bbox: List[float], limit: int = 10, start_date: Optional[str] = None, end_date: Optional[str] = None) -> Dict[str, Any]:
    urls = {
        "planetary_computer": "https://planetarycomputer.microsoft.com/api/stac/v1/search",
        "aws_earth_search": "https://earth-search.aws.element84.com/v1/search",
    }
    if source not in urls:
        raise ValueError("Unsupported STAC source.")
    payload: Dict[str, Any] = {"collections": [collection], "bbox": bbox, "limit": max(1, min(int(limit), 100))}
    if start_date or end_date:
        payload["datetime"] = f"{start_date or '..'}/{end_date or '..'}"
    request = urllib.request.Request(urls[source], data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json", "User-Agent": "Caldrexa/2.0"}, method="POST")
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def lake_root(project_id: str) -> str:
    root = os.path.join(get_project_root(project_id), "data")
    for name in ("raw", "processed", "manifests", "previews", "logs"):
        os.makedirs(os.path.join(root, name), exist_ok=True)
    return root


def _manifest_path(project_id: str, asset_id: str) -> str:
    return os.path.join(lake_root(project_id), "manifests", f"{asset_id}.json")


def save_manifest(project_id: str, manifest: Dict[str, Any]) -> Dict[str, Any]:
    asset_id = manifest.get("asset_id") or uuid.uuid4().hex
    manifest = {**manifest, "asset_id": asset_id, "project_id": project_id}
    manifest.setdefault("file_url", f"/api/data/file/{project_id}/{asset_id}")
    if "preview_url" not in manifest:
        media_type = str(manifest.get("media_type") or "").lower()
        if "tiff" in media_type or str(manifest.get("path") or "").lower().endswith((".tif", ".tiff")):
            manifest["preview_url"] = f"/api/raster/preview?path={urllib.parse.quote(str(manifest.get('path') or ''), safe='')}"
        else:
            manifest["preview_url"] = manifest["file_url"]
    path = _manifest_path(project_id, asset_id)
    fd, tmp = tempfile.mkstemp(prefix=".manifest-", suffix=".tmp", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(manifest, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return manifest


def list_manifests(project_id: str) -> List[Dict[str, Any]]:
    directory = os.path.join(lake_root(project_id), "manifests")
    rows = []
    for name in sorted(os.listdir(directory)):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(directory, name), "r", encoding="utf-8") as handle:
                rows.append(json.load(handle))
        except (OSError, json.JSONDecodeError):
            continue
    return rows


def get_manifest(project_id: str, asset_id: str) -> Optional[Dict[str, Any]]:
    path = _manifest_path(project_id, asset_id)
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        return None


_PC_BLOB_HOSTS = (
    "sentinel2l2a01.blob.core.windows.net",
    "sentinel2l1c01.blob.core.windows.net",
    "elevationeuwest.blob.core.windows.net",
)


def _is_planetary_computer_url(url: str) -> bool:
    return urllib.parse.urlsplit(url).hostname in _PC_BLOB_HOSTS


def _sign_planetary_computer_url(url: str) -> str:
    if not _is_planetary_computer_url(url):
        return url
    sign_url = "https://planetarycomputer.microsoft.com/api/sas/v1/sign?href=" + urllib.parse.quote(url, safe="")
    with urllib.request.urlopen(urllib.request.Request(sign_url, headers={"User-Agent": "Caldrexa/2.0"}), timeout=30) as signed_response:
        signed = json.loads(signed_response.read().decode("utf-8"))
    return signed.get("href") or url


def download_asset(
    project_id: str,
    url: str,
    filename: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    budget_approved: bool = False,
) -> Dict[str, Any]:
    if not url.startswith(("https://", "http://")):
        raise ValueError("Only HTTP(S) data assets can be downloaded.")
    from core.api_client import validate_url
    validate_url(url)
    asset_id = uuid.uuid4().hex
    safe_name = os.path.basename(filename or url.split("?", 1)[0].rstrip("/").split("/")[-1] or asset_id)
    raw_path = os.path.join(lake_root(project_id), "raw", f"{asset_id}_{safe_name}")
    partial = raw_path + ".part"
    is_planetary_computer_asset = _is_planetary_computer_url(url)
    for attempt in range(3):
        download_url = _sign_planetary_computer_url(url)
        request = urllib.request.Request(download_url, headers={"User-Agent": "Caldrexa/2.0 real-data-downloader"})
        try:
            response = urllib.request.urlopen(request, timeout=60)
            break
        except urllib.error.HTTPError as exc:
            if not is_planetary_computer_asset or exc.code not in (401, 403) or attempt == 2:
                raise
            exc.close()
    started = time.time()
    digest = hashlib.sha256()
    size = 0
    last_report_at = 0.0
    total_bytes = 0
    try:
        with response, open(partial, "wb") as output:
            try:
                total_bytes = int(response.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                total_bytes = 0
            limits = _budget_limits()
            if not budget_approved:
                if total_bytes and total_bytes > limits["max_download_bytes"]:
                    raise ResourceBudgetExceeded(
                        f"Asset size ({total_bytes} bytes) exceeds download budget ({limits['max_download_bytes']} bytes); explicit approval required.",
                        {"requested_bytes": total_bytes, "limit_bytes": limits["max_download_bytes"], "budget": "download_size"},
                    )
                used_disk = _project_disk_usage_bytes(project_id)
                if used_disk + total_bytes > limits["max_project_disk_bytes"]:
                    raise ResourceBudgetExceeded(
                        f"Project data lake usage ({used_disk + total_bytes} bytes) exceeds disk budget ({limits['max_project_disk_bytes']} bytes); explicit approval required.",
                        {"used_bytes": used_disk, "requested_bytes": total_bytes, "limit_bytes": limits["max_project_disk_bytes"], "budget": "project_disk"},
                    )
            if progress_callback:
                progress_callback({"status": "started", "downloaded_bytes": 0, "total_bytes": total_bytes, "percent": 0.0 if total_bytes else None})
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                if not budget_approved and (size + len(chunk)) > limits["max_download_bytes"]:
                    raise ResourceBudgetExceeded(
                        f"Streamed asset exceeded download budget ({limits['max_download_bytes']} bytes); explicit approval required.",
                        {"transferred_bytes": size + len(chunk), "limit_bytes": limits["max_download_bytes"], "budget": "download_size"},
                    )
                output.write(chunk)
                digest.update(chunk)
                size += len(chunk)
                now = time.time()
                if progress_callback and (now - last_report_at >= 0.35 or (total_bytes and size >= total_bytes)):
                    progress_callback({
                        "status": "downloading",
                        "downloaded_bytes": size,
                        "total_bytes": total_bytes,
                        "percent": round((size / total_bytes) * 100, 2) if total_bytes else None,
                    })
                    last_report_at = now
        if total_bytes and size != total_bytes:
            raise IOError(f"Incomplete asset: expected {total_bytes} bytes, received {size}.")
        if size == 0:
            raise RuntimeError("Downloaded asset is empty.")
        if progress_callback:
            progress_callback({"status": "verified", "downloaded_bytes": size, "total_bytes": total_bytes or size, "percent": 100.0})
        os.replace(partial, raw_path)
    except Exception:
        if os.path.exists(partial):
            os.unlink(partial)
        raise
    manifest = {
        "asset_id": asset_id,
        "filename": safe_name,
        "path": raw_path,
        "source_url": url,
        "download_url": download_url,
        "size_bytes": size,
        "sha256": digest.hexdigest(),
        "retrieved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "duration_seconds": round(time.time() - started, 3),
        "status": "verified",
        **(metadata or {}),
    }
    # Persist stable first-party URLs with the manifest.  Without these, a
    # completed download could be listed but the UI had no way to open the
    # verified file or raster preview later.
    manifest["file_url"] = f"/api/data/file/{project_id}/{asset_id}"
    media_type = str(manifest.get("media_type") or "").lower()
    if "tiff" in media_type or raw_path.lower().endswith((".tif", ".tiff")):
        manifest["preview_url"] = f"/api/raster/preview?path={urllib.parse.quote(raw_path, safe='')}"
    else:
        manifest["preview_url"] = manifest["file_url"]
    return save_manifest(project_id, manifest)


def download_asset_window(
    project_id: str,
    url: str,
    bbox: List[float],
    filename: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    budget_approved: bool = False,
) -> Dict[str, Any]:
    """Read and persist a real COG window for a WGS84 AOI.

    Sentinel-2 assets are cloud-optimized GeoTIFFs.  Opening the signed COG
    through GDAL lets it issue HTTP range requests and saves only the selected
    AOI, while preserving the source CRS, transform, resolution, and values.
    This is deliberately separate from ``download_asset`` so callers that need
    a complete source file can retain that behavior.
    """
    if not url.startswith(("https://", "http://")):
        raise ValueError("Only HTTP(S) data assets can be downloaded.")
    from core.api_client import validate_url
    validate_url(url)
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        raise ValueError("A WGS84 bbox is required for a raster window download.")
    asset_id = uuid.uuid4().hex
    safe_name = os.path.basename(filename or url.split("?", 1)[0].rstrip("/").split("/")[-1] or asset_id)
    raw_path = os.path.join(lake_root(project_id), "raw", f"{asset_id}_{safe_name}")
    partial = raw_path + ".part"
    is_planetary_computer_asset = _is_planetary_computer_url(url)
    download_url = _sign_planetary_computer_url(url)

    import rasterio
    from rasterio.warp import transform_bounds
    from rasterio.windows import Window, from_bounds, intersection

    started = time.time()
    network_bytes = None
    if progress_callback:
        progress_callback({"status": "started", "downloaded_bytes": 0, "output_bytes": 0, "total_bytes": 0, "percent": None})
    try:
        def _read_window(active_url: str):
            vsi_url = active_url if active_url.startswith("/vsicurl/") else f"/vsicurl/{active_url}"
            # Avoid stale GDAL range-cache entries.  Planetary Computer signs
            # each retry separately because a failed Azure range response can
            # otherwise be reused for the same COG tile.
            with rasterio.Env(
                CPL_VSIL_CURL_NON_CACHED="YES",
                GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",
                CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif,.tiff",
                CPL_VSIL_NETWORK_STATS_ENABLED="YES",
                GDAL_HTTP_MAX_RETRY="3",
                GDAL_HTTP_RETRY_DELAY="1",
            ):
                with rasterio.open(vsi_url) as source:
                    if not source.crs:
                        raise ValueError("Remote raster has no CRS; refusing to create an unreferenced output.")
                    native_bbox = transform_bounds("EPSG:4326", source.crs, *[float(v) for v in bbox], densify_pts=21)
                    requested = from_bounds(*native_bbox, transform=source.transform)
                    try:
                        window = intersection(requested, Window(0, 0, source.width, source.height))
                    except rasterio.errors.WindowError as exc:
                        raise ValueError("The requested AOI does not intersect the remote raster.") from exc
                    rows, cols = window.toslices()
                    window = Window.from_slices(rows, cols)
                    if window.width < 1 or window.height < 1:
                        raise ValueError("The requested AOI produced an empty remote raster window.")
                    pixel_count = int(window.width) * int(window.height) * max(1, int(source.count))
                    limits = _budget_limits()
                    if not budget_approved and pixel_count > limits["max_pixels"]:
                        raise ResourceBudgetExceeded(
                            f"Requested COG window ({pixel_count} pixels) exceeds pixel budget ({limits['max_pixels']} pixels); explicit approval required.",
                            {"requested_pixels": pixel_count, "limit_pixels": limits["max_pixels"], "budget": "pixel_count"},
                        )
                    if not budget_approved:
                        import numpy as np
                        estimated_output_bytes = int(window.width) * int(window.height) * sum(
                            np.dtype(dtype).itemsize for dtype in source.dtypes
                        )
                        used_disk = _project_disk_usage_bytes(project_id)
                        if used_disk + estimated_output_bytes > limits["max_project_disk_bytes"]:
                            raise ResourceBudgetExceeded(
                                f"Projected COG window output ({estimated_output_bytes} bytes) would exceed the project disk budget ({limits['max_project_disk_bytes']} bytes); explicit approval required.",
                                {
                                    "used_bytes": used_disk,
                                    "estimated_output_bytes": estimated_output_bytes,
                                    "limit_bytes": limits["max_project_disk_bytes"],
                                    "budget": "project_disk",
                                },
                            )
                    array = source.read(window=window)
                    profile = source.profile.copy()
                    profile.update(
                        driver="GTiff",
                        width=int(window.width),
                        height=int(window.height),
                        transform=source.window_transform(window),
                        crs=source.crs,
                        compress="deflate",
                        tiled=False,
                    )
                    return array, profile, list(source.descriptions), source.crs, source.res, window

        stats_api = _vsi_network_stats_api()
        # GDAL's counters are process-global. Serialize this measured range-read
        # section so another data-lake COG request cannot mix its bytes into
        # this asset's provenance.
        with _VSI_NETWORK_STATS_LOCK:
            if stats_api:
                stats_api[1]()
            try:
                for attempt in range(1, 4):
                    try:
                        array, profile, descriptions, source_crs, source_resolution, window = _read_window(download_url)
                        break
                    except rasterio.errors.RasterioIOError:
                        if attempt >= 3 or not is_planetary_computer_asset:
                            raise
                        download_url = _sign_planetary_computer_url(url)
                        if progress_callback:
                            progress_callback({"status": "retrying", "downloaded_bytes": 0, "output_bytes": 0, "total_bytes": 0, "percent": None, "attempt": attempt + 1})
            finally:
                network_bytes = _vsi_downloaded_bytes(stats_api)

        with rasterio.open(partial, "w", **profile) as target:
            target.write(array)
            for index, description in enumerate(descriptions, start=1):
                if description:
                    target.set_band_description(index, description)
            target.update_tags(
                CALDREXA_SOURCE_URL=url,
                CALDREXA_SOURCE_CRS=str(source_crs),
                CALDREXA_SOURCE_RESOLUTION=json.dumps([abs(float(source_resolution[0])), abs(float(source_resolution[1]))]),
                CALDREXA_SOURCE_WINDOW=json.dumps([window.col_off, window.row_off, window.width, window.height]),
            )
        if not os.path.exists(partial) or os.path.getsize(partial) == 0:
            raise RuntimeError("Remote raster window produced an empty file.")
        size = os.path.getsize(partial)
        digest = hashlib.sha256()
        with open(partial, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        if progress_callback:
            progress_callback({
                "status": "verified",
                "downloaded_bytes": network_bytes if network_bytes is not None else size,
                "output_bytes": size,
                "network_bytes_measured": network_bytes is not None,
                "total_bytes": network_bytes if network_bytes is not None else size,
                "percent": 100.0,
            })
        os.replace(partial, raw_path)
    except Exception:
        if os.path.exists(partial):
            os.unlink(partial)
        raise

    manifest = {
        "asset_id": asset_id,
        "filename": safe_name,
        "path": raw_path,
        "source_url": url,
        "download_url": download_url,
        "size_bytes": size,
        "network_bytes_transferred": network_bytes,
        "network_bytes_measured": network_bytes is not None,
        "sha256": digest.hexdigest(),
        "retrieved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "duration_seconds": round(time.time() - started, 3),
        "status": "verified",
        "download_mode": "cog_window",
        "requested_bbox_wgs84": [float(v) for v in bbox],
        **(metadata or {}),
    }
    manifest["file_url"] = f"/api/data/file/{project_id}/{asset_id}"
    manifest["preview_url"] = f"/api/raster/preview?path={urllib.parse.quote(raw_path, safe='')}"
    return save_manifest(project_id, manifest)


def mosaic_raster_assets(
    project_id: str,
    manifests: List[Dict[str, Any]],
    filename: str = "boundary_mosaic.tif",
    metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Merge verified GeoTIFF tiles into one project-scoped GeoTIFF (reprojecting mismatched CRS if needed)."""
    paths = [str(item.get("path") or "") for item in manifests]
    paths = [path for path in paths if os.path.isfile(path) and path.lower().endswith((".tif", ".tiff"))]
    if not paths:
        raise ValueError("At least one verified GeoTIFF is required for a mosaic.")
    import rasterio
    from rasterio.merge import merge
    from rasterio.vrt import WarpedVRT

    root = lake_root(project_id)
    asset_id = uuid.uuid4().hex
    safe_name = os.path.basename(filename) or f"{asset_id}.tif"
    output_path = os.path.join(root, "processed", f"{asset_id}_{safe_name}")
    raw_sources = [rasterio.open(path) for path in paths]
    target_crs = raw_sources[0].crs
    sources = [
        (src if src.crs == target_crs else WarpedVRT(src, crs=target_crs))
        for src in raw_sources
    ]
    try:
        mosaic, transform = merge(sources)
        profile = raw_sources[0].profile.copy()
        profile.update(driver="GTiff", crs=target_crs, height=mosaic.shape[1], width=mosaic.shape[2], transform=transform, compress="deflate", tiled=False)
        with rasterio.open(output_path, "w", **profile) as target:
            target.write(mosaic)
            target.update_tags(CALDREXA_MOSAIC_SOURCES=json.dumps(paths))
    finally:
        for src in sources:
            try:
                src.close()
            except Exception:
                pass
        for src in raw_sources:
            try:
                src.close()
            except Exception:
                pass
    digest = hashlib.sha256()
    size = 0
    with open(output_path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
    manifest = {
        "asset_id": asset_id, "filename": safe_name, "path": output_path,
        "source_url": "caldrexa://mosaic", "size_bytes": size,
        "sha256": digest.hexdigest(), "retrieved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "status": "verified", "download_mode": "mosaic", "source_asset_ids": [m.get("asset_id") for m in manifests],
        **(metadata or {}),
    }
    manifest["file_url"] = f"/api/data/file/{project_id}/{asset_id}"
    manifest["preview_url"] = f"/api/raster/preview?path={urllib.parse.quote(output_path, safe='')}"
    return save_manifest(project_id, manifest)


def clip_raster_to_boundary(
    project_id: str,
    raster_manifest: Dict[str, Any],
    boundary_geojson: Dict[str, Any],
    filename: Optional[str] = None,
) -> Dict[str, Any]:
    """Strictly clip a GeoTIFF to a GeoJSON boundary polygon (nodata outside)."""
    src_path = str(raster_manifest.get("path") or "")
    if not os.path.isfile(src_path):
        raise ValueError("Source raster file missing for boundary clip.")
    import rasterio
    from rasterio.mask import mask as rio_mask
    from rasterio.warp import transform_geom

    geoms: List[Dict[str, Any]] = []
    if boundary_geojson.get("type") == "FeatureCollection":
        geoms = [f["geometry"] for f in (boundary_geojson.get("features") or []) if isinstance(f, dict) and f.get("geometry")]
    elif boundary_geojson.get("type") == "Feature" and boundary_geojson.get("geometry"):
        geoms = [boundary_geojson["geometry"]]
    elif boundary_geojson.get("type") in ("Polygon", "MultiPolygon"):
        geoms = [boundary_geojson]
    if not geoms:
        return raster_manifest

    root = lake_root(project_id)
    asset_id = uuid.uuid4().hex
    base = filename or f"clipped_{os.path.basename(src_path)}"
    safe_name = os.path.basename(base) or f"{asset_id}.tif"
    output_path = os.path.join(root, "processed", f"{asset_id}_{safe_name}")

    with rasterio.open(src_path) as src:
        if not src.crs:
            return raster_manifest
        native_geoms = [transform_geom("EPSG:4326", src.crs, g) for g in geoms]
        nodata_val = src.nodata if src.nodata is not None else 0
        out_img, out_transform = rio_mask(src, native_geoms, crop=True, nodata=nodata_val)
        profile = src.profile.copy()
        profile.update(
            driver="GTiff",
            height=out_img.shape[1],
            width=out_img.shape[2],
            transform=out_transform,
            nodata=nodata_val,
            compress="deflate",
            tiled=False,
        )
        with rasterio.open(output_path, "w", **profile) as dst:
            dst.write(out_img)

    digest = hashlib.sha256()
    size = 0
    with open(output_path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
    manifest = {
        **raster_manifest,
        "asset_id": asset_id,
        "filename": safe_name,
        "path": output_path,
        "size_bytes": size,
        "sha256": digest.hexdigest(),
        "retrieved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "download_mode": "boundary_clipped",
    }
    manifest["file_url"] = f"/api/data/file/{project_id}/{asset_id}"
    manifest["preview_url"] = f"/api/raster/preview?path={urllib.parse.quote(output_path, safe='')}"
    return save_manifest(project_id, manifest)
