# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Extended vector verification: GeoJSON RFC 7946, duplicates, overlap, antimeridian, and zonal alignment."""
from __future__ import annotations

import json
import math
from typing import Any, Dict, List, Optional, Tuple

from core.verigeo.records import VerificationReport


def _walk_coords(coords: Any) -> List[Tuple[float, float]]:
    pts: List[Tuple[float, float]] = []
    if isinstance(coords, (list, tuple)) and len(coords) >= 2 and isinstance(coords[0], (int, float)) and isinstance(coords[1], (int, float)):
        pts.append((float(coords[0]), float(coords[1])))
    elif isinstance(coords, (list, tuple)):
        for sub in coords:
            pts.extend(_walk_coords(sub))
    return pts


def verify_geojson_features(
    fc: Dict[str, Any],
    subject: str = "geojson",
    check_partition_overlap: bool = False,
) -> VerificationReport:
    """Validate an arbitrary GeoJSON FeatureCollection for scientific & topological defects."""
    report = VerificationReport(subject=subject, kind="vector")
    if not isinstance(fc, dict) or fc.get("type") != "FeatureCollection":
        report.add("geojson_structure", "error", "Payload is not a valid GeoJSON FeatureCollection.")
        return report

    features = fc.get("features")
    if not isinstance(features, list):
        report.add("geojson_features", "error", "FeatureCollection 'features' field must be a list.")
        return report
    if not features:
        report.add("empty_features", "info", "FeatureCollection contains 0 features.")
        return report

    seen_ids = set()
    dup_ids = 0
    seen_geom_hashes = set()
    dup_geoms = 0
    null_geoms = 0
    nonfinite = 0
    out_of_lonlat = 0
    crosses_antimeridian = 0
    geom_types: Dict[str, int] = {}

    for idx, feat in enumerate(features):
        if not isinstance(feat, dict):
            report.add("invalid_feature", "error", f"Feature at index {idx} is not an object.")
            continue
        fid = feat.get("id")
        if fid is not None:
            sfid = str(fid)
            if sfid in seen_ids:
                dup_ids += 1
            seen_ids.add(sfid)

        geom = feat.get("geometry")
        if geom is None:
            null_geoms += 1
            continue
        if not isinstance(geom, dict) or not geom.get("type"):
            report.add("invalid_geometry", "error", f"Feature {idx} has malformed geometry object.")
            continue
        gtype = str(geom["type"])
        geom_types[gtype] = geom_types.get(gtype, 0) + 1
        pts = _walk_coords(geom.get("coordinates"))
        if not pts:
            null_geoms += 1
            continue
        gkey = json.dumps(geom, sort_keys=True, separators=(",", ":"))
        if gkey in seen_geom_hashes:
            dup_geoms += 1
        seen_geom_hashes.add(gkey)

        lons = []
        for x, y in pts:
            if not (math.isfinite(x) and math.isfinite(y)):
                nonfinite += 1
                continue
            lons.append(x)
            if not (-180.0 <= x <= 180.0 and -90.0 <= y <= 90.0):
                out_of_lonlat += 1
        if lons and (max(lons) - min(lons)) > 180.0:
            crosses_antimeridian += 1

    if nonfinite:
        report.add("nonfinite_coordinates", "error", f"Detected {nonfinite} non-finite (NaN/Inf) coordinates.", {"count": nonfinite})
    if out_of_lonlat:
        report.add(
            "crs_lonlat_bounds",
            "warning",
            f"Detected {out_of_lonlat} coordinate pairs outside WGS84 [-180,180]x[-90,90]; layer may be projected instead of RFC 7946 lon/lat.",
            {"count": out_of_lonlat},
        )
    if crosses_antimeridian:
        report.add(
            "antimeridian_wrap",
            "warning",
            f"{crosses_antimeridian} feature(s) span >180 deg longitude (possible antimeridian wrapping).",
            {"count": crosses_antimeridian},
        )
    if dup_ids:
        report.add("duplicate_ids", "warning", f"{dup_ids} duplicate feature ID(s) detected.", {"count": dup_ids})
    if dup_geoms:
        report.add("duplicate_geometries", "warning", f"{dup_geoms} exact duplicate geometries detected.", {"count": dup_geoms})
    if null_geoms:
        report.add("null_geometries", "info", f"{null_geoms} feature(s) have null/empty geometry.", {"count": null_geoms})
    if len(geom_types) > 1:
        report.add(
            "mixed_geometry_types",
            "warning",
            f"Layer mixes multiple geometry types: {geom_types}.",
            {"geometry_types": geom_types},
        )

    # Optional polygon validity & partition overlap check via shapely.
    if check_partition_overlap and any("Polygon" in gt for gt in geom_types):
        try:
            from shapely.geometry import shape
            from shapely.ops import unary_union

            polys = []
            invalid_count = 0
            for feat in features:
                g = (feat or {}).get("geometry")
                if isinstance(g, dict) and "Polygon" in str(g.get("type")):
                    s = shape(g)
                    if not s.is_valid:
                        invalid_count += 1
                        s = s.buffer(0)
                    if not s.is_empty:
                        polys.append(s)
            if invalid_count:
                report.add(
                    "invalid_polygon_topology",
                    "warning",
                    f"{invalid_count} polygon(s) required topological repair.",
                    {"invalid_count": invalid_count},
                    repair="safe_make_valid",
                    repair_class="semantics_preserving",
                )
            if len(polys) > 1:
                sum_area = sum(p.area for p in polys)
                union_area = unary_union(polys).area
                overlap_ratio = max(0.0, (sum_area - union_area) / sum_area) if sum_area > 0 else 0.0
                if overlap_ratio > 1e-4:
                    report.add(
                        "partition_self_overlap",
                        "warning",
                        f"Polygonal partition exhibits {overlap_ratio * 100:.3f}% internal overlap.",
                        {"overlap_ratio": round(overlap_ratio, 6)},
                    )
        except Exception as exc:
            report.add("shapely_topology_check_error", "info", f"Skipped shapely topology check: {exc}")

    return report


def verify_vector_raster_alignment(
    vector_gdf_or_fc: Any,
    raster_path: str,
    subject: str = "vector_raster_alignment",
) -> VerificationReport:
    """Verify CRS compatibility and extent overlap between a vector layer and a raster."""
    report = VerificationReport(subject=subject, kind="vector_raster")
    try:
        import geopandas as gpd
        import rasterio
        from rasterio.warp import transform_bounds

        if isinstance(vector_gdf_or_fc, dict):
            gdf = gpd.GeoDataFrame.from_features(vector_gdf_or_fc.get("features") or [], crs="EPSG:4326")
        else:
            gdf = vector_gdf_or_fc
        if gdf is None or len(gdf) == 0:
            report.add("empty_vector", "error", "Vector layer is empty; zonal alignment cannot succeed.")
            return report
        if gdf.crs is None:
            report.add("missing_vector_crs", "error", "Vector layer has no CRS defined.", repair="assign_or_reject")
            return report
        with rasterio.open(raster_path) as src:
            if src.crs is None:
                report.add("missing_raster_crs", "error", "Raster has no CRS defined.")
                return report
            if gdf.crs != src.crs:
                report.add(
                    "crs_mismatch",
                    "warning",
                    f"Vector CRS ({gdf.crs}) differs from raster CRS ({src.crs}); reproject vector before zonal stats.",
                    {"vector_crs": str(gdf.crs), "raster_crs": str(src.crs)},
                    repair="reproject_vector_to_raster_crs",
                    repair_class="semantics_preserving",
                )
            v_bounds = transform_bounds(gdf.crs, "EPSG:4326", *gdf.total_bounds)
            r_bounds = transform_bounds(src.crs, "EPSG:4326", *src.bounds)
            ix0 = max(v_bounds[0], r_bounds[0])
            iy0 = max(v_bounds[1], r_bounds[1])
            ix1 = min(v_bounds[2], r_bounds[2])
            iy1 = min(v_bounds[3], r_bounds[3])
            if ix1 <= ix0 or iy1 <= iy0:
                report.add(
                    "disjoint_extents",
                    "error",
                    "Vector and raster WGS84 bounding boxes do not overlap.",
                    {"vector_bounds": list(v_bounds), "raster_bounds": list(r_bounds)},
                )
            else:
                v_area = max((v_bounds[2] - v_bounds[0]) * (v_bounds[3] - v_bounds[1]), 1e-12)
                i_area = (ix1 - ix0) * (iy1 - iy0)
                frac = min(1.0, i_area / v_area)
                if frac < 0.99:
                    report.add(
                        "partial_overlap",
                        "warning",
                        f"Raster covers only {frac * 100:.1f}% of the vector bounding box.",
                        {"overlap_fraction": round(frac, 4)},
                    )
    except Exception as exc:
        report.add("alignment_check_error", "error", f"Vector-raster alignment check failed: {exc}")
    return report
