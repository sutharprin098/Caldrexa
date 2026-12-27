# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Comprehensive tests for VeriGeo 2.0 runtime verification & accuracy across all 6 domains."""
from __future__ import annotations

import numpy as np
import rasterio
from rasterio.transform import from_origin

from core.verigeo import (
    VeriGeoRuntimeMiddleware,
    compute_getis_ord_gi_star,
    compute_global_moran,
    compute_gwr_diagnostics,
    compute_local_moran_fdr,
    evaluate_classification,
    evaluate_regression,
    repair_dem_feet_to_metres,
    stac_item_to_expectations,
    verify_dem_hydrology,
    verify_derived_index,
    verify_geojson_features,
    verify_segmentation_mask_alignment,
    verify_spatial_ml,
    verify_spatial_regression_residuals,
)


def _write_tif(path, arr, crs="EPSG:32643", res=30.0, nodata=-9999.0, tags=None):
    h, w = arr.shape
    with rasterio.open(
        path, "w", driver="GTiff", height=h, width=w, count=1,
        dtype=str(arr.dtype), crs=crs, transform=from_origin(500000, 3000000, res, res),
        nodata=nodata,
    ) as dst:
        dst.write(arr, 1)
        if tags:
            dst.update_tags(**tags)


def test_vector_geojson_verification_catches_defects():
    fc = {
        "type": "FeatureCollection",
        "features": [
            {"type": "Feature", "id": "a", "geometry": {"type": "Point", "coordinates": [77.0, 28.0]}, "properties": {}},
            {"type": "Feature", "id": "a", "geometry": {"type": "Point", "coordinates": [77.0, 28.0]}, "properties": {}},
            {"type": "Feature", "id": "b", "geometry": {"type": "Point", "coordinates": [float("nan"), 28.0]}, "properties": {}},
        ],
    }
    rep = verify_geojson_features(fc)
    assert not rep.ok
    checks = {f.check for f in rep.findings}
    assert "nonfinite_coordinates" in checks
    assert "duplicate_ids" in checks
    assert "duplicate_geometries" in checks


def test_derived_index_and_uint_truncation_check(tmp_path):
    bad_path = str(tmp_path / "ndvi_bad.tif")
    _write_tif(bad_path, np.full((10, 10), 120, dtype=np.uint8), nodata=0)
    rep = verify_derived_index(bad_path, index_kind="ndvi", red_wavelength_um=0.665, nir_wavelength_um=0.842)
    assert not rep.ok
    assert any(f.check == "unsigned_int_index_truncation" for f in rep.findings)

    good_path = str(tmp_path / "ndvi_good.tif")
    arr = np.linspace(-0.3, 0.85, 100, dtype=np.float32).reshape(10, 10)
    _write_tif(good_path, arr, nodata=np.nan)
    rep_good = verify_derived_index(good_path, index_kind="ndvi", red_wavelength_um=0.665, nir_wavelength_um=0.842)
    assert rep_good.ok


def test_dem_feet_repair_and_slope_check(tmp_path):
    dem_ft = str(tmp_path / "dem_ft.tif")
    dem_m = str(tmp_path / "dem_m.tif")
    z = np.tile(np.linspace(1000.0, 1500.0, 20, dtype=np.float32), (20, 1))
    _write_tif(dem_ft, z, tags={"vertical_units": "feet"})
    rep = verify_dem_hydrology(dem_ft)
    assert any(f.check == "dem_vertical_units_feet" for f in rep.findings)
    repair_dem_feet_to_metres(dem_ft, dem_m)
    with rasterio.open(dem_m) as src:
        out = src.read(1)
    assert np.isclose(np.nanmin(out), 1000.0 * 0.3048, atol=1e-2)
    assert verify_dem_hydrology(dem_m).ok


def test_stac_item_to_expectations_bridge():
    item = {
        "collection": "sentinel-2-l2a",
        "properties": {"datetime": "2026-01-15T05:00:00Z", "eo:cloud_cover": 4.2, "proj:epsg": 32643},
        "assets": {"B08": {"raster:bands": [{"nodata": 0, "scale": 0.0001, "offset": -0.1}], "eo:bands": [{"common_name": "nir", "center_wavelength": 0.842}]}},
    }
    exp = stac_item_to_expectations(item, "B08")
    assert exp["common_name"] == "nir"
    assert exp["scale"] == 0.0001
    assert exp["offset"] == -0.1


def test_spatial_stats_suite():
    rng = np.random.default_rng(7)
    xs, ys = np.meshgrid(np.arange(6), np.arange(6))
    coords = list(zip(xs.ravel().astype(float), ys.ravel().astype(float)))
    values = (xs.ravel() * 2.0 + ys.ravel() * 1.5 + rng.normal(0, 0.2, 36)).tolist()

    moran = compute_global_moran(values, coords, permutations=199)
    assert moran["ok"] and moran["I"] > 0.5 and moran["p_sim"] < 0.05

    lisa = compute_local_moran_fdr(values, coords, permutations=99)
    assert lisa["ok"] and lisa["multiple_testing_correction"] == "benjamini_hochberg_fdr"

    gi = compute_getis_ord_gi_star(values, coords)
    assert gi["ok"] and len(gi["z_scores"]) == 36

    gwr = compute_gwr_diagnostics(values, np.column_stack([xs.ravel(), ys.ravel()]), coords)
    assert gwr["ok"] and gwr["local_r2"] > 0.95

    res_rep = verify_spatial_regression_residuals(values, coords)
    assert any(f.check == "residual_spatial_autocorrelation" for f in res_rep.findings)


def test_spatial_ml_and_mask_alignment(tmp_path):
    coords = [(float(i), 0.0) for i in range(10)]
    rep_leak = verify_spatial_ml(
        y_true=[0, 1, 0, 1, 0], y_pred=[0, 1, 0, 1, 1],
        train_coords=coords[:5], test_coords=coords[:5],
    )
    assert not rep_leak.ok
    assert any(f.check == "spatial_leakage_exact_overlap" for f in rep_leak.findings)

    rep_imb = verify_spatial_ml(
        y_true=[0]*18 + [1]*2, y_pred=[0]*17 + [1]*3,
        task_type="classification", reported_metric="accuracy",
    )
    assert any(f.check == "imbalanced_accuracy_metric" for f in rep_imb.findings)

    src = str(tmp_path / "src.tif")
    msk = str(tmp_path / "msk.tif")
    _write_tif(src, np.ones((8, 8), dtype=np.float32))
    _write_tif(msk, np.eye(8, dtype=np.uint8), nodata=0)
    assert verify_segmentation_mask_alignment(msk, src).ok


def test_ground_truth_metrics_and_runtime_middleware(tmp_path):
    reg = evaluate_regression([1, 2, 3, 4], [1.0, 2.0, 3.0, 4.0])
    assert reg["ok"] and reg["r2"] == 1.0 and reg["rmse"] == 0.0
    cls = evaluate_classification([0, 0, 1, 1], [0, 0, 1, 1])
    assert cls["ok"] and cls["macro_f1"] == 1.0 and cls["mean_iou"] == 1.0

    dem_ft = str(tmp_path / "elev_dem.tif")
    _write_tif(dem_ft, np.full((12, 12), 1000.0, dtype=np.float32), tags={"vertical_units": "feet"})
    mw = VeriGeoRuntimeMiddleware(repair_policy="safe")
    updated, report = mw.verify_and_repair_node_output("n1", {"raster_path": dem_ft})
    assert updated["raster_path"].endswith("_metres.tif")
    assert report.repairs
    # Structural checks without independent ground truth must NOT claim scientifically_verified=True
    assert report.profile["structural_checks_passed"] is True
    assert report.profile["scientifically_verified"] is False
    assert report.profile["accuracy_status"] == "structural_checks_only"


def test_ground_truth_rejects_misaligned_and_mismatched_rasters(tmp_path):
    import io
    from unittest.mock import patch
    from rasterio.transform import from_origin
    from core import data_lake
    from core.verigeo.ground_truth import evaluate_raster_accuracy

    arr = np.arange(64, dtype=np.float32).reshape(8, 8)
    truth = str(tmp_path / "truth.tif")
    pred_ok = str(tmp_path / "pred_ok.tif")
    pred_shifted = str(tmp_path / "pred_shifted.tif")
    pred_res = str(tmp_path / "pred_res.tif")
    _write_tif(truth, arr)
    _write_tif(pred_ok, arr)

    import rasterio
    # Same pixel values, shifted affine transform -> MUST reject!
    with rasterio.open(pred_shifted, "w", driver="GTiff", height=8, width=8, count=1, dtype="float32", crs="EPSG:4326", transform=from_origin(78.0, 29.0, 0.001, 0.001)) as dst:
        dst.write(arr, 1)
    # Same pixel values, different pixel resolution -> MUST reject!
    with rasterio.open(pred_res, "w", driver="GTiff", height=8, width=8, count=1, dtype="float32", crs="EPSG:4326", transform=from_origin(77.0, 28.0, 0.002, 0.002)) as dst:
        dst.write(arr, 1)

    ok_res = evaluate_raster_accuracy(pred_ok, truth)
    assert ok_res["ok"] and ok_res["scientifically_verified"] is True and ok_res["r2"] == 1.0

    bad_shift = evaluate_raster_accuracy(pred_shifted, truth)
    assert not bad_shift["ok"] and bad_shift["scientifically_verified"] is False
    assert "misalignment" in bad_shift["error"].lower()

    bad_res = evaluate_raster_accuracy(pred_res, truth)
    assert not bad_res["ok"] and bad_res["scientifically_verified"] is False

    bad_unit = evaluate_raster_accuracy(pred_ok, truth, expected_units="metres", actual_units="feet")
    assert not bad_unit["ok"] and bad_unit["scientifically_verified"] is False

    # Enforceable download-size budget blocks multi-GB downloads without explicit approval
    big_resp = io.BytesIO(b"x" * 16)
    big_resp.headers = {"Content-Length": str(500 * 1024 * 1024)}
    with patch("core.api_client.validate_url", return_value=None), patch("urllib.request.urlopen", return_value=big_resp):
        import pytest
        with pytest.raises(data_lake.ResourceBudgetExceeded):
            data_lake.download_asset("budget_proj", "https://example.com/huge.tif")
