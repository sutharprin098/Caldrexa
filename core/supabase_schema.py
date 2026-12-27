# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Supabase schema verification and automatic DDL bootstrapper for Caldrexa."""

from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

REQUIRED_TABLES: List[str] = [
    "caldrexa_users",
    "caldrexa_downloads",
    "caldrexa_contacts",
    "caldrexa_preregistrations",
    "caldrexa_consent_logs",
    "caldrexa_chat_logs",
    "caldrexa_user_telemetry",
    "caldrexa_bug_reports",
    "caldrexa_blog_posts",
    "caldrexa_desktop_codes",
]

_SCHEMA_PATH = Path(__file__).resolve().parent.parent / "scripts" / "supabase_schema.sql"
_BOOTSTRAP_LOCK = threading.Lock()
_BOOTSTRAP_ATTEMPTED = False


def get_schema_sql() -> str:
    return _SCHEMA_PATH.read_text(encoding="utf-8")


def _vault_or_env(name: str) -> str:
    val = (os.environ.get(name) or "").strip()
    if val:
        return val
    try:
        from core.secrets_vault import get_secret
        return (get_secret(name) or "").strip()
    except Exception:
        return ""


def _supabase_project_ref(explicit_ref: Optional[str] = None, supabase_url: Optional[str] = None) -> str:
    ref = (explicit_ref or _vault_or_env("SUPABASE_PROJECT_REF")).strip()
    if ref:
        return ref
    url = (supabase_url or _vault_or_env("SUPABASE_URL")).strip()
    if ".supabase.co" in url:
        host = urllib.parse.urlparse(url).hostname or ""
        return host.split(".")[0]
    return ""


def check_supabase_tables(
    supabase_url: Optional[str] = None,
    supabase_key: Optional[str] = None,
    timeout: int = 5,
) -> Dict[str, Any]:
    """Check which required Caldrexa tables exist in Supabase PostgREST."""
    url = (supabase_url or _vault_or_env("SUPABASE_URL")).rstrip("/")
    key = (supabase_key or _vault_or_env("SUPABASE_SERVICE_ROLE_KEY") or _vault_or_env("SUPABASE_ANON_KEY")).strip()
    if not url or not key:
        return {"configured": False, "ready": False, "present": [], "missing": list(REQUIRED_TABLES), "error": "Supabase URL or key not configured"}

    headers = {"apikey": key, "Accept": "application/json"}
    if not key.startswith("sb_"):
        headers["Authorization"] = f"Bearer {key}"

    present: List[str] = []
    missing: List[str] = []
    errors: List[str] = []
    for table in REQUIRED_TABLES:
        req = urllib.request.Request(f"{url}/rest/v1/{table}?select=*&limit=1", headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status < 400:
                    present.append(table)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            if exc.code == 404 or "PGRST205" in body:
                missing.append(table)
            else:
                errors.append(f"{table}: HTTP {exc.code}: {body[:160]}")
        except Exception as exc:
            errors.append(f"{table}: {exc}")

    return {
        "configured": True,
        "ready": len(missing) == 0 and len(errors) == 0,
        "present": present,
        "missing": missing,
        "errors": errors,
        "sql_path": "scripts/supabase_schema.sql",
    }


def ensure_supabase_schema(
    access_token: Optional[str] = None,
    project_ref: Optional[str] = None,
    force: bool = False,
) -> Dict[str, Any]:
    """Apply `scripts/supabase_schema.sql` via Supabase Management API when a valid access token is configured."""
    global _BOOTSTRAP_ATTEMPTED
    with _BOOTSTRAP_LOCK:
        if _BOOTSTRAP_ATTEMPTED and not force:
            return {"status": "skipped", "detail": "Bootstrap already attempted in this process", "sql_path": "scripts/supabase_schema.sql"}
        _BOOTSTRAP_ATTEMPTED = True

    token = (access_token or _vault_or_env("SUPABASE_ACCESS_TOKEN")).strip()
    ref = _supabase_project_ref(project_ref)
    if not token or not ref:
        return {
            "status": "needs_token",
            "detail": "Set a valid SUPABASE_ACCESS_TOKEN (sbp_...) and SUPABASE_PROJECT_REF, or run scripts/supabase_schema.sql in the Supabase SQL Editor.",
            "sql_path": "scripts/supabase_schema.sql",
        }

    sql = get_schema_sql()
    req = urllib.request.Request(
        f"https://api.supabase.com/v1/projects/{urllib.parse.quote(ref)}/database/query",
        data=json.dumps({"query": sql}).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "Caldrexa/2.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return {"status": "ready", "project_ref": ref, "response": raw[:300], "sql_path": "scripts/supabase_schema.sql"}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        return {
            "status": "needs_token" if exc.code == 401 else "error",
            "http_status": exc.code,
            "detail": f"Supabase Management API ({exc.code}): {detail}. Run scripts/supabase_schema.sql in Supabase SQL Editor or refresh SUPABASE_ACCESS_TOKEN.",
            "sql_path": "scripts/supabase_schema.sql",
        }
    except Exception as exc:
        return {"status": "error", "detail": str(exc), "sql_path": "scripts/supabase_schema.sql"}
