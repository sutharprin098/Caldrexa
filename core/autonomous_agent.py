# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Provider-agnostic autonomous workflow planner & editor for the 6 Universal Core Nodes.

Capabilities come strictly from `NodeRegistry` (the 6 universal core nodes +
dynamic custom nodes), `DataSourceRegistry` (verified capability contracts
including `spatial_mode`), and `DynamicApiRegistry`.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import time
from typing import Any, Callable, Dict, List, Optional

from core.ai_agent_loop import get_compact_node_catalog, validate_workflow_against_catalog
from core.ai_router import AIRouterClient
from core.api_registry import DynamicApiRegistry
from core.data_source_registry import DataSourceRegistry
from core.nodes.base import NodeRegistry
from core.pipeline_engine import CaldrexaPipelineExecutor
from core.workflow_model import normalize_workflow


class AgentPlanningError(RuntimeError):
    """Raised when a model response cannot be converted into a safe plan."""


def _json_object(raw: str) -> Dict[str, Any]:
    try:
        from core.structured_ai import parse_json_document
        value = parse_json_document(raw)
    except (ValueError, json.JSONDecodeError) as exc:
        raise AgentPlanningError(f"AI returned invalid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise AgentPlanningError("AI plan must be a JSON object")
    return value


class AutonomousWorkflowAgent:
    """Plan, edit, validate, and execute workflows on the 6 universal core nodes without domain templates."""

    def __init__(self, router: Optional[AIRouterClient] = None, executor: Optional[CaldrexaPipelineExecutor] = None):
        self.router = router or AIRouterClient()
        self.executor = executor or CaldrexaPipelineExecutor()
        self.api_registry = DynamicApiRegistry()
        self.ds_registry = DataSourceRegistry()

    def discover_nodes(self) -> List[Dict[str, Any]]:
        NodeRegistry.load_builtins()
        return get_compact_node_catalog(include_custom=True)

    def discover_apis(self, request: str = "") -> Dict[str, Any]:
        """Return registered APIs and probe explicit URLs; never invent endpoints."""
        explicit = []
        for url in re.findall(r"https?://[^\s'\"<>()[\]]+", request or "", flags=re.I):
            url = url.rstrip(".,;:)")
            if url not in explicit:
                explicit.append(url)
        # Dataset/provider requests already have their verified capabilities in
        # DataSourceRegistry. Broad web search and probing several unrelated
        # results for every workflow adds latency and needless external traffic.
        # Keep live API discovery for requests that explicitly ask for an API,
        # endpoint, REST service, or webhook, and for user-supplied URLs.
        needs_live_api_discovery = bool(explicit) or bool(re.search(
            r"\b(?:api|apis|endpoint|endpoints|rest|webhook|webhooks)\b",
            str(request or ""),
            flags=re.IGNORECASE,
        ))
        if not needs_live_api_discovery:
            registered = [
                api for api in self.api_registry.find_matching_apis(request)
                if api.get("verified_at")
            ]
            return {"registered": registered[:20], "explicit": [], "researched": []}
        return self.api_registry.discover(request, explicit)

    def classify_request(self, prompt: str, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Semantically understand user intent in the unified autonomous chat (no manual modes)."""
        ctx = context or {}
        has_canvas = bool(ctx.get("has_canvas"))
        has_failed_run = bool(ctx.get("has_failed_run"))

        def deterministic_fallback() -> Optional[Dict[str, Any]]:
            text = str(prompt or "").strip().lower()
            if not text:
                return {"intent": "unknown", "confidence": 0.0, "reason": "empty prompt"}
            greetings = {"hi", "hii", "hello", "hey", "namaste", "good morning", "good evening", "ping", "thanks", "thank you"}
            if text in greetings:
                return {"intent": "greeting", "confidence": 0.95, "reason": "greeting"}
            if re.search(r"\b(fix|repair|heal|debug|solve error|why did .* fail)\b", text) and (has_failed_run or has_canvas):
                return {"intent": "workflow_repair", "confidence": 0.85, "reason": "repair request"}
            if (
                re.search(r"\b(dashboard|widget|panel|layout|theme|basemap)\b", text)
                and re.search(r"\b(update|modify|change|redesign|switch|set|badlo)\b", text)
                and not re.search(r"\b(node|nodes|edge|edges|workflow|pipeline)\b", text)
                and has_canvas
            ):
                return {"intent": "dashboard_edit", "confidence": 0.8, "reason": "dashboard edit fallback"}
            if re.search(r"\b(custom node|new node type|reusable node)\b", text) and re.search(r"\b(create|define|register|build|make)\b", text):
                return {"intent": "create_custom_node", "confidence": 0.82, "reason": "custom node creation"}
            if re.search(r"^(run|execute|start workflow|run pipeline|chalao)\b", text) and has_canvas:
                return {"intent": "execute", "confidence": 0.85, "reason": "execute existing canvas"}
            if re.search(r"\b(clear canvas|reset canvas|delete all nodes|sab hatao)\b", text):
                return {"intent": "clear", "confidence": 0.88, "reason": "clear canvas"}
            if re.search(r"\b(publish|deploy to render|deploy online)\b", text):
                return {"intent": "publish", "confidence": 0.85, "reason": "publish"}
            if re.match(r"^(what is|what are|explain|how does|why is|tell me about|define|difference between)\b", text) and not re.search(r"\b(build|create|workflow|pipeline|dashboard|fetch|download|map|plot|chart)\b", text):
                return {"intent": "question", "confidence": 0.8, "reason": "conceptual question"}
            if re.search(r"\b(add|create|insert|update|modify|change|delete|remove|connect|replace|fetch|load|analyze|monitor|track|detect|map|show|build|lagao|jodo|hatao|badlo|banao)\b", text):
                intent = "workflow_edit" if has_canvas and not re.search(r"\b(new workflow|new project|from scratch|fresh workflow)\b", text) else "workflow_create"
                return {"intent": intent, "confidence": 0.75, "reason": "workflow operation fallback"}
            return None

        fallback_intent = deterministic_fallback()
        if not self.router.is_configured():
            return fallback_intent or {"intent": "unknown", "confidence": 0.0, "reason": "no AI provider configured"}

        system = (
            "You are the intent classifier for Caldrexa Studio's unified autonomous AI interface (there are NO separate Ask/Action/Agent modes).\n"
            "Determine the user's true intent from their message and project state. Return ONLY JSON:\n"
            '{"intent":"workflow_create|workflow_edit|workflow_repair|execute|dashboard_edit|create_custom_node|question|greeting|clear|publish|unknown",'
            '"confidence":0.0,"needs_clarification":false,"reason":"short"}\n'
            "Rules:\n"
            "- `question`: The user is asking a conceptual/scientific/GIS question, asking to explain existing results/files, or asking about capabilities WITHOUT wanting to create or edit a workflow.\n"
            "- `workflow_create`: Building a new workflow/analysis/map/dashboard (or any data/analysis request when `has_canvas` is false, or when the user explicitly asks for a new workflow).\n"
            "- `workflow_edit`: Modifying nodes, parameters, thresholds, data sources, code, or connections of an existing canvas (`has_canvas` is true).\n"
            "- `workflow_repair`: Debugging, fixing, or repairing a failed node/run.\n"
            "- `execute`: Running/executing the current workflow (`has_canvas` must be true).\n"
            "- `dashboard_edit`: Changing visual theme, layout, basemap, or widgets of the current project's dashboard (`has_canvas` must be true).\n"
            "- `create_custom_node`: Defining/registering a reusable custom node type.\n"
            "- When `has_canvas` is false, NEVER return `execute`, `workflow_edit`, or `dashboard_edit`.\n"
            "- Understand English, Hindi, Hinglish, and mixed natural language."
        )
        try:
            raw = self.router.chat_completion(
                [{"role": "system", "content": system}, {"role": "user", "content": json.dumps({"prompt": prompt, "context": ctx}, ensure_ascii=False)}],
                max_tokens=600,
                temperature=0.0,
            )
            result = _json_object(raw)
            allowed = {
                "workflow_create", "workflow_edit", "workflow_repair", "execute",
                "dashboard_edit", "create_custom_node", "question", "greeting",
                "clear", "publish", "unknown",
            }
            if result.get("intent") not in allowed:
                result["intent"] = "unknown"
            if not has_canvas and result.get("intent") in ("execute", "workflow_edit", "dashboard_edit"):
                result["intent"] = "workflow_create"
            result["confidence"] = max(0.0, min(1.0, float(result.get("confidence", 0.0) or 0.0)))
            return result
        except Exception as exc:
            return fallback_intent or {"intent": "unknown", "confidence": 0.0, "reason": f"classification failed: {exc}"}

    def _model_json(self, prompt: str, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if not self.router.is_configured():
            raise AgentPlanningError("No AI provider is configured; configure a provider before autonomous planning")
        raw_catalog = self.discover_nodes()
        catalog = [
            {
                "node_type": c["node_type"],
                "is_custom": c.get("is_custom", False),
                "inputs": [p["name"] for p in (c.get("inputs") or [])],
                "outputs": [p["name"] for p in (c.get("outputs") or [])],
                "config_fields": [f["name"] for f in (c.get("config_fields") or [])],
            }
            for c in raw_catalog
        ]
        data_capabilities = [
            {
                "source": cap.get("source_type") or cap.get("source"),
                "adapter": cap.get("adapter"),
                "spatial_mode": cap.get("spatial_mode"),
                "required_params": cap.get("required_params"),
                "default_collection": cap.get("default_collection"),
                "collections": cap.get("collections", []),
            }
            for cap in self.ds_registry.discover()
        ]
        api_context = self.discover_apis(prompt)
        api_context["registered"] = [api for api in api_context.get("registered", []) if api.get("verified")]
        api_context["researched"] = [api for api in api_context.get("researched", []) if api.get("verified")]

        system = (
            "You are Caldrexa's autonomous workflow architect. Build executable DAGs using ONLY the 6 Universal Core Nodes "
            "(`trigger`, `data`, `processing`, `logic`, `storage`, `output`) or registered custom nodes in `node_catalog`.\n"
            "Return ONLY JSON with keys: `title`, `intent`, `assumptions`, `nodes`, `edges`, `explanation`.\n"
            "Each node must have `id`, `type`, `data: {title, node_type, config}`.\n"
            "UNIVERSAL NODE CONTRACTS:\n"
            "1. `trigger`: Add ONLY when the user explicitly wants scheduling, webhooks, file watch, or recurring automation. Omit `trigger` for one-time/manual analyses.\n"
            "2. `data`: Set `config.adapter` to:\n"
            "   - `'catalog'` for satellite/STAC/geospatial feeds (`config.source` in `data_capabilities`, `config.collection`).\n"
            "     CRITICAL SPATIAL RULE: Check `spatial_mode` in `data_capabilities`! When `spatial_mode` is `'global_or_bbox'` (such as `usgs_feeds` global feeds `all_day`, `m4.5_day`, `significant_day`, `all_week` or `nasa_eonet` global events) and the user asks for global/worldwide data, set `bbox: ''` (EMPTY) — NEVER invent or require a bounding box for global feeds! Only set `bbox: 'west,south,east,north'` when the user asked for a specific region or when `spatial_mode` is `'bbox_required'`.\n"
            "     For `planetary_computer` / `aws_earth_search`, ALWAYS set `clip_to_bbox: true`.\n"
            "   - `'local'` for local rasters/vectors/CSVs (`config.file_path`, `config.data_type`).\n"
            "   - `'api'` for verified HTTPS REST APIs (`config.url`, `config.method`).\n"
            "   - `'database'` for SQL read queries (`config.db_provider`: `'sqlite'` or `'supabase'`, `config.sql`).\n"
            "3. `processing`: Set `config.engine` to:\n"
            "   - `'python'`: Write a concise complete `def run(inputs, config, ctx):` function (using Python stdlib `json, math, statistics, datetime, collections, re`, or set `scientific_mode: true` when numpy/rasterio/geopandas/shapely/scipy are required). Read `data = inputs.get('data') or inputs.get('result') or {}` (handling GeoJSON `FeatureCollection` via `data.get('features') or (data.get('geojson') or {}).get('features') or []`, and preserving `raster_layer`/`raster_layers`). Return `{'outputs': {'result': {'geojson': fc, 'chart': {'label': '...', 'labels': [...], 'values': [...]}, 'table': [...], 'metrics': {...}}}, 'preview': {'type': 'geojson', 'geojson': fc}, 'metrics': {...}, 'summary': '...'}`.\n"
            "   - `'ai_llm'`: For LLM summarization/classification (`system_prompt`, `user_prompt` with `{{input}}`, `output_mode`: `'text'|'json'`).\n"
            "   - `'external_model'`: For external vision/segmentation models like SAM3 on georeferenced rasters (`model_provider: 'replicate'`, `prompt: '...'`, `threshold: 0.5`).\n"
            "4. `logic`: Set `config.operation` to `'condition'` (`expression`), `'switch'` (`rules`), `'loop'` (`max_iterations`), `'merge'` (`mode`), `'wait'`, or `'subworkflow'`. Never add `wait` unless explicitly requested.\n"
            "5. `storage`: Set `config.backend` to `'local'`, `'database'` (SQLite/Supabase SQL persistence), `'cloud'`, or `'cache'`.\n"
            "6. `output`: Set `config.output_mode` to `'dashboard'`, `'alert'`, `'dashboard_and_alert'`, `'report'`, or `'export'`.\n"
            "EDGES: Use `source`, `target`, `sourceHandle`, `targetHandle` matching port names (`trigger`->`event`, `data`->`data`, `processing`->`result`, `storage`->`data`, `logic`->`true_out|false_out|case_0|merged|item|result`, `output` input `data` or `result`).\n"
            "Never invent fake data, fake URLs, or unrequested nodes."
        )
        payload = {
            "request": prompt,
            "context": context or {},
            "node_catalog": catalog,
            "data_capabilities": data_capabilities,
            "api_context": api_context,
        }
        messages = [{"role": "system", "content": system}, {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]
        last_error = None
        budget = max(2400, min(20000, 1800 + len(json.dumps(payload, ensure_ascii=False)) // 2))
        for attempt in range(2):
            raw = self.router.chat_completion(messages, max_tokens=budget, temperature=0.1 if attempt == 0 else 0.0)
            try:
                return _json_object(raw)
            except AgentPlanningError as exc:
                last_error = exc
                messages.extend([
                    {"role": "assistant", "content": str(raw or "")[-6000:]},
                    {"role": "user", "content": "The previous response was truncated or invalid JSON. Return ONLY the complete valid JSON object now."},
                ])
        raise last_error or AgentPlanningError("AI did not return a JSON object")

    @staticmethod
    def _auto_layout_nodes(nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]) -> None:
        if not nodes:
            return
        coords = {
            (float((n.get("position") or {}).get("x", 0) or 0), float((n.get("position") or {}).get("y", 0) or 0))
            for n in nodes
        }
        if len(coords) == len(nodes) and len(nodes) > 1:
            return
        if len(nodes) == 1 and coords != {(0.0, 0.0)}:
            return
        indegree: Dict[str, int] = {str(n["id"]): 0 for n in nodes}
        children: Dict[str, List[str]] = {str(n["id"]): [] for n in nodes}
        for e in edges or []:
            src, tgt = str(e.get("source") or ""), str(e.get("target") or "")
            if src in children and tgt in indegree:
                children[src].append(tgt)
                indegree[tgt] += 1
        depth: Dict[str, int] = {}
        queue = [nid for nid, deg in indegree.items() if deg == 0] or [str(nodes[0]["id"])]
        for nid in queue:
            depth[nid] = 0
        idx = 0
        while idx < len(queue):
            curr = queue[idx]
            idx += 1
            for nxt in children.get(curr, []):
                depth[nxt] = max(depth.get(nxt, 0), depth[curr] + 1)
                indegree[nxt] -= 1
                if indegree[nxt] <= 0 and nxt not in queue:
                    queue.append(nxt)
        by_layer: Dict[int, List[Dict[str, Any]]] = {}
        for n in nodes:
            by_layer.setdefault(depth.get(str(n["id"]), 0), []).append(n)
        for layer, layer_nodes in by_layer.items():
            for row, n in enumerate(layer_nodes):
                n["position"] = {"x": 80 + layer * 280, "y": 80 + row * 170}

    @staticmethod
    def _resolve_edge_ports(nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]) -> None:
        NodeRegistry.load_builtins()
        catalog = {e["node_type"]: e for e in NodeRegistry.get_catalog(include_extended=True, include_custom=True)}
        by_id = {str(n.get("id")): n for n in nodes}
        for edge in edges:
            src_node = by_id.get(str(edge.get("source") or ""))
            tgt_node = by_id.get(str(edge.get("target") or ""))
            if src_node:
                src_type = src_node.get("type") or (src_node.get("data") or {}).get("node_type")
                src_outs = [p.get("name") for p in (catalog.get(src_type, {}).get("outputs") or []) if p.get("name")]
                sh = edge.get("sourceHandle") or edge.get("source_port")
                if src_outs and (not sh or sh in ("default", "output")):
                    edge["sourceHandle"] = src_outs[0]
            if tgt_node:
                tgt_type = tgt_node.get("type") or (tgt_node.get("data") or {}).get("node_type")
                tgt_ins = [p.get("name") for p in (catalog.get(tgt_type, {}).get("inputs") or []) if p.get("name")]
                th = edge.get("targetHandle") or edge.get("target_port")
                if tgt_ins and (not th or th in ("default", "input")):
                    edge["targetHandle"] = tgt_ins[0]

    @staticmethod
    def validate(nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]) -> Dict[str, Any]:
        normalized_nodes, normalized_edges = normalize_workflow(nodes or [], edges or [])
        AutonomousWorkflowAgent._resolve_edge_ports(normalized_nodes, normalized_edges)
        AutonomousWorkflowAgent._auto_layout_nodes(normalized_nodes, normalized_edges)
        result = validate_workflow_against_catalog(normalized_nodes, normalized_edges)
        ids = [str(n.get("id")) for n in normalized_nodes]
        if len(ids) != len(set(ids)):
            result["errors"].append("Node ids must be unique.")
        result["valid"] = not result["errors"]
        result["nodes"], result["edges"] = normalized_nodes, normalized_edges
        return result

    def plan(self, prompt: str, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        proposal = self._model_json(prompt, context)
        validation = self.validate(proposal.get("nodes") or [], proposal.get("edges") or [])
        if not validation["valid"]:
            repair_prompt = (
                f"{prompt}\n\nYour previous workflow failed validation with these errors:\n"
                + "\n".join(f"- {err}" for err in validation["errors"])
                + "\nFix ONLY those errors using the 6 universal core nodes and return the complete valid JSON graph."
            )
            proposal = self._model_json(repair_prompt, context)
            validation = self.validate(proposal.get("nodes") or [], proposal.get("edges") or [])
        if not validation["valid"]:
            raise AgentPlanningError("Generated workflow failed validation: " + "; ".join(validation["errors"]))
        digest = hashlib.sha256(json.dumps({"prompt": prompt, "nodes": validation["nodes"], "edges": validation["edges"]}, sort_keys=True).encode()).hexdigest()[:16]
        return {
            "status": "ready",
            "plan_id": f"agent_{digest}",
            "title": proposal.get("title", ""),
            "intent": proposal.get("intent", ""),
            "assumptions": proposal.get("assumptions", []),
            "explanation": proposal.get("explanation", ""),
            "nodes": validation["nodes"],
            "edges": validation["edges"],
            "validation": validation,
            "created_at": time.time(),
        }

    def modify(self, nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]], instruction: str, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        norm_nodes, norm_edges = normalize_workflow(nodes or [], edges or [])
        graph = {"nodes": copy.deepcopy(norm_nodes), "edges": copy.deepcopy(norm_edges)}
        proposal = self._model_json(
            "Modify this existing workflow with the smallest safe change. Preserve unrelated nodes, edges, and user-defined thresholds. "
            "Return the complete resulting graph using the 6 universal core nodes.\nInstruction: " + instruction,
            {**(context or {}), "existing_graph": graph},
        )
        validation = self.validate(proposal.get("nodes") or [], proposal.get("edges") or [])
        if not validation["valid"]:
            raise AgentPlanningError("Modified workflow failed validation: " + "; ".join(validation["errors"]))
        return {
            "status": "success",
            "nodes": validation["nodes"],
            "edges": validation["edges"],
            "validation": validation,
            "summary": proposal.get("explanation", "Workflow updated"),
        }

    def execute_with_repair(
        self,
        plan: Dict[str, Any],
        context: Optional[Dict[str, Any]] = None,
        repair: Optional[Callable[..., Optional[Dict[str, Any]]]] = None,
        max_repairs: int = 2,
    ) -> Dict[str, Any]:
        """Execute, inspect real errors + upstream schemas, and apply bounded targeted repairs without repeating unchanged configs."""
        from core.self_healing import AutonomousSelfHealer

        current = copy.deepcopy(plan)
        history: List[Dict[str, Any]] = []
        seen_signatures = set()
        healer = AutonomousSelfHealer(ai_router=self.router)
        pid = str((context or {}).get("project_id") or "agent_exec")

        for attempt in range(max(0, int(max_repairs)) + 1):
            validation = self.validate(current.get("nodes", []), current.get("edges", []))
            if not validation["valid"]:
                return {"status": "failed", "phase": "validate", "errors": validation["errors"], "history": history}

            cfg_sig = hashlib.sha256(json.dumps({"nodes": validation["nodes"], "edges": validation["edges"]}, sort_keys=True, default=str).encode()).hexdigest()
            if cfg_sig in seen_signatures:
                return {"status": "failed", "verified": False, "error": "Halted to avoid repeating an unchanged failed configuration.", "history": history}
            seen_signatures.add(cfg_sig)

            result = self.executor.execute_graph(
                validation["nodes"],
                validation["edges"],
                {**(context or {}), "mode": "autonomous", "max_retries": 0, "auto_repair": False},
            )
            history.append({"attempt": attempt, "result": result})
            result_map = result.get("results") if isinstance(result.get("results"), dict) else {}
            expected_ids = {str(node.get("id")) for node in validation["nodes"] if not node.get("disabled")}
            skipped_ids = {str(log.get("node_id")) for log in result.get("logs", []) if log.get("status") == "skipped"}
            verified = (
                result.get("status") == "success"
                and (expected_ids - skipped_ids).issubset(result_map)
                and not any(isinstance(value, dict) and value.get("error") and not value.get("continued_on_fail") for value in result_map.values())
            )
            if verified:
                return {"status": "success", "verified": True, "nodes": validation["nodes"], "edges": validation["edges"], "result": result, "history": history}

            error = " | ".join(str(log.get("error")) for log in result.get("logs", []) if log.get("status") == "failed") or "workflow execution failed"
            if attempt >= max_repairs:
                return {"status": "failed", "verified": False, "error": error, "result": result, "history": history}

            if repair is not None:
                repaired = repair(current, error, result, attempt)
                if not repaired:
                    return {"status": "failed", "verified": False, "error": error, "result": result, "history": history}
                current = repaired
            else:
                failed_jobs = [
                    {"node_id": log.get("node_id"), "error": log.get("error"), "logs": log.get("logs") or []}
                    for log in result.get("logs", [])
                    if log.get("status") == "failed"
                ]
                heal_out = healer.diagnose_and_repair(
                    project_id=pid,
                    nodes=validation["nodes"],
                    edges=validation["edges"],
                    failed_jobs=failed_jobs,
                    objective=str(current.get("title") or current.get("intent") or ""),
                    inline_results=result_map,
                )
                if heal_out.get("status") != "fixed" or not heal_out.get("can_retry"):
                    return {
                        "status": "failed",
                        "verified": False,
                        "error": error,
                        "guidance": heal_out.get("guidance"),
                        "root_causes": heal_out.get("root_causes"),
                        "result": result,
                        "history": history,
                    }
                current = {**current, "nodes": heal_out["nodes"], "edges": heal_out["edges"]}

        return {"status": "failed", "verified": False, "error": "repair limit reached", "history": history}
