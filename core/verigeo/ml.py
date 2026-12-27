# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""VeriGeo spatial machine-learning and segmentation verification."""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from core.verigeo.records import VerificationReport
from core.verigeo.spatial_stats import compute_global_moran


def verify_spatial_ml(
    y_true: Sequence[float],
    y_pred: Sequence[float],
    train_coords: Optional[Sequence[Tuple[float, float]]] = None,
    test_coords: Optional[Sequence[Tuple[float, float]]] = None,
    X_train: Optional[Sequence[Sequence[float]]] = None,
    X_test: Optional[Sequence[Sequence[float]]] = None,
    task_type: str = "classification",
    min_separation_distance: Optional[float] = None,
    reported_metric: Optional[str] = None,
) -> VerificationReport:
    """Audit spatial ML splits, leakage, imbalance, covariate shift, and residual autocorrelation."""
    report = VerificationReport(subject=f"spatial_ml_{task_type}", kind="ml")
    yt = np.asarray(y_true, dtype=float)
    yp = np.asarray(y_pred, dtype=float)
    if yt.size == 0 or yt.shape != yp.shape:
        report.add("ml_shape_mismatch", "error", "y_true and y_pred must be non-empty arrays with identical shape.")
        return report
    if not (np.all(np.isfinite(yt)) and np.all(np.isfinite(yp))):
        report.add("ml_nonfinite_predictions", "error", "y_true or y_pred contains NaN/Inf values.")
        return report

    # Constant predictions check.
    if np.unique(yp).size == 1:
        report.add("constant_predictions", "error", f"Model emitted constant prediction ({float(yp[0])}).")

    # 1. Spatial data leakage check between train and test coordinates.
    if train_coords is not None and test_coords is not None:
        tr = np.asarray(train_coords, dtype=float)
        te = np.asarray(test_coords, dtype=float)
        if tr.size and te.size:
            diff = te[:, None, :] - tr[None, :, :]
            dists = np.sqrt(np.sum(diff ** 2, axis=-1))
            nn_dists = np.min(dists, axis=1)
            exact_overlap = int(np.sum(nn_dists <= 1e-9))
            if exact_overlap > 0:
                report.add(
                    "spatial_leakage_exact_overlap",
                    "error",
                    f"{exact_overlap} test location(s) overlap exactly with training locations; use spatial block CV.",
                    {"overlap_count": exact_overlap},
                )
            elif min_separation_distance is not None:
                too_close = int(np.sum(nn_dists < float(min_separation_distance)))
                if too_close > 0:
                    frac = too_close / len(te)
                    report.add(
                        "spatial_leakage_buffer",
                        "warning" if frac < 0.25 else "error",
                        f"{too_close}/{len(te)} ({frac * 100:.1f}%) test points fall inside the minimum spatial buffer ({min_separation_distance}).",
                        {"fraction": round(frac, 4), "min_nn_dist": round(float(np.min(nn_dists)), 6)},
                    )

    # 2. Feature integrity & covariate shift (AOA proxy).
    if X_train is not None and X_test is not None:
        Xtr = np.asarray(X_train, dtype=float)
        Xte = np.asarray(X_test, dtype=float)
        if Xtr.ndim == 1:
            Xtr = Xtr[:, None]
        if Xte.ndim == 1:
            Xte = Xte[:, None]
        if not np.all(np.isfinite(Xtr)) or not np.all(np.isfinite(Xte)):
            report.add("ml_feature_nonfinite", "error", "Feature matrices contain NaN/Inf values.")
        else:
            stds = np.std(Xtr, axis=0)
            const_cols = [int(i) for i, s in enumerate(stds) if s <= 1e-12]
            if const_cols:
                report.add("constant_features", "warning", f"Constant feature column(s) detected: {const_cols}.", {"columns": const_cols})
            lo = np.min(Xtr, axis=0)
            hi = np.max(Xtr, axis=0)
            oob = np.any((Xte < lo) | (Xte > hi), axis=1)
            oob_frac = float(np.mean(oob))
            if oob_frac > 0.15:
                report.add(
                    "covariate_shift_extrapolation",
                    "warning",
                    f"{oob_frac * 100:.1f}% of test/inference samples fall outside training feature range (Area of Applicability warning).",
                    {"oob_fraction": round(oob_frac, 4)},
                )

    # 3. Class imbalance & metric appropriateness.
    if task_type == "classification":
        classes, counts = np.unique(yt, return_counts=True)
        if len(classes) >= 2:
            maj_frac = float(np.max(counts) / np.sum(counts))
            if maj_frac >= 0.80 and (reported_metric or "").lower() == "accuracy":
                report.add(
                    "imbalanced_accuracy_metric",
                    "warning",
                    f"Dataset is imbalanced (majority class={maj_frac * 100:.1f}%); report macro-F1/IoU/PR-AUC instead of raw accuracy alone.",
                    {"majority_fraction": round(maj_frac, 4)},
                )
    else:
        # Regression residual spatial autocorrelation check.
        resid = yt - yp
        if test_coords is not None and len(test_coords) >= 6:
            moran = compute_global_moran(resid, test_coords, k=min(4, max(1, len(test_coords) - 2)), permutations=199)
            if moran.get("ok") and float(moran["p_sim"]) < 0.05 and abs(float(moran["I"])) > 0.2:
                report.add(
                    "ml_residual_spatial_autocorrelation",
                    "warning",
                    f"Regression test residuals exhibit spatial autocorrelation (Moran's I={moran['I']:.3f}, p={moran['p_sim']:.4f}).",
                    moran,
                )

    return report


def verify_segmentation_mask_alignment(
    mask_path: str,
    source_raster_path: str,
) -> VerificationReport:
    """Verify segmentation mask CRS, transform, shape, and non-trivial coverage vs source raster."""
    import rasterio

    report = VerificationReport(subject=os.path.basename(mask_path), kind="segmentation_mask")
    if not os.path.isfile(mask_path) or not os.path.isfile(source_raster_path):
        report.add("missing_raster_file", "error", "Mask or source raster file does not exist.")
        return report
    with rasterio.open(mask_path) as mds, rasterio.open(source_raster_path) as sds:
        if mds.crs != sds.crs:
            report.add("mask_crs_mismatch", "error", f"Mask CRS ({mds.crs}) differs from source CRS ({sds.crs}).")
        if mds.shape != sds.shape:
            report.add("mask_shape_mismatch", "error", f"Mask shape {mds.shape} differs from source shape {sds.shape}.")
        if not mds.transform.almost_equals(sds.transform):
            report.add("mask_transform_mismatch", "error", "Mask geotransform does not match source raster transform.")
        arr = mds.read(1)
        pos_frac = float(np.mean(arr > 0))
        if pos_frac == 0.0:
            report.add("empty_segmentation_mask", "warning", "Segmentation mask contains 0 foreground pixels.")
        else:
            report.add("mask_coverage", "info", f"Foreground mask covers {pos_frac * 100:.2f}% of scene.", {"positive_fraction": round(pos_frac, 5)})
    return report
