"""Project-scoped real-data storage, manifests, and verified downloads."""
import hashlib
import json
import os
import tempfile
import time
import urllib.request
import urllib.error
import urllib.parse
import uuid
from typing import Any, Callable, Dict, List, Optional

from core.project_store import get_project_root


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


def download_asset(
    project_id: str,
    url: str,
    filename: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    if not url.startswith(("https://", "http://")):
        raise ValueError("Only HTTP(S) data assets can be downloaded.")
    asset_id = uuid.uuid4().hex
    safe_name = os.path.basename(filename or url.split("?", 1)[0].rstrip("/").split("/")[-1] or asset_id)
    raw_path = os.path.join(lake_root(project_id), "raw", f"{asset_id}_{safe_name}")
    partial = raw_path + ".part"
    download_url = url
    is_planetary_computer_asset = any(host in url for host in ("sentinel2l2a01.blob.core.windows.net", "sentinel2l1c01.blob.core.windows.net", "elevationeuwest.blob.core.windows.net"))

    def _signed_asset_url() -> str:
        if not is_planetary_computer_asset:
            return url
        sign_url = "https://planetarycomputer.microsoft.com/api/sas/v1/sign?href=" + urllib.parse.quote(url, safe="")
        with urllib.request.urlopen(urllib.request.Request(sign_url, headers={"User-Agent": "Caldrexa/2.0"}), timeout=30) as signed_response:
            signed = json.loads(signed_response.read().decode("utf-8"))
        return signed.get("href") or url

    if is_planetary_computer_asset:
        download_url = _signed_asset_url()
    request = urllib.request.Request(download_url, headers={"User-Agent": "Caldrexa/2.0 real-data-downloader"})
    started = time.time()
    digest = hashlib.sha256()
    size = 0
    last_report_at = 0.0
    total_bytes = 0
    try:
        with urllib.request.urlopen(request, timeout=60) as response, open(partial, "wb") as output:
            try:
                total_bytes = int(response.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                total_bytes = 0
            if progress_callback:
                progress_callback({"status": "started", "downloaded_bytes": 0, "total_bytes": total_bytes, "percent": 0.0 if total_bytes else None})
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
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
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        raise ValueError("A WGS84 bbox is required for a raster window download.")
    asset_id = uuid.uuid4().hex
    safe_name = os.path.basename(filename or url.split("?", 1)[0].rstrip("/").split("/")[-1] or asset_id)
    raw_path = os.path.join(lake_root(project_id), "raw", f"{asset_id}_{safe_name}")
    partial = raw_path + ".part"
    download_url = url
    is_planetary_computer_asset = any(host in url for host in ("sentinel2l2a01.blob.core.windows.net", "sentinel2l1c01.blob.core.windows.net", "elevationeuwest.blob.core.windows.net"))
    if is_planetary_computer_asset:
        sign_url = "https://planetarycomputer.microsoft.com/api/sas/v1/sign?href=" + urllib.parse.quote(url, safe="")
        with urllib.request.urlopen(urllib.request.Request(sign_url, headers={"User-Agent": "Caldrexa/2.0"}), timeout=30) as signed_response:
            signed = json.loads(signed_response.read().decode("utf-8"))
        download_url = signed.get("href") or url

    import rasterio
    from rasterio.warp import transform_bounds
    from rasterio.windows import Window, from_bounds, intersection

    started = time.time()
    if progress_callback:
        progress_callback({"status": "started", "downloaded_bytes": 0, "total_bytes": 0, "percent": None})
    try:
        def _read_window(active_url: str):
            # Avoid stale GDAL range-cache entries.  Planetary Computer signs
            # each retry separately because a failed Azure range response can
            # otherwise be reused for the same COG tile.
            with rasterio.Env(
                CPL_VSIL_CURL_NON_CACHED="YES",
                GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",
                GDAL_HTTP_MAX_RETRY="3",
                GDAL_HTTP_RETRY_DELAY="1",
            ):
                with rasterio.open(active_url) as source:
                    if not source.crs:
                        raise ValueError("Remote raster has no CRS; refusing to create an unreferenced output.")
                    native_bbox = transform_bounds("EPSG:4326", source.crs, *[float(v) for v in bbox], densify_pts=21)
                    requested = from_bounds(*native_bbox, transform=source.transform)
                    try:
                        window = intersection(requested, Window(0, 0, source.width, source.height))
                    except Exception as exc:
                        raise ValueError("The requested AOI does not intersect the remote raster.") from exc
                    window = window.round_offsets().round_lengths()
                    if window.width < 1 or window.height < 1:
                        raise ValueError("The requested AOI produced an empty remote raster window.")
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

        last_error = None
        for attempt in range(1, 4):
            try:
                array, profile, descriptions, source_crs, source_resolution, window = _read_window(download_url)
                break
            except rasterio.errors.RasterioIOError as exc:
                last_error = exc
                if attempt >= 3 or not is_planetary_computer_asset:
                    raise
                download_url = _signed_asset_url()
                if progress_callback:
                    progress_callback({"status": "retrying", "downloaded_bytes": 0, "total_bytes": 0, "percent": None, "attempt": attempt + 1})
        else:
            raise last_error or RuntimeError("Remote raster window read failed.")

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
        os.replace(partial, raw_path)
        size = os.path.getsize(raw_path)
        digest = hashlib.sha256()
        with open(raw_path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        if progress_callback:
            progress_callback({"status": "verified", "downloaded_bytes": size, "total_bytes": size, "percent": 100.0})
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
    """Merge verified GeoTIFF tiles into one project-scoped GeoTIFF."""
    paths = [str(item.get("path") or "") for item in manifests]
    paths = [path for path in paths if os.path.isfile(path) and path.lower().endswith((".tif", ".tiff"))]
    if not paths:
        raise ValueError("At least one verified GeoTIFF is required for a mosaic.")
    import rasterio
    from rasterio.merge import merge

    root = lake_root(project_id)
    asset_id = uuid.uuid4().hex
    safe_name = os.path.basename(filename) or f"{asset_id}.tif"
    output_path = os.path.join(root, "processed", f"{asset_id}_{safe_name}")
    sources = [rasterio.open(path) for path in paths]
    try:
        mosaic, transform = merge(sources)
        profile = sources[0].profile.copy()
        profile.update(driver="GTiff", height=mosaic.shape[1], width=mosaic.shape[2], transform=transform, compress="deflate", tiled=False)
        with rasterio.open(output_path, "w", **profile) as target:
            target.write(mosaic)
            target.update_tags(CALDREXA_MOSAIC_SOURCES=json.dumps(paths))
    finally:
        for source in sources:
            source.close()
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
