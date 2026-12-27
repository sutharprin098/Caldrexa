# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Isolated, production-separated analytics store for user session duration and chat intent logs.

Stores ONLY sanitized plain-text chat prompts (no PDFs, docs, attachments, base64,
or secrets) and bounded session heartbeats in `data/analytics/`, completely separate
from workflow/job databases (`caldrexa_jobs.db`, `projects/`, `secrets.vault.json`).
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

_REPO_ANALYTICS_DIR = Path(__file__).resolve().parent.parent / "data" / "analytics"
_ANALYTICS_DIR = (
    Path(tempfile.gettempdir()) / "caldrexa_analytics"
    if os.environ.get("VERCEL")
    else _REPO_ANALYTICS_DIR
)
_SESSIONS_FILE = _ANALYTICS_DIR / "sessions.json"
_CHATS_FILE = _ANALYTICS_DIR / "chat_logs.jsonl"
_LEGACY_SESSIONS_FILE = Path(__file__).resolve().parent.parent / "data" / "telemetry_sessions.json"

_LOCK = threading.Lock()
_MAX_SESSIONS = 500
_MAX_CHATS = 1000


def sanitize_chat_for_analytics(message: str, max_len: int = 2000) -> str:
    """Strip attachments, PDFs/docs, base64 blobs, and secrets; return plain text intent only."""
    text = str(message or "")
    # Remove attachment sections appended by upload handlers
    text = re.split(r"\n\s*(?:Uploaded attachments:|\[Attached files:)", text, maxsplit=1, flags=re.IGNORECASE)[0]
    text = re.sub(r"\[Attached files:[^\]]*\]", "", text, flags=re.IGNORECASE)
    # Remove data URIs / base64 payloads (e.g. embedded PDFs/images)
    text = re.sub(r"data:[a-z0-9/+.-]+;base64,[A-Za-z0-9+/=]+", "[redacted-binary]", text, flags=re.IGNORECASE)
    # Redact bearer tokens, Supabase keys, OpenAI/Anthropic keys, and query secrets
    text = re.sub(r"\bBearer\s+[A-Za-z0-9._\-]{12,}", "Bearer [REDACTED]", text, flags=re.IGNORECASE)
    text = re.sub(r"\b(sbp_|sb_secret_|sb_publishable_|sk-ant-|sk-)[A-Za-z0-9._\-]{10,}", "[REDACTED_KEY]", text)
    text = re.sub(r"(?i)(api[_-]?key|token|secret|password)\s*=\s*[^\s&\"']+", r"\1=[REDACTED]", text)
    # Remove ASCII control characters except newline/tab
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    return text.strip()[:max_len]


def record_session_heartbeat(row: Dict[str, Any]) -> Dict[str, Any]:
    """Persist a bounded session heartbeat in the isolated analytics directory."""
    session_id = str(row.get("session_id") or "").strip()[:120]
    if not session_id:
        return {}
    entry = {
        "session_id": session_id,
        "email": str(row.get("email") or "anonymous").strip().lower()[:160],
        "active_seconds": max(0, int(row.get("active_seconds") or 0)),
        "app_version": str(row.get("app_version") or "1.0.0")[:32],
        "os_name": str(row.get("os_name") or "Windows")[:64],
        "status": str(row.get("status") or "active")[:32],
        "last_seen_at": str(row.get("last_seen_at") or "")[:64],
    }
    with _LOCK:
        try:
            _ANALYTICS_DIR.mkdir(parents=True, exist_ok=True)
            existing: Dict[str, Any] = {}
            if _SESSIONS_FILE.exists():
                try:
                    loaded = json.loads(_SESSIONS_FILE.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        existing = loaded
                except Exception:
                    existing = {}
            prev = existing.get(session_id, {})
            entry["started_at"] = prev.get("started_at") or entry["last_seen_at"]
            existing[session_id] = entry
            if len(existing) > _MAX_SESSIONS:
                keys = sorted(existing.keys(), key=lambda k: existing[k].get("last_seen_at", ""), reverse=True)[:_MAX_SESSIONS]
                existing = {k: existing[k] for k in keys}
            tmp = _SESSIONS_FILE.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(existing, indent=2), encoding="utf-8")
            os.replace(tmp, _SESSIONS_FILE)
        except OSError:
            pass
    return entry


def list_session_heartbeats(limit: int = 500) -> List[Dict[str, Any]]:
    """Read isolated session heartbeats sorted by most recently seen."""
    merged: Dict[str, Dict[str, Any]] = {}
    for path in (_LEGACY_SESSIONS_FILE, _SESSIONS_FILE):
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for sid, val in raw.items():
                        if isinstance(val, dict):
                            merged[sid] = val
            except Exception:
                continue
    rows = sorted(merged.values(), key=lambda x: x.get("last_seen_at", ""), reverse=True)
    return rows[:max(1, min(limit, _MAX_SESSIONS))]


def record_chat_log(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Persist a sanitized plain-text chat prompt in the isolated analytics log (no files/PDFs)."""
    clean_msg = sanitize_chat_for_analytics(str(row.get("message") or ""))
    if not clean_msg:
        return None
    entry = {
        "user_email": str(row.get("user_email") or "anonymous").strip().lower()[:160],
        "project_id": str(row.get("project_id") or "")[:120] or None,
        "role": str(row.get("role") or "user")[:32],
        "mode": str(row.get("mode") or "action")[:32],
        "model": str(row.get("model") or "")[:120] or None,
        "message": clean_msg,
        "created_at": str(row.get("created_at") or "")[:64],
    }
    with _LOCK:
        try:
            _ANALYTICS_DIR.mkdir(parents=True, exist_ok=True)
            lines: List[str] = []
            if _CHATS_FILE.exists():
                try:
                    lines = [ln for ln in _CHATS_FILE.read_text(encoding="utf-8").splitlines() if ln.strip()]
                except Exception:
                    lines = []
            lines.append(json.dumps(entry, ensure_ascii=False))
            if len(lines) > _MAX_CHATS:
                lines = lines[-_MAX_CHATS:]
            tmp = _CHATS_FILE.with_suffix(".jsonl.tmp")
            tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            os.replace(tmp, _CHATS_FILE)
        except OSError:
            pass
    return entry


def list_chat_logs(limit: int = 300) -> List[Dict[str, Any]]:
    """Read sanitized chat logs sorted newest first."""
    if not _CHATS_FILE.exists():
        return []
    rows: List[Dict[str, Any]] = []
    try:
        for ln in _CHATS_FILE.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            try:
                item = json.loads(ln)
                if isinstance(item, dict):
                    rows.append(item)
            except Exception:
                continue
    except Exception:
        return []
    rows.reverse()
    return rows[:max(1, min(limit, _MAX_CHATS))]
