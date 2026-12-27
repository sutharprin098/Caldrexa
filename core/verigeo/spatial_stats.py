# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Real spatial statistics estimators and diagnostics (Moran's I, FDR LISA, Gi*, GWR, residuals).

Zero external PySAL dependency required — implemented cleanly in NumPy/SciPy
so Caldrexa runs full spatial diagnostics everywhere.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from scipy import stats

from core.verigeo.records import VerificationReport


def _benjamini_hochberg(p_values: np.ndarray, alpha: float = 0.05) -> np.ndarray:
    m = len(p_values)
    if m == 0:
        return np.array([], dtype=float)
    order = np.argsort(p_values)
    ranked = p_values[order]
    q = ranked * m / np.arange(1, m + 1)
    q = np.minimum.accumulate(q[::-1])[::-1]
    q = np.clip(q, 0.0, 1.0)
    out = np.empty_like(q)
    out[order] = q
    return out


def _knn_weights(coords: np.ndarray, k: int = 4) -> np.ndarray:
    n = coords.shape[0]
    if n < 2:
        return np.zeros((n, n), dtype=float)
    k = max(1, min(k, n - 1))
    diff = coords[:, None, :] - coords[None, :, :]
    dist = np.sqrt(np.sum(diff ** 2, axis=-1))
    np.fill_diagonal(dist, np.inf)
    w = np.zeros((n, n), dtype=float)
    for i in range(n):
        idx = np.argpartition(dist[i], k)[:k]
        w[i, idx] = 1.0 / k
    return w


def compute_global_moran(
    values: Sequence[float],
    coords: Sequence[Tuple[float, float]],
    weights: Optional[np.ndarray] = None,
    k: int = 4,
    permutations: int = 499,
    seed: int = 42,
) -> Dict[str, Any]:
    """Compute Global Moran's I and conditional permutation pseudo p-value."""
    y = np.asarray(values, dtype=float)
    xy = np.asarray(coords, dtype=float)
    valid = np.isfinite(y) & np.all(np.isfinite(xy), axis=1)
    y = y[valid]
    xy = xy[valid]
    n = len(y)
    if n < 4:
        return {"ok": False, "error": "Global Moran's I requires at least 4 valid observations.", "n": n}
    z = y - y.mean()
    denom = float(np.sum(z ** 2))
    if denom <= 1e-12:
        return {"ok": False, "error": "Variable has zero variance.", "n": n}
    w = np.asarray(weights, dtype=float) if weights is not None else _knn_weights(xy, k=k)
    s0 = float(w.sum())
    if s0 <= 0:
        return {"ok": False, "error": "Spatial weight matrix sum is zero.", "n": n}
    i_obs = float((n / s0) * (z @ w @ z) / denom)
    rng = np.random.default_rng(seed)
    more_extreme = 0
    expected = -1.0 / (n - 1)
    for _ in range(permutations):
        zp = rng.permutation(z)
        ip = float((n / s0) * (zp @ w @ zp) / denom)
        if abs(ip - expected) >= abs(i_obs - expected):
            more_extreme += 1
    p_sim = (more_extreme + 1) / (permutations + 1)
    return {
        "ok": True,
        "I": round(i_obs, 6),
        "expected_I": round(expected, 6),
        "p_sim": round(float(p_sim), 6),
        "n": n,
        "permutations": permutations,
    }


def compute_local_moran_fdr(
    values: Sequence[float],
    coords: Sequence[Tuple[float, float]],
    k: int = 4,
    permutations: int = 199,
    alpha: float = 0.05,
    seed: int = 42,
) -> Dict[str, Any]:
    """Local Moran's I (LISA) with Benjamini-Hochberg FDR multiple-testing adjustment."""
    y = np.asarray(values, dtype=float)
    xy = np.asarray(coords, dtype=float)
    valid = np.isfinite(y) & np.all(np.isfinite(xy), axis=1)
    y = y[valid]
    xy = xy[valid]
    n = len(y)
    if n < 5:
        return {"ok": False, "error": "Local Moran's I requires at least 5 valid observations.", "n": n}
    std = float(y.std(ddof=1))
    if std <= 1e-12:
        return {"ok": False, "error": "Zero variance in attribute values.", "n": n}
    z = (y - y.mean()) / std
    w = _knn_weights(xy, k=k)
    local_i = z * (w @ z)
    rng = np.random.default_rng(seed)
    p_vals = np.ones(n, dtype=float)
    for i in range(n):
        others = np.delete(z, i)
        sim_lags = []
        wi = w[i]
        nz = np.where(wi > 0)[0]
        deg = len(nz)
        if deg == 0:
            continue
        for _ in range(permutations):
            samp = rng.choice(others, size=deg, replace=False)
            sim_lags.append(z[i] * float(np.sum(wi[nz] * samp)))
        sim_arr = np.asarray(sim_lags)
        p_vals[i] = (np.sum(np.abs(sim_arr) >= abs(local_i[i])) + 1) / (permutations + 1)
    q_vals = _benjamini_hochberg(p_vals, alpha=alpha)
    return {
        "ok": True,
        "n": n,
        "local_i": [round(float(v), 5) for v in local_i],
        "p_values": [round(float(v), 5) for v in p_vals],
        "fdr_q_values": [round(float(v), 5) for v in q_vals],
        "significant_raw_count": int(np.sum(p_vals < alpha)),
        "significant_fdr_count": int(np.sum(q_vals < alpha)),
        "multiple_testing_correction": "benjamini_hochberg_fdr",
    }


def compute_getis_ord_gi_star(
    values: Sequence[float],
    coords: Sequence[Tuple[float, float]],
    k: int = 4,
    alpha: float = 0.05,
) -> Dict[str, Any]:
    """Compute Getis-Ord Gi* hot/cold spot z-scores with FDR adjustment."""
    y = np.asarray(values, dtype=float)
    xy = np.asarray(coords, dtype=float)
    valid = np.isfinite(y) & np.all(np.isfinite(xy), axis=1)
    y = y[valid]
    xy = xy[valid]
    n = len(y)
    if n < 5:
        return {"ok": False, "error": "Getis-Ord Gi* requires at least 5 observations.", "n": n}
    w = _knn_weights(xy, k=k)
    np.fill_diagonal(w, 1.0)
    # Row-sum for Gi*
    x_bar = float(y.mean())
    s = float(np.sqrt(np.mean(y ** 2) - x_bar ** 2))
    if s <= 1e-12:
        return {"ok": False, "error": "Zero variance in values.", "n": n}
    z_scores = np.zeros(n, dtype=float)
    for i in range(n):
        wi = w[i]
        sum_w = float(wi.sum())
        sum_w2 = float(np.sum(wi ** 2))
        denom = s * math.sqrt(max((n * sum_w2 - sum_w ** 2) / max(n - 1, 1), 1e-12))
        z_scores[i] = (float(np.sum(wi * y)) - x_bar * sum_w) / denom
    p_vals = 2.0 * (1.0 - stats.norm.cdf(np.abs(z_scores)))
    q_vals = _benjamini_hochberg(p_vals, alpha=alpha)
    return {
        "ok": True,
        "n": n,
        "z_scores": [round(float(v), 4) for v in z_scores],
        "p_values": [round(float(v), 5) for v in p_vals],
        "fdr_q_values": [round(float(v), 5) for v in q_vals],
        "hotspot_count_fdr": int(np.sum((q_vals < alpha) & (z_scores > 0))),
        "coldspot_count_fdr": int(np.sum((q_vals < alpha) & (z_scores < 0))),
    }


def compute_gwr_diagnostics(
    y: Sequence[float],
    X: Sequence[Sequence[float]],
    coords: Sequence[Tuple[float, float]],
    bandwidth_k: Optional[int] = None,
) -> Dict[str, Any]:
    """Fit adaptive-bandwidth Gaussian GWR and audit local collinearity & residual autocorrelation."""
    yv = np.asarray(y, dtype=float)
    Xm = np.asarray(X, dtype=float)
    if Xm.ndim == 1:
        Xm = Xm[:, None]
    xy = np.asarray(coords, dtype=float)
    n, p = Xm.shape
    design = np.column_stack([np.ones(n), Xm])
    k = int(bandwidth_k or max(p + 3, int(round(n * 0.4))))
    k = max(p + 2, min(k, n))
    if n <= p + 2:
        return {"ok": False, "error": f"GWR requires n ({n}) > p + 2 ({p + 2})."}

    diff = xy[:, None, :] - xy[None, :, :]
    dist = np.sqrt(np.sum(diff ** 2, axis=-1))
    preds = np.zeros(n, dtype=float)
    max_cond = 0.0
    degenerate = 0
    for i in range(n):
        bw = float(np.partition(dist[i], k - 1)[k - 1])
        if bw <= 1e-12:
            degenerate += 1
            bw = max(float(np.max(dist[i])), 1e-6)
        w = np.exp(-0.5 * (dist[i] / bw) ** 2)
        sqrt_w = np.sqrt(w)
        xw = design * sqrt_w[:, None]
        yw = yv * sqrt_w
        try:
            cond = float(np.linalg.cond(xw))
            max_cond = max(max_cond, cond)
            beta, *_ = np.linalg.lstsq(xw, yw, rcond=None)
            preds[i] = float(design[i] @ beta)
        except np.linalg.LinAlgError:
            degenerate += 1
            preds[i] = float(yv.mean())
    resid = yv - preds
    ss_res = float(np.sum(resid ** 2))
    ss_tot = float(np.sum((yv - yv.mean()) ** 2))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 1e-12 else 0.0
    rmse = float(np.sqrt(ss_res / n))
    resid_moran = compute_global_moran(resid, xy, k=min(4, max(1, n - 2)), permutations=199)
    return {
        "ok": True,
        "n": n,
        "bandwidth_k": k,
        "local_r2": round(r2, 5),
        "rmse": round(rmse, 5),
        "max_local_condition_number": round(max_cond, 2),
        "degenerate_locations": degenerate,
        "residual_moran": resid_moran,
    }


def verify_spatial_regression_residuals(
    residuals: Sequence[float],
    coords: Sequence[Tuple[float, float]],
    crs_is_geographic: bool = False,
    alpha: float = 0.05,
) -> VerificationReport:
    """Verify spatial regression residuals for remaining spatial autocorrelation and CRS unit errors."""
    report = VerificationReport(subject="spatial_regression", kind="spatial_statistics")
    if crs_is_geographic:
        report.add(
            "geographic_crs_distance_weights",
            "warning",
            "Spatial weights/bandwidth computed on geographic (degree) CRS; project to metric CRS for isotropic distances.",
        )
    res = compute_global_moran(residuals, coords, permutations=399)
    if not res.get("ok"):
        report.add("residual_moran_failed", "warning", str(res.get("error")))
        return report
    p_sim = float(res["p_sim"])
    i_val = float(res["I"])
    if p_sim < alpha and abs(i_val) > 0.15:
        report.add(
            "residual_spatial_autocorrelation",
            "warning",
            f"Model residuals remain significantly spatially autocorrelated (Moran's I={i_val:.3f}, p={p_sim:.4f}); consider spatial lag/error or GWR.",
            res,
        )
    else:
        report.add(
            "residual_spatial_independence",
            "info",
            f"Residuals show no strong spatial autocorrelation (Moran's I={i_val:.3f}, p={p_sim:.4f}).",
            res,
        )
    return report
