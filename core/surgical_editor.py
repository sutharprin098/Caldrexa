# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Transactional Lovable-style surgical patch engine for workflows and dashboards.

Guarantees byte-identical preservation of every unaffected node, edge, and
dashboard component. Validates contracts before committing a new revision.
"""
from __future__ import annotations

import copy
import json
from typing import Any, Dict, List, Optional, Tuple

from core.ai_agent_loop import validate_workflow_against_catalog
from core.version_store import commit_revision


def apply_workflow_patch(
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
    patch: Dict[str, Any],
    validate: bool = True,
) -> Dict[str, Any]:
    """Apply surgical DAG mutations while strictly preserving unaffected nodes and edges."""
    orig_nodes = {str(n["id"]): copy.deepcopy(n) for n in (nodes or []) if isinstance(n, dict) and n.get("id")}
    work_nodes = copy.deepcopy(nodes or [])
    work_edges = copy.deepcopy(edges or [])
    by_id = {str(n["id"]): n for n in work_nodes if isinstance(n, dict) and n.get("id")}

    added_ids: List[str] = []
    updated_ids: List[str] = []
    removed_ids: List[str] = []

    # 1. Remove nodes & incident edges.
    for rid in patch.get("remove_node_ids") or []:
        srid = str(rid)
        if srid in by_id:
            removed_ids.append(srid)
            by_id.pop(srid, None)
            work_nodes = [n for n in work_nodes if str(n.get("id")) != srid]
            work_edges = [e for e in work_edges if str(e.get("source")) != srid and str(e.get("target")) != srid]

    # 2. Update existing nodes surgically (shallow/nested config merge).
    for upd in patch.get("update_nodes") or []:
        if not isinstance(upd, dict) or not upd.get("id"):
            continue
        uid = str(upd["id"])
        target = by_id.get(uid)
        if target is None:
            continue
        if "position" in upd and isinstance(upd["position"], dict):
            target["position"] = copy.deepcopy(upd["position"])
        if "disabled" in upd:
            target["disabled"] = bool(upd["disabled"])
        tdata = target.setdefault("data", {})
        for key in ("title", "label", "role", "description", "generated_code"):
            if key in upd:
                tdata[key] = upd[key]
        if isinstance(upd.get("data"), dict):
            for k, v in upd["data"].items():
                if k == "config" and isinstance(v, dict):
                    tdata.setdefault("config", {}).update(copy.deepcopy(v))
                else:
                    tdata[k] = copy.deepcopy(v)
        if isinstance(upd.get("config"), dict):
            tdata.setdefault("config", {}).update(copy.deepcopy(upd["config"]))
            if "code" in upd["config"] and target.get("type") == "python_process":
                tdata["generated_code"] = upd["config"]["code"]
        if uid not in updated_ids:
            updated_ids.append(uid)

    # 3. Add new nodes.
    for node in patch.get("add_nodes") or []:
        if not isinstance(node, dict) or not node.get("id"):
            continue
        nid = str(node["id"])
        if nid in by_id:
            raise ValueError(f"Cannot add node '{nid}': ID already exists.")
        new_node = copy.deepcopy(node)
        new_node.setdefault("position", {"x": 240 + len(work_nodes) * 240, "y": 180})
        work_nodes.append(new_node)
        by_id[nid] = new_node
        added_ids.append(nid)

    # 4. Remove edges.
    for re_edge in patch.get("remove_edges") or []:
        if not isinstance(re_edge, dict):
            continue
        re_id = re_edge.get("id")
        re_src = re_edge.get("source")
        re_tgt = re_edge.get("target")
        work_edges = [
            e for e in work_edges
            if not (
                (re_id and e.get("id") == re_id)
                or (re_src and re_tgt and str(e.get("source")) == str(re_src) and str(e.get("target")) == str(re_tgt))
            )
        ]

    # 5. Add edges (avoid exact duplicates).
    existing_edge_keys = {
        (str(e.get("source")), str(e.get("target")), str(e.get("sourceHandle") or ""), str(e.get("targetHandle") or ""))
        for e in work_edges
    }
    for edge in patch.get("add_edges") or []:
        if not isinstance(edge, dict) or not edge.get("source") or not edge.get("target"):
            continue
        ekey = (str(edge["source"]), str(edge["target"]), str(edge.get("sourceHandle") or ""), str(edge.get("targetHandle") or ""))
        if ekey in existing_edge_keys:
            continue
        new_edge = copy.deepcopy(edge)
        new_edge.setdefault("id", f"edge_{edge['source']}_{edge['target']}_{len(work_edges)}")
        work_edges.append(new_edge)
        existing_edge_keys.add(ekey)

    # 6. Verify preservation invariant for all untouched nodes.
    preserved_ids: List[str] = []
    mutated = set(added_ids) | set(updated_ids) | set(removed_ids)
    for nid, orig in orig_nodes.items():
        if nid in mutated:
            continue
        curr = by_id.get(nid)
        if curr is None or json.dumps(orig, sort_keys=True, default=str) != json.dumps(curr, sort_keys=True, default=str):
            raise RuntimeError(f"Surgical preservation invariant violated for untouched node '{nid}'.")
        preserved_ids.append(nid)

    validation = validate_workflow_against_catalog(work_nodes, work_edges) if validate else {"valid": True, "errors": []}
    if validate and not validation.get("valid"):
        return {
            "status": "invalid_patch",
            "errors": validation.get("errors") or [],
            "nodes": nodes,
            "edges": edges,
            "diff": {"added": [], "updated": [], "removed": [], "preserved": list(orig_nodes)},
        }

    return {
        "status": "success",
        "nodes": work_nodes,
        "edges": work_edges,
        "validation": validation,
        "diff": {
            "added": added_ids,
            "updated": updated_ids,
            "removed": removed_ids,
            "preserved": preserved_ids,
        },
    }


def apply_dashboard_patch(
    spec: Dict[str, Any],
    patch: Dict[str, Any],
) -> Dict[str, Any]:
    """Apply surgical edits to individual dashboard_spec components without rebuilding unaffected widgets."""
    orig_spec = copy.deepcopy(spec or {"title": "Dashboard", "theme": "dark_ops", "components": []})
    work_spec = copy.deepcopy(orig_spec)
    comps: List[Dict[str, Any]] = list(work_spec.get("components") or [])
    orig_by_id = {str(c.get("id")): copy.deepcopy(c) for c in comps if isinstance(c, dict) and c.get("id")}
    by_id = {str(c.get("id")): c for c in comps if isinstance(c, dict) and c.get("id")}

    added: List[str] = []
    updated: List[str] = []
    removed: List[str] = []

    for key in ("title", "subtitle", "theme", "basemap", "layout"):
        if key in patch:
            work_spec[key] = patch[key]

    for rid in patch.get("remove_component_ids") or []:
        srid = str(rid)
        if srid in by_id:
            removed.append(srid)
            by_id.pop(srid, None)
            comps = [c for c in comps if str(c.get("id")) != srid]

    for upd in patch.get("update_components") or []:
        if not isinstance(upd, dict) or not upd.get("id"):
            continue
        uid = str(upd["id"])
        target = by_id.get(uid)
        if target is None:
            continue
        for k, v in upd.items():
            if k == "id":
                continue
            if k == "style" and isinstance(v, dict):
                target.setdefault("style", {}).update(copy.deepcopy(v))
            elif k == "binding" and isinstance(v, dict):
                target.setdefault("binding", {}).update(copy.deepcopy(v))
            else:
                target[k] = copy.deepcopy(v)
        if uid not in updated:
            updated.append(uid)

    for comp in patch.get("add_components") or []:
        if not isinstance(comp, dict) or not comp.get("id"):
            continue
        cid = str(comp["id"])
        if cid in by_id:
            raise ValueError(f"Cannot add component '{cid}': ID already exists.")
        comps.append(copy.deepcopy(comp))
        by_id[cid] = comps[-1]
        added.append(cid)

    if isinstance(patch.get("reorder"), list):
        order = {str(cid): idx for idx, cid in enumerate(patch["reorder"])}
        comps.sort(key=lambda c: order.get(str(c.get("id")), 9999))

    preserved: List[str] = []
    mutated = set(added) | set(updated) | set(removed)
    for cid, orig in orig_by_id.items():
        if cid in mutated:
            continue
        curr = by_id.get(cid)
        if curr is None or json.dumps(orig, sort_keys=True, default=str) != json.dumps(curr, sort_keys=True, default=str):
            raise RuntimeError(f"Surgical dashboard preservation invariant violated for component '{cid}'.")
        preserved.append(cid)

    work_spec["components"] = comps
    return {
        "status": "success",
        "dashboard_spec": work_spec,
        "diff": {
            "added": added,
            "updated": updated,
            "removed": removed,
            "preserved": preserved,
        },
    }


def commit_surgical_change(
    project_id: str,
    flow: Optional[Dict[str, Any]] = None,
    dashboard_spec: Optional[Dict[str, Any]] = None,
    dashboard_html: Optional[str] = None,
    actor: str = "agent",
    prompt: str = "",
    summary: str = "",
) -> Dict[str, Any]:
    """Convenience helper committing a revision snapshot after a validated surgical edit."""
    return commit_revision(
        project_id=project_id,
        flow=flow,
        dashboard_spec=dashboard_spec,
        dashboard_html=dashboard_html,
        actor=actor,
        prompt=prompt,
        summary=summary,
    )
