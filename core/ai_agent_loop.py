# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Schema-aware AI workflow catalog helpers and generic capability-driven validation."""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List

from core.data_source_registry import DataSourceRegistry, get_supported_data_sources_map
from core.nodes.base import NodeRegistry
from core.workflow_model import normalize_edges, normalize_workflow

logger = logging.getLogger(__name__)

# Dynamically populated from DataSourceRegistry capability contracts.
SUPPORTED_DATA_SOURCES: Dict[str, List[str]] = get_supported_data_sources_map()


def get_compact_node_catalog(include_custom: bool = True) -> List[Dict[str, Any]]:
    """Return a compact, LLM-ready node catalog for the 6 universal core nodes (+ custom nodes)."""
    NodeRegistry.load_builtins()
    catalog = NodeRegistry.get_catalog(include_extended=True, include_custom=include_custom)
    compact: List[Dict[str, Any]] = []

    def _port(port: Dict[str, Any]) -> Dict[str, Any]:
        value = str(port.get("port_type", "any")).lower().split(".")[-1]
        return {
            "name": port.get("name"),
            "port_type": value,
            "required": bool(port.get("required", True)),
            "description": port.get("description", ""),
        }

    for entry in catalog:
        fields = [
            {
                "name": f.get("name"),
                "type": f.get("field_type"),
                "default": f.get("default"),
                "required": bool(f.get("required", False)),
                "description": f.get("description", ""),
                **({"options": f.get("options")} if f.get("options") else {}),
                **({"show_when": f.get("show_when")} if f.get("show_when") else {}),
            }
            for f in (entry.get("config_schema") or [])
        ]
        compact.append({
            "node_type": entry.get("node_type"),
            "title": entry.get("title"),
            "category": entry.get("category"),
            "is_custom": bool(entry.get("is_custom", False)),
            "description": entry.get("description", ""),
            "capabilities": entry.get("capabilities", []),
            "dependencies": entry.get("dependencies", []),
            "execution_requirements": entry.get("execution_requirements", {}),
            "inputs": [_port(p) for p in (entry.get("inputs") or [])],
            "outputs": [_port(p) for p in (entry.get("outputs") or [])],
            "config_fields": fields,
        })
    return compact


def validate_workflow_against_catalog(
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Validate workflow nodes and edges against the 6 universal core nodes (+ custom nodes) and capability contracts."""
    NodeRegistry.load_builtins()
    raw_edges = normalize_edges(edges or [])
    norm_nodes, norm_edges = normalize_workflow(nodes or [], edges or [])
    catalog = {e["node_type"]: e for e in NodeRegistry.get_catalog(include_extended=True, include_custom=True)}
    ds_registry = DataSourceRegistry()
    errors: List[str] = []
    node_ids = set()

    incoming_ports: Dict[str, set] = {}
    for edge in norm_edges:
        tgt_id = str(edge.get("target") or "").strip()
        if tgt_id:
            port_name = edge.get("targetHandle") or edge.get("target_port") or "input"
            incoming_ports.setdefault(tgt_id, set()).add(port_name)

    for n in norm_nodes:
        nid = str(n.get("id") or "").strip()
        if not nid:
            errors.append("Every node must have a non-empty 'id'.")
            continue
        node_ids.add(nid)
        ntype = n.get("type") or (n.get("data") or {}).get("node_type")
        if ntype not in catalog:
            errors.append(f"Node '{nid}' uses unregistered type '{ntype}'.")
            continue
        schema = catalog[ntype]
        cfg = (n.get("data") or {}).get("config") or n.get("parameters") or {}
        if not isinstance(cfg, dict):
            errors.append(f"Node '{nid}' config must be an object.")
            continue

        if ntype == "data":
            has_upstream = bool(incoming_ports.get(nid))
            ds_check = ds_registry.validate_config(
                cfg,
                inputs={"event": {"bbox": [0.0, 0.0, 1.0, 1.0]}} if has_upstream and not cfg.get("bbox") else None,
                strict_runtime=False,
            )
            for err in ds_check.get("errors") or []:
                errors.append(f"Node '{nid}' (data): {err}")

        for field in (schema.get("config_schema") or []):
            if field.get("required") and not cfg.get(field.get("name")) and field.get("default") is None:
                errors.append(f"Node '{nid}' ({ntype}) is missing required config '{field.get('name')}'.")

        known_inputs = {p.get("name") for p in (schema.get("inputs") or [])}
        known_outputs = {p.get("name") for p in (schema.get("outputs") or [])}
        for edge in norm_edges:
            if str(edge.get("source") or "") == nid:
                port = edge.get("sourceHandle") or edge.get("source_port")
                if port and port != "output" and port not in known_outputs:
                    errors.append(f"Node '{nid}' has no output port '{port}'.")
            if str(edge.get("target") or "") == nid:
                port = edge.get("targetHandle") or edge.get("target_port")
                if port and port != "input" and port not in known_inputs:
                    errors.append(f"Node '{nid}' has no input port '{port}'.")

    # normalize_workflow drops stale endpoints for execution safety. Validate
    # the original normalized edge list first so callers receive an actionable
    # dangling-edge error instead of silently losing an invalid connection.
    for e in raw_edges:
        src = str(e.get("source") or "").strip()
        tgt = str(e.get("target") or "").strip()
        if src not in node_ids or tgt not in node_ids:
            errors.append(f"Edge '{src}' -> '{tgt}' references a non-existent node.")

    by_id = {str(n.get("id")): n for n in norm_nodes}
    for e in norm_edges:
        edge_src = str(e.get("source") or "").strip()
        edge_tgt = str(e.get("target") or "").strip()
        src_node, tgt_node = by_id.get(edge_src), by_id.get(edge_tgt)
        if not src_node or not tgt_node:
            continue
        src_schema = catalog.get(src_node.get("type"), {})
        tgt_schema = catalog.get(tgt_node.get("type"), {})
        src_port = e.get("sourceHandle") or e.get("source_port")
        tgt_port = e.get("targetHandle") or e.get("target_port")
        if src_port in (None, "output") or tgt_port in (None, "input"):
            continue
        src_def = next((p for p in src_schema.get("outputs", []) if p.get("name") == src_port), None)
        tgt_def = next((p for p in tgt_schema.get("inputs", []) if p.get("name") == tgt_port), None)
        if src_def and tgt_def:
            src_type = str(src_def.get("port_type", "any")).lower().split(".")[-1]
            tgt_type = str(tgt_def.get("port_type", "any")).lower().split(".")[-1]
            if src_type != tgt_type and "any" not in {src_type, tgt_type}:
                errors.append(
                    f"Edge '{edge_src}->{edge_tgt}' is incompatible: {src_port} ({src_type}) -> {tgt_port} ({tgt_type})."
                )

    for node in norm_nodes:
        node_id = str(node.get("id"))
        node_type = node.get("type") or (node.get("data") or {}).get("node_type")
        schema = catalog.get(node_type, {})
        connected = incoming_ports.get(node_id, set())
        if "input" in connected and len(schema.get("inputs", []) or []) >= 1:
            connected = connected | {schema["inputs"][0].get("name")}
        if node_type == "output" and not (connected & {"data", "result"}):
            errors.append(f"Node '{node_id}' ({node_type}) requires an incoming connection on 'data' or 'result'.")
            continue
        for port in schema.get("inputs", []) or []:
            if port.get("required", True) and port.get("name") not in connected:
                errors.append(f"Node '{node_id}' is missing a connection to required input '{port.get('name')}'.")

    return {"valid": len(errors) == 0, "errors": errors, "nodes": norm_nodes, "edges": norm_edges}


def parse_structured_actions(raw_text: str) -> List[Dict[str, Any]]:
    """Parse <caldrexa-action type="...">...</caldrexa-action> blocks."""
    actions: List[Dict[str, Any]] = []
    pattern = re.compile(
        r'<caldrexa-action\s+type="([^"]+)"(?:\s+path="([^"]*)")?\s*>(.*?)</caldrexa-action>',
        re.DOTALL | re.IGNORECASE,
    )
    for m in pattern.finditer(raw_text or ""):
        atype = m.group(1).strip()
        apath = (m.group(2) or "").strip()
        body = m.group(3).strip()
        parsed_body: Any = body
        if body.startswith("{") or body.startswith("["):
            try:
                parsed_body = json.loads(body)
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                logger.warning("Invalid structured action payload for '%s': %s", atype, exc)
        actions.append({"type": atype, "path": apath, "payload": parsed_body})
    return actions
