# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Deterministic execution-plan boundary for AI-generated workflows.

The language model may suggest a workflow, but this module is the authority
that validates it against the registered node catalog before a run is queued.
That separation prevents a chat reply from being mistaken for execution.
"""

from __future__ import annotations

import hashlib
import time
from typing import Any, Dict, List, Optional

from core.nodes.base import NodeRegistry
from core.workflow_model import normalize_workflow


def build_execution_plan(
    nodes: List[Dict[str, Any]],
    edges: Optional[List[Dict[str, Any]]] = None,
    connections: Optional[Dict[str, Any]] = None,
    prompt: str = "",
    mode: str = "manual",
) -> Dict[str, Any]:
    normalized_nodes, normalized_edges = normalize_workflow(nodes, edges or [], connections)
    NodeRegistry.load_builtins()
    catalog = {entry["node_type"]: entry for entry in NodeRegistry.get_catalog(include_extended=True)}
    steps: List[Dict[str, Any]] = []
    warnings: List[str] = []
    for index, node in enumerate(normalized_nodes, start=1):
        node_type = node["type"]
        schema = catalog.get(node_type)
        if not schema:
            warnings.append(f"Node '{node['name']}' uses an unregistered type '{node_type}' and will require the legacy code runner.")
        steps.append({
            "index": index,
            "nodeId": node["id"],
            "name": node["name"],
            "type": node_type,
            "typeVersion": node.get("typeVersion", 1),
            "status": "ready" if schema else "legacy",
            "inputPorts": [port["name"] for port in (schema or {}).get("inputs", [])],
            "outputPorts": [port["name"] for port in (schema or {}).get("outputs", [])],
        })
    plan_hash = hashlib.sha256(
        (prompt + repr([(n["id"], n["type"], n.get("typeVersion", 1)) for n in normalized_nodes]) + repr(normalized_edges)).encode("utf-8")
    ).hexdigest()[:16]
    agent_mode = str(mode or "manual").lower() in {"ai", "agent", "autonomous"}
    plan_status = "blocked" if agent_mode and warnings else ("ready" if not warnings else "ready_with_warnings")
    return {
        "planId": f"plan_{plan_hash}",
        "status": plan_status,
        "mode": mode,
        "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "prompt": prompt,
        "nodeCount": len(normalized_nodes),
        "edgeCount": len(normalized_edges),
        "steps": steps,
        "warnings": warnings,
        "canExecute": not (agent_mode and warnings),
        "execution": {
            "queue": "caldrexa-worker",
            "persistNodeResults": True,
            "itemized": True,
            "cancellable": True,
            "retryable": True,
        },
        "nodes": normalized_nodes,
        "edges": normalized_edges,
    }
