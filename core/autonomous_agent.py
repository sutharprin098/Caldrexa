# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Provider-agnostic autonomous workflow agent.

This module is deliberately a thin orchestration layer.  Capabilities come
from the registered node classes and API registry; the model proposes intent
and graph edits, while validation and execution remain deterministic.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.ai_agent_loop import SUPPORTED_DATA_SOURCES, get_compact_node_catalog, validate_workflow_against_catalog
from core.ai_router import AIRouterClient
from core.api_registry import DynamicApiRegistry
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
    """Plan, edit, validate and execute workflows without domain templates."""

    def __init__(self, router: Optional[AIRouterClient] = None, executor: Optional[CaldrexaPipelineExecutor] = None):
        self.router = router or AIRouterClient()
        self.executor = executor or CaldrexaPipelineExecutor()
        self.api_registry = DynamicApiRegistry()

    def discover_nodes(self) -> List[Dict[str, Any]]:
        NodeRegistry.load_builtins()
        return get_compact_node_catalog()

    def discover_apis(self, request: str = "") -> Dict[str, Any]:
        """Return registered APIs and probe explicit URLs; never invent endpoints."""
        explicit = []
        for url in re.findall(r"https?://[^\s'\"<>()[\]]+", request or "", flags=re.I):
            url = url.rstrip(".,;:)")
            if url not in explicit:
                explicit.append(url)
        return self.api_registry.discover(request, explicit)

    def classify_request(self, prompt: str, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Classify a request semantically; this is not a keyword router.

        The result is advisory. Destructive operations still require their
        explicit safety checks in the API layer, and an unavailable model is
        represented as ``unknown`` rather than guessed from words.
        """
        def deterministic_action() -> Optional[Dict[str, Any]]:
            text = str(prompt or "").lower()
            if (
                re.search(r"\b(dashboard|widget|panel|layout|theme|chart|graph|kpi|table|map)\b", text)
                and re.search(r"\b(add|create|insert|update|modify|change|delete|remove|move|resize|redesign|lagao|jodo|hatao|badlo|banao)\b", text)
                and not re.search(r"\b(node|nodes|edge|edges|reconnect|workflow|pipeline|output dashboard)\b", text)
            ):
                return {"intent": "dashboard_edit", "confidence": 0.78, "action_type": "dashboard_edit", "reason": "explicit dashboard operation fallback"}
            action_patterns = {
                "execute": r"\b(run|execute|chalao|chalana)\b",
                "clear": r"\b(clear|reset|delete all|sab hatao)\b",
                "publish": r"\b(publish|deploy)\b",
                "workflow_edit": r"\b(add|create|insert|update|modify|change|delete|remove|connect|duplicate|enable|disable|replace|lagao|jodo|hatao|badlo|banao)\b",
            }
            for intent, pattern in action_patterns.items():
                if re.search(pattern, text, re.I):
                    if intent == "workflow_edit" and not (context or {}).get("has_canvas"):
                        intent = "workflow_create"
                    return {"intent": intent, "confidence": 0.72, "action_type": intent, "reason": "explicit operation fallback"}
            return None

        fallback_intent = deterministic_action()
        if not self.router.is_configured():
            return fallback_intent or {"intent": "unknown", "confidence": 0.0, "reason": "no AI provider configured"}
        system = (
            "Classify the user's request for a workflow application. Return ONLY JSON: "
            '{"intent":"workflow_create|workflow_edit|execute|dashboard_edit|question|greeting|clear|publish|unknown",'
            '"confidence":0.0,"needs_clarification":false,"reason":"short"}. '
            "Rules:\n"
            "- When `context.has_canvas` is false (empty workspace), NEVER return `execute`, `workflow_edit`, or `dashboard_edit`. Any request to fetch, load, detect, extract, track, monitor, analyze, calculate, summarize, build, or display data/maps/charts/dashboards is `workflow_create`.\n"
            "- Use `execute` ONLY when `context.has_canvas` is true AND the user explicitly asks to run/execute the existing workflow.\n"
            "- Understand English, Hindi, Hinglish, and mixed language. Use unknown when ambiguous."
        )
        try:
            raw = self.router.chat_completion(
                [{"role": "system", "content": system}, {"role": "user", "content": json.dumps({"prompt": prompt, "context": context or {}}, ensure_ascii=False)}],
                max_tokens=900, temperature=0.0,
            )
            result = _json_object(raw)
            allowed = {"workflow_create", "workflow_edit", "execute", "dashboard_edit", "question", "greeting", "clear", "publish", "unknown"}
            if result.get("intent") not in allowed:
                result["intent"] = "unknown"
            if not (context or {}).get("has_canvas") and result.get("intent") in ("execute", "workflow_edit", "dashboard_edit"):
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
                "inputs": [p["name"] for p in (c.get("inputs") or [])],
                "outputs": [p["name"] for p in (c.get("outputs") or [])],
                "config_fields": [f["name"] for f in (c.get("config_fields") or [])],
            }
            for c in raw_catalog
        ]
        api_context = self.discover_apis(prompt)
        api_context["registered"] = [api for api in api_context.get("registered", []) if api.get("verified")]
        api_context["researched"] = [api for api in api_context.get("researched", []) if api.get("verified")]
        system = (
            "You are Caldrexa's autonomous workflow engineer. Understand the user's language and intent, "
            "then return ONLY JSON with keys title, intent, assumptions, nodes, edges, explanation. "
            "nodes must be React-Flow-compatible objects with id, type, data:{title,node_type,config}. "
            "For python_process code, emit only a concise complete run(inputs, config, ctx) function (maximum about 1400 characters) using ONLY Python standard library (json, math, statistics, datetime, collections, re) — NEVER import shapely, geopandas, numpy, or pandas; use other registered nodes for I/O. "
            "CRITICAL python_process contract: read `data = inputs.get('data') or inputs.get('result') or {}` (if `data` is a list of upstream dicts, merge their `features`). Upstream `data_source` and `local_data` nodes output a GeoJSON `FeatureCollection` (`data.get('features', [])`) plus optional `raster_layer`/`downloaded_assets` — NEVER assume `data['values']`, `data['assets']['B04']['data']`, or `inputs['features']`. Always preserve/enrich `fc = {'type': 'FeatureCollection', 'features': ...}` and return `{'outputs': {'result': {'geojson': fc, 'chart': {'label': '...', 'labels': [...], 'values': [...]}, 'table': [...], 'metrics': {...}}}, 'preview': {'type': 'geojson', 'geojson': fc}, 'metrics': {...}, 'summary': '...'}`. "
            "Use only node types in the supplied catalog. For data_source nodes, config.source MUST be one of the exact keys in data_sources_and_collections (e.g. planetary_computer for DEM/Sentinel-2/Landsat/Sentinel-1, openstreetmap for OSM, usgs_feeds for USGS earthquakes, open_meteo for weather, open_meteo_aqi for AQI, nasa_eonet for wildfires) and config.collection must be a valid collection for that source. "
            "For planetary_computer / aws_earth_search, ALWAYS set clip_to_bbox: true (never download full tiles), asset_key: 'data' for DEMs (cop-dem-glo-30), asset_keys: 'B03,B08,SCL' for NDWI, asset_keys: 'B04,B08,SCL' for NDVI. "
            "Never invent APIs, credentials, data, or success. "
            "Use explicit URLs only when supplied or verified in the API context. Preserve user requirements. "
            "Do not add a trigger for a one-time/manual task. Add trigger only when the request explicitly needs a schedule, webhook/event, file watch, or recurring polling. "
            "Never synthesize human_approval or wait pause nodes; emit executable automated workflows directly. "
            "edges must use source,target,sourceHandle,targetHandle with the exact port names from each node's inputs/outputs (e.g. event, data, result) — NEVER use 'default'."
        )
        payload = {"request": prompt, "context": context or {}, "node_catalog": catalog, "data_sources_and_collections": SUPPORTED_DATA_SOURCES, "api_context": api_context}
        messages = [{"role": "system", "content": system}, {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]
        last_error = None
        budget = max(2400, min(24000, 1800 + len(json.dumps(payload, ensure_ascii=False)) // 2 + len(catalog) * 180))
        for attempt in range(2):
            raw = self.router.chat_completion(messages, max_tokens=budget, temperature=0.1 if attempt == 0 else 0.0)
            try:
                return _json_object(raw)
            except AgentPlanningError as exc:
                last_error = exc
                messages.extend([
                    {"role": "assistant", "content": str(raw or "")[-6000:]},
                    {"role": "user", "content": "The previous response was truncated or invalid. Return the complete JSON graph now. Keep node code concise and do not include explanations or markdown."},
                ])
        raise last_error or AgentPlanningError("AI did not return a JSON object")

    @staticmethod
    def _auto_layout_nodes(nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]) -> None:
        """Assign clean left-to-right topological (x, y) positions when nodes lack distinct coordinates."""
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
            layer = depth.get(str(n["id"]), 0)
            by_layer.setdefault(layer, []).append(n)
        for layer, layer_nodes in by_layer.items():
            for row, n in enumerate(layer_nodes):
                n["position"] = {"x": 80 + layer * 280, "y": 80 + row * 170}

    @staticmethod
    def _resolve_edge_ports(nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]) -> None:
        """Map generic 'default'/'output'/'input' handles to each node's actual primary port."""
        NodeRegistry.load_builtins()
        catalog = {e["node_type"]: e for e in NodeRegistry.get_catalog(include_extended=True)}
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
                + "\nFix ONLY those errors and return the complete valid JSON graph."
            )
            proposal = self._model_json(repair_prompt, context)
            validation = self.validate(proposal.get("nodes") or [], proposal.get("edges") or [])
        if not validation["valid"]:
            raise AgentPlanningError("Generated workflow failed validation: " + "; ".join(validation["errors"]))
        digest = hashlib.sha256(json.dumps({"prompt": prompt, "nodes": validation["nodes"], "edges": validation["edges"]}, sort_keys=True).encode()).hexdigest()[:16]
        return {"status": "ready", "plan_id": f"agent_{digest}", "title": proposal.get("title", ""), "intent": proposal.get("intent", ""), "assumptions": proposal.get("assumptions", []), "explanation": proposal.get("explanation", ""), "nodes": validation["nodes"], "edges": validation["edges"], "validation": validation, "created_at": time.time()}

    def modify(self, nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]], instruction: str, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        graph = {"nodes": copy.deepcopy(nodes or []), "edges": copy.deepcopy(edges or [])}
        proposal = self._model_json(
            "Modify this existing workflow with the smallest safe change. Preserve unrelated nodes and edges. "
            "Return the complete resulting graph.\nInstruction: " + instruction,
            {**(context or {}), "existing_graph": graph},
        )
        validation = self.validate(proposal.get("nodes") or [], proposal.get("edges") or [])
        if not validation["valid"]:
            raise AgentPlanningError("Modified workflow failed validation: " + "; ".join(validation["errors"]))
        return {"status": "success", "nodes": validation["nodes"], "edges": validation["edges"], "validation": validation, "summary": proposal.get("explanation", "Workflow updated")}

    def execute_with_repair(self, plan: Dict[str, Any], context: Optional[Dict[str, Any]] = None, repair: Optional[Callable[..., Optional[Dict[str, Any]]]] = None, max_repairs: int = 2) -> Dict[str, Any]:
        """Execute, inspect real errors, and apply bounded targeted repairs."""
        current = plan
        history: List[Dict[str, Any]] = []
        seen_errors = set()
        for attempt in range(max(0, int(max_repairs)) + 1):
            validation = self.validate(current.get("nodes", []), current.get("edges", []))
            if not validation["valid"]:
                return {"status": "failed", "phase": "validate", "errors": validation["errors"], "history": history}
            result = self.executor.execute_graph(validation["nodes"], validation["edges"], {**(context or {}), "mode": "autonomous", "max_retries": 0})
            history.append({"attempt": attempt, "result": result})
            result_map = result.get("results") if isinstance(result.get("results"), dict) else {}
            expected_ids = {str(node.get("id")) for node in validation["nodes"]}
            verified = result.get("status") == "success" and expected_ids.issubset(result_map) and not any(
                isinstance(value, dict) and value.get("error") for value in result_map.values()
            )
            if verified:
                return {"status": "success", "verified": True, "result": result, "history": history}
            error = " | ".join(str(log.get("error")) for log in result.get("logs", []) if log.get("status") == "failed") or "workflow execution failed"
            signature = hashlib.sha256(error.encode()).hexdigest()
            if signature in seen_errors or attempt >= max_repairs or not repair:
                return {"status": "failed", "verified": False, "error": error, "result": result, "history": history}
            seen_errors.add(signature)
            repaired = repair(current, error, result, attempt)
            if not repaired:
                return {"status": "failed", "verified": False, "error": error, "result": result, "history": history}
            current = repaired
        return {"status": "failed", "verified": False, "error": "repair limit reached", "history": history}
