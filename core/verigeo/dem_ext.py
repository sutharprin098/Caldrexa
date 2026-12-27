# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Extended DEM hydrology, derived spectral index, and STAC-to-VeriGeo metadata bridge."""
from __future__ import annotations

import math
import os
from typing import Any, Dict, List, Optional

import numpy as np

from core.verigeo.records import VerificationReport, file_digest


def stac_item_to_expectations(stac_item: Dict[str, Any], asset_key: str) -> Dict[str, Any]:
    """Translate STAC item metadata into VeriGeo raster/radiometry expectations."""
    props = (stac_item or {}).get("properties") or {}
    assets = (stac_item or {}).get("assets") or {}
    asset = assets.get(asset_key) or {}
    rb_list = asset.get("raster:bands") or []
    rb = rb_list[0] if rb_list and isinstance(rb_list[0], dict) else {}
    eo_bands = asset.get("eo:bands") or []

    exp: Dict[str, Any] = {
        "asset_key": asset_key,
        "collection": stac_item.get("collection"),
        "datetime": props.get("datetime"),
        "cloud_cover": props.get("eo:cloud_cover"),
        "epsg": props.get("proj:epsg") or asset.get("proj:epsg"),
        "nodata": rb.get("nodata"),
        "scale": rb.get("scale"),
        "offset": rb.get("offset"),
        "unit": rb.get("unit"),
        "center_wavelength_um": (eo_bands[0].get("center_wavelength") if eo_bands else None),
        "common_name": (eo_bands[0].get("common_name") if eo_bands else None),
    }
    return {k: v for k, v in exp.items() if v is not None}


def verify_derived_index(
    path: str,
    index_kind: str = "normalized_difference",
    source_paths: Optional[List[str]] = None,
    red_wavelength_um: Optional[float] = None,
    nir_wavelength_um: Optional[float] = None,
) -> VerificationReport:
    """Verify derived spectral index rasters (bounds, NaN explosion, uint truncation, geotransform match)."""
    import rasterio

    report = VerificationReport(subject=os.path.basename(path), kind="spectral_index")
    if red_wavelength_um is not None and nir_wavelength_um is not None:
        if nir_wavelength_um <= red_wavelength_um:
            report.add(
                "band_wavelength_order",
                "error",
                f"Invalid band pairing: NIR wavelength ({nir_wavelength_um} um) must exceed Red wavelength ({red_wavelength_um} um).",
            )

    with rasterio.open(path) as src:
        dtype = str(src.dtypes[0])
        is_normalized = index_kind.lower() in {"ndvi", "ndwi", "ndbi", "nbr", "mndwi", "ndsi", "normalized_difference"}
        if is_normalized and dtype.startswith("uint"):
            report.add(
                "unsigned_int_index_truncation",
                "error",
                f"Normalized index raster '{path}' is stored as unsigned integer ({dtype}), truncating negative values.",
                {"dtype": dtype},
            )
        arr = src.read(1, masked=True).astype("float64")
        data = np.asarray(arr.filled(np.nan), dtype="float64")
        finite = np.isfinite(data)
        total = max(data.size, 1)
        valid_frac = float(finite.sum()) / total
        if valid_frac < 0.01:
            report.add("mostly_invalid_index", "error", f"Only {valid_frac * 100:.2f}% of pixels are finite.", {"valid_fraction": valid_frac})
        if finite.any():
            vmin = float(np.nanmin(data[finite]))
            vmax = float(np.nanmax(data[finite]))
            if is_normalized and (vmin < -1.05 or vmax > 1.05):
                report.add(
                    "index_out_of_bounds",
                    "error",
                    f"Normalized index values [{vmin:.3f}, {vmax:.3f}] violate physical range [-1, 1] (possible unapplied reflectance scale/offset).",
                    {"min": round(vmin, 4), "max": round(vmax, 4)},
                )
            if abs(vmax - vmin) < 1e-8:
                report.add("constant_index", "warning", f"Index raster is constant ({vmin:.4f}).")

        if source_paths:
            for sp in source_paths:
                if not os.path.isfile(sp):
                    continue
                with rasterio.open(sp) as ref:
                    if src.crs != ref.crs:
                        report.add("output_crs_drift", "error", f"Derived index CRS ({src.crs}) differs from source ({ref.crs}).")
                    if src.shape != ref.shape:
                        report.add("output_shape_drift", "warning", f"Derived index shape {src.shape} differs from source {ref.shape}.")
    return report


def verify_dem_hydrology(
    dem_path: str,
    slope_path: Optional[str] = None,
    vertical_datum: Optional[str] = None,
    water_level_datum: Optional[str] = None,
) -> VerificationReport:
    """Verify DEM vertical datum consistency, pit/sink prevalence, and metric slope correctness."""
    import rasterio

    report = VerificationReport(subject=os.path.basename(dem_path), kind="dem_hydrology")
    if vertical_datum and water_level_datum and vertical_datum.lower() != water_level_datum.lower():
        report.add(
            "vertical_datum_mismatch",
            "error",
            f"DEM vertical datum ({vertical_datum}) differs from water-level/reference datum ({water_level_datum}); geoid conversion required.",
            {"dem_datum": vertical_datum, "reference_datum": water_level_datum},
        )

    with rasterio.open(dem_path) as src:
        crs = src.crs
        is_geographic = bool(crs and crs.is_geographic)
        z = src.read(1, masked=True).astype("float64").filled(np.nan)
        finite = np.isfinite(z)
        if not finite.any():
            report.add("empty_dem", "error", "DEM contains no finite elevation pixels.")
            return report

        # Quick local sink/pit detection on valid interior pixels.
        if z.shape[0] >= 3 and z.shape[1] >= 3:
            c = z[1:-1, 1:-1]
            nbr_min = np.full_like(c, np.inf)
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    if dy == 0 and dx == 0:
                        continue
                    shifted = z[1 + dy:z.shape[0] - 1 + dy, 1 + dx:z.shape[1] - 1 + dx]
                    nbr_min = np.minimum(nbr_min, np.where(np.isfinite(shifted), shifted, np.inf))
            sinks = np.isfinite(c) & np.isfinite(nbr_min) & (c < nbr_min)
            interior_valid = int(np.isfinite(c).sum())
            sink_frac = float(sinks.sum()) / max(interior_valid, 1)
            if sink_frac > 0.05:
                report.add(
                    "high_sink_fraction",
                    "warning",
                    f"DEM has {sink_frac * 100:.2f}% interior single-cell pits/sinks; fill depressions before flow accumulation.",
                    {"sink_fraction": round(sink_frac, 4)},
                )

        if slope_path and os.path.isfile(slope_path):
            with rasterio.open(slope_path) as sds:
                sarr = sds.read(1, masked=True).astype("float64").filled(np.nan)
                sfin = np.isfinite(sarr)
                if sfin.any():
                    s_med = float(np.nanmedian(sarr[sfin]))
                    s_p95 = float(np.nanpercentile(sarr[sfin], 95))
                    if is_geographic and sds.crs and sds.crs.is_geographic and s_p95 > 85.0:
                        report.add(
                            "geographic_degree_slope_bug",
                            "error",
                            f"Slope p95={s_p95:.2f} deg on a geographic (degree) CRS — slope was likely computed without z-factor or metric reprojection.",
                            {"slope_median": round(s_med, 2), "slope_p95": round(s_p95, 2)},
                        )
                    elif s_p95 > 89.9:
                        report.add(
                            "unphysical_slope",
                            "warning",
                            f"Slope p95={s_p95:.2f} deg approaches vertical.",
                            {"slope_p95": round(s_p95, 2)},
                        )

        tags = {k.lower(): str(v).lower() for k, v in (src.tags() or {}).items()}
        unit_hint = tags.get("vertical_units") or tags.get("units") or ""
        if "foot" in unit_hint or unit_hint in {"ft", "feet"}:
            report.add(
                "dem_vertical_units_feet",
                "warning",
                f"DEM elevation units appear to be feet ({unit_hint}); convert to metres before metric slope/volume analysis.",
                {"vertical_units": unit_hint},
                repair="repair_dem_feet_to_metres",
                repair_class="semantics_preserving",
            )
    return report


def repair_dem_feet_to_metres(in_path: str, out_path: str, factor: float = 0.3048) -> Dict[str, Any]:
    """Non-destructive blockwise DEM unit conversion from feet to metres."""
    import rasterio

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with rasterio.open(in_path) as src:
        meta = src.meta.copy()
        meta.update({"dtype": "float32", "compress": "deflate", "tiled": True})
        with rasterio.open(out_path, "w", **meta) as dst:
            dst.update_tags(**{**(src.tags() or {}), "vertical_units": "metres", "verigeo_repaired": "feet_to_metres"})
            for _, win in src.block_windows(1):
                data = src.read(1, window=win, masked=True).astype("float32")
                scaled = data * factor
                fill_val = meta.get("nodata")
                if fill_val is None or not math.isfinite(float(fill_val)):
                    dst.write(np.asarray(scaled.filled(np.nan), dtype="float32"), 1, window=win)
                else:
                    dst.write(np.asarray(scaled.filled(float(fill_val)), dtype="float32"), 1, window=win)
    return {
        "in_path": in_path,
        "out_path": out_path,
        "factor": factor,
        "input_digest": file_digest(in_path),
        "output_digest": file_digest(out_path),
    }
