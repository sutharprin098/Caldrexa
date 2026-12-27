# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Supabase-backed artifact bridge for the separated Render worker.

Render web services and background workers do not share a filesystem.  This
module keeps the worker's real raster outputs and dashboard snapshot in the
private Supabase bucket/table configured by the deployment wizard, then lets
the web service fetch them on demand.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.parse
from pathlib import Path
from typing import Any, Dict, Optional

import requests


BUCKET_NAME = "caldrexa-exports"
SNAPSHOT_TABLE = "caldrexa_deployment_snapshots"


def _config() -> tuple[str, str]:
    url = (os.environ.get("SUPABASE_URL") or "").strip().rstrip("/")
    key = (os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or os.environ.get("SUPABASE_SECRET_KEY") or "").strip()
    if not url or not key:
        raise RuntimeError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are required for cloud artifacts")
    return url, key


def _headers(key: str, content_type: Optional[str] = None) -> Dict[str, str]:
    headers = {"Authorization": f"Bearer {key}", "apikey": key}
    if content_type:
        headers["Content-Type"] = content_type
    return headers


def _safe_segment(value: str, fallback: str = "artifact") -> str:
    clean = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "")).strip("._")
    return clean[:160] or fallback


def upload_file(local_path: str, object_path: str, bucket: str = BUCKET_NAME) -> Dict[str, Any]:
    """Upload a local artifact without making the bucket public."""
    url, key = _config()
    path = os.path.realpath(local_path)
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    clean_object = "/".join(_safe_segment(part) for part in str(object_path).split("/") if part)
    endpoint = f"{url}/storage/v1/object/{urllib.parse.quote(bucket, safe='')}/{urllib.parse.quote(clean_object, safe='/')}"
    size = os.path.getsize(path)
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    with open(path, "rb") as handle:
        response = requests.post(
            endpoint,
            headers={**_headers(key, "application/octet-stream"), "x-upsert": "true", "cache-control": "3600"},
            data=handle,
            timeout=180,
        )
    if response.status_code >= 300:
        raise RuntimeError(f"Supabase Storage upload failed ({response.status_code}): {response.text[:500]}")
    return {"bucket": bucket, "path": clean_object, "size_bytes": size, "sha256": digest.hexdigest()}


def download_file(object_path: str, local_path: str, bucket: str = BUCKET_NAME) -> str:
    """Download one private artifact into a controlled local cache path."""
    url, key = _config()
    clean_object = "/".join(_safe_segment(part) for part in str(object_path).split("/") if part)
    endpoint = f"{url}/storage/v1/object/{urllib.parse.quote(bucket, safe='')}/{urllib.parse.quote(clean_object, safe='/')}"
    destination = os.path.realpath(local_path)
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    partial = destination + ".part"
    response = requests.get(endpoint, headers=_headers(key), stream=True, timeout=60)
    if response.status_code >= 300:
        raise RuntimeError(f"Supabase Storage download failed ({response.status_code}): {response.text[:500]}")
    try:
        with open(partial, "wb") as handle:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    handle.write(chunk)
        os.replace(partial, destination)
    finally:
        if os.path.exists(partial):
            os.unlink(partial)
    return destination


def save_snapshot(project_id: str, snapshot: Dict[str, Any]) -> Dict[str, Any]:
    """Upsert the latest dashboard snapshot through Supabase PostgREST."""
    url, key = _config()
    deployment_key = f"project:{_safe_segment(project_id)}:latest"
    endpoint = f"{url}/rest/v1/{SNAPSHOT_TABLE}"
    payload = [{
        "deployment_key": deployment_key,
        "project_id": str(project_id),
        "snapshot": snapshot,
    }]
    response = requests.post(
        endpoint,
        headers={**_headers(key, "application/json"), "Prefer": "resolution=merge-duplicates,return=representation"},
        json=payload,
        timeout=45,
    )
    if response.status_code >= 300:
        raise RuntimeError(f"Supabase snapshot save failed ({response.status_code}): {response.text[:500]}")
    return {"deployment_key": deployment_key, "project_id": str(project_id)}


def load_snapshot(project_id: str) -> Dict[str, Any]:
    """Read the latest worker-produced snapshot from Supabase."""
    url, key = _config()
    deployment_key = f"project:{_safe_segment(project_id)}:latest"
    query = urllib.parse.urlencode({"deployment_key": f"eq.{deployment_key}", "select": "snapshot,updated_at"})
    endpoint = f"{url}/rest/v1/{SNAPSHOT_TABLE}?{query}"
    response = requests.get(endpoint, headers=_headers(key), timeout=30)
    if response.status_code >= 300:
        raise RuntimeError(f"Supabase snapshot read failed ({response.status_code}): {response.text[:500]}")
    rows = response.json()
    if not isinstance(rows, list) or not rows:
        return {}
    snapshot = rows[0].get("snapshot")
    return snapshot if isinstance(snapshot, dict) else {}


def artifact_cache_path(bucket: str, object_path: str) -> str:
    """Return a deterministic cache location under the managed data folder."""
    data_root = os.path.abspath(os.environ.get("CALDREXA_DATA_DIR") or os.path.join(os.path.dirname(os.path.dirname(__file__)), "data"))
    digest = hashlib.sha256(f"{bucket}:{object_path}".encode("utf-8")).hexdigest()[:24]
    suffix = Path(str(object_path).split("/")[-1]).suffix or ".bin"
    return os.path.join(data_root, "cloud_cache", f"{digest}{suffix}")


def publish_run_status(status: Dict[str, Any], project_id: str, run_id: str) -> Dict[str, Any]:
    """Upload worker files and publish the dashboard snapshot.

    The status is copied and rewritten so all dashboard URLs point to the web
    service's cloud proxy rather than the worker's private filesystem.
    """
    from copy import deepcopy

    published = deepcopy(status)
    files: Dict[str, Dict[str, Any]] = {}
    root = f"projects/{_safe_segment(project_id)}/runs/{_safe_segment(run_id)}"

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for key in ("path", "output_path"):
                candidate = value.get(key)
                if isinstance(candidate, str) and os.path.isfile(candidate):
                    absolute = os.path.realpath(candidate)
                    if absolute not in files:
                        files[absolute] = upload_file(absolute, f"{root}/{_safe_segment(os.path.basename(absolute))}")
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(published)
    by_local = {local: info for local, info in files.items()}
    by_basename = {os.path.basename(local): info for local, info in files.items()}

    def rewrite(value: Any) -> Any:
        if isinstance(value, list):
            return [rewrite(item) for item in value]
        if not isinstance(value, dict):
            return value
        result = {key: rewrite(child) for key, child in value.items()}
        local = None
        for key in ("path", "output_path"):
            candidate = value.get(key)
            if isinstance(candidate, str) and os.path.isfile(candidate):
                local = os.path.realpath(candidate)
                break
        artifact = by_local.get(local or "")
        if artifact:
            cloud_file = f"/api/cloud/storage/file?bucket={urllib.parse.quote(artifact['bucket'])}&path={urllib.parse.quote(artifact['path'], safe='/')}"
            result["remote_storage"] = artifact
            if "file_url" in result:
                result["file_url"] = cloud_file
            if "output_file_url" in result:
                result["output_file_url"] = cloud_file
            if "manifest_url" in result:
                result["manifest_url"] = None
            if "output_manifest_url" in result:
                result["output_manifest_url"] = None
            if "path" in result:
                result["path"] = None
            if "output_path" in result:
                result["output_path"] = None
        if isinstance(value.get("raster_layer"), dict):
            layer = dict(result["raster_layer"])
            layer_artifact = by_local.get(os.path.realpath(str(value["raster_layer"].get("path") or "")))
            layer_artifact = layer_artifact or by_basename.get(str(value["raster_layer"].get("filename") or ""))
            if not layer_artifact and artifact:
                layer_artifact = artifact
            if layer_artifact:
                query = f"bucket={urllib.parse.quote(layer_artifact['bucket'])}&path={urllib.parse.quote(layer_artifact['path'], safe='/')}"
                layer["url"] = f"/api/cloud/raster/preview?{query}&band=1&cmap=rdylgn&max_dim=1024"
                layer["tile_url"] = f"/api/cloud/raster/tiles/{{z}}/{{x}}/{{y}}.png?{query}&band=1&cmap=rdylgn"
                layer["file_url"] = f"/api/cloud/storage/file?{query}"
                layer["remote_storage"] = layer_artifact
                layer["path"] = None
            result["raster_layer"] = layer
        return result

    published = rewrite(published)
    dashboard = {}
    for job in published.get("jobs", []) if isinstance(published.get("jobs"), list) else []:
        result = job.get("result") if isinstance(job, dict) else None
        candidate = result.get("outputs", {}).get("dashboard") if isinstance(result, dict) else None
        if isinstance(candidate, dict):
            dashboard = candidate
    if dashboard:
        save_snapshot(project_id, dashboard)
    published["cloud_artifacts"] = {"bucket": BUCKET_NAME, "files": list(files.values()), "snapshot_saved": bool(dashboard)}
    return published
