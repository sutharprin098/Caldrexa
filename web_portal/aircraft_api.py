# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

import requests

import tempfile

_default_store = Path(__file__).resolve().parent.parent / "data" / "aircraft_analyses.json"
if os.environ.get("VERCEL") or os.environ.get("AWS_LAMBDA_FUNCTION_NAME"):
    STORE = Path(tempfile.gettempdir()) / "caldrexa_data" / "aircraft_analyses.json"
else:
    STORE = _default_store
try:
    STORE.parent.mkdir(parents=True, exist_ok=True)
except OSError:
    STORE = Path(tempfile.gettempdir()) / "caldrexa_data" / "aircraft_analyses.json"
    STORE.parent.mkdir(parents=True, exist_ok=True)
REPLICATE_API = "https://api.replicate.com/v1"
MODEL_OWNER = "mattsays"
MODEL_NAME = "sam3-image"


def _token() -> str:
    return (os.getenv("REPLICATE_API_TOKEN") or "").strip()


def _headers() -> Dict[str, str]:
    token = _token()
    if not token:
        raise RuntimeError("REPLICATE_API_TOKEN is not configured")
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def _read_store():
    if not STORE.exists():
        return {}
    try:
        return json.loads(STORE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_store(value):
    STORE.write_text(json.dumps(value, indent=2), encoding="utf-8")


def connection() -> Dict[str, Any]:
    configured = bool(_token())
    return {
        "replicate_configured": configured,
        "model": f"{MODEL_OWNER}/{MODEL_NAME}",
        "basemap_configured": bool(os.getenv("ARCGIS_API_KEY")),
        "historical_imagery_configured": bool(os.getenv("HISTORICAL_IMAGERY_API_URL")),
        "historical_imagery_note": "Requires a licensed historical imagery API; no imagery is fabricated.",
    }


def create_prediction(image_url: str, classes, threshold: float = 0.5) -> Dict[str, Any]:
    if not image_url.startswith(("https://", "http://")):
        raise ValueError("image_url must be an HTTP(S) URL from the configured imagery provider")
    version = os.getenv("REPLICATE_SAM3_VERSION", "").strip()
    if not version:
        model = requests.get(f"{REPLICATE_API}/models/{MODEL_OWNER}/{MODEL_NAME}", headers=_headers(), timeout=20)
        model.raise_for_status()
        version = model.json().get("latest_version", {}).get("id")
    if not version:
        raise RuntimeError("Replicate model version could not be resolved")
    prompt = " and ".join(classes)
    payload = {"version": version, "input": {
        "image": image_url, "prompt": prompt, "threshold": threshold,
        "mask_only": False, "return_zip": True, "save_overlay": True,
        "mask_color": "green", "mask_opacity": 0.55,
    }}
    response = requests.post(f"{REPLICATE_API}/predictions", headers=_headers(), json=payload, timeout=30)
    response.raise_for_status()
    prediction = response.json()
    analysis_id = str(uuid.uuid4())
    record = {"id": analysis_id, "prediction_id": prediction["id"], "status": prediction.get("status", "starting"), "created_at": time.time(), "classes": classes, "image_url": image_url}
    store = _read_store(); store[analysis_id] = record; _write_store(store)
    record["prediction"] = prediction
    return record


def get_prediction(analysis_id: str) -> Dict[str, Any]:
    store = _read_store(); record = store.get(analysis_id)
    if not record:
        raise KeyError(analysis_id)
    response = requests.get(f"{REPLICATE_API}/predictions/{record['prediction_id']}", headers=_headers(), timeout=20)
    response.raise_for_status()
    prediction = response.json()
    record.update({"status": prediction.get("status"), "output": prediction.get("output"), "error": prediction.get("error"), "completed_at": prediction.get("completed_at")})
    store[analysis_id] = record; _write_store(store)
    record["prediction"] = prediction
    return record


def cancel_prediction(analysis_id: str) -> Dict[str, Any]:
    store = _read_store(); record = store.get(analysis_id)
    if not record:
        raise KeyError(analysis_id)
    response = requests.post(f"{REPLICATE_API}/predictions/{record['prediction_id']}/cancel", headers=_headers(), timeout=20)
    response.raise_for_status()
    record["status"] = "canceled"; store[analysis_id] = record; _write_store(store)
    return record
