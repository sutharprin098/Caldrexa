# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Hardened VeriGeo verifier (Caldrexa fork of NS-VGP/1.0).

Subclasses the *unmodified* upstream ``NeuroSymbolicGeoVerifier`` (vendored in
``core/verigeo/upstream``, MIT, commit d4f4841) and overrides the parts that the audit
(``docs/VERIGEO_AUDIT.md``) found unsafe or wrong:

1. attribute typing      -> :mod:`core.verigeo.attributes` (evidence based, ``unknown`` is legal)
2. geometry removal      -> quarantine + safe repair; slivers flagged, removed only if negligible
3. non-metric CRS units  -> :mod:`core.verigeo.crs_units` (unit factor, area of use, measured distortion)
4. partial coverage      -> :mod:`core.verigeo.interpolation` (lost-mass accounting, no invented values)
5. unsafe auto-repairs   -> ``repair_policy``: ``safe`` (default) applies only semantics-preserving
                            repairs; method-changing repairs are *recommended*, applied only in
                            ``assertive``; ``report_only`` repairs nothing.

Also: spatial-statistics inference (conditional permutation p-values) is actually executed, NaNs are
excluded rather than median-imputed, island detection uses a spatial index (O(n log n)), and the
verification record carries SHA-256 digests of the real input/output layers.

The ``scientific_validity_score`` of upstream is the fraction of applicable checks that passed.  It is
*not* an accuracy; it is exposed here as ``checks_passed_fraction`` and the legacy key is kept only
for API compatibility.
"""
from __future__ import annotations

import copy
import datetime
import hashlib
import json
import time
import uuid
from dataclasses import asdict
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from .attributes import AttributeTyping, EXTENSIVE, INTENSIVE, NOMINAL, UNKNOWN, classify_schema
from .crs_units import (CrsFacts, area_ratio_vs_equal_area, bounds_wgs84, choose_metric_crs, crs_facts,
                        metres_to_crs_units, outside_area_of_use, sample_distortion, suspect_crs_label)
from .interpolation import areal_interpolate, safe_make_valid
from .records import canonical_digest
from .upstream import protocol as _up
from .upstream.protocol import (AGGREGATION_OPERATORS, EQUAL_AREA_OPERATORS, METRIC_REQUIRED_OPERATORS,
                                PROTOCOL_VERSION, SPATIAL_STAT_OPERATORS, AxiomCheckResult,
                                NeuroSymbolicGeoVerifier, SpatialProofCertificate, polsby_popper_compactness)

import geopandas as gpd
from pyproj import CRS

HARDENED_VERSION = "caldrexa-verigeo/2.0 (fork of NS-VGP/1.0.0 @ d4f4841)"
REPAIR_POLICIES = ("report_only", "safe", "assertive")


class MissingCRSError(ValueError):
    """Layer without an explicit CRS: never guessed."""


def gdf_digest(gdf: "gpd.GeoDataFrame") -> str:
    """Digest of geometry (WKB) + attributes, order dependent.  Audit identity, not a signature."""
    h = hashlib.sha256()
    h.update(str(gdf.crs).encode())
    try:
        h.update(b"".join(gdf.geometry.to_wkb(hex=False).tolist() if hasattr(gdf.geometry, "to_wkb") else []))
    except Exception:
        h.update(str(len(gdf)).encode())
    try:
        import pandas as pd
        attrs = gdf.drop(columns=[gdf.geometry.name])
        h.update(pd.util.hash_pandas_object(attrs.astype(str), index=True).to_numpy().tobytes())
    except Exception:
        pass
    return h.hexdigest()


def _axiom(axiom_id: str, name: str, status: str, pre: bool, post: bool, expr: str,
           violation: str = "", repair: str = "", metrics: Optional[Dict[str, Any]] = None) -> AxiomCheckResult:
    return AxiomCheckResult(axiom_id=axiom_id, axiom_name=name, status=status, pre_condition_met=pre,
                            post_condition_met=post, formal_expression=expr, violation_details=violation,
                            repair_action=repair, metrics=metrics or {})


_CRS_NAME = "Metric & Geodesic CRS Invariant"
_CRS_EXPR = "op in O_metric => unit(CRS) known & metric-valid over extent and CRS(L1) == CRS(L2)"


class HardenedGeoVerifier(NeuroSymbolicGeoVerifier):
    def __init__(self, auto_heal: bool = True, repair_policy: str = "safe", sliver_action: str = "remove_if_negligible",
                 negligible_sliver_area_fraction: float = 0.005, max_distance_error_pct: float = 0.1,
                 area_tolerance_pct: float = 0.5, permutations: int = 999, random_state: int = 12345, **kwargs: Any) -> None:
        if repair_policy not in REPAIR_POLICIES:
            raise ValueError(f"repair_policy must be one of {REPAIR_POLICIES}")
        super().__init__(auto_heal=auto_heal and repair_policy != "report_only", **kwargs)
        self.repair_policy = "report_only" if not auto_heal else repair_policy
        self.sliver_action = sliver_action
        self.negligible_sliver_area_fraction = negligible_sliver_area_fraction
        self.max_distance_error_pct = max_distance_error_pct
        self.area_tolerance_pct = area_tolerance_pct
        self.permutations = permutations
        self.random_state = random_state
        self.typing_details: Dict[str, AttributeTyping] = {}
        self._quarantine: Dict[str, Any] = {}
        self._extras: Dict[str, Any] = {}

    # ------------------------------------------------------------------ policy helpers
    @property
    def _may_repair_safe(self) -> bool:
        return self.repair_policy in {"safe", "assertive"}

    @property
    def _may_repair_method(self) -> bool:
        return self.repair_policy == "assertive"

    # ------------------------------------------------------------------ 1. attribute typing
    def inspect_semantic_schema(self, gdf: "gpd.GeoDataFrame", explicit_overrides: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        details = classify_schema(gdf, explicit_overrides)
        self.typing_details.update(details)
        return {c: t.kind for c, t in details.items()}

    # ------------------------------------------------------------------ entry point
    def verify_and_execute(self, operator: str, primary_gdf: "gpd.GeoDataFrame", secondary_gdf: "gpd.GeoDataFrame | None" = None,
                           parameters: Optional[Dict[str, Any]] = None, semantic_overrides: Optional[Dict[str, str]] = None):
        self.typing_details = {}
        self._quarantine = {}
        self._extras = {"input_digests": {"primary": gdf_digest(primary_gdf)}}
        if secondary_gdf is not None:
            self._extras["input_digests"]["secondary"] = gdf_digest(secondary_gdf)
        t0 = time.perf_counter()
        result, spc = super().verify_and_execute(operator, primary_gdf, secondary_gdf, parameters, semantic_overrides)
        wall = time.perf_counter() - t0
        extras = dict(self._extras)
        extras.update({
            "hardened_version": HARDENED_VERSION,
            "repair_policy": self.repair_policy,
            "attribute_typing": {c: t.to_dict() for c, t in self.typing_details.items()},
            "quarantine": self._quarantine,
            "wall_seconds": round(wall, 4),
            "checks_passed_fraction": spc.scientific_validity_score,
            "note": "checks_passed_fraction is the share of applicable verification checks that passed; it is NOT an accuracy.",
        })
        if isinstance(result, gpd.GeoDataFrame):
            extras["output_digest"] = gdf_digest(result)
            result.attrs["verigeo_valid"] = bool(spc.verifiable_guarantee)
            result.attrs["verigeo_record_id"] = spc.certificate_id
        # integrity digest over the *complete* record (not only metadata)
        spc.extras = extras  # type: ignore[attr-defined]
        spc.record_digest = canonical_digest({"spc": spc.to_dict(), "extras": extras})  # type: ignore[attr-defined]
        return result, spc

    @staticmethod
    def record_dict(spc: SpatialProofCertificate) -> Dict[str, Any]:
        d = spc.to_dict()
        d["extras"] = getattr(spc, "extras", {})
        d["record_digest_sha256"] = getattr(spc, "record_digest", None)
        d["record_type"] = "Spatial Verification Record"
        return d

    # ------------------------------------------------------------------ 2. topology: quarantine + safe repair
    def _verify_and_heal_topology_pre(self, gdf1, gdf2, repairs):
        name = "Topological validity & geometry preservation"
        expr = "forall g: valid(g) or repaired(g) with |dArea|<=1%; no feature silently removed"
        metrics: Dict[str, Any] = {}
        violations: List[str] = []
        actions: List[str] = []
        status = "SATISFIED"
        post_ok = True

        def process(gdf, label):
            nonlocal status, post_ok
            if gdf is None:
                return None
            null_mask = gdf.geometry.isna() | gdf.geometry.is_empty
            n_null = int(null_mask.sum())
            if n_null:
                ids = [str(i) for i in gdf.index[null_mask][:50]]
                num_cols = [c for c in gdf.columns if c != gdf.geometry.name and np.issubdtype(gdf[c].dtype, np.number)]
                sums = {c: float(np.nansum(gdf.loc[null_mask, c].to_numpy(dtype=float))) for c in num_cols[:20]}
                self._quarantine[label] = {"n_features": n_null, "sample_index": ids, "attribute_sums_at_risk": sums}
                violations.append(f"{label}: {n_null} feature(s) have null/empty geometry (quarantined, attribute sums kept in record)")
                if self._may_repair_safe:
                    gdf = gdf.loc[~null_mask].copy()
                    actions.append(f"{label}: quarantined {n_null} null/empty feature(s) (not deleted from record)")
                    status = "AUTO_REPAIRED" if status != "VIOLATED" else status
                else:
                    status = "VIOLATED"; post_ok = False
            gtypes = gdf.geometry.geom_type
            valid = gdf.geometry.is_valid
            n_inv = int((~valid).sum())
            metrics[f"{label}_invalid_geometries"] = n_inv
            metrics[f"{label}_features"] = int(len(gdf))
            if n_inv:
                violations.append(f"{label}: {n_inv} invalid geometries")
                if self._may_repair_safe:
                    fixed = []
                    rejected = 0
                    for g, ok in zip(gdf.geometry, valid):
                        if ok:
                            fixed.append(g)
                        else:
                            ng, info = safe_make_valid(g)
                            rejected += int(not info.get("applied", False))
                            fixed.append(ng)
                    gdf = gdf.copy()
                    gdf["geometry"] = fixed
                    still = int((~gdf.geometry.is_valid).sum())
                    metrics[f"{label}_repairs_rejected_as_unsafe"] = rejected
                    metrics[f"{label}_invalid_after_repair"] = still
                    actions.append(f"{label}: repaired {n_inv - still} geometries (area change <=1%, dimension preserved); {rejected} unsafe repair(s) refused")
                    if still:
                        status = "VIOLATED"; post_ok = False
                    elif status != "VIOLATED":
                        status = "AUTO_REPAIRED"
                else:
                    status = "VIOLATED"; post_ok = False
            return gdf

        gdf1 = process(gdf1, "primary")
        gdf2 = process(gdf2, "secondary")
        if actions:
            repairs.append("[A_TOPO:PRE] " + "; ".join(actions))
        res = _axiom("A_TOPO", name, status, status == "SATISFIED", post_ok, expr, " ".join(violations), "; ".join(actions), metrics)
        return gdf1, gdf2, res

    def _verify_and_heal_topology_post(self, op_norm, result_gdf, topo_pre, repairs):
        out = result_gdf.copy()
        geom = out.geometry
        post_invalid = int((geom.isna() | geom.is_empty | ~geom.is_valid).sum())
        metrics = dict(topo_pre.metrics)
        metrics["post_invalid_geometries"] = post_invalid
        sliver_mask = np.zeros(len(out), dtype=bool)
        poly = geom.geom_type.isin(["Polygon", "MultiPolygon"]).to_numpy()
        overlay_op = op_norm in {"intersection", "overlay", "clip", "difference", "sym_difference"}
        if poly.any() and len(out) > 1 and overlay_op:
            areas = geom.area.to_numpy(dtype=float)
            perims = geom.length.to_numpy(dtype=float)
            unit = 1.0
            if out.crs is not None:
                f = crs_facts(out.crs)
                unit = 111320.0 if f.is_geographic else (f.metres_per_unit or 1.0)
            widths = 2.0 * areas / np.maximum(perims, 1e-12) * unit
            pp = np.array([polsby_popper_compactness(g) for g in geom], dtype=float)
            sliver_mask = poly & (widths < self.sliver_min_width_m) & (pp < 0.25)
        n_sliver = int(sliver_mask.sum())
        metrics["post_sliver_polygons_detected"] = n_sliver
        removed = 0
        removed_area_fraction = 0.0
        status = topo_pre.status
        msgs: List[str] = []
        if n_sliver:
            tot = float(out.geometry.area.sum()) or 1.0
            sl_area = float(out.geometry.area[sliver_mask].sum())
            removed_area_fraction = sl_area / tot
            metrics["sliver_area_fraction"] = removed_area_fraction
            can_remove = (self._may_repair_safe and self.sliver_action != "flag_only"
                          and removed_area_fraction <= self.negligible_sliver_area_fraction)
            if can_remove:
                out = out.loc[~sliver_mask].copy()
                removed = n_sliver
                repairs.append(f"[A_TOPO:POST] removed {n_sliver} sliver(s) holding {removed_area_fraction:.4%} of output area")
                msgs.append(f"removed {n_sliver} negligible sliver(s) ({removed_area_fraction:.4%} of area)")
                status = "AUTO_REPAIRED"
            else:
                out["verigeo_sliver"] = sliver_mask
                msgs.append(
                    f"flagged {n_sliver} possible sliver(s) holding {removed_area_fraction:.4%} of output area; kept because removal "
                    f"is not negligible or not permitted (they may be legitimate small features)")
        metrics["slivers_removed"] = removed
        if post_invalid and self._may_repair_safe:
            fixed = [safe_make_valid(g)[0] if (g is not None and not g.is_empty and not g.is_valid) else g for g in out.geometry]
            out["geometry"] = fixed
            post_invalid = int((out.geometry.isna() | out.geometry.is_empty | ~out.geometry.is_valid).sum())
            metrics["post_invalid_after_repair"] = post_invalid
        ok = post_invalid == 0 and topo_pre.post_condition_met
        res = _axiom("A_TOPO", topo_pre.axiom_name, "VIOLATED" if not ok else status, topo_pre.pre_condition_met,
                     ok, topo_pre.formal_expression, (topo_pre.violation_details + " " + "; ".join(msgs)).strip(),
                     "; ".join(filter(None, [topo_pre.repair_action] + msgs)), metrics)
        return out, res

    # ------------------------------------------------------------------ 3. CRS
    def _verify_and_heal_crs(self, op_norm, gdf1, gdf2, params, repairs):
        requires_metric = (op_norm in METRIC_REQUIRED_OPERATORS or op_norm in AGGREGATION_OPERATORS
                           or bool(params.get("distance_m")) or bool(params.get("buffer_distance")))
        need_ea = op_norm in EQUAL_AREA_OPERATORS or op_norm in AGGREGATION_OPERATORS
        if gdf1.crs is None or (gdf2 is not None and gdf2.crs is None):
            raise MissingCRSError("Every input layer must have an explicitly defined CRS; VeriGeo never guesses a CRS.")
        f1 = crs_facts(gdf1.crs)
        f2 = crs_facts(gdf2.crs) if gdf2 is not None else None
        metrics: Dict[str, Any] = {"primary_crs": f1.to_dict(), "operator_requires_metric": requires_metric,
                                   "operator_requires_equal_area": need_ea}
        if f2 is not None:
            metrics["secondary_crs"] = f2.to_dict()
        violations: List[str] = []
        for label, g in (("primary", gdf1), ("secondary", gdf2)):
            if g is None:
                continue
            s = suspect_crs_label(g)
            if s:
                violations.append(f"{label}: {s}")
        if violations:   # not repairable without knowing the truth
            return gdf1, gdf2, params, _axiom("A_CRS", _CRS_NAME, "VIOLATED", False, False, _CRS_EXPR, " ".join(violations),
                                              "", {**metrics, "needs": "human or evidence-based CRS assignment"})
        mismatch = f2 is not None and not (CRS.from_user_input(gdf1.crs) == CRS.from_user_input(gdf2.crs))
        try:
            bounds = bounds_wgs84(gdf1)
        except Exception as exc:
            return gdf1, gdf2, params, _axiom("A_CRS", _CRS_NAME, "VIOLATED", False, False, _CRS_EXPR,
                                              f"cannot determine layer extent: {exc}", "", metrics)
        own_ok = True
        reasons: List[str] = []
        if requires_metric:
            if f1.is_geographic:
                own_ok = False; reasons.append(f"geographic CRS ({f1.crs.name}) is not metric")
            elif f1.is_web_mercator:
                own_ok = False; reasons.append("Web Mercator distorts distance and area with latitude")
            else:
                out_frac = outside_area_of_use(gdf1, f1)
                metrics["fraction_outside_area_of_use"] = out_frac
                if out_frac is not None and out_frac > 0.05:
                    own_ok = False; reasons.append(f"{out_frac:.0%} of the extent lies outside the CRS area of use")
                d = sample_distortion(f1.crs, bounds)
                metrics["measured_distortion"] = d
                if np.isfinite(d["max_distance_error_pct"]) and d["max_distance_error_pct"] > self.max_distance_error_pct and not need_ea:
                    own_ok = False; reasons.append(f"measured distance error {d['max_distance_error_pct']:.3f}% exceeds {self.max_distance_error_pct}%")
                if need_ea and not f1.is_equal_area:
                    a = area_ratio_vs_equal_area(gdf1, bounds)
                    metrics["area_check"] = a
                    if a["relative_error_pct"] > self.area_tolerance_pct:
                        own_ok = False; reasons.append(f"area in layer CRS deviates {a['relative_error_pct']:.2f}% from equal-area truth")
        if own_ok and not mismatch:
            if requires_metric and f1.metres_per_unit and abs(f1.metres_per_unit - 1) > 1e-9:
                self._convert_distance_params(params, f1)
                metrics["distance_parameter_converted_to_crs_units"] = f1.linear_unit
            metrics["final_crs"] = str(gdf1.crs)
            return gdf1, gdf2, params, _axiom("A_CRS", _CRS_NAME, "SATISFIED", True, True, _CRS_EXPR, "", "", metrics)
        if mismatch:
            reasons.append(f"layer CRS differ ({f1.crs.name} vs {f2.crs.name})")
        if not self._may_repair_safe:
            return gdf1, gdf2, params, _axiom("A_CRS", _CRS_NAME, "VIOLATED", False, False, _CRS_EXPR, "; ".join(reasons), "", metrics)
        if requires_metric and not own_ok:
            choice = choose_metric_crs(bounds, equal_area=need_ea, max_distance_error_pct=self.max_distance_error_pct)
            target = choice.crs
            metrics["selected_metric_crs"] = {"definition": choice.code, "rationale": choice.rationale,
                                              "distortion": choice.distortion, "warnings": choice.warnings}
            fT = crs_facts(target)
        else:
            target = CRS.from_user_input(gdf1.crs)   # only alignment needed
            fT = f1
        gdf1 = gdf1.to_crs(target)
        if gdf2 is not None:
            gdf2 = gdf2.to_crs(target)
        if requires_metric:
            self._convert_distance_params(params, fT)
        msg = f"reprojected to {target.name if hasattr(target, 'name') else target} ({'; '.join(reasons)})"
        repairs.append(f"[A_CRS] {msg}")
        metrics["final_crs"] = str(target)
        ok_post = not metrics.get("selected_metric_crs", {}).get("warnings")
        return gdf1, gdf2, params, _axiom("A_CRS", _CRS_NAME, "AUTO_REPAIRED", False, True, _CRS_EXPR, "; ".join(reasons), msg, metrics)

    @staticmethod
    def _convert_distance_params(params: Dict[str, Any], facts: CrsFacts) -> None:
        """Express metre distances in CRS units (fixes feet-based CRS mis-scaling)."""
        if "distance_m" in params:
            params["buffer_distance"] = metres_to_crs_units(float(params["distance_m"]), facts)
        elif "buffer_distance" in params and not params.get("_buffer_converted"):
            params["buffer_distance"] = metres_to_crs_units(float(params["buffer_distance"]), facts)
        params["_buffer_converted"] = True
        params["_metres_per_crs_unit"] = facts.metres_per_unit

    # ------------------------------------------------------------------ 4. MAUP / aggregation
    def _verify_and_heal_maup_pre(self, op_norm, gdf1, gdf2, params, semantic_schema, repairs):
        name = "Attribute scale type & aggregation validity"
        expr = "sum only for extensive; mean-like only for intensive; no unknown-typed attribute auto-processed; coverage complete"
        if op_norm not in AGGREGATION_OPERATORS:
            return params, _axiom("A_MAUP", name, "NOT_APPLICABLE", True, True, expr)
        requested = params.get("aggfunc", params.get("aggregations"))
        explicit_cols = params.get("columns")
        numeric = [c for c in gdf1.columns if c != gdf1.geometry.name and (
            np.issubdtype(gdf1[c].dtype, np.number) or (self.typing_details.get(c) and self.typing_details[c].numeric_as_text))]
        cols = [c for c in (explicit_cols or numeric) if c in gdf1.columns]
        ext = [c for c in cols if semantic_schema.get(c) == EXTENSIVE]
        inten = [c for c in cols if semantic_schema.get(c) == INTENSIVE]
        unknown = [c for c in cols if semantic_schema.get(c) == UNKNOWN]
        nominal_req = [c for c in (explicit_cols or []) if semantic_schema.get(c) == NOMINAL]
        violations: List[str] = []
        if isinstance(requested, str):
            if requested.lower() == "sum" and inten:
                violations.append(f"'sum' requested for intensive attribute(s) {inten}")
            if requested.lower() in {"mean", "avg"} and ext and op_norm in {"spatial_join", "areal_interpolation", "pycnophylactic_interpolation"}:
                violations.append(f"unweighted '{requested}' requested for extensive attribute(s) {ext} across incongruent zones")
        elif isinstance(requested, dict):
            for c, fn in requested.items():
                if semantic_schema.get(c) == INTENSIVE and str(fn).lower() == "sum":
                    violations.append(f"'sum' requested for intensive attribute '{c}'")
                if semantic_schema.get(c) == EXTENSIVE and str(fn).lower() in {"mean", "avg", "median"} and op_norm in {"spatial_join", "areal_interpolation", "pycnophylactic_interpolation"}:
                    violations.append(f"'{fn}' requested for extensive attribute '{c}'")
        if op_norm == "spatial_join" and gdf2 is not None and (ext or inten) and not params.get("use_areal_interpolation", False):
            violations.append("naive spatial_join duplicates source attributes across overlapping target zones without area weighting")
        if nominal_req:
            violations.append(f"identifier/categorical column(s) {nominal_req} requested for numeric aggregation")
        metrics = {"extensive_columns": ext, "intensive_columns": inten, "unknown_type_columns": unknown,
                   "excluded_unknown_columns_note": "unknown-typed attributes are never auto-aggregated; pass semantic_overrides to include them"
                   if unknown else ""}
        params["_verified_extensive_cols"] = ext
        params["_verified_intensive_cols"] = inten
        warn_unknown = bool(unknown) and not explicit_cols
        if not violations:
            params["use_areal_interpolation"] = True
            metrics["warning"] = f"{len(unknown)} attribute(s) of unknown scale type were not interpolated: {unknown}" if warn_unknown else ""
            return params, _axiom("A_MAUP", name, "SATISFIED", True, True, expr, "", "", metrics)
        if self._may_repair_method:
            params["use_areal_interpolation"] = True
            msg = (f"replaced requested aggregation by mass-preserving interpolation for {ext} and area-weighted mean for {inten} "
                   f"(METHOD-CHANGING repair: {'; '.join(violations)})")
            repairs.append(f"[A_MAUP] {msg}")
            return params, _axiom("A_MAUP", name, "AUTO_REPAIRED", False, True, expr, "; ".join(violations), msg, metrics)
        metrics["recommended_repair"] = "use mass-preserving areal interpolation for extensive and area-weighted mean for intensive attributes"
        return params, _axiom("A_MAUP", name, "VIOLATED", False, False, expr, "; ".join(violations),
                              "not applied: changes the requested method (repair_policy != 'assertive')", metrics)

    def _finalize_maup_axiom(self, maup_pre, exec_diagnostics):
        if maup_pre.status == "NOT_APPLICABLE":
            return maup_pre
        md = exec_diagnostics.get("maup_diagnostics")
        if md:
            maup_pre.metrics["interpolation"] = md
            if md.get("blocking"):
                maup_pre.post_condition_met = False
                maup_pre.status = "VIOLATED"
                maup_pre.violation_details = (maup_pre.violation_details + " " + " ".join(md.get("warnings", []))).strip() or "partial spatial coverage"
            elif md.get("warnings"):
                maup_pre.metrics["warnings"] = md["warnings"]
        return maup_pre

    # ------------------------------------------------------------------ 5. spatial statistics
    def _verify_and_heal_statistics(self, op_norm, gdf1, params, repairs):
        name = "Spatial statistics pre-conditions"
        expr = "N>=N_min; var(x)>0; no NaN in analysed rows; weights connectivity reported; conditioning reported"
        if op_norm not in SPATIAL_STAT_OPERATORS:
            return gdf1, params, _axiom("A_STAT", name, "NOT_APPLICABLE", True, True, expr)
        col = params.get("column") or params.get("target")
        if not col:
            nums = [c for c in gdf1.columns if c != gdf1.geometry.name and np.issubdtype(gdf1[c].dtype, np.number)]
            col = nums[0] if nums else None
            if col:
                params["column"] = col
        n = len(gdf1)
        violations: List[str] = []
        notes: List[str] = []
        metrics: Dict[str, Any] = {"sample_size_n": n, "target_column": col}
        valid_mask = np.ones(n, dtype=bool)
        if col is None or col not in gdf1.columns:
            violations.append("no numeric target column")
        else:
            vals = gdf1[col].to_numpy(dtype=float)
            valid_mask = np.isfinite(vals)
            n_bad = int((~valid_mask).sum())
            metrics["missing_values_count"] = n_bad
            if n_bad:
                notes.append(f"{n_bad} NaN/Inf row(s) in '{col}' excluded listwise (never imputed)")
            if valid_mask.sum() and float(np.var(vals[valid_mask])) <= 1e-12:
                violations.append(f"'{col}' has zero variance")
            metrics["attribute_variance"] = float(np.var(vals[valid_mask])) if valid_mask.any() else None
        params["_valid_mask"] = valid_mask
        n_eff = int(valid_mask.sum())
        metrics["effective_n"] = n_eff
        if n_eff < self.min_stat_sample_size:
            violations.append(f"effective N={n_eff} < {self.min_stat_sample_size}")
        elif n_eff < 30:
            notes.append(f"N={n_eff}<30: asymptotic normality not assumed; inference uses conditional permutation")
        # connectivity via spatial index (queen contiguity)
        islands = 0
        requested_w = str(params.get("weights", "queen")).lower()
        if n_eff >= 2 and requested_w in {"queen", "rook", "contiguity"}:
            sub = gdf1.loc[valid_mask]
            hits = sub.sindex.query(sub.geometry.values, predicate="intersects")
            deg = np.bincount(hits[0], minlength=len(sub)) - 1
            islands = int((deg <= 0).sum())
        metrics["contiguity_islands_detected"] = islands
        if islands:
            if self._may_repair_method:
                k = max(3, min(6, n_eff - 1))
                params["weights"] = "knn"
                params["knn_k"] = k
                notes.append(f"METHOD-CHANGING: {islands} island(s) -> row-standardised k-NN weights (k={k})")
                repairs.append(f"[A_STAT] {notes[-1]}")
            else:
                notes.append(f"{islands} island(s) have no neighbours; their local statistics are reported as NaN and excluded from global Moran's I")
        preds = params.get("predictors")
        if op_norm in {"gwr", "spatial_regression"} and isinstance(preds, list) and len(preds) >= 2:
            vp = [p for p in preds if p in gdf1.columns]
            if len(vp) >= 2:
                X = gdf1.loc[valid_mask, vp].to_numpy(dtype=float)
                Xs = (X - X.mean(0)) / np.clip(X.std(0), 1e-9, None)
                kappa = float(np.linalg.cond(Xs))
                metrics["design_matrix_condition_number"] = kappa
                if kappa > 30:
                    msg = f"design matrix condition number {kappa:.1f} > 30 (multicollinearity)"
                    if self._may_repair_method:
                        keep = list(vp)
                        while len(keep) > 1:
                            Xc = gdf1.loc[valid_mask, keep].to_numpy(dtype=float)
                            Xc = (Xc - Xc.mean(0)) / np.clip(Xc.std(0), 1e-9, None)
                            if np.linalg.cond(Xc) <= 30:
                                break
                            corr = np.abs(np.corrcoef(Xc, rowvar=False)); np.fill_diagonal(corr, 0)
                            keep.pop(int(np.argmax(corr.max(0))))
                        params["predictors"] = keep
                        notes.append(f"METHOD-CHANGING: pruned predictors to {keep}")
                        repairs.append(f"[A_STAT] {notes[-1]}")
                    else:
                        violations.append(msg + " (not auto-pruned: changes the model)")
        metrics["notes"] = notes
        ok = not violations
        status = "SATISFIED" if ok and not any("METHOD" in x for x in notes) else ("AUTO_REPAIRED" if ok else "VIOLATED")
        return gdf1, params, _axiom("A_STAT", name, status, ok and not notes, ok, expr, "; ".join(violations), "; ".join(notes), metrics)

    # ------------------------------------------------------------------ execution
    def _execute_spatial_operator(self, op_norm, gdf1, gdf2, params, semantic_schema):
        diagnostics: Dict[str, Any] = {}
        mpu = float(params.get("_metres_per_crs_unit") or 1.0)
        if gdf1.crs is not None and "_metres_per_crs_unit" not in params:
            f = crs_facts(gdf1.crs)
            mpu = f.metres_per_unit or 1.0
        if op_norm == "buffer":
            dist = params.get("buffer_distance")
            if dist is None:
                raise ValueError("buffer requires 'distance_m' or 'buffer_distance'")
            out = gdf1.copy()
            out["geometry"] = out.geometry.buffer(float(dist))
            out["buffer_area_m2"] = out.geometry.area * mpu * mpu
            return out, diagnostics
        if op_norm in {"area", "clip_and_area"}:
            out = gdf1.copy()
            if gdf2 is not None:
                out = gpd.clip(out, gdf2)
            out["area_m2"] = out.geometry.area * mpu * mpu
            out["area_km2"] = out["area_m2"] / 1e6
            return out, diagnostics
        if op_norm in {"areal_interpolation", "pycnophylactic_interpolation", "spatial_join_area_weighted", "spatial_join"} and params.get("use_areal_interpolation"):
            if gdf2 is None:
                raise ValueError(f"Operator '{op_norm}' requires a secondary target layer")
            method = "pycnophylactic" if op_norm == "pycnophylactic_interpolation" or params.get("method") == "pycnophylactic" else "areal_weighting"
            out, diag = areal_interpolate(gdf1, gdf2, params.get("_verified_extensive_cols"), params.get("_verified_intensive_cols"),
                                          method=method, allow_partial_coverage=bool(params.get("allow_partial_coverage", False)))
            diagnostics["maup_diagnostics"] = diag
            return out, diagnostics
        if op_norm in SPATIAL_STAT_OPERATORS:
            return self._execute_moran(gdf1, params), diagnostics
        return super()._execute_spatial_operator(op_norm, gdf1, gdf2, params, semantic_schema)

    def _execute_moran(self, gdf1, params):
        col = params.get("column")
        valid = np.asarray(params.get("_valid_mask", np.ones(len(gdf1), bool)))
        sub = gdf1.loc[valid].reset_index(drop=True)
        n = len(sub)
        x = sub[col].to_numpy(dtype=float) if col else np.zeros(n)
        scheme = str(params.get("weights", "queen")).lower()
        W = np.zeros((n, n))
        if scheme in {"queen", "rook", "contiguity"}:
            ii, jj = sub.sindex.query(sub.geometry.values, predicate="intersects")
            for i, j in zip(ii, jj):
                if i != j:
                    W[i, j] = 1.0
        else:
            cen = np.column_stack([sub.geometry.centroid.x, sub.geometry.centroid.y])
            k = int(params.get("knn_k", min(4, max(1, n - 1))))
            from scipy.spatial import cKDTree
            _, idx = cKDTree(cen).query(cen, k=min(k + 1, n))
            for i, row in enumerate(np.atleast_2d(idx)):
                for j in row[1:]:
                    W[i, j] = 1.0
        rs = W.sum(1)
        islands = rs <= 0
        Wn = np.divide(W, rs[:, None], out=np.zeros_like(W), where=rs[:, None] > 0)

        def moran(vec: np.ndarray) -> float:
            z = vec - vec.mean()
            den = float((z ** 2).sum())
            s0 = float(Wn.sum())
            return float((n / s0) * (z @ Wn @ z) / den) if den > 1e-12 and s0 > 0 else float("nan")

        I = moran(x)
        rng = np.random.default_rng(self.random_state)
        perms = int(params.get("permutations", self.permutations))
        sims = np.array([moran(rng.permutation(x)) for _ in range(perms)]) if np.isfinite(I) else np.array([])
        p = float((1 + np.sum(np.abs(sims - np.nanmean(sims)) >= abs(I - np.nanmean(sims)))) / (perms + 1)) if sims.size else float("nan")
        z = x - x.mean()
        den = float((z ** 2).sum())
        local = (n * z / den) * (Wn @ z) if den > 1e-12 else np.full(n, np.nan)
        local[islands] = np.nan
        out = gdf1.copy()
        out["local_moran_i"] = np.nan
        out.loc[valid, "local_moran_i"] = local
        out["global_moran_i"] = I
        out.attrs.update({"moran_i": I, "moran_p_sim": p, "moran_permutations": perms, "weights_scheme_used": scheme,
                          "weights_islands": int(islands.sum()), "effective_n": n,
                          "inference": "conditional permutation (pseudo p-value)",
                          "predictors_used": list(params.get("predictors") or [])})
        return out
