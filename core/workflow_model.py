# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Canonical workflow model used by the editor, API and worker.

The public canvas historically stored React-Flow nodes (``data.config`` and
``sourceHandle``).  This module gives those nodes the same stable envelope as
an automation engine: versioned node parameters, named connections, item
inputs/outputs and safe expressions.  It deliberately keeps the old shape
valid so existing Caldrexa projects do not need a migration.
"""

from __future__ import annotations

import copy
import json
import os
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple


def _node_type(node: Dict[str, Any]) -> str:
    data = node.get("data") if isinstance(node.get("data"), dict) else {}
    raw = str(node.get("type") or data.get("node_type") or "custom_python")
    aliases = {
        "n8n-nodes-base.httpRequest": "http_request",
        "n8n-nodes-base.code": "python_process",
        "n8n-nodes-base.if": "condition_if",
        "n8n-nodes-base.webhook": "trigger",
        "n8n-nodes-base.scheduleTrigger": "trigger",
        "n8n-nodes-base.manualTrigger": "trigger",
    }
    return aliases.get(raw, raw)


def _node_name(node: Dict[str, Any]) -> str:
    data = node.get("data") if isinstance(node.get("data"), dict) else {}
    return str(node.get("name") or data.get("title") or data.get("label") or node.get("id") or _node_type(node))


def normalize_node(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize React-Flow or n8n-shaped node data without dropping fields."""
    if not isinstance(raw, dict):
        raise ValueError("Workflow node must be an object")
    node = copy.deepcopy(raw)
    node_id = str(node.get("id") or node.get("node_id") or "").strip()
    if not node_id:
        raise ValueError("Every workflow node must have a non-empty id")
    data = node.get("data") if isinstance(node.get("data"), dict) else {}
    node_type = _node_type(node)
    name = _node_name(node)
    parameters = node.get("parameters") if isinstance(node.get("parameters"), dict) else {}
    config = data.get("config") if isinstance(data.get("config"), dict) else {}
    # n8n calls the node's editable payload parameters; Caldrexa called it
    # config.  Parameters win only when a field is explicitly present.
    merged_parameters = {**config, **parameters}
    for control in ("retryOnFail", "maxTries", "waitBetweenTries", "continueOnFail", "disabled"):
        if control in node and control not in merged_parameters:
            merged_parameters[control] = node[control]
    node["id"] = node_id
    node["name"] = name
    node["type"] = node_type
    node.setdefault("originalType", str(raw.get("type") or node_type))
    node["typeVersion"] = node.get("typeVersion", node.get("version", data.get("typeVersion", 1)))
    node["parameters"] = merged_parameters
    node["data"] = {**data, "title": name, "node_type": node_type, "config": merged_parameters}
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
            # JSON clients sometimes collapse n8n's one-element nested array
            # into a flat list. Accept both representations.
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


def _remove_control_pause_nodes(nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Remove only obsolete aliases and preserve queue-backed wait nodes."""
    removed_ids = {
        node.get("id")
        for node in nodes
        if str(node.get("type") or node.get("data", {}).get("node_type") or "").lower()
        # `wait` and `human_approval` are now real queue-backed nodes. Keep
        # removing only obsolete aliases that have no registered executor.
        in {"resume", "db_query"}
    }
    removed_ids.discard(None)
    if not removed_ids:
        return nodes, edges

    kept_nodes = [node for node in nodes if node.get("id") not in removed_ids]
    kept_edges = list(edges)
    # Remove one obsolete node at a time. Updating the working edge list after
    # each pass also handles chains such as trigger -> wait -> resume -> chart.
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
                    "sourceHandle": upstream.get("sourceHandle") or "result",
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


def normalize_workflow(nodes: List[Dict[str, Any]], edges: Optional[List[Dict[str, Any]]] = None, connections: Any = None) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    normalized = [normalize_node(node) for node in nodes]
    normalized_edges = normalize_edges(edges, connections)
    normalized, normalized_edges = _remove_control_pause_nodes(normalized, normalized_edges)
    # Editors can briefly hold a stale edge while a node is being deleted.
    # Never persist or schedule a graph with an unknown endpoint; execution
    # should fail on a real node error, not because of a visual-editor race.
    known_ids = {str(node.get("id")) for node in normalized}
    normalized_edges = [
        edge for edge in normalized_edges
        if str(edge.get("source")) in known_ids and str(edge.get("target")) in known_ids
    ]
    return normalized, normalized_edges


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
        # Security: only explicitly public non-secret environment variables are exposed.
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
    out["items"] = items_by_output.get("result") or items_by_output.get("data") or as_items(outputs)
    out["itemsByOutput"] = items_by_output
    out.setdefault("executionData", {})
    out["executionData"].update({"itemCount": len(out["items"]), "outputPorts": list(outputs.keys())})
    return out
