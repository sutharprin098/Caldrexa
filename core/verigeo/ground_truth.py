# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Independent ground-truth scientific accuracy evaluation helpers."""
from __future__ import annotations

import math
from typing import Any, Dict, Optional, Sequence

import numpy as np


def evaluate_regression(y_true: Sequence[float], y_pred: Sequence[float]) -> Dict[str, Any]:
    yt = np.asarray(y_true, dtype=float)
    yp = np.asarray(y_pred, dtype=float)
    valid = np.isfinite(yt) & np.isfinite(yp)
    yt, yp = yt[valid], yp[valid]
    if yt.size == 0:
        return {"ok": False, "error": "No valid overlapping samples."}
    err = yp - yt
    mae = float(np.mean(np.abs(err)))
    rmse = float(np.sqrt(np.mean(err ** 2)))
    bias = float(np.mean(err))
    ss_tot = float(np.sum((yt - yt.mean()) ** 2))
    r2 = float(1.0 - np.sum(err ** 2) / ss_tot) if ss_tot > 1e-12 else 0.0
    return {
        "ok": True,
        "n": int(yt.size),
        "mae": round(mae, 6),
        "rmse": round(rmse, 6),
        "bias": round(bias, 6),
        "r2": round(r2, 6),
    }


def evaluate_classification(y_true: Sequence[Any], y_pred: Sequence[Any]) -> Dict[str, Any]:
    yt = np.asarray(y_true)
    yp = np.asarray(y_pred)
    if yt.size == 0 or yt.shape != yp.shape:
        return {"ok": False, "error": "Invalid arrays."}
    acc = float(np.mean(yt == yp))
    classes = np.unique(np.concatenate([yt, yp]))
    f1s = []
    ious = []
    for c in classes:
        tp = float(np.sum((yt == c) & (yp == c)))
        fp = float(np.sum((yt != c) & (yp == c)))
        fn = float(np.sum((yt == c) & (yp != c)))
        prec = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        rec = tp / (tp + fn) if (tp + fn) > 0 else 0.0
        f1 = 2 * prec * rec / (prec + rec) if (prec + rec) > 0 else 0.0
        iou = tp / (tp + fp + fn) if (tp + fp + fn) > 0 else 0.0
        f1s.append(f1)
        ious.append(iou)
    return {
        "ok": True,
        "n": int(yt.size),
        "accuracy": round(acc, 6),
        "macro_f1": round(float(np.mean(f1s)), 6),
        "mean_iou": round(float(np.mean(ious)), 6),
    }


def evaluate_raster_accuracy(
    pred_path: str,
    truth_path: str,
    *,
    expected_units: Optional[str] = None,
    actual_units: Optional[str] = None,
    expected_time: Optional[str] = None,
    actual_time: Optional[str] = None,
    tol: float = 1e-6,
) -> Dict[str, Any]:
    """Compare predicted raster against independent ground truth with strict spatial/unit/temporal checks.

    Rejects spatially misaligned rasters (CRS, shape, affine transform, pixel resolution,
    or spatial extent mismatch) even when raw pixel arrays are identical.
    """
    import rasterio

    if expected_units and actual_units and str(expected_units).strip().lower() != str(actual_units).strip().lower():
        return {
            "ok": False,
            "scientifically_verified": False,
            "error": f"Unit mismatch: pred={actual_units!r} vs truth={expected_units!r}",
        }
    if expected_time and actual_time and str(expected_time).strip() != str(actual_time).strip():
        return {
            "ok": False,
            "scientifically_verified": False,
            "error": f"Temporal mismatch: pred={actual_time!r} vs truth={expected_time!r}",
        }

    with rasterio.open(pred_path) as pds, rasterio.open(truth_path) as tds:
        if pds.crs != tds.crs:
            return {
                "ok": False,
                "scientifically_verified": False,
                "error": f"Spatial misalignment (CRS mismatch): pred={pds.crs} vs truth={tds.crs}",
            }
        if pds.shape != tds.shape:
            return {
                "ok": False,
                "scientifically_verified": False,
                "error": f"Spatial misalignment (shape mismatch): pred={pds.shape} vs truth={tds.shape}",
            }
        pt = tuple(pds.transform)[:6]
        tt = tuple(tds.transform)[:6]
        if any(abs(float(a) - float(b)) > tol for a, b in zip(pt, tt)):
            return {
                "ok": False,
                "scientifically_verified": False,
                "error": f"Spatial misalignment (affine transform mismatch): pred={pt} vs truth={tt}",
            }
        if any(abs(float(a) - float(b)) > tol for a, b in zip(pds.res, tds.res)):
            return {
                "ok": False,
                "scientifically_verified": False,
                "error": f"Spatial misalignment (resolution mismatch): pred={pds.res} vs truth={tds.res}",
            }
        if any(abs(float(a) - float(b)) > tol for a, b in zip(pds.bounds, tds.bounds)):
            return {
                "ok": False,
                "scientifically_verified": False,
                "error": f"Spatial misalignment (extent mismatch): pred={tuple(pds.bounds)} vs truth={tuple(tds.bounds)}",
            }
        if pds.nodata is not None and tds.nodata is not None:
            if not (math.isnan(float(pds.nodata)) and math.isnan(float(tds.nodata))) and abs(float(pds.nodata) - float(tds.nodata)) > tol:
                return {
                    "ok": False,
                    "scientifically_verified": False,
                    "error": f"NoData mismatch: pred={pds.nodata} vs truth={tds.nodata}",
                }
        pa = pds.read(1, masked=True).astype("float64").filled(np.nan)
        ta = tds.read(1, masked=True).astype("float64").filled(np.nan)
    res = evaluate_regression(ta.ravel(), pa.ravel())
    if res.get("ok"):
        finite_t = ta[np.isfinite(ta) & np.isfinite(pa)]
        span = float(np.max(finite_t) - np.min(finite_t)) if finite_t.size else 0.0
        res["nrmse"] = round(res["rmse"] / span, 6) if span > 1e-12 else 0.0
        res["scientifically_verified"] = True
        res["spatial_checks"] = {
            "crs_matched": True,
            "transform_matched": True,
            "resolution_matched": True,
            "bounds_matched": True,
            "nodata_matched": True,
        }
    else:
        res["scientifically_verified"] = False
    return res
