# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Caldrexa VeriGeo 2.0 public runtime verification facade."""
from __future__ import annotations

from core.verigeo.records import Finding, VerificationReport, canonical_digest, file_digest
from core.verigeo.hardened import HardenedGeoVerifier
from core.verigeo.attributes import classify_attribute, classify_schema
from core.verigeo.crs_units import crs_facts, choose_metric_crs, sample_distortion, suspect_crs_label
from core.verigeo.interpolation import areal_interpolate, safe_make_valid
from core.verigeo.raster import (
    inspect_raster,
    verify_raster,
    verify_alignment,
    verify_cloud_mask,
    verify_dem,
    verify_radiometry,
    verify_resampling,
    verify_temporal_consistency,
    repair_scale_offset,
    repair_align_to_reference,
    repair_define_nodata,
    aggregate_report,
)
from core.verigeo.vector_ext import verify_geojson_features, verify_vector_raster_alignment
from core.verigeo.dem_ext import (
    stac_item_to_expectations,
    verify_derived_index,
    verify_dem_hydrology,
    repair_dem_feet_to_metres,
)
from core.verigeo.spatial_stats import (
    compute_global_moran,
    compute_local_moran_fdr,
    compute_getis_ord_gi_star,
    compute_gwr_diagnostics,
    verify_spatial_regression_residuals,
)
from core.verigeo.ml import verify_spatial_ml, verify_segmentation_mask_alignment
from core.verigeo.ground_truth import evaluate_regression, evaluate_classification, evaluate_raster_accuracy
from core.verigeo.runtime import VeriGeoRuntimeMiddleware

__all__ = [
    "Finding",
    "VerificationReport",
    "HardenedGeoVerifier",
    "VeriGeoRuntimeMiddleware",
    "canonical_digest",
    "file_digest",
    "classify_attribute",
    "classify_schema",
    "crs_facts",
    "choose_metric_crs",
    "sample_distortion",
    "suspect_crs_label",
    "areal_interpolate",
    "safe_make_valid",
    "inspect_raster",
    "verify_raster",
    "verify_alignment",
    "verify_cloud_mask",
    "verify_dem",
    "verify_radiometry",
    "verify_resampling",
    "verify_temporal_consistency",
    "repair_scale_offset",
    "repair_align_to_reference",
    "repair_define_nodata",
    "aggregate_report",
    "verify_geojson_features",
    "verify_vector_raster_alignment",
    "stac_item_to_expectations",
    "verify_derived_index",
    "verify_dem_hydrology",
    "repair_dem_feet_to_metres",
    "compute_global_moran",
    "compute_local_moran_fdr",
    "compute_getis_ord_gi_star",
    "compute_gwr_diagnostics",
    "verify_spatial_regression_residuals",
    "verify_spatial_ml",
    "verify_segmentation_mask_alignment",
    "evaluate_regression",
    "evaluate_classification",
    "evaluate_raster_accuracy",
]
