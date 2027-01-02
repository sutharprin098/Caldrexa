# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

"""Per-project isolated storage for flows, live data, chat history, alerts, and files."""

import json
import os
import tempfile
import re
import sys
import time
from typing import Any, Dict, List, Optional

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DATA_ROOT = os.path.abspath(os.path.expandvars(os.path.expanduser(
    os.environ.get("CALDREXA_DATA_DIR") or os.path.join(PROJECT_ROOT, "data")
)))
PROJECTS_ROOT = (
    os.path.join(os.path.dirname(_DATA_ROOT), "projects")
    if getattr(sys, "frozen", False)
    else os.path.join(PROJECT_ROOT, "projects")
)
_WORKSPACE_CFG_FILE = os.path.join(_DATA_ROOT, "workspace_config.json")
_VALID_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,32}$")


def get_projects_root() -> str:
    env_dir = (os.environ.get("CALDREXA_PROJECTS_DIR") or "").strip()
    if env_dir:
        os.makedirs(env_dir, exist_ok=True)
        return env_dir
    if os.path.exists(_WORKSPACE_CFG_FILE):
        try:
            with open(_WORKSPACE_CFG_FILE, "r", encoding="utf-8") as f:
                custom = (json.load(f).get("projects_root") or "").strip()
            if custom:
                os.makedirs(custom, exist_ok=True)
                return custom
        except Exception:
            pass
    os.makedirs(PROJECTS_ROOT, exist_ok=True)
    return PROJECTS_ROOT


def set_projects_root(new_dir: str) -> str:
    clean = os.path.abspath(new_dir.strip())
    os.makedirs(clean, exist_ok=True)
    os.makedirs(os.path.dirname(_WORKSPACE_CFG_FILE), exist_ok=True)
    with open(_WORKSPACE_CFG_FILE, "w", encoding="utf-8") as f:
        json.dump({"projects_root": clean, "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")}, f, indent=2)
    return clean


def sanitize_project_id(project_id: Optional[str], fallback: str = "001") -> str:
    pid = (project_id or "").strip()
    if pid and _VALID_ID_RE.match(pid):
        return pid
    cleaned = re.sub(r"[^a-zA-Z0-9_-]", "_", pid).strip("_")[:32]
    return cleaned or fallback


def get_project_root(project_id: str) -> str:
    pid = sanitize_project_id(project_id)
    path = os.path.join(get_projects_root(), pid)
    os.makedirs(path, exist_ok=True)
    return path


def get_project_owner(project_id: str) -> Optional[str]:
    """Return the hosted account bound to a project, if it has an owner."""
    owner = _read_json(os.path.join(get_project_root(project_id), ".owner.json"), {})
    value = owner.get("email") if isinstance(owner, dict) else None
    return str(value).strip().lower() if value else None


def claim_project_owner(project_id: str, email: str) -> bool:
    """Atomically bind an unowned project to one verified account."""
    pid = sanitize_project_id(project_id)
    normalized = str(email or "").strip().lower()
    if not normalized:
        return False
    path = os.path.join(get_project_root(pid), ".owner.json")
    with _project_lock(pid):
        if os.path.lexists(path):
            if os.path.islink(path) or not os.path.isfile(path):
                return False
            existing = _read_json(path, None)
            if not isinstance(existing, dict):
                return False
            existing_email = str(existing.get("email") or "").strip().lower()
            return bool(existing_email) and existing_email == normalized
        _write_json(path, {"email": normalized, "created_at": time.time()})
        return True


import threading

_PROJECT_LOCKS_GUARD = threading.Lock()
_PROJECT_LOCKS: Dict[str, threading.Lock] = {}


def _project_lock(project_id: str) -> threading.Lock:
    pid = sanitize_project_id(project_id)
    with _PROJECT_LOCKS_GUARD:
        lock = _PROJECT_LOCKS.get(pid)
        if lock is None:
            lock = threading.Lock()
            _PROJECT_LOCKS[pid] = lock
        return lock


def get_project_subdir(project_id: str, subdir: str) -> str:
    root = os.path.realpath(get_project_root(project_id))
    safe_sub = os.path.basename(str(subdir or "data").strip()) or "data"
    path = os.path.realpath(os.path.join(root, safe_sub))
    if os.path.commonpath([path, root]) != root:
        raise ValueError(f"Invalid project subdirectory: {subdir}")
    os.makedirs(path, exist_ok=True)
    return path


def _read_json(path: str, default: Any) -> Any:
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path: str, data: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".caldrexa-", suffix=".tmp", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(5):
            try:
                os.replace(tmp_path, path)
                break
            except PermissionError as exc:
                # Windows antivirus/indexers can briefly deny replacement of
                # an existing file even when application writers are locked.
                # Retry only the transient sharing/access-denied cases; all
                # other errors and persistent denials still fail closed.
                if os.name != "nt" or getattr(exc, "winerror", None) not in {5, 32} or attempt == 4:
                    raise
                time.sleep(0.01 * (2 ** attempt))
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


def load_project_flow(project_id: str) -> Dict[str, Any]:
    path = os.path.join(get_project_root(project_id), "flow.json")
    data = _read_json(path, None)
    if isinstance(data, dict):
        # Normalize on read as well as write so older projects cannot expose or
        # execute the removed Human Approval node from a stale flow file.
        from core.workflow_model import normalize_workflow
        nodes, edges = normalize_workflow(data.get("nodes") or [], data.get("edges") or [], data.get("connections"))
        data = dict(data)
        data["nodes"] = nodes
        data["edges"] = edges
        return data
    return {"project_id": sanitize_project_id(project_id), "flow_title": f"Workspace • {project_id}", "nodes": [], "edges": []}


def save_project_flow(project_id: str, flow: Dict[str, Any]) -> Dict[str, Any]:
    pid = sanitize_project_id(project_id)
    from core.secrets_vault import protect_workflow_secrets
    payload = protect_workflow_secrets(flow or {})
    from core.workflow_model import normalize_workflow
    nodes, edges = normalize_workflow(payload.get("nodes") or [], payload.get("edges") or [], payload.get("connections"))
    payload["nodes"] = nodes
    payload["edges"] = edges
    payload["project_id"] = pid
    # Studio can autosave node edits while an explicit save or chat-driven
    # workflow revision is also writing this file. Serialize per project so
    # concurrent atomic replacements cannot collide (notably on Windows).
    with _project_lock(pid):
        _write_json(os.path.join(get_project_root(pid), "flow.json"), payload)
    return payload


def load_project_live(project_id: str) -> Dict[str, Any]:
    return _read_json(os.path.join(get_project_root(project_id), "live_data.json"), {})


def save_project_live(project_id: str, snapshot: Dict[str, Any]) -> None:
    _write_json(os.path.join(get_project_root(project_id), "live_data.json"), snapshot)


def load_project_chat(project_id: str, limit: int = 40) -> List[Dict[str, Any]]:
    rows = _read_json(os.path.join(get_project_root(project_id), "chat_history.json"), [])
    return rows[-limit:] if isinstance(rows, list) else []


def append_project_chat(project_id: str, role: str, content: str, action: Optional[str] = None) -> None:
    with _project_lock(project_id):
        path = os.path.join(get_project_root(project_id), "chat_history.json")
        rows = _read_json(path, [])
        if not isinstance(rows, list):
            rows = []
        rows.append({
            "role": role,
            "content": content,
            "action": action,
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        })
        _write_json(path, rows[-100:])


def load_project_alerts(project_id: str, limit: int = 20) -> List[Dict[str, Any]]:
    rows = _read_json(os.path.join(get_project_root(project_id), "alerts.json"), [])
    if not isinstance(rows, list):
        return []
    return list(reversed(rows[-limit:]))


def append_project_alert(project_id: str, alert: Dict[str, Any]) -> None:
    with _project_lock(project_id):
        path = os.path.join(get_project_root(project_id), "alerts.json")
        rows = _read_json(path, [])
        if not isinstance(rows, list):
            rows = []
        entry = dict(alert or {})
        entry.setdefault("project_id", sanitize_project_id(project_id))
        entry.setdefault("created_at", time.strftime("%Y-%m-%d %H:%M:%S"))
        msg_key = str(entry.get("message") or "").strip()
        if msg_key:
            rows = [r for r in rows if not (isinstance(r, dict) and str(r.get("message") or "").strip() == msg_key)]
        rows.append(entry)
        _write_json(path, rows[-50:])


def list_projects() -> List[Dict[str, Any]]:
    root = get_projects_root()
    os.makedirs(root, exist_ok=True)
    items: List[Dict[str, Any]] = []
    for name in sorted(os.listdir(root)):
        full = os.path.join(root, name)
        if not os.path.isdir(full):
            continue
        flow = _read_json(os.path.join(full, "flow.json"), {})
        has_dash = os.path.exists(os.path.join(full, "dashboard", "index.html"))
        items.append({
            "project_id": name,
            "title": flow.get("flow_title") or f"Project {name}",
            "node_count": len(flow.get("nodes", [])),
            "has_dashboard": has_dash,
            "url": f"/{name}",
            "dashboard_url": f"/{name}/dashboard" if has_dash else None,
        })
    return items
