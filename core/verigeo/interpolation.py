# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Coverage-aware areal interpolation with explicit mass accounting.

Fixes over upstream VeriGeo's ``pycnophylactic_areal_interpolation``:

* Partial spatial coverage was hidden: the "mass conserved" flag compared target mass with the
  mass of only the *covered* source zones, so a target layer covering half of the study region
  still reported ``mass_conserved=True``.  Here coverage is computed per source zone and per target
  zone, lost mass is reported against the *total* source mass, and the result is only flagged
  conserved when the lost mass is inside tolerance.
* Intensive variables of uncovered targets were filled with the *global source mean* (a fabricated
  value).  Here they are NaN, with a per-target coverage column.
* ``make_valid`` could silently return GeometryCollections / change areas by large factors.  Repairs
  go through :func:`safe_make_valid`, which refuses an unsafe repair.
* Support-ratio diagnostics (MAUP): median source area / median target area is reported so a caller
  can see when the problem is a disaggregation from much coarser zones.

Methods
-------
``areal_weighting``  : classic Goodchild & Lam (1980) area-proportional allocation.
``pycnophylactic``   : Tobler (1979) smoothed density weights, normalised per source zone.  Smoothing
                       is evaluated on a lattice (diagnostic approximation of the continuous surface).
Which method is *more accurate* is data dependent; the caller (or the model-selection layer) should
choose using held-out zones, not by assumption.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

try:
    import geopandas as gpd
    import shapely
    from shapely.geometry import GeometryCollection
    from shapely.validation import make_valid
except Exception:  # pragma: no cover
    gpd = None

from .crs_units import bounds_wgs84, choose_metric_crs, crs_facts


def safe_make_valid(geom: Any, *, max_area_change: float = 0.01) -> Tuple[Any, Dict[str, Any]]:
    """Repair a geometry only when the repair is demonstrably safe.

    Returns ``(geometry, info)``.  The repair is rejected (original returned, ``info['applied']``
    False) when the repaired geometry loses its dimension (polygon -> lines/points) or changes area by
    more than ``max_area_change`` (relative), because such a "repair" silently alters the data.
    """
    if geom is None or geom.is_empty or geom.is_valid:
        return geom, {"applied": False, "reason": "already valid or empty"}
    before_area = float(geom.area) if geom.geom_type in {"Polygon", "MultiPolygon"} else None
    try:
        fixed = make_valid(geom, method="structure") if hasattr(shapely, "make_valid") else make_valid(geom)
    except TypeError:
        fixed = make_valid(geom)
    except Exception as exc:  # pragma: no cover
        return geom, {"applied": False, "reason": f"make_valid failed: {exc}"}
    if before_area is not None:
        polys = _polygonal_part(fixed)
        if polys is None or polys.is_empty:
            return geom, {"applied": False, "reason": "repair lost polygon dimension"}
        after_area = float(polys.area)
        if before_area > 0 and abs(after_area - before_area) / before_area > max_area_change:
            return geom, {"applied": False, "reason": f"repair changes area by {abs(after_area-before_area)/before_area:.2%}"}
        fixed = polys
    return fixed, {"applied": True, "area_before": before_area, "area_after": float(fixed.area) if before_area is not None else None}


def _polygonal_part(geom: Any) -> Any:
    if geom.geom_type in {"Polygon", "MultiPolygon"}:
        return geom
    if isinstance(geom, GeometryCollection) or geom.geom_type == "GeometryCollection":
        parts = [g for g in geom.geoms if g.geom_type in {"Polygon", "MultiPolygon"}]
        if not parts:
            return None
        return shapely.union_all(parts) if hasattr(shapely, "union_all") else parts[0]
    return None


def _prepare(gdf: "gpd.GeoDataFrame") -> Tuple["gpd.GeoDataFrame", int]:
    gdf = gdf[gdf.geometry.notna() & ~gdf.geometry.is_empty].copy()
    n_fixed = 0
    new = []
    for g in gdf.geometry:
        fixed, info = safe_make_valid(g)
        n_fixed += int(info.get("applied", False))
        new.append(fixed)
    gdf["geometry"] = new
    return gdf, n_fixed


def _tobler_weights(src: "gpd.GeoDataFrame", col: str, inter: "gpd.GeoDataFrame", grid_resolution: int,
                    iterations: int, relaxation: float) -> np.ndarray:
    minx, miny, maxx, maxy = src.total_bounds
    res = max(int(grid_resolution), 8)
    xs = np.linspace(minx + 0.5 * (maxx - minx) / res, maxx - 0.5 * (maxx - minx) / res, res)
    ys = np.linspace(miny + 0.5 * (maxy - miny) / res, maxy - 0.5 * (maxy - miny) / res, res)
    xx, yy = np.meshgrid(xs, ys)
    pts = gpd.GeoDataFrame({"_c": np.arange(xx.size)}, geometry=gpd.points_from_xy(xx.ravel(), yy.ravel()), crs=src.crs)
    j = gpd.sjoin(pts, src[["_src_id", "geometry"]], how="left", predicate="within").drop_duplicates("_c")
    zone = j["_src_id"].fillna(-1).to_numpy(dtype=int).reshape(res, res)
    vals = src[col].astype(float).fillna(0.0).to_numpy()
    rho = np.zeros((res, res))
    for sid, v in enumerate(vals):
        m = zone == sid
        n = int(m.sum())
        if n:
            rho[m] = v / n
    for _ in range(iterations):
        p = np.pad(rho, 1, mode="edge")
        avg = 0.25 * (p[1:-1, :-2] + p[1:-1, 2:] + p[:-2, 1:-1] + p[2:, 1:-1])
        rho = np.maximum((1 - relaxation) * rho + relaxation * avg, 0.0)
        for sid, v in enumerate(vals):
            m = zone == sid
            s = float(rho[m].sum())
            if s > 1e-12:
                rho[m] *= v / s
    c = inter.geometry.centroid
    gx = np.clip(((c.x.to_numpy() - minx) / max(maxx - minx, 1e-9) * (res - 1)).round().astype(int), 0, res - 1)
    gy = np.clip(((c.y.to_numpy() - miny) / max(maxy - miny, 1e-9) * (res - 1)).round().astype(int), 0, res - 1)
    return np.maximum(rho[gy, gx], 1e-9)


def areal_interpolate(
    source: "gpd.GeoDataFrame",
    target: "gpd.GeoDataFrame",
    extensive: Optional[Sequence[str]] = None,
    intensive: Optional[Sequence[str]] = None,
    *,
    method: str = "areal_weighting",
    allow_partial_coverage: bool = False,
    coverage_tolerance: float = 1e-3,
    min_target_coverage: float = 0.5,
    grid_resolution: int = 40,
    iterations: int = 35,
    relaxation: float = 0.8,
) -> Tuple["gpd.GeoDataFrame", Dict[str, Any]]:
    """Interpolate attributes from ``source`` zones to ``target`` zones with full accounting."""
    if gpd is None:  # pragma: no cover
        raise RuntimeError("GeoPandas is required for areal interpolation")
    extensive = list(extensive or [])
    intensive = list(intensive or [])
    if source.crs is None or target.crs is None:
        raise ValueError("source and target must have an explicit CRS")
    if method not in {"areal_weighting", "pycnophylactic"}:
        raise ValueError(f"unknown interpolation method {method!r}")

    # equal-area working CRS (measured, extent-aware)
    facts = crs_facts(source.crs)
    work_crs = source.crs
    if not (facts.is_projected and facts.is_equal_area and facts.metres_per_unit and abs(facts.metres_per_unit - 1) < 1e-9):
        choice = choose_metric_crs(bounds_wgs84(source), equal_area=True)
        work_crs = choice.crs
    src, fixed_s = _prepare(source.to_crs(work_crs))
    tgt, fixed_t = _prepare(target.to_crs(work_crs))
    src = src.reset_index(drop=True)
    tgt = tgt.reset_index(drop=True)
    src["_src_id"] = np.arange(len(src))
    tgt["_tgt_id"] = np.arange(len(tgt))
    src["_src_area"] = src.geometry.area
    tgt["_tgt_area"] = tgt.geometry.area
    keep_geom = [c for c in ("geometry",)]
    inter = gpd.overlay(
        src[["_src_id", "_src_area", *extensive, *intensive, *keep_geom]],
        tgt[["_tgt_id", "_tgt_area", *keep_geom]],
        how="intersection", keep_geom_type=True,
    )
    inter["_a"] = inter.geometry.area
    inter = inter[inter["_a"] > 0].copy()

    cov_src = inter.groupby("_src_id")["_a"].sum().reindex(src["_src_id"]).fillna(0.0)
    src_cov_frac = (cov_src.to_numpy() / src["_src_area"].to_numpy().clip(min=1e-12)).clip(0, 1.0 + 1e-6)
    cov_tgt = inter.groupby("_tgt_id")["_a"].sum().reindex(tgt["_tgt_id"]).fillna(0.0)
    tgt_cov_frac = (cov_tgt.to_numpy() / tgt["_tgt_area"].to_numpy().clip(min=1e-12)).clip(0, 1.0 + 1e-6)

    diag: Dict[str, Any] = {
        "method": method,
        "working_crs": work_crs.to_string() if hasattr(work_crs, "to_string") else str(work_crs),
        "geometries_repaired": {"source": fixed_s, "target": fixed_t},
        "coverage": {
            "source_min": float(src_cov_frac.min()) if len(src_cov_frac) else None,
            "source_mean": float(src_cov_frac.mean()) if len(src_cov_frac) else None,
            "source_zones_not_fully_covered": int((src_cov_frac < 1 - coverage_tolerance).sum()),
            "target_min": float(tgt_cov_frac.min()) if len(tgt_cov_frac) else None,
            "target_mean": float(tgt_cov_frac.mean()) if len(tgt_cov_frac) else None,
            "target_zones_not_fully_covered": int((tgt_cov_frac < 1 - coverage_tolerance).sum()),
        },
        "support_ratio_median_source_to_target_area": float(np.median(src["_src_area"]) / max(np.median(tgt["_tgt_area"]), 1e-12)),
        "extensive": {},
        "intensive": {},
        "warnings": [],
    }
    partial = diag["coverage"]["source_zones_not_fully_covered"] > 0
    diag["partial_coverage"] = bool(partial)
    if partial:
        diag["warnings"].append(
            f"{diag['coverage']['source_zones_not_fully_covered']} source zone(s) are not fully covered by the target layer "
            f"(min coverage {diag['coverage']['source_min']:.3f}); extensive mass outside the target extent is lost"
        )
    if diag["support_ratio_median_source_to_target_area"] > 10.0:
        diag["warnings"].append(
            "source zones are >10x larger than target zones (disaggregation): assumes uniform density inside each "
            "source zone; expect large errors where density varies"
        )
    out = tgt.drop(columns=["_tgt_area"]).copy()

    for col in extensive:
        vals = src[col].astype(float)
        if method == "pycnophylactic":
            w = _tobler_weights(src, col, inter, grid_resolution, iterations, relaxation)
            raw = inter["_a"].to_numpy() * w
            tot = inter.assign(_raw=raw).groupby("_src_id")["_raw"].transform("sum").clip(lower=1e-12).to_numpy()
            frac = raw / tot       # all of the source mass goes to covered pieces (normalised)
        else:
            frac = (inter["_a"] / inter["_src_area"]).to_numpy()
        alloc = inter[col].astype(float).to_numpy() * frac
        tsum = inter.assign(_alloc=alloc).groupby("_tgt_id")["_alloc"].sum()
        out[col] = out["_tgt_id"].map(tsum).fillna(0.0)
        src_total = float(vals.fillna(0.0).sum())
        tgt_total = float(out[col].sum())
        lost = src_total - tgt_total
        rel = abs(lost) / max(abs(src_total), 1e-12)
        conserved = rel <= max(coverage_tolerance, 1e-6)
        diag["extensive"][col] = {
            "source_total": src_total, "target_total": tgt_total, "lost_mass": lost,
            "relative_mass_error": rel, "mass_conserved": bool(conserved),
            "source_nan_count": int(vals.isna().sum()),
        }
    for col in intensive:
        w = inter[col].astype(float) * inter["_a"]
        num = inter.assign(_w=w).groupby("_tgt_id")["_w"].sum()
        den = inter.groupby("_tgt_id")["_a"].sum()
        est = (num / den).reindex(out["_tgt_id"])
        est[tgt_cov_frac < min_target_coverage] = np.nan   # never invent values for uncovered targets
        out[col] = est.to_numpy()
        diag["intensive"][col] = {
            "targets_without_estimate": int(out[col].isna().sum()),
            "min_target_coverage_required": min_target_coverage,
            "note": "area-weighted mean over covered overlap only; unsuitable for medians/ratios of totals (use numerator/denominator)",
        }
    out["_coverage"] = tgt_cov_frac
    out = out.drop(columns=["_tgt_id"])
    all_conserved = all(v["mass_conserved"] for v in diag["extensive"].values()) if diag["extensive"] else True
    diag["status"] = "complete" if (all_conserved and not partial) else "partial"
    if diag["status"] == "partial" and not allow_partial_coverage:
        diag["blocking"] = True
    return out, diag
