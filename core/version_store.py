# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Append-only per-project version store with undo, redo, rollback, and structural diffing."""
from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional

from core.project_store import get_project_subdir, sanitize_project_id

_LOCKS: Dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _proj_lock(pid: str) -> threading.Lock:
    with _LOCKS_GUARD:
        if pid not in _LOCKS:
            _LOCKS[pid] = threading.Lock()
        return _LOCKS[pid]


def _atomic_write_json(path: str, payload: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, default=str)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _read_json(path: str, default: Any = None) -> Any:
    if not os.path.isfile(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return default


def _revisions_dir(project_id: str) -> str:
    return get_project_subdir(sanitize_project_id(project_id), "revisions")


def _index_path(project_id: str) -> str:
    return os.path.join(_revisions_dir(project_id), "index.json")


def _load_index(project_id: str) -> Dict[str, Any]:
    return _read_json(_index_path(project_id), {"head_rev_id": None, "redo_stack": [], "revisions": []})


def _compute_flow_diff(old_flow: Optional[Dict[str, Any]], new_flow: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    old_nodes = {str(n.get("id")): n for n in ((old_flow or {}).get("nodes") or []) if isinstance(n, dict) and n.get("id")}
    new_nodes = {str(n.get("id")): n for n in ((new_flow or {}).get("nodes") or []) if isinstance(n, dict) and n.get("id")}
    added = sorted(set(new_nodes) - set(old_nodes))
    removed = sorted(set(old_nodes) - set(new_nodes))
    updated = sorted(
        nid for nid in (set(old_nodes) & set(new_nodes))
        if json.dumps(old_nodes[nid], sort_keys=True, default=str) != json.dumps(new_nodes[nid], sort_keys=True, default=str)
    )
    preserved = sorted(set(old_nodes) & set(new_nodes) - set(updated))
    return {
        "added_nodes": added,
        "updated_nodes": updated,
        "removed_nodes": removed,
        "preserved_nodes": preserved,
        "counts": {
            "added": len(added),
            "updated": len(updated),
            "removed": len(removed),
            "preserved": len(preserved),
        },
    }


def _compute_dashboard_diff(old_spec: Optional[Dict[str, Any]], new_spec: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    old_w = {str(w.get("id")): w for w in ((old_spec or {}).get("components") or []) if isinstance(w, dict) and w.get("id")}
    new_w = {str(w.get("id")): w for w in ((new_spec or {}).get("components") or []) if isinstance(w, dict) and w.get("id")}
    added = sorted(set(new_w) - set(old_w))
    removed = sorted(set(old_w) - set(new_w))
    updated = sorted(
        wid for wid in (set(old_w) & set(new_w))
        if json.dumps(old_w[wid], sort_keys=True, default=str) != json.dumps(new_w[wid], sort_keys=True, default=str)
    )
    preserved = sorted(set(old_w) & set(new_w) - set(updated))
    return {
        "added_components": added,
        "updated_components": updated,
        "removed_components": removed,
        "preserved_components": preserved,
    }


def commit_revision(
    project_id: str,
    flow: Optional[Dict[str, Any]] = None,
    dashboard_spec: Optional[Dict[str, Any]] = None,
    dashboard_html: Optional[str] = None,
    designer_layout: Optional[Dict[str, Any]] = None,
    actor: str = "agent",
    prompt: str = "",
    summary: str = "",
) -> Dict[str, Any]:
    """Commit a new immutable revision snapshot and advance head_rev_id."""
    pid = sanitize_project_id(project_id)
    with _proj_lock(pid):
        idx = _load_index(pid)
        prev_id = idx.get("head_rev_id")
        prev_rev = get_revision(pid, prev_id) if prev_id else None
        seq = len(idx.get("revisions") or []) + 1
        rev_id = f"rev_{seq:04d}"

        snap_flow = copy.deepcopy(flow if flow is not None else (prev_rev.get("flow") if prev_rev else {"nodes": [], "edges": []}))
        snap_spec = copy.deepcopy(dashboard_spec if dashboard_spec is not None else (prev_rev.get("dashboard_spec") if prev_rev else None))
        snap_html = dashboard_html if dashboard_html is not None else (prev_rev.get("dashboard_html") if prev_rev else None)
        snap_layout = copy.deepcopy(designer_layout if designer_layout is not None else (prev_rev.get("designer_layout") if prev_rev else None))

        diff = {
            "flow": _compute_flow_diff(prev_rev.get("flow") if prev_rev else None, snap_flow),
            "dashboard": _compute_dashboard_diff(prev_rev.get("dashboard_spec") if prev_rev else None, snap_spec),
        }
        snapshot = {
            "rev_id": rev_id,
            "parent_rev_id": prev_id,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "actor": actor,
            "prompt": (prompt or "")[:2000],
            "summary": (summary or f"Revision {rev_id}")[:500],
            "diff": diff,
            "flow": snap_flow,
            "dashboard_spec": snap_spec,
            "dashboard_html": snap_html,
            "designer_layout": snap_layout,
        }
        rev_path = os.path.join(_revisions_dir(pid), f"{rev_id}.json")
        _atomic_write_json(rev_path, snapshot)

        idx.setdefault("revisions", []).append(
            {
                "rev_id": rev_id,
                "parent_rev_id": prev_id,
                "timestamp": snapshot["timestamp"],
                "actor": actor,
                "summary": snapshot["summary"],
                "prompt": snapshot["prompt"][:240],
                "diff": diff,
            }
        )
        idx["head_rev_id"] = rev_id
        idx["redo_stack"] = []
        _atomic_write_json(_index_path(pid), idx)
        return snapshot


def list_revisions(project_id: str) -> Dict[str, Any]:
    pid = sanitize_project_id(project_id)
    idx = _load_index(pid)
    return {
        "project_id": pid,
        "head_rev_id": idx.get("head_rev_id"),
        "can_undo": bool(idx.get("head_rev_id") and _parent_of(idx, idx.get("head_rev_id"))),
        "can_redo": bool(idx.get("redo_stack")),
        "redo_stack": list(idx.get("redo_stack") or []),
        "revisions": list(reversed(idx.get("revisions") or [])),
    }


def _parent_of(idx: Dict[str, Any], rev_id: Optional[str]) -> Optional[str]:
    if not rev_id:
        return None
    for entry in idx.get("revisions") or []:
        if entry.get("rev_id") == rev_id:
            return entry.get("parent_rev_id")
    return None


def get_revision(project_id: str, rev_id: Optional[str]) -> Optional[Dict[str, Any]]:
    if not rev_id:
        return None
    pid = sanitize_project_id(project_id)
    safe_rev = "".join(c for c in str(rev_id) if c.isalnum() or c in "-_")
    path = os.path.join(_revisions_dir(pid), f"{safe_rev}.json")
    return _read_json(path)


def diff_revisions(project_id: str, rev_a: str, rev_b: str) -> Dict[str, Any]:
    a = get_revision(project_id, rev_a)
    b = get_revision(project_id, rev_b)
    if not a or not b:
        raise KeyError("One or both revision IDs were not found.")
    return {
        "from_rev": rev_a,
        "to_rev": rev_b,
        "flow": _compute_flow_diff(a.get("flow"), b.get("flow")),
        "dashboard": _compute_dashboard_diff(a.get("dashboard_spec"), b.get("dashboard_spec")),
    }


def _restore_snapshot_files(project_id: str, snap: Dict[str, Any]) -> None:
    from core.project_store import save_project_flow

    if snap.get("flow") is not None:
        save_project_flow(project_id, snap["flow"])
    if snap.get("dashboard_spec") is not None:
        spec_path = os.path.join(get_project_subdir(project_id, "dashboard"), "dashboard_spec.json")
        _atomic_write_json(spec_path, snap["dashboard_spec"])
    if snap.get("dashboard_html") is not None:
        html_path = os.path.join(get_project_subdir(project_id, "dashboard"), "index.html")
        os.makedirs(os.path.dirname(html_path), exist_ok=True)
        with open(html_path, "w", encoding="utf-8") as fh:
            fh.write(str(snap["dashboard_html"]))
    if snap.get("designer_layout") is not None:
        layout_path = os.path.join(get_project_subdir(project_id, "dashboard"), "designer_layout.json")
        _atomic_write_json(layout_path, snap["designer_layout"])


def undo(project_id: str) -> Dict[str, Any]:
    pid = sanitize_project_id(project_id)
    with _proj_lock(pid):
        idx = _load_index(pid)
        head = idx.get("head_rev_id")
        parent = _parent_of(idx, head)
        if not parent:
            return {"status": "no_op", "message": "Already at the earliest revision.", "head_rev_id": head}
        snap = get_revision(pid, parent)
        if not snap:
            raise KeyError(f"Parent revision '{parent}' snapshot missing.")
        _restore_snapshot_files(pid, snap)
        redo_stack = list(idx.get("redo_stack") or [])
        if head:
            redo_stack.append(head)
        idx["head_rev_id"] = parent
        idx["redo_stack"] = redo_stack
        _atomic_write_json(_index_path(pid), idx)
        return {"status": "success", "restored_rev_id": parent, "head_rev_id": parent, "flow": snap.get("flow"), "dashboard_spec": snap.get("dashboard_spec")}


def redo(project_id: str) -> Dict[str, Any]:
    pid = sanitize_project_id(project_id)
    with _proj_lock(pid):
        idx = _load_index(pid)
        redo_stack = list(idx.get("redo_stack") or [])
        if not redo_stack:
            return {"status": "no_op", "message": "Nothing to redo.", "head_rev_id": idx.get("head_rev_id")}
        target = redo_stack.pop()
        snap = get_revision(pid, target)
        if not snap:
            raise KeyError(f"Redo revision '{target}' snapshot missing.")
        _restore_snapshot_files(pid, snap)
        idx["head_rev_id"] = target
        idx["redo_stack"] = redo_stack
        _atomic_write_json(_index_path(pid), idx)
        return {"status": "success", "restored_rev_id": target, "head_rev_id": target, "flow": snap.get("flow"), "dashboard_spec": snap.get("dashboard_spec")}


def rollback(project_id: str, rev_id: str) -> Dict[str, Any]:
    pid = sanitize_project_id(project_id)
    with _proj_lock(pid):
        snap = get_revision(pid, rev_id)
        if not snap:
            raise KeyError(f"Revision '{rev_id}' not found.")
        _restore_snapshot_files(pid, snap)
        new_rev = None
        # Record rollback as a new forward revision so history remains append-only & undoable.
        idx = _load_index(pid)
        prev_id = idx.get("head_rev_id")
        seq = len(idx.get("revisions") or []) + 1
        new_id = f"rev_{seq:04d}"
        new_snap = {
            **copy.deepcopy(snap),
            "rev_id": new_id,
            "parent_rev_id": prev_id,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "actor": "rollback",
            "summary": f"Rollback to {rev_id}",
            "prompt": f"Rollback to {rev_id}",
        }
        _atomic_write_json(os.path.join(_revisions_dir(pid), f"{new_id}.json"), new_snap)
        idx.setdefault("revisions", []).append(
            {
                "rev_id": new_id,
                "parent_rev_id": prev_id,
                "timestamp": new_snap["timestamp"],
                "actor": "rollback",
                "summary": new_snap["summary"],
                "prompt": new_snap["prompt"],
                "diff": new_snap.get("diff") or {},
            }
        )
        idx["head_rev_id"] = new_id
        idx["redo_stack"] = []
        _atomic_write_json(_index_path(pid), idx)
        new_rev = new_id
        return {
            "status": "success",
            "rolled_back_to": rev_id,
            "head_rev_id": new_rev,
            "flow": new_snap.get("flow"),
            "dashboard_spec": new_snap.get("dashboard_spec"),
        }


def ensure_baseline_revision(
    project_id: str,
    flow: Optional[Dict[str, Any]] = None,
    actor: str = "system",
    summary: str = "Baseline workflow snapshot",
) -> Optional[Dict[str, Any]]:
    """Record an initial baseline revision if none exists yet and flow has content."""
    pid = sanitize_project_id(project_id)
    idx = _load_index(pid)
    if idx.get("head_rev_id"):
        return None
    if not isinstance(flow, dict) or not (flow.get("nodes") or flow.get("edges")):
        return None
    return commit_revision(
        project_id=pid,
        flow=flow,
        actor=actor,
        prompt="",
        summary=summary,
    )


def commit_if_flow_changed(
    project_id: str,
    flow: Dict[str, Any],
    actor: str = "user",
    prompt: str = "",
    summary: str = "Saved workflow changes",
) -> Optional[Dict[str, Any]]:
    """Commit a revision only when the workflow graph changed relative to head_rev_id."""
    if not isinstance(flow, dict):
        return None
    pid = sanitize_project_id(project_id)
    idx = _load_index(pid)
    head_id = idx.get("head_rev_id")
    if not head_id:
        if not (flow.get("nodes") or flow.get("edges")):
            return None
        return commit_revision(pid, flow=flow, actor=actor, prompt=prompt, summary=summary)
    head_snap = get_revision(pid, head_id) or {}
    head_flow = head_snap.get("flow") or {}
    old_sig = json.dumps({"nodes": head_flow.get("nodes") or [], "edges": head_flow.get("edges") or []}, sort_keys=True, default=str)
    new_sig = json.dumps({"nodes": flow.get("nodes") or [], "edges": flow.get("edges") or []}, sort_keys=True, default=str)
    if old_sig == new_sig:
        return None
    return commit_revision(pid, flow=flow, actor=actor, prompt=prompt, summary=summary)


class VersionStore:
    """Object-oriented facade over per-project revision history operations."""

    def save_revision(
        self,
        project_id: str,
        flow: Optional[Dict[str, Any]] = None,
        source: str = "agent",
        message: str = "",
        summary: str = "",
        dashboard_spec: Optional[Dict[str, Any]] = None,
        dashboard_html: Optional[str] = None,
        designer_layout: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        return commit_revision(
            project_id=project_id,
            flow=flow,
            dashboard_spec=dashboard_spec,
            dashboard_html=dashboard_html,
            designer_layout=designer_layout,
            actor=source or "agent",
            prompt=message,
            summary=summary or message or f"Revision ({source or 'agent'})",
        )

    commit_revision = staticmethod(commit_revision)
    ensure_baseline_revision = staticmethod(ensure_baseline_revision)
    commit_if_flow_changed = staticmethod(commit_if_flow_changed)
    list_revisions = staticmethod(list_revisions)
    get_revision = staticmethod(get_revision)
    diff_revisions = staticmethod(diff_revisions)
    undo = staticmethod(undo)
    redo = staticmethod(redo)
    rollback = staticmethod(rollback)
