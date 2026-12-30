# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Canonical 6-Universal-Node workflow model & automatic legacy workflow migrator.

All workflows in Caldrexa Studio execute on the six universal core nodes:
  1. trigger    — Manual execution, scheduling, webhooks, file watch, events
  2. data       — Satellite imagery, DEM, raster, vector, local files, databases, APIs
  3. processing — Python, GIS, remote sensing, AI/LLM, external ML models (incl. SAM3), custom algorithms
  4. logic      — Conditions, switch routing, loops, merging, wait/pause, subworkflows
  5. storage    — Local persistence/deduplication, SQL/Supabase storage, cloud storage, caching
  6. output     — Dynamic dashboards, maps, charts, tables, reports, alerts, exports

Plus any user- or AI-created dynamic custom nodes (`custom_*`).
"""
from __future__ import annotations

import copy
import json
import os
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

UNIVERSAL_NODE_TYPES = {"trigger", "data", "storage", "processing", "logic", "output"}

SAM3_REPLICATE_MODEL = "mattsays/sam3-image:d73db077226443ba4fafd34e233b3626b552eac2a433f90c7c32a9ac89bd9e72"

# Canonical mapping from every legacy or n8n node identifier to one of the 6 core nodes.
LEGACY_NODE_TYPE_MAP: Dict[str, str] = {
    # 1. Trigger
    "trigger": "trigger",
    "n8n-nodes-base.webhook": "trigger",
    "n8n-nodes-base.scheduleTrigger": "trigger",
    "n8n-nodes-base.manualTrigger": "trigger",
    # 2. Data Source
    "data": "data",
    "data_source": "data",
    "local_data": "data",
    "http_request": "data",
    "api_request": "data",
    "http_api": "data",
    "n8n-nodes-base.httpRequest": "data",
    # 3. Python & AI Processing
    "processing": "processing",
    "python_process": "processing",
    "custom_python": "processing",
    "n8n-nodes-base.code": "processing",
    "ai_prompt": "processing",
    "replicate_sam3": "processing",
    "gas_agent": "processing",
    # 4. Workflow Control
    "logic": "logic",
    "workflow_control": "logic",
    "condition_if": "logic",
    "n8n-nodes-base.if": "logic",
    "switch_router": "logic",
    "n8n-nodes-base.switch": "logic",
    "loop": "logic",
    "merge": "logic",
    "n8n-nodes-base.merge": "logic",
    "wait": "logic",
    "human_approval": "logic",
    "subworkflow": "logic",
    # 5. Data Storage
    "storage": "storage",
    "data_storage": "storage",
    "supabase_database": "storage",
    # 6. Dashboard & Alerts
    "output": "output",
    "dashboard": "output",
    "output_dashboard": "output",
    "alert": "output",
    "alerts": "output",
}


def _raw_node_type(node: Dict[str, Any]) -> str:
    data = node.get("data") if isinstance(node.get("data"), dict) else {}
    if node.get("gas_agent") or data.get("gas_agent"):
        raw = str(node.get("type") or data.get("node_type") or "gas_agent")
        return raw
    return str(node.get("type") or data.get("node_type") or "processing").strip()


def _node_name(node: Dict[str, Any], resolved_type: str) -> str:
    data = node.get("data") if isinstance(node.get("data"), dict) else {}
    return str(node.get("name") or data.get("title") or data.get("label") or node.get("id") or resolved_type)


def migrate_legacy_node_config(raw_type: str, merged_params: Dict[str, Any], data: Dict[str, Any], node: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
    """Migrate any legacy node type & config into its universal core node equivalent without losing fields."""
    cfg = copy.deepcopy(merged_params)
    rt = str(raw_type or "").strip()

    # Preserve custom nodes untouched if registered or prefixed custom_*
    if rt.startswith("custom_") and rt != "custom_python":
        return rt, cfg

    # Special case: supabase_database can be a read query (Data) or persistent DDL/write (Storage).
    if rt == "supabase_database":
        sql_txt = str(cfg.get("sql") or "").strip()
        is_read_only = bool(re.match(r"^(select|with)\b", sql_txt, flags=re.IGNORECASE)) and not bool(
            re.search(r"\b(insert|update|delete|create|alter|drop|truncate)\b", sql_txt, flags=re.IGNORECASE)
        )
        cfg.setdefault("db_provider", "supabase")
        if is_read_only:
            cfg["adapter"] = "database"
            return "data", cfg
        cfg["backend"] = "database"
        return "storage", cfg

    canonical = LEGACY_NODE_TYPE_MAP.get(rt, rt)

    if canonical == "data":
        if rt == "data_source":
            if str(cfg.get("source") or "").strip() == "local_files":
                cfg.setdefault("adapter", "local")
            else:
                cfg.setdefault("adapter", "catalog")
        elif rt == "local_data":
            cfg["adapter"] = "local"
        elif rt in {"http_request", "api_request", "http_api", "n8n-nodes-base.httpRequest"}:
            cfg["adapter"] = "api"
        else:
            cfg.setdefault("adapter", "auto")

    elif canonical == "processing":
        if rt in {"python_process", "custom_python", "n8n-nodes-base.code"}:
            cfg.setdefault("engine", "python")
            if not cfg.get("code") and data.get("generated_code"):
                cfg["code"] = data["generated_code"]
        elif rt == "ai_prompt":
            cfg["engine"] = "ai_llm"
        elif rt == "replicate_sam3":
            cfg["engine"] = "external_model"
            cfg.setdefault("model_provider", "replicate")
            cfg.setdefault("model_id", SAM3_REPLICATE_MODEL)
        elif rt == "gas_agent" or node.get("gas_agent") or data.get("gas_agent"):
            cfg["engine"] = "gas_agent"
            aid = cfg.get("agent_id") or data.get("gas_agent") or node.get("gas_agent") or data.get("agent_id")
            if aid:
                cfg["agent_id"] = aid
            if data.get("instructions") and not cfg.get("instructions"):
                cfg["instructions"] = data["instructions"]
        else:
            cfg.setdefault("engine", "python")
            if not cfg.get("code") and data.get("generated_code"):
                cfg["code"] = data["generated_code"]

    elif canonical == "logic":
        if rt in {"condition_if", "n8n-nodes-base.if"}:
            cfg["operation"] = "condition"
        elif rt in {"switch_router", "n8n-nodes-base.switch"}:
            cfg["operation"] = "switch"
        elif rt == "loop":
            cfg["operation"] = "loop"
        elif rt in {"merge", "n8n-nodes-base.merge"}:
            cfg["operation"] = "merge"
        elif rt in {"wait", "human_approval"}:
            cfg["operation"] = "wait"
            if rt == "human_approval":
                cfg.setdefault("mode", "approval")
        elif rt == "subworkflow":
            cfg["operation"] = "subworkflow"
        else:
            cfg.setdefault("operation", "condition")

    elif canonical == "storage":
        if rt == "data_storage":
            cfg.setdefault("backend", "local")
        else:
            cfg.setdefault("backend", "local")

    elif canonical == "output":
        if rt in {"alert", "alerts"}:
            cfg["output_mode"] = "alert"
            cfg.setdefault("condition", "always")
        elif rt in {"output_dashboard", "dashboard"}:
            cfg["output_mode"] = "dashboard"
        else:
            cfg.setdefault("output_mode", "dashboard")

    return canonical, cfg


def normalize_node(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize and migrate React-Flow, n8n, or legacy Caldrexa node records."""
    if not isinstance(raw, dict):
        raise ValueError("Workflow node must be an object")
    node = copy.deepcopy(raw)
    node_id = str(node.get("id") or node.get("node_id") or "").strip()
    if not node_id:
        raise ValueError("Every workflow node must have a non-empty id")
    data = node.get("data") if isinstance(node.get("data"), dict) else {}
    raw_type = _raw_node_type(node)
    parameters = node.get("parameters") if isinstance(node.get("parameters"), dict) else {}
    config = data.get("config") if isinstance(data.get("config"), dict) else {}
    merged_parameters = {**config, **parameters}
    for control in ("retryOnFail", "maxTries", "waitBetweenTries", "continueOnFail", "disabled"):
        if control in node and control not in merged_parameters:
            merged_parameters[control] = node[control]

    node_type, migrated_config = migrate_legacy_node_config(raw_type, merged_parameters, data, node)
    name = _node_name(node, node_type)

    node["id"] = node_id
    node["name"] = name
    node["type"] = node_type
    node.setdefault("originalType", str(raw.get("originalType") or raw_type or node_type))
    node["typeVersion"] = node.get("typeVersion", node.get("version", data.get("typeVersion", 2)))
    node["parameters"] = migrated_config
    updated_data = {**data, "title": name, "node_type": node_type, "config": migrated_config}
    if node_type == "processing" and migrated_config.get("engine", "python") == "python" and migrated_config.get("code"):
        updated_data["generated_code"] = migrated_config["code"]
    node["data"] = updated_data
    node.setdefault("position", {"x": 0, "y": 0})
    return node


def _connection_edges(connections: Any) -> List[Dict[str, Any]]:
    """Convert n8n's ``connections`` object to Caldrexa edge records."""
    edges: List[Dict[str, Any]] = []
    if not isinstance(connections, dict):
        return edges
    for source, outputs in connections.items():
        if not isinstance(outputs, dict):
            continue
        for source_port, groups in outputs.items():
            if not isinstance(groups, list):
                continue
            if groups and all(isinstance(connection, dict) for connection in groups):
                groups = [groups]
            for output_index, group in enumerate(groups):
                if not isinstance(group, list):
                    continue
                for connection in group:
                    if not isinstance(connection, dict):
                        continue
                    target = connection.get("node") or connection.get("target")
                    if not target:
                        continue
                    resolved_handle = source_port
                    if source_port == "main" and len(groups) == 2:
                        resolved_handle = "true_out" if output_index == 0 else "false_out"
                    elif source_port == "main" and len(groups) > 2:
                        resolved_handle = f"case_{output_index}"
                    edges.append({
                        "id": f"edge_{source}_{target}_{resolved_handle}_{output_index}",
                        "source": source,
                        "target": target,
                        "sourceHandle": resolved_handle,
                        "targetHandle": connection.get("type") or connection.get("targetHandle") or "input",
                        "sourceIndex": connection.get("index", output_index),
                        "targetIndex": connection.get("index", 0),
                    })
    return edges


def normalize_edges(raw_edges: Optional[Iterable[Dict[str, Any]]], connections: Any = None) -> List[Dict[str, Any]]:
    edges: List[Dict[str, Any]] = []
    for raw in raw_edges or []:
        if not isinstance(raw, dict):
            continue
        source = str(raw.get("source") or raw.get("source_node") or "").strip()
        target = str(raw.get("target") or raw.get("target_node") or "").strip()
        if not source or not target:
            continue
        edge = copy.deepcopy(raw)
        edge.update({
            "source": source,
            "target": target,
            "sourceHandle": raw.get("sourceHandle") or raw.get("source_port") or raw.get("type") or "output",
            "targetHandle": raw.get("targetHandle") or raw.get("target_port") or "input",
            "sourceIndex": raw.get("sourceIndex", raw.get("source_index", 0)),
            "targetIndex": raw.get("targetIndex", raw.get("target_index", 0)),
        })
        edges.append(edge)
    if not edges:
        edges.extend(_connection_edges(connections))
    return edges


def _remove_obsolete_alias_nodes(nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Remove obsolete non-executable placeholder nodes (`resume`, `db_query`) and bridge edges."""
    removed_ids = {
        node.get("id")
        for node in nodes
        if str(node.get("originalType") or node.get("type") or "").lower() in {"resume", "db_query"}
    }
    removed_ids.discard(None)
    if not removed_ids:
        return nodes, edges

    kept_nodes = [node for node in nodes if node.get("id") not in removed_ids]
    kept_edges = list(edges)
    for removed_id in removed_ids:
        incoming = [edge for edge in kept_edges if edge.get("target") == removed_id]
        outgoing = [edge for edge in kept_edges if edge.get("source") == removed_id]
        kept_edges = [edge for edge in kept_edges if edge.get("source") != removed_id and edge.get("target") != removed_id]
        for upstream in incoming:
            for downstream in outgoing:
                if upstream.get("source") == downstream.get("target"):
                    continue
                kept_edges.append({
                    "id": f"edge_{upstream.get('source')}_{downstream.get('target')}_auto",
                    "source": upstream.get("source"),
                    "target": downstream.get("target"),
                    "sourceHandle": upstream.get("sourceHandle") or "output",
                    "targetHandle": downstream.get("targetHandle") or "input",
                    "sourceIndex": upstream.get("sourceIndex", 0),
                    "targetIndex": downstream.get("targetIndex", 0),
                })
    seen = set()
    result_edges: List[Dict[str, Any]] = []
    for edge in kept_edges:
        key = (edge.get("source"), edge.get("target"), edge.get("sourceHandle"), edge.get("targetHandle"))
        if key not in seen and edge.get("source") and edge.get("target"):
            seen.add(key)
            result_edges.append(edge)
    return kept_nodes, result_edges


def _harmonize_migrated_edge_ports(nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]) -> None:
    """Align edge port handles when legacy specialized nodes migrate to the 6 universal core nodes."""
    by_id = {str(n["id"]): n for n in nodes}
    logic_branch_ports = {"true_out", "false_out", "case_0", "case_1", "case_2", "case_3", "default_out", "item", "done", "merged", "result"}

    for edge in edges:
        src = by_id.get(str(edge.get("source") or ""))
        tgt = by_id.get(str(edge.get("target") or ""))
        sh = str(edge.get("sourceHandle") or "output")
        th = str(edge.get("targetHandle") or "input")
        if sh == "main":
            sh = "output"
        if th == "main":
            th = "input"

        if src:
            st = src.get("type")
            if st == "trigger" and sh in {"output", "default", "result", "data"}:
                sh = "event"
            elif st == "data" and sh in {"output", "default", "result"}:
                sh = "data"
            elif st == "processing" and sh in {"output", "default", "data"}:
                sh = "result"
            elif st == "storage" and sh in {"output", "default", "result"}:
                sh = "data"
            elif st == "logic" and sh not in logic_branch_ports:
                op = str((src.get("data") or {}).get("config", {}).get("operation") or "condition")
                sh = "merged" if op == "merge" else "result"
            elif st == "output" and sh in {"default"}:
                sh = "output"
            elif st == "alert" and sh in {"default", "result"}:
                sh = "alert"
            edge["sourceHandle"] = sh

        if tgt:
            tt = tgt.get("type")
            if tt == "trigger":
                edge["targetHandle"] = "event"
            elif tt == "data":
                edge["targetHandle"] = "event" if th == "event" else ("data" if th in {"data", "result"} else ("event" if (src and src.get("type") == "trigger") else "data"))
            elif tt == "processing":
                edge["targetHandle"] = "data"
            elif tt == "storage":
                edge["targetHandle"] = "data"
            elif tt == "logic":
                if th not in {"data", "input_a", "input_b", "items"}:
                    op = str((tgt.get("data") or {}).get("config", {}).get("operation") or "condition")
                    edge["targetHandle"] = "items" if op == "loop" else "data"
                else:
                    edge["targetHandle"] = th
            elif tt in {"output", "alert"}:
                edge["targetHandle"] = "result" if th == "result" else "data"


def normalize_workflow(nodes: List[Dict[str, Any]], edges: Optional[List[Dict[str, Any]]] = None, connections: Any = None) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    raw_nodes = [copy.deepcopy(n) for n in (nodes or []) if isinstance(n, dict)]
    raw_edges = normalize_edges(edges, connections)
    raw_nodes, raw_edges = _remove_obsolete_alias_nodes(raw_nodes, raw_edges)
    normalized = [normalize_node(node) for node in raw_nodes]
    known_ids = {str(node.get("id")) for node in normalized}
    normalized_edges = [
        edge for edge in raw_edges
        if str(edge.get("source")) in known_ids and str(edge.get("target")) in known_ids
    ]
    _harmonize_migrated_edge_ports(normalized, normalized_edges)
    return normalized, normalized_edges


def migrate_workflow(flow: Dict[str, Any]) -> Dict[str, Any]:
    """Migrate a complete saved workflow object in-place-safe fashion and attach migration metadata."""
    out = copy.deepcopy(flow or {})
    orig_types = [str(n.get("type") or (n.get("data") or {}).get("node_type") or "") for n in (out.get("nodes") or []) if isinstance(n, dict)]
    nodes, edges = normalize_workflow(out.get("nodes") or [], out.get("edges") or [], out.get("connections"))
    out["nodes"] = nodes
    out["edges"] = edges
    new_types = [str(n.get("type") or "") for n in nodes]
    if orig_types != new_types:
        out["migrated_to_universal_v2"] = True
    return out


def item(json_value: Any, binary: Optional[Dict[str, Any]] = None, paired_item: Any = None) -> Dict[str, Any]:
    """Create one n8n-compatible execution item."""
    result: Dict[str, Any] = {"json": json_value if isinstance(json_value, dict) else {"value": json_value}}
    if binary is not None:
        result["binary"] = binary
    if paired_item is not None:
        result["pairedItem"] = paired_item
    return result


def as_items(value: Any) -> List[Dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, list) and all(isinstance(v, dict) and "json" in v for v in value):
        return value
    if isinstance(value, list):
        return [item(v) for v in value]
    if isinstance(value, dict) and "json" in value and isinstance(value.get("json"), dict):
        return [value]
    return [item(value)]


def _lookup_path(value: Any, path: str) -> Any:
    current = value
    for part in [p for p in path.split(".") if p]:
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list) and part.isdigit():
            current = current[int(part)] if int(part) < len(current) else None
        else:
            return None
    return current


def resolve_expression(value: Any, inputs: Dict[str, Any], upstream: Dict[str, Any], context: Optional[Dict[str, Any]] = None) -> Any:
    """Resolve only data/env expressions; never evaluate arbitrary Python."""
    context = context or {}
    first_input = as_items(inputs.get("_items") or inputs.get("data") or inputs.get("result"))
    json_value = first_input[0].get("json", {}) if first_input else {}
    aliases = {
        "$json": json_value,
        "$input": json_value,
        "$execution": {"id": context.get("run_id"), "mode": context.get("mode", "manual")},
        "$env": {k: v for k, v in os.environ.items() if k.startswith("CALDREXA_PUBLIC_")},
    }
    node_titles = context.get("node_titles") if isinstance(context.get("node_titles"), dict) else {}

    def replace(match: re.Match[str]) -> str:
        expr = match.group(1).strip()
        node_match = re.fullmatch(r'\$node\[?["\']([^"\']+)["\']\]?\.json(?:\.([\w.-]+))?', expr)
        if node_match:
            ref_name = node_match.group(1)
            resolved_key = ref_name if ref_name in upstream else node_titles.get(ref_name, ref_name)
            node_value = upstream.get(resolved_key, {})
            value_obj = node_value.get("json", node_value) if isinstance(node_value, dict) else node_value
            result = _lookup_path(value_obj, node_match.group(2) or "") if node_match.group(2) else value_obj
        else:
            match_alias = re.fullmatch(r'(\$json|\$input|\$env|\$execution)(?:\.([\w.-]+))?', expr)
            if not match_alias:
                return match.group(0)
            result = aliases[match_alias.group(1)]
            if match_alias.group(2):
                result = _lookup_path(result, match_alias.group(2))
        if isinstance(result, (dict, list)):
            return json.dumps(result, separators=(",", ":"))
        return "" if result is None else str(result)

    if isinstance(value, str):
        work_str = value[1:] if value.startswith("=") else value
        replaced = re.sub(
            r"\{\{\s*(.*?)\s*\}\}",
            replace,
            work_str,
        )
        if value.strip().startswith("={{") and value.rstrip().endswith("}}"):
            raw = value.strip()[3:-2].strip()
            fake = type("M", (), {"group": lambda self, n: raw})()
            expr_text = replace(fake)
            try:
                return json.loads(expr_text)
            except Exception:
                return expr_text
        return replaced
    if isinstance(value, list):
        return [resolve_expression(v, inputs, upstream, context) for v in value]
    if isinstance(value, dict):
        return {k: resolve_expression(v, inputs, upstream, context) for k, v in value.items()}
    return value


def enrich_result_with_items(result: Dict[str, Any]) -> Dict[str, Any]:
    """Add item output without changing legacy ``outputs`` consumers."""
    out = copy.deepcopy(result)
    outputs = out.get("outputs") if isinstance(out.get("outputs"), dict) else {}
    items_by_output: Dict[str, List[Dict[str, Any]]] = {}
    for port, value in outputs.items():
        items_by_output[port] = as_items(value)
    out["items"] = items_by_output.get("result") or items_by_output.get("data") or items_by_output.get("output") or as_items(outputs)
    out["itemsByOutput"] = items_by_output
    out.setdefault("executionData", {})
    out["executionData"].update({"itemCount": len(out["items"]), "outputPorts": list(outputs.keys())})
    return out
