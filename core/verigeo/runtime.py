# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""VeriGeo runtime verification middleware with two-tier repair-retest & SVR persistence."""
from __future__ import annotations

import json
import os
import tempfile
from typing import Any, Dict, List, Optional, Tuple

from core.verigeo.dem_ext import repair_dem_feet_to_metres, verify_dem_hydrology, verify_derived_index
from core.verigeo.raster import (
    repair_define_nodata,
    repair_scale_offset,
    verify_dem,
    verify_raster,
)
from core.verigeo.records import VerificationReport, canonical_digest
from core.verigeo.vector_ext import verify_geojson_features


def _collect_artifacts(obj: Any, found: Optional[Dict[str, List[Any]]] = None) -> Dict[str, List[Any]]:
    if found is None:
        found = {"geojsons": [], "rasters": []}
    if isinstance(obj, dict):
        if obj.get("type") == "FeatureCollection" and isinstance(obj.get("features"), list):
            found["geojsons"].append(obj)
        for key in ("path", "file_path", "output_path", "raster_path", "dem_path", "ndvi_path"):
            val = obj.get(key)
            if isinstance(val, str) and val.lower().endswith((".tif", ".tiff")) and os.path.isfile(val):
                if val not in found["rasters"]:
                    found["rasters"].append(val)
        for v in obj.values():
            if isinstance(v, (dict, list)):
                _collect_artifacts(v, found)
    elif isinstance(obj, list):
        for item in obj[:20]:
            _collect_artifacts(item, found)
    return found


class VeriGeoRuntimeMiddleware:
    """Automatic pre/post-node VeriGeo scientific verification and Tier-1 safe auto-repair."""

    def __init__(
        self,
        repair_policy: str = "safe",
        project_id: Optional[str] = None,
        run_id: Optional[str] = None,
    ):
        self.repair_policy = repair_policy if repair_policy in {"report_only", "safe", "assertive"} else "safe"
        self.project_id = project_id
        self.run_id = run_id

    def verify_and_repair_node_output(
        self,
        node_id: str,
        node_output: Any,
        context_meta: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Any, VerificationReport]:
        """Inspect node outputs across vector/raster/DEM/index domains, safely repair & re-verify."""
        combined = VerificationReport(subject=f"node:{node_id}", kind="node_output", profile={"repair_policy": self.repair_policy})
        artifacts = _collect_artifacts(node_output)

        # 1. Verify GeoJSON FeatureCollections.
        for idx, fc in enumerate(artifacts["geojsons"][:5]):
            vr = verify_geojson_features(fc, subject=f"{node_id}:geojson[{idx}]", check_partition_overlap=True)
            combined.merge(vr)

        # 2. Verify GeoTIFF rasters (generic + DEM + normalized index detection by metadata/name).
        repaired_paths: Dict[str, str] = {}
        for rpath in artifacts["rasters"][:5]:
            lower_name = os.path.basename(rpath).lower()
            r_report = verify_raster(rpath)
            combined.merge(r_report)
            if "dem" in lower_name or "elev" in lower_name or "srtm" in lower_name:
                combined.merge(verify_dem(rpath))
                dem_h = verify_dem_hydrology(rpath)
                combined.merge(dem_h)
                if self.repair_policy in {"safe", "assertive"}:
                    for f in list(dem_h.findings):
                        if f.check == "dem_vertical_units_feet" and f.repair_class == "semantics_preserving":
                            out_path = rpath.replace(".tif", "_metres.tif")
                            try:
                                rep = repair_dem_feet_to_metres(rpath, out_path)
                                recheck = verify_dem_hydrology(out_path)
                                if recheck.ok:
                                    f.repaired = True
                                    repaired_paths[rpath] = out_path
                                    combined.repairs.append({"action": "repair_dem_feet_to_metres", **rep})
                            except Exception as exc:
                                combined.add("repair_failed", "warning", f"Feet-to-metres repair failed: {exc}")
            elif any(tok in lower_name for tok in ("ndvi", "ndwi", "ndbi", "nbr", "mndwi", "ndsi")):
                idx_kind = next(t for t in ("ndvi", "ndwi", "ndbi", "nbr", "mndwi", "ndsi") if t in lower_name)
                combined.merge(verify_derived_index(rpath, index_kind=idx_kind))

            # Tier-1 deterministic scale/offset or undefined-nodata safe repair + re-verify.
            if self.repair_policy in {"safe", "assertive"}:
                for f in list(r_report.findings):
                    if f.severity == "error" and f.repair == "repair_scale_offset" and f.repair_class == "semantics_preserving":
                        out_path = rpath.replace(".tif", "_scaled.tif")
                        try:
                            rep = repair_scale_offset(rpath, out_path)
                            recheck = verify_raster(out_path)
                            if len(recheck.errors) < len(r_report.errors):
                                f.repaired = True
                                repaired_paths[rpath] = out_path
                                combined.repairs.append({"action": "repair_scale_offset", **rep})
                        except Exception:
                            pass
                    elif f.severity == "error" and f.repair == "repair_define_nodata" and f.repair_class == "semantics_preserving":
                        nodata_val = (f.evidence or {}).get("sentinel")
                        if nodata_val is not None:
                            out_path = rpath.replace(".tif", "_nodata.tif")
                            try:
                                rep = repair_define_nodata(rpath, out_path, float(nodata_val))
                                recheck = verify_raster(out_path)
                                if len(recheck.errors) < len(r_report.errors):
                                    f.repaired = True
                                    repaired_paths[rpath] = out_path
                                    combined.repairs.append({"action": "repair_define_nodata", **rep})
                            except Exception:
                                pass

        has_ground_truth = False
        gt_path = (context_meta or {}).get("ground_truth_path") if isinstance(context_meta, dict) else None
        if gt_path and os.path.isfile(str(gt_path)) and artifacts["rasters"]:
            from core.verigeo.ground_truth import evaluate_raster_accuracy
            gt_res = evaluate_raster_accuracy(
                artifacts["rasters"][0],
                str(gt_path),
                expected_units=(context_meta or {}).get("expected_units"),
                actual_units=(context_meta or {}).get("actual_units"),
                expected_time=(context_meta or {}).get("expected_time"),
                actual_time=(context_meta or {}).get("actual_time"),
            )
            has_ground_truth = bool(gt_res.get("ok"))
            combined.profile["ground_truth"] = gt_res
            if not has_ground_truth:
                combined.add("ground_truth_accuracy", "error", str(gt_res.get("error") or "Ground-truth verification failed"))

        combined.profile["structural_checks_passed"] = bool(combined.ok)
        combined.profile["scientifically_verified"] = bool(has_ground_truth and combined.ok)
        combined.profile["accuracy_status"] = (
            "verified_against_ground_truth"
            if (has_ground_truth and combined.ok)
            else ("structural_checks_only" if combined.ok else "verification_failed")
        )

        if repaired_paths and isinstance(node_output, dict):
            node_output = _replace_paths(node_output, repaired_paths)

        self._persist_svr(node_id, combined)
        return node_output, combined

    def _persist_svr(self, node_id: str, report: VerificationReport) -> Optional[str]:
        if not self.project_id or not self.run_id:
            return None
        try:
            from core.project_store import get_project_subdir
            vdir = os.path.join(get_project_subdir(self.project_id, "verifications"), self.run_id)
            os.makedirs(vdir, exist_ok=True)
            safe_nid = "".join(c if c.isalnum() or c in "-_" else "_" for c in node_id)
            path = os.path.join(vdir, f"{safe_nid}_svr.json")
            payload = report.to_dict()
            payload["record_digest"] = canonical_digest(payload)
            fd, tmp = tempfile.mkstemp(dir=vdir, suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2, default=str)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
            return path
        except Exception:
            return None


def _replace_paths(obj: Any, mapping: Dict[str, str]) -> Any:
    if isinstance(obj, str):
        return mapping.get(obj, obj)
    if isinstance(obj, list):
        return [_replace_paths(x, mapping) for x in obj]
    if isinstance(obj, dict):
        return {k: _replace_paths(v, mapping) for k, v in obj.items()}
    return obj
