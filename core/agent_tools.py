# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Controlled unified tool registry for the Caldrexa Autonomous Geospatial Agent Engine.

Provides safe, audited access to workspace files, isolated Python, STAC/COG
discovery & windowed streaming, live web/literature search, API probing,
n8n-style workflow creation/patching/execution, VeriGeo verification,
dynamic dashboards, Playwright testing, and persistent FTS5 memory.
"""
from __future__ import annotations

import importlib.util
import json
import os
import tempfile
from typing import Any, Callable, Dict, List, Optional

from core.project_store import get_project_subdir, load_project_flow, sanitize_project_id, save_project_flow

_BLOCKED_FILE_NAMES = {".env", "secrets.json", "secrets_vault.json", "id_rsa", "credentials.json"}


def _safe_workspace_path(root: str, rel_path: str) -> str:
    real_root = os.path.realpath(root)
    candidate = os.path.realpath(os.path.join(real_root, rel_path or ""))
    if candidate != real_root and not candidate.startswith(real_root + os.sep):
        raise ValueError("Path escapes allowed workspace directory.")
    if os.path.basename(candidate).lower() in _BLOCKED_FILE_NAMES:
        raise ValueError(f"Access to sensitive file '{os.path.basename(candidate)}' is blocked.")
    return candidate


class AgentToolRegistry:
    """Registry of typed, sandboxed tools invocable by AutonomousGeospatialEngine."""

    def __init__(
        self,
        project_id: str,
        workspace_root: Optional[str] = None,
        trusted_budget_approval: Optional[Dict[str, Any]] = None,
    ):
        self.project_id = sanitize_project_id(project_id)
        self.workspace_root = workspace_root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self._trusted_budget_approval: Optional[tuple[str, str]] = None
        if isinstance(trusted_budget_approval, dict):
            approved_name = str(trusted_budget_approval.get("tool_name") or "")
            approved_args = trusted_budget_approval.get("tool_args")
            if approved_name and isinstance(approved_args, dict):
                self._trusted_budget_approval = (
                    approved_name,
                    json.dumps(approved_args, sort_keys=True, separators=(",", ":"), default=str),
                )
        self._handlers: Dict[str, Callable[[Dict[str, Any]], Dict[str, Any]]] = {}
        self._specs: List[Dict[str, Any]] = []
        self._register_defaults()

    def register(
        self,
        name: str,
        description: str,
        parameters: Dict[str, Any],
        handler: Callable[[Dict[str, Any]], Dict[str, Any]],
    ) -> None:
        self._handlers[name] = handler
        self._specs.append({"name": name, "description": description, "parameters": parameters})

    def list_specs(self) -> List[Dict[str, Any]]:
        return list(self._specs)

    def execute(self, name: str, args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        handler = self._handlers.get(name)
        if not handler:
            return {"ok": False, "error": f"Unknown tool '{name}'. Available: {sorted(self._handlers)}"}
        try:
            res = handler(args or {})
            return res if isinstance(res, dict) else {"ok": True, "result": res}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def _has_trusted_budget_approval(self, name: str, args: Dict[str, Any]) -> bool:
        if not self._trusted_budget_approval or self._trusted_budget_approval[0] != name:
            return False
        current = json.dumps(args, sort_keys=True, separators=(",", ":"), default=str)
        return current == self._trusted_budget_approval[1]

    def _register_defaults(self) -> None:
        self.register(
            "list_workspace_files",
            "List files inside the project directory (or safe subdirectory).",
            {"subdir": "optional relative path inside project"},
            self._list_workspace_files,
        )
        self.register(
            "read_workspace_file",
            "Read a UTF-8 text file inside the project workspace (secrets blocked).",
            {"path": "relative path", "max_chars": "optional int (default 8000)"},
            self._read_workspace_file,
        )
        self.register(
            "write_project_file",
            "Atomically write a file inside the current project workspace.",
            {"path": "relative path inside project", "content": "text content"},
            self._write_project_file,
        )
        self.register(
            "inspect_python_env",
            "Check which geospatial/ML Python libraries are installed.",
            {"packages": "optional list of package names"},
            self._inspect_python_env,
        )
        self.register(
            "run_python_sandbox",
            "Execute Python code in the hardened isolated subprocess sandbox (scientific_mode supported).",
            {"code": "python source defining run(inputs, config, ctx)", "inputs": "optional dict", "scientific_mode": "bool", "timeout_seconds": "int"},
            self._run_python_sandbox,
        )
        self.register(
            "discover_stac_datasets",
            "Discover and score real satellite/DEM/raster STAC collections & items across Planetary Computer and Earth Search.",
            {"keywords": "list of strings", "bands": "list of common band names", "bbox": "[minx,miny,maxx,maxy]", "datetime_range": "ISO start/end", "max_cloud_cover": "float", "top": "int"},
            self._discover_stac_datasets,
        )
        self.register(
            "fetch_cog_window",
            "Stream an AOI-clipped windowed GeoTIFF read from a remote COG (avoids full-scene downloads).",
            {"href": "COG URL", "bbox": "[minx,miny,maxx,maxy] WGS84", "target_resolution_m": "optional float", "band": "int (default 1)"},
            self._fetch_cog_window,
        )
        self.register(
            "search_web",
            "Search the live web for APIs, documentation, or current geospatial context.",
            {"query": "search query", "max_results": "int"},
            self._search_web,
        )
        self.register(
            "search_scientific_literature",
            "Search scholarly literature live across OpenAlex, Crossref, Europe PMC, and arXiv; results distinguish preprints and open-access availability.",
            {"query": "scientific query", "limit": "int"},
            self._search_literature,
        )
        self.register(
            "retrieve_open_access_paper",
            "Retrieve bounded text from a verified open-access paper returned by search_scientific_literature. Abstract-only and unavailable papers are reported without bypassing access controls.",
            {"paper": "one paper result object returned by search_scientific_literature", "max_chars": "optional response text cap, default 12000"},
            self._retrieve_open_access_paper,
        )
        self.register(
            "probe_api_endpoint",
            "Safely probe a public HTTP/JSON/GeoJSON/STAC endpoint (SSRF-protected).",
            {"url": "public URL"},
            self._probe_api,
        )
        self.register(
            "list_node_catalog",
            "Inspect the 6 universal Caldrexa core nodes plus any registered custom nodes, ports, and config schemas.",
            {},
            self._list_node_catalog,
        )
        self.register(
            "discover_data_capabilities",
            "Inspect verified data source capabilities, spatial_mode (global_or_bbox vs bbox_required), required_params, and scientifically ranked providers for an objective.",
            {"intent": "optional search or scientific objective"},
            self._discover_data_capabilities,
        )
        self.register(
            "discover_collections",
            "Dynamically discover collections/layers from a live provider (STAC, OGC, ArcGIS, WMS/WFS/WCS/WMTS, WorldPop, Overture, Copernicus).",
            {"source_or_url": "provider key or endpoint URL", "protocol": "optional auto|stac|ogc_api|wms|wfs|wcs|wmts|arcgis_rest"},
            self._discover_collections,
        )
        self.register(
            "inspect_data_schema",
            "Inspect dynamic schema, fields, geometry, CRS, or bands for any local file, catalog provider, protocol endpoint, database, or cloud bucket.",
            {"config": "universal Data node config dict", "objective": "optional objective for dynamic band selection"},
            self._inspect_data_schema,
        )
        self.register(
            "create_custom_node",
            "Create and register a reusable custom node type backed by sandboxed Python code.",
            {"node_type": "slug e.g. custom_spectral_index", "title": "display title", "description": "description", "code": "def run(inputs, config, ctx): ...", "scientific_mode": "bool", "config_schema": "optional list of field dicts"},
            self._create_custom_node,
        )
        self.register(
            "self_heal_workflow",
            "Diagnose failed workflow nodes using execution errors & upstream output schemas and apply a minimal validated surgical repair.",
            {"failed_jobs": "list of {node_id, error, logs}", "objective": "optional user objective", "run_id": "optional run_id"},
            self._self_heal_workflow,
        )
        self.register(
            "inspect_project_state",
            "Read the project's current workflow DAG, revision head, and dashboard spec.",
            {},
            self._inspect_project_state,
        )
        self.register(
            "patch_workflow",
            "Surgically add/update/remove workflow nodes & edges while preserving unaffected nodes and committing a version revision.",
            {"patch": "{add_nodes, update_nodes, remove_node_ids, add_edges, remove_edges}", "summary": "brief change description"},
            self._patch_workflow,
        )
        self.register(
            "execute_workflow",
            "Execute the current project workflow with VeriGeo runtime verification and return node results & SVR summaries.",
            {"verify_verigeo": "bool (default true)", "repair_policy": "report_only|safe|assertive"},
            self._execute_workflow,
        )
        self.register(
            "verify_scientific_artifact",
            "Run VeriGeo verification on a GeoTIFF raster or GeoJSON file inside the project.",
            {"path": "file path", "kind": "auto|raster|dem|vector|index", "index_kind": "optional ndvi|ndwi|nbr|..."},
            self._verify_artifact,
        )
        self.register(
            "save_project_memory",
            "Store a persistent fact, user preference, or verified repair lesson in FTS5 memory.",
            {"content": "text", "category": "fact|preference|decision"},
            self._save_memory,
        )
        self.register(
            "recall_project_memory",
            "Search persistent project memory via SQLite FTS5.",
            {"query": "search query", "limit": "int"},
            self._recall_memory,
        )
        self.register(
            "test_dashboard_in_browser",
            "Open a running dashboard URL in Playwright headless Chromium and report errors, rendered widgets, and data fidelity.",
            {"url": "http://127.0.0.1:<port>/<pid>/dashboard", "expected_metrics": "optional dict"},
            self._test_dashboard,
        )

    def _list_workspace_files(self, args: Dict[str, Any]) -> Dict[str, Any]:
        proj_root = get_project_subdir(self.project_id, "")
        target = _safe_workspace_path(proj_root, str(args.get("subdir") or ""))
        if not os.path.isdir(target):
            return {"ok": False, "error": "Directory does not exist."}
        items: List[str] = []
        for root, dirs, files in os.walk(target):
            dirs[:] = [d for d in dirs if d not in {".git", "__pycache__", "node_modules"}]
            for fn in files:
                if fn.lower() in _BLOCKED_FILE_NAMES:
                    continue
                rel = os.path.relpath(os.path.join(root, fn), proj_root).replace("\\", "/")
                items.append(rel)
                if len(items) >= 200:
                    break
        return {"ok": True, "files": items}

    def _read_workspace_file(self, args: Dict[str, Any]) -> Dict[str, Any]:
        proj_root = get_project_subdir(self.project_id, "")
        path = _safe_workspace_path(proj_root, str(args.get("path") or ""))
        if not os.path.isfile(path):
            return {"ok": False, "error": "File not found."}
        max_chars = max(200, min(int(args.get("max_chars") or 8000), 40000))
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read(max_chars)
        return {"ok": True, "path": args.get("path"), "content": text}

    def _write_project_file(self, args: Dict[str, Any]) -> Dict[str, Any]:
        proj_root = get_project_subdir(self.project_id, "")
        path = _safe_workspace_path(proj_root, str(args.get("path") or ""))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(str(args.get("content") or ""))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        return {"ok": True, "path": args.get("path")}

    def _inspect_python_env(self, args: Dict[str, Any]) -> Dict[str, Any]:
        pkgs = args.get("packages") or [
            "numpy", "pandas", "geopandas", "shapely", "rasterio", "pyproj",
            "scipy", "sklearn", "xarray", "pystac_client", "planetary_computer", "playwright",
        ]
        status = {str(p): bool(importlib.util.find_spec(str(p))) for p in pkgs}
        return {"ok": True, "packages": status}

    def _run_python_sandbox(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core.code_sandbox import execute_isolated_python
        work_dir = get_project_subdir(self.project_id, "sandbox")
        res = execute_isolated_python(
            str(args.get("code") or ""),
            inputs=args.get("inputs") if isinstance(args.get("inputs"), dict) else {},
            timeout_seconds=float(args.get("timeout_seconds") or 30),
            work_dir=work_dir,
            scientific_mode=bool(args.get("scientific_mode", True)),
        )
        return {"ok": True, **res}

    def _discover_stac_datasets(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core.geoai.stac_catalog import Requirements, rank_datasets
        req = Requirements(
            keywords=tuple(args.get("keywords") or ()),
            bands_common_names=tuple(args.get("bands") or ()),
            bbox=tuple(args["bbox"]) if isinstance(args.get("bbox"), list) and len(args["bbox"]) == 4 else None,
            datetime_range=args.get("datetime_range"),
            max_cloud_cover=args.get("max_cloud_cover"),
        )
        ranked = rank_datasets(req, top=max(1, min(int(args.get("top") or 5), 10)))
        return {"ok": True, "datasets": ranked}

    def _fetch_cog_window(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core.api_client import validate_url
        from core.data_lake import ResourceBudgetExceeded
        from core.geoai.cog_io import AOIReader, TransferMeter
        href = str(args.get("href") or "").strip()
        validate_url(href)
        bbox = args.get("bbox")
        if not isinstance(bbox, list) or len(bbox) != 4:
            return {"ok": False, "error": "bbox must be [minx, miny, maxx, maxy] in WGS84."}
        out_dir = get_project_subdir(self.project_id, "rasters")
        reader = AOIReader()
        try:
            with TransferMeter() as meter:
                res = reader.read_window(
                    href=href,
                    aoi_bounds_wgs84=tuple(float(x) for x in bbox),
                    band=int(args.get("band") or 1),
                    target_resolution_m=float(args["target_resolution_m"]) if args.get("target_resolution_m") else None,
                    out_path=os.path.join(out_dir, f"cog_{abs(hash(href)) % 10**8}.tif"),
                    # Model arguments never count as consent. A trusted server
                    # approval can authorize this exact, one-use tool call.
                    budget_approved=self._has_trusted_budget_approval("fetch_cog_window", args),
                )
        except ResourceBudgetExceeded as exc:
            return {
                "ok": False,
                "needs_approval": True,
                "budget_details": exc.budget_details,
                "error": str(exc),
            }
        return {
            "ok": True,
            "path": res.path,
            "crs": str(res.crs),
            "shape": list(res.array.shape),
            "cache_hit": res.cache_hit,
            "bytes_estimated_window": res.bytes_estimated_window,
            "source_size_bytes": res.source_size_bytes,
            "transfer_meter": {"elapsed_s": round(meter.elapsed_s, 3), "peak_rss_mb": round(meter.peak_rss_bytes / (1024 * 1024), 2)},
        }

    def _search_web(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core.web_search import search_web
        return {"ok": True, "results": search_web(str(args.get("query") or ""), max_results=int(args.get("max_results") or 5))}

    def _search_literature(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core.scientific_literature import ScientificLiteratureEngine
        return {"ok": True, "papers": ScientificLiteratureEngine(project_id=self.project_id).search_literature(str(args.get("query") or ""), limit=int(args.get("limit") or 5))}

    def _retrieve_open_access_paper(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core.scientific_literature import ScientificLiteratureEngine
        paper = args.get("paper")
        if not isinstance(paper, dict):
            return {"ok": False, "status": "invalid_input", "error": "paper must be a literature result object"}
        result = ScientificLiteratureEngine().retrieve_open_access_text(paper)
        max_chars = max(500, min(int(args.get("max_chars") or 12_000), 50_000))
        if isinstance(result.get("text"), str):
            result["text"] = result["text"][:max_chars]
            result["truncated"] = bool(result.get("truncated")) or len(result["text"]) >= max_chars
        return {"ok": result.get("status") == "retrieved", **result}

    def _probe_api(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core.api_registry import DynamicApiRegistry
        return {"ok": True, **DynamicApiRegistry().probe_endpoint(str(args.get("url") or ""))}

    def _list_node_catalog(self, _args: Dict[str, Any]) -> Dict[str, Any]:
        from core.ai_agent_loop import get_compact_node_catalog
        return {"ok": True, "nodes": get_compact_node_catalog(include_custom=True)}

    def _discover_data_capabilities(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core.data_source_registry import DataSourceRegistry
        from core.universal_data_engine import UniversalDataEngine
        reg = DataSourceRegistry()
        intent = str(args.get("intent") or "").strip()
        if intent:
            return {
                "ok": True,
                "recommended": UniversalDataEngine().discover_sources(intent)["recommended_sources"],
                "capabilities": reg.search(intent),
            }
        return {"ok": True, "capabilities": reg.discover()}

    def _discover_collections(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core.universal_data_engine import UniversalDataEngine
        src = str(args.get("source_or_url") or args.get("source") or args.get("url") or "").strip()
        proto = str(args.get("protocol") or "auto").strip()
        return {"ok": True, **UniversalDataEngine().discover_collections(src, protocol=proto)}

    def _inspect_data_schema(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core.universal_data_engine import UniversalDataEngine, select_bands_dynamically
        cfg = args.get("config") if isinstance(args.get("config"), dict) else args
        res = UniversalDataEngine().inspect_schema(cfg)
        if args.get("available_assets") and isinstance(args.get("available_assets"), dict):
            res["band_selection"] = select_bands_dynamically(args["available_assets"], str(args.get("objective") or ""))
        return {"ok": True, **res}

    def _create_custom_node(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core.nodes.custom_registry import upsert_custom_node
        spec = dict(args or {})
        spec["created_by"] = "autonomous_ai"
        schema = upsert_custom_node(spec)
        return {"ok": True, "custom_node": schema}

    def _self_heal_workflow(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core.self_healing import AutonomousSelfHealer
        from core.version_store import commit_if_flow_changed, ensure_baseline_revision
        flow = load_project_flow(self.project_id) or {"nodes": [], "edges": []}
        ensure_baseline_revision(self.project_id, flow=flow, actor="system", summary="Baseline before autonomous self-healing")
        healer = AutonomousSelfHealer()
        res = healer.diagnose_and_repair(
            project_id=self.project_id,
            nodes=flow.get("nodes") or [],
            edges=flow.get("edges") or [],
            failed_jobs=args.get("failed_jobs") if isinstance(args.get("failed_jobs"), list) else [],
            objective=str(args.get("objective") or flow.get("prompt") or ""),
            run_id=args.get("run_id"),
        )
        if res.get("status") == "fixed":
            updated = {**flow, "nodes": res["nodes"], "edges": res["edges"]}
            save_project_flow(self.project_id, updated)
            commit_if_flow_changed(self.project_id, updated, actor="self_healer", summary="; ".join(res.get("fixes") or [])[:200])
        return {"ok": res.get("status") == "fixed", **res}

    def _inspect_project_state(self, _args: Dict[str, Any]) -> Dict[str, Any]:
        from core.version_store import list_revisions
        flow = load_project_flow(self.project_id) or {"nodes": [], "edges": []}
        revs = list_revisions(self.project_id)
        spec_path = os.path.join(get_project_subdir(self.project_id, "dashboard"), "dashboard_spec.json")
        dash_spec = None
        if os.path.isfile(spec_path):
            try:
                dash_spec = json.load(open(spec_path, "r", encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                pass
        return {
            "ok": True,
            "project_id": self.project_id,
            "node_count": len(flow.get("nodes") or []),
            "edge_count": len(flow.get("edges") or []),
            "nodes": flow.get("nodes") or [],
            "edges": flow.get("edges") or [],
            "head_rev_id": revs.get("head_rev_id"),
            "revision_count": len(revs.get("revisions") or []),
            "has_dashboard_spec": dash_spec is not None,
        }

    def _patch_workflow(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core.surgical_editor import apply_workflow_patch, commit_surgical_change
        from core.version_store import ensure_baseline_revision
        flow = load_project_flow(self.project_id) or {"nodes": [], "edges": []}
        ensure_baseline_revision(self.project_id, flow=flow, actor="system", summary="Baseline workflow before agent patch")
        res = apply_workflow_patch(flow.get("nodes") or [], flow.get("edges") or [], args.get("patch") or {})
        if res.get("status") != "success":
            return {"ok": False, **res}
        new_flow = {"nodes": res["nodes"], "edges": res["edges"]}
        save_project_flow(self.project_id, new_flow)
        rev = commit_surgical_change(
            self.project_id,
            flow=new_flow,
            actor="agent",
            summary=str(args.get("summary") or "Surgical workflow patch"),
        )
        return {"ok": True, "rev_id": rev["rev_id"], "diff": res["diff"], "node_count": len(res["nodes"])}

    def _execute_workflow(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core.pipeline_engine import CaldrexaPipelineExecutor
        flow = load_project_flow(self.project_id) or {"nodes": [], "edges": []}
        res = CaldrexaPipelineExecutor().execute_graph(
            flow.get("nodes") or [],
            flow.get("edges") or [],
            context={
                "project_id": self.project_id,
                "mode": "agent",
                "verify_verigeo": bool(args.get("verify_verigeo", True)),
                "verigeo_repair_policy": str(args.get("repair_policy") or "safe"),
            },
        )
        return {"ok": res.get("status") == "success", **res}

    def _verify_artifact(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core.verigeo import verify_dem, verify_dem_hydrology, verify_derived_index, verify_geojson_features, verify_raster
        path = str(args.get("path") or "")
        if not os.path.isfile(path):
            return {"ok": False, "error": f"Artifact not found: {path}"}
        kind = str(args.get("kind") or "auto").lower()
        if kind == "vector" or path.lower().endswith(".geojson"):
            fc = json.load(open(path, "r", encoding="utf-8"))
            rep = verify_geojson_features(fc, subject=os.path.basename(path), check_partition_overlap=True)
        elif kind == "dem":
            rep = verify_dem(path)
            rep.merge(verify_dem_hydrology(path))
        elif kind == "index":
            rep = verify_derived_index(path, index_kind=str(args.get("index_kind") or "normalized_difference"))
        else:
            rep = verify_raster(path)
        return {"ok": rep.ok, "report": rep.to_dict()}

    def _save_memory(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core.memory_store import MemoryStore
        mid = MemoryStore().add_memory(str(args.get("content") or ""), category=str(args.get("category") or "fact"), project_id=self.project_id)
        return {"ok": bool(mid), "memory_id": mid}

    def _recall_memory(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core.memory_store import MemoryStore
        mems = MemoryStore().search_memories(str(args.get("query") or ""), limit=int(args.get("limit") or 10), project_id=self.project_id)
        return {"ok": True, "memories": mems}

    def _test_dashboard(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from core.browser_verifier import BrowserDashboardVerifier
        return BrowserDashboardVerifier().verify_url(
            str(args.get("url") or ""),
            expected_metrics=args.get("expected_metrics") if isinstance(args.get("expected_metrics"), dict) else None,
        )
