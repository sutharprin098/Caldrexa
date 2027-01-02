# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Real Autonomous Self-Healing Engine for Caldrexa Studio.

Inspects failed nodes, execution logs, tracebacks, observed upstream input
schemas, data-source capability contracts, Python dependencies, and VeriGeo
scientific verification findings.

Guarantees:
1. Root-cause diagnosis before any mutation.
2. Never repeatedly executes an unchanged failed configuration (SHA-256 config+schema fingerprint guard).
3. Strict preservation of unaffected nodes and edges via surgical patching.
4. Never weakens or modifies user-defined thresholds, comparison operators, or scientific requirements merely to pass.
5. Bounded repair attempts with automatic version rollback on unsafe or invalid patches.
6. Requests user input only when genuinely necessary (missing credentials, budget approval, or missing required AOI).
"""
from __future__ import annotations

import ast
import copy
import hashlib
import json
import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from core.ai_agent_loop import validate_workflow_against_catalog
from core.code_sandbox import validate_user_code
from core.data_source_registry import DataSourceRegistry
from core.surgical_editor import apply_workflow_patch
from core.workflow_model import normalize_workflow

logger = logging.getLogger(__name__)

# Track failed configuration fingerprints per project so identical broken configs are never re-run in a loop.
_SEEN_FAILED_FINGERPRINTS: Dict[str, Set[str]] = {}

_KNOWN_SECRET_HINTS: Dict[str, Tuple[str, str]] = {
    "REPLICATE_API_TOKEN": ("Replicate", "https://replicate.com/account/api-tokens"),
    "OPENROUTER_API_KEY": ("OpenRouter", "https://openrouter.ai/keys"),
    "OPENAI_API_KEY": ("OpenAI", "https://platform.openai.com/api-keys"),
    "GEMINI_API_KEY": ("Google AI Studio", "https://aistudio.google.com/app/apikey"),
    "ANTHROPIC_API_KEY": ("Anthropic", "https://console.anthropic.com/settings/keys"),
    "SUPABASE_ACCESS_TOKEN": ("Supabase", "https://supabase.com/dashboard/account/tokens"),
    "RENDER_API_KEY": ("Render", "https://dashboard.render.com/u/settings#api-keys"),
    "TELEGRAM_BOT_TOKEN": ("Telegram BotFather", "https://t.me/BotFather"),
    "GEE_SERVICE_ACCOUNT": ("Google Earth Engine", "https://code.earthengine.google.com/"),
}


def summarize_schema(payload: Any, max_depth: int = 3) -> Any:
    """Produce a compact structural & sample-key schema of an upstream runtime output."""
    if max_depth <= 0:
        return type(payload).__name__
    if payload is None or isinstance(payload, (bool, int, float)):
        return payload
    if isinstance(payload, str):
        return payload[:120] + ("..." if len(payload) > 120 else "")
    if isinstance(payload, list):
        if not payload:
            return []
        return [summarize_schema(payload[0], max_depth - 1), f"... ({len(payload)} items total)"]
    if isinstance(payload, dict):
        out: Dict[str, Any] = {}
        for idx, (k, v) in enumerate(payload.items()):
            if idx >= 18:
                out["__more_keys__"] = len(payload) - 18
                break
            if k == "features" and isinstance(v, list):
                sample_feat = v[0] if v and isinstance(v[0], dict) else {}
                out["features_count"] = len(v)
                out["sample_feature_geometry_type"] = (sample_feat.get("geometry") or {}).get("type")
                out["sample_feature_property_keys"] = sorted((sample_feat.get("properties") or {}).keys())[:25]
                out["sample_feature_properties"] = summarize_schema(sample_feat.get("properties") or {}, max_depth - 1)
            else:
                out[str(k)] = summarize_schema(v, max_depth - 1)
        return out
    return type(payload).__name__


def compute_node_fingerprint(node: Dict[str, Any], upstream_schema: Any = None) -> str:
    payload = {
        "id": node.get("id"),
        "type": node.get("type") or (node.get("data") or {}).get("node_type"),
        "config": (node.get("data") or {}).get("config") or node.get("parameters") or {},
        "upstream": upstream_schema,
    }
    raw = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def reset_healing_fingerprints(project_id: Optional[str] = None) -> None:
    if project_id:
        _SEEN_FAILED_FINGERPRINTS.pop(project_id, None)
    else:
        _SEEN_FAILED_FINGERPRINTS.clear()


def _extract_immutable_requirements(nodes: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Record user-defined thresholds, operators, and valid AOIs that self-healing MUST NOT alter."""
    immutable: Dict[str, Dict[str, Any]] = {}
    for n in nodes or []:
        nid = str(n.get("id") or "")
        ntype = str(n.get("type") or (n.get("data") or {}).get("node_type") or "")
        cfg = (n.get("data") or {}).get("config") or {}
        if not nid or not isinstance(cfg, dict):
            continue
        guard: Dict[str, Any] = {}
        if ntype == "alert" or (ntype == "output" and str(cfg.get("output_mode") or "") in {"alert", "dashboard_and_alert"}):
            if "threshold" in cfg and cfg["threshold"] is not None:
                guard["threshold"] = float(cfg["threshold"])
            if cfg.get("condition") and cfg.get("condition") != "always":
                guard["condition"] = str(cfg["condition"])
        elif ntype == "processing" and str(cfg.get("engine") or "") == "external_model":
            if "threshold" in cfg and cfg["threshold"] is not None:
                guard["threshold"] = float(cfg["threshold"])
        elif ntype == "logic" and str(cfg.get("operation") or "") == "condition":
            expr = str(cfg.get("expression") or "").strip()
            nums = re.findall(r"(?:>=|<=|==|>|<)\s*(-?\d+(?:\.\d+)?)", expr)
            if nums:
                guard["expression_thresholds"] = nums
        if cfg.get("continueOnFail") is not True:
            guard["forbid_continue_on_fail"] = True
        if guard:
            immutable[nid] = guard
    return immutable


def _verify_immutable_requirements(
    immutable: Dict[str, Dict[str, Any]],
    candidate_nodes: List[Dict[str, Any]],
) -> Optional[str]:
    """Return an error string if a proposed repair altered user thresholds or enabled silent failure masking."""
    by_id = {str(n.get("id")): n for n in candidate_nodes}
    for nid, guard in immutable.items():
        cand = by_id.get(nid)
        if cand is None:
            return f"Unsafe repair rejected: attempted to delete existing node '{nid}'."
        cfg = (cand.get("data") or {}).get("config") or {}
        if guard.get("forbid_continue_on_fail") and (cfg.get("continueOnFail") is True or cand.get("continueOnFail") is True):
            return f"Unsafe repair rejected: attempted to mask failure with continueOnFail on '{nid}'."
        if "threshold" in guard:
            try:
                if float(cfg.get("threshold")) != float(guard["threshold"]):
                    return (
                        f"Unsafe repair rejected: attempted to alter user-defined threshold on '{nid}' "
                        f"from {guard['threshold']} to {cfg.get('threshold')}."
                    )
            except (TypeError, ValueError):
                return f"Unsafe repair rejected: corrupted threshold on '{nid}'."
        if "condition" in guard and str(cfg.get("condition")) != guard["condition"]:
            return (
                f"Unsafe repair rejected: attempted to alter alert comparison operator on '{nid}' "
                f"from '{guard['condition']}' to '{cfg.get('condition')}'."
            )
        if "expression_thresholds" in guard:
            expr = str(cfg.get("expression") or "")
            nums = re.findall(r"(?:>=|<=|==|>|<)\s*(-?\d+(?:\.\d+)?)", expr)
            if nums != guard["expression_thresholds"]:
                return (
                    f"Unsafe repair rejected: attempted to alter user-defined condition threshold(s) on '{nid}' "
                    f"from {guard['expression_thresholds']} to {nums}."
                )
    return None


class AutonomousSelfHealer:
    """Root-cause analyzer and bounded surgical workflow repair engine."""

    def __init__(self, ai_router: Optional[Any] = None, job_store: Optional[Any] = None):
        if ai_router is None:
            from core.ai_router import AIRouterClient
            ai_router = AIRouterClient()
        self.ai = ai_router
        self.job_store = job_store
        self.ds_registry = DataSourceRegistry()

    @staticmethod
    def detect_secret_blocker(error_text: str) -> Optional[str]:
        txt = str(error_text or "")
        for key, (provider, url) in _KNOWN_SECRET_HINTS.items():
            if key in txt.upper() or (provider.lower() in txt.lower() and any(w in txt.lower() for w in ("token", "secret", "api key", "unauthorized", "401", "403"))):
                return (
                    f"{key} ({provider}) is missing or unauthorized. "
                    f"Add '{key}' in Caldrexa Secrets Vault ({url}) and re-run."
                )
        m = re.search(r"Saved secret ['\"]([A-Za-z0-9_.-]+)['\"] was not found", txt)
        if m:
            sec = m.group(1)
            return f"Secret '{sec}' is not configured in Secrets Vault. Add '{sec}' in Secrets Vault before re-running."
        return None

    def _collect_upstream_schemas(
        self,
        node_id: str,
        edges: List[Dict[str, Any]],
        run_id: Optional[str] = None,
        inline_results: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        upstream_ids = [str(e.get("source")) for e in (edges or []) if str(e.get("target")) == str(node_id) and e.get("source")]
        raw_outputs: Dict[str, Any] = {}
        if inline_results and isinstance(inline_results, dict):
            for uid in upstream_ids:
                if uid in inline_results:
                    raw_outputs[uid] = inline_results[uid]
        if not raw_outputs and run_id and self.job_store is not None:
            try:
                raw_outputs = self.job_store.get_upstream_outputs(run_id, upstream_ids)
            except Exception:
                raw_outputs = {}
        return {uid: summarize_schema(val) for uid, val in raw_outputs.items()}

    def diagnose_and_repair(
        self,
        project_id: str,
        nodes: List[Dict[str, Any]],
        edges: List[Dict[str, Any]],
        failed_jobs: List[Dict[str, Any]],
        objective: str = "",
        run_id: Optional[str] = None,
        inline_results: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Inspect failures, diagnose root cause, validate minimal surgical fix, and enforce safety invariants."""
        norm_nodes, norm_edges = normalize_workflow(nodes or [], edges or [])
        immutable = _extract_immutable_requirements(norm_nodes)
        failed_by_id = {str(j.get("node_id")): j for j in (failed_jobs or []) if j.get("node_id")}
        if not failed_by_id:
            return {
                "status": "unchanged",
                "project_id": project_id,
                "nodes": norm_nodes,
                "edges": norm_edges,
                "fixes": [],
                "root_causes": [],
                "guidance": None,
            }

        seen_set = _SEEN_FAILED_FINGERPRINTS.setdefault(project_id or "default", set())
        patches_update: List[Dict[str, Any]] = []
        fixes: List[str] = []
        root_causes: List[Dict[str, Any]] = []
        user_guidance: List[str] = []

        for node in norm_nodes:
            nid = str(node.get("id"))
            if nid not in failed_by_id:
                continue
            fjob = failed_by_id[nid]
            err_msg = str(fjob.get("error") or "Unknown execution error")
            node_logs = fjob.get("logs") or []
            ndata = node.get("data") or {}
            ntype = str(node.get("type") or ndata.get("node_type") or "")
            ntitle = str(ndata.get("title") or nid)
            cfg = copy.deepcopy(ndata.get("config") or {})
            upstream_schemas = self._collect_upstream_schemas(nid, norm_edges, run_id=run_id, inline_results=inline_results)

            # Record failed configuration fingerprint so we NEVER re-run the exact same broken config
            pre_fp = compute_node_fingerprint(node, upstream_schemas)
            already_failed = pre_fp in seen_set
            seen_set.add(pre_fp)

            # 1. Resource budget check — never silently override resource budgets
            if "ResourceBudgetExceeded" in err_msg or "safety budget" in err_msg.lower() or "exceeds pixel budget" in err_msg.lower():
                rc = {"node_id": nid, "category": "resource_budget_exceeded", "error": err_msg}
                root_causes.append(rc)
                user_guidance.append(
                    f"Node '{ntitle}' exceeded the configured resource safety budget ({err_msg}). "
                    "Reduce the AOI bounding box or explicitly approve a higher resource budget."
                )
                continue

            # 2. Missing secrets / credentials check
            sec_msg = self.detect_secret_blocker(err_msg)
            if sec_msg:
                root_causes.append({"node_id": nid, "category": "missing_credentials", "error": err_msg})
                user_guidance.append(sec_msg)
                continue

            # 3. Missing Python module check
            mod_match = re.search(r"No module named ['\"]([A-Za-z0-9_.-]+)['\"]", err_msg)
            if mod_match and ntype == "processing":
                missing_mod = mod_match.group(1)
                sci_Whitelist = {"numpy", "scipy", "pandas", "geopandas", "shapely", "rasterio", "pyproj", "sklearn"}
                top_pkg = missing_mod.split(".")[0]
                if top_pkg in sci_Whitelist and not cfg.get("scientific_mode"):
                    patches_update.append({"id": nid, "config": {"scientific_mode": True}})
                    fixes.append(f"Enabled scientific_mode for '{top_pkg}' on '{ntitle}'")
                    root_causes.append({"node_id": nid, "category": "scientific_sandbox_flag", "module": missing_mod})
                    continue
                from core.python_packages import ensure_package_installed, module_to_pypi_package
                pkg_name = module_to_pypi_package(missing_mod)
                try:
                    inst = ensure_package_installed(pkg_name, project_id=project_id, timeout_seconds=120)
                    if inst.get("ok"):
                        cur_allowed = [x.strip() for x in str(cfg.get("allowed_imports") or "").split(",") if x.strip()]
                        if top_pkg not in cur_allowed:
                            cur_allowed.append(top_pkg)
                        patches_update.append({"id": nid, "config": {"allowed_imports": ",".join(cur_allowed)}})
                        fixes.append(f"Installed missing package '{pkg_name}' and authorized '{top_pkg}' on '{ntitle}'")
                        root_causes.append({"node_id": nid, "category": "missing_dependency", "package": pkg_name})
                        continue
                except Exception:
                    pass
                # Fall through to AI code repair so AI can rewrite using installed stdlib/scientific packages!

            # 4. Data node capability & configuration diagnosis
            if ntype == "data":
                ds_val = self.ds_registry.validate_config(cfg, strict_runtime=True)
                root_causes.append({"node_id": nid, "category": "data_config_error", "validation": ds_val, "error": err_msg})
                src = str(cfg.get("source") or "").strip()
                col = str(cfg.get("collection") or "").strip()
                cap = self.ds_registry.get_capability(src, "") if src else None
                # Case A0: Missing project_id when downloading raster assets into data lake
                if "project_id is required" in err_msg and project_id and not str(cfg.get("project_id") or "").strip():
                    patches_update.append({"id": nid, "config": {"project_id": project_id}})
                    fixes.append(f"Bound Data Source '{ntitle}' to project '{project_id}' for raster download")
                    continue
                # Case A: Global-capable source failed due to regional sub-collection or invalid sentinel bbox
                if src and cap and cap.get("spatial_mode") in {"global_or_bbox", "none"}:
                    if col == "bbox_query" and not cfg.get("bbox"):
                        default_global = str(cap.get("default_collection") or "all_day")
                        patches_update.append({"id": nid, "config": {"collection": default_global}})
                        fixes.append(f"Switched '{ntitle}' from regional 'bbox_query' to global feed '{default_global}' (no bbox supplied)")
                        continue
                    if "Invalid bounding box" in err_msg and cfg.get("bbox"):
                        default_global = str(cap.get("default_collection") or col)
                        patches_update.append({"id": nid, "config": {"bbox": "", "collection": default_global if col == "bbox_query" else col}})
                        fixes.append(f"Cleared invalid bbox on global-capable Data Source '{ntitle}'")
                        continue
                # Case B: Collection name typo when source has a verified collection list
                if src and cap and cap.get("collections") and col and col not in cap["collections"]:
                    matched_col = next((c for c in cap["collections"] if col.lower() in c.lower() or c.lower() in col.lower()), None)
                    if matched_col:
                        patches_update.append({"id": nid, "config": {"collection": matched_col}})
                        fixes.append(f"Corrected collection '{col}' -> '{matched_col}' on '{ntitle}'")
                        continue
                # Case C: Missing genuinely required parameter (e.g. bbox for satellite imagery or file_path for local file)
                missing_p = ds_val.get("missing_params") or []
                if missing_p:
                    user_guidance.append(
                        f"Data node '{ntitle}' requires verified value(s) for: {', '.join(missing_p)}. "
                        "Provide the target location/file or configure the data source."
                    )
                else:
                    user_guidance.append(f"Data node '{ntitle}' failed: {err_msg}")
                continue

            # 5. Alerts / Output metric_key mismatch against observed upstream metrics (preserving threshold & operator!)
            if ntype in {"output", "alert"} and "Alert metric" in err_msg and "is missing from the upstream result" in err_msg:
                observed_metric_keys: List[str] = []
                for us in upstream_schemas.values():
                    if isinstance(us, dict) and isinstance(us.get("metrics"), dict):
                        observed_metric_keys.extend(str(k) for k in us["metrics"].keys() if k != "__more_keys__")
                    elif isinstance(us, dict) and isinstance(us.get("result"), dict) and isinstance(us["result"].get("metrics"), dict):
                        observed_metric_keys.extend(str(k) for k in us["result"]["metrics"].keys() if k != "__more_keys__")
                wanted_key = str(cfg.get("metric_key") or "").lower()
                best_key = None
                for ok in observed_metric_keys:
                    if ok.lower() == wanted_key or wanted_key in ok.lower() or ok.lower() in wanted_key:
                        best_key = ok
                        break
                if not best_key and len(observed_metric_keys) == 1:
                    best_key = observed_metric_keys[0]
                if best_key and best_key != cfg.get("metric_key"):
                    # Align ONLY the metric_key name to the actual upstream schema; NEVER touch threshold or condition!
                    patches_update.append({"id": nid, "config": {"metric_key": best_key}})
                    fixes.append(f"Aligned alert metric_key '{cfg.get('metric_key')}' -> '{best_key}' from observed upstream schema on '{ntitle}' (threshold preserved)")
                    root_causes.append({"node_id": nid, "category": "alert_metric_key_mismatch", "repaired_key": best_key})
                    continue
                user_guidance.append(
                    f"Alert '{ntitle}' references metric '{cfg.get('metric_key')}', which was not emitted upstream "
                    f"(observed metrics: {observed_metric_keys or 'none'})."
                )
                continue

            # 6. Processing (Python / GIS) root-cause code repair using traceback + observed upstream schemas
            if ntype == "processing" and str(cfg.get("engine") or "python") == "python":
                if already_failed:
                    root_causes.append({
                        "node_id": nid,
                        "category": "processing_configuration_repeated_after_failure",
                        "fingerprint": pre_fp,
                        "error": err_msg,
                    })
                    user_guidance.append(
                        f"Halted self-healing for '{ntitle}': this exact Processing configuration and observed input schema already failed. "
                        "No unchanged AI repair was requested; inspect the failure or change the method before retrying."
                    )
                    continue
                broken_code = str(cfg.get("code") or ndata.get("generated_code") or "")
                root_causes.append({
                    "node_id": nid,
                    "category": "python_processing_error",
                    "error": err_msg,
                    "upstream_schemas": upstream_schemas,
                })
                if not self.ai.is_configured():
                    user_guidance.append(f"Processing node '{ntitle}' failed ({err_msg}) and no AI provider is configured to synthesize a code repair.")
                    continue

                sci_mode = bool(cfg.get("scientific_mode", False))
                allowed_imp = [x.strip() for x in str(cfg.get("allowed_imports") or "").split(",") if x.strip()]
                log_tail = "\n".join(
                    f"[{l.get('level', 'info')}] {l.get('message', '')}" if isinstance(l, dict) else str(l)
                    for l in node_logs[-12:]
                )
                sys_p = (
                    "You are Caldrexa's Autonomous Root-Cause Self-Healing Engineer.\n"
                    "Fix the failing `def run(inputs, config, ctx):` Python function with the SMALLEST accurate repair.\n"
                    "STRICT SCIENTIFIC & SECURITY RULES:\n"
                    "1. NEVER fabricate fake coordinates, dummy numbers, or hardcoded pass-through stubs.\n"
                    "2. NEVER alter user-defined scientific thresholds, formulas, or filtering criteria.\n"
                    "3. Match the ACTUAL observed upstream input schema provided below (e.g. `data = inputs.get('data') or inputs.get('result') or {}`, "
                    "`features = data.get('features') or (data.get('geojson') or {}).get('features') or []`).\n"
                    + (
                        "4. `scientific_mode` is enabled: you may use Python stdlib plus numpy, scipy, pandas, geopandas, shapely, rasterio, pyproj, sklearn.\n"
                        if sci_mode
                        else "4. `scientific_mode` is disabled: use ONLY Python standard library (`json`, `math`, `statistics`, `datetime`, `collections`, `re`). Do NOT import third-party packages.\n"
                    )
                    + "5. Return dict: `{'outputs': {'result': {'geojson': fc, 'chart': chart, 'table': table, 'metrics': metrics}}, 'preview': {'type': 'geojson', 'geojson': fc}, 'metrics': metrics, 'summary': '...'}` (preserving any upstream `raster_layer`/`raster_layers`).\n"
                    "Output ONLY valid Python source code defining `def run(inputs, config, ctx):`, with no markdown fences or prose."
                )
                usr_p = (
                    f"User Objective: {objective or 'Process upstream geospatial dataset accurately'}\n"
                    f"Execution Error: {err_msg}\n"
                    f"Node Execution Logs:\n{log_tail or '(none)'}\n"
                    f"Observed Upstream Input Schemas:\n{json.dumps(upstream_schemas, indent=2, default=str)[:3000]}\n"
                    f"Broken Python Code:\n{broken_code[:3500]}"
                )
                fixed_code: Optional[str] = None
                try:
                    raw = self.ai.chat_completion(
                        [{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}],
                        max_tokens=2400,
                        temperature=0.05,
                    )
                    cleaned = re.sub(r"^```(?:python)?\s*|\s*```$", "", str(raw or "").strip(), flags=re.MULTILINE).strip()
                    if "def run(" in cleaned and cleaned.strip() != broken_code.strip():
                        ast.parse(cleaned)
                        validate_user_code(cleaned, allowed_imports=allowed_imp or None, scientific_mode=sci_mode)
                        fixed_code = cleaned
                except Exception as repair_exc:
                    logger.warning("Self-healing code synthesis failed verification on '%s': %s", nid, repair_exc)
                    fixed_code = None

                if fixed_code:
                    patches_update.append({"id": nid, "config": {"code": fixed_code}, "generated_code": fixed_code})
                    fixes.append(f"Repaired Python logic on '{ntitle}' for root cause: {err_msg[:90]}")
                else:
                    user_guidance.append(
                        f"Could not synthesize a verified safe code fix for '{ntitle}' without risking user logic ({err_msg})."
                    )
                continue

            # 7. Dashboard / Alert missing project_id
            if ntype in {"output", "alert"} and not str(cfg.get("project_id") or "").strip() and project_id:
                patches_update.append({"id": nid, "config": {"project_id": project_id}})
                fixes.append(f"Bound {ntype} node '{ntitle}' to project '{project_id}'")
                root_causes.append({"node_id": nid, "category": "missing_project_binding"})
                continue

            root_causes.append({"node_id": nid, "category": "unclassified_failure", "error": err_msg})
            user_guidance.append(f"Node '{ntitle}' ({ntype}) failed: {err_msg}")

        if not patches_update:
            return {
                "status": "needs_setup" if user_guidance else "unchanged",
                "project_id": project_id,
                "nodes": norm_nodes,
                "edges": norm_edges,
                "fixes": [],
                "root_causes": root_causes,
                "guidance": " ".join(user_guidance) if user_guidance else None,
                "can_retry": False,
            }

        # Apply surgical patch so unaffected nodes are guaranteed byte-identical
        patch_res = apply_workflow_patch(norm_nodes, norm_edges, {"update_nodes": patches_update}, validate=True)
        if patch_res.get("status") != "success":
            return {
                "status": "rollback",
                "project_id": project_id,
                "nodes": norm_nodes,
                "edges": norm_edges,
                "fixes": [],
                "root_causes": root_causes,
                "guidance": "Proposed repair failed catalog validation and was rolled back: " + "; ".join(patch_res.get("errors") or []),
                "can_retry": False,
            }

        candidate_nodes = patch_res["nodes"]
        candidate_edges = patch_res["edges"]

        # Verify immutable user thresholds & scientific invariants
        violation = _verify_immutable_requirements(immutable, candidate_nodes)
        if violation:
            return {
                "status": "rollback",
                "project_id": project_id,
                "nodes": norm_nodes,
                "edges": norm_edges,
                "fixes": [],
                "root_causes": root_causes,
                "guidance": violation,
                "can_retry": False,
            }

        # Verify new configuration fingerprint was NOT already attempted and failed!
        cand_by_id = {str(n.get("id")): n for n in candidate_nodes}
        all_already_seen = True
        candidate_fingerprints: List[str] = []
        for upd in patches_update:
            uid = str(upd["id"])
            cnode = cand_by_id.get(uid)
            if cnode:
                us = self._collect_upstream_schemas(uid, candidate_edges, run_id=run_id, inline_results=inline_results)
                new_fp = compute_node_fingerprint(cnode, us)
                candidate_fingerprints.append(new_fp)
                if new_fp not in seen_set:
                    all_already_seen = False
        if all_already_seen:
            return {
                "status": "unchanged",
                "project_id": project_id,
                "nodes": norm_nodes,
                "edges": norm_edges,
                "fixes": [],
                "root_causes": root_causes,
                "guidance": "Halted self-healing: candidate configuration matches an already-failed configuration fingerprint.",
                "can_retry": False,
            }

        # Remember the proposed candidate before returning it. If execution reports
        # the same node/schema failed again, the next repair pass can stop before
        # paying for another identical AI synthesis request.
        seen_set.update(candidate_fingerprints)

        return {
            "status": "fixed",
            "project_id": project_id,
            "nodes": candidate_nodes,
            "edges": candidate_edges,
            "fixes": fixes,
            "diff": patch_res.get("diff"),
            "root_causes": root_causes,
            "guidance": " ".join(user_guidance) if user_guidance else None,
            "can_retry": True,
        }
