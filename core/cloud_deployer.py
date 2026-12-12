"""Provider helpers for Render publishing and Supabase persistence.

Render hosts the complete Caldrexa application (web/API plus the background
processing service). Supabase stores SQL-managed project metadata and result
snapshots. Provider credentials are accepted for a request and kept only in
Caldrexa's encrypted local vault.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional


class CloudDeploymentError(RuntimeError):
    pass


def _json_request(
    method: str,
    url: str,
    *,
    token: str = "",
    body: Optional[Any] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: int = 30,
) -> Any:
    request_headers = {"Accept": "application/json"}
    if token:
        request_headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        request_headers["Content-Type"] = "application/json"
    request_headers.update(headers or {})
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, headers=request_headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
            if not raw:
                return {}
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                return {"raw": raw}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(raw)
        except json.JSONDecodeError:
            detail = raw[:500]
        if isinstance(detail, dict):
            detail = detail.get("error") or detail.get("message") or detail
        raise CloudDeploymentError(f"Provider request failed ({exc.code}): {detail}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise CloudDeploymentError(f"Provider connection failed: {exc}") from exc


def _provider_project(ref: str, token: str) -> Dict[str, Any]:
    if not re.fullmatch(r"[a-z0-9]{5,32}", ref or ""):
        raise CloudDeploymentError("Supabase project ref must be the 5–32 character project ref.")
    result = _json_request("GET", f"https://api.supabase.com/v1/projects/{urllib.parse.quote(ref)}", token=token)
    return result if isinstance(result, dict) else {}


def _render_account(api_key: str) -> Dict[str, Any]:
    if not api_key:
        raise CloudDeploymentError("Render API key is required.")
    result = _json_request("GET", "https://api.render.com/v1/owners?limit=5", token=api_key)
    if not isinstance(result, list) or not result:
        raise CloudDeploymentError("Render returned no accessible workspace.")
    owner = result[0].get("owner") or result[0]
    return owner if isinstance(owner, dict) else {}


def validate_credentials(
    *,
    render_api_key: str,
    supabase_access_token: str,
    supabase_project_ref: str,
) -> Dict[str, Any]:
    if not render_api_key:
        raise CloudDeploymentError("Render API key is required.")
    if not supabase_access_token:
        raise CloudDeploymentError("Supabase Management API token is required.")
    owner = _render_account(render_api_key)
    supabase_project = _provider_project(supabase_project_ref, supabase_access_token)
    return {
        "render": {
            "connected": True,
            "owner": {k: owner.get(k) for k in ("id", "name", "email") if owner.get(k)},
        },
        "supabase": {
            "connected": True,
            "project": {
                "id": supabase_project.get("id") or supabase_project_ref,
                "ref": supabase_project.get("ref") or supabase_project_ref,
                "name": supabase_project.get("name") or "Supabase project",
                "region": supabase_project.get("region"),
                "status": supabase_project.get("status"),
            },
        },
    }


def _run_supabase_sql(project_ref: str, token: str, query: str) -> Any:
    return _json_request(
        "POST",
        f"https://api.supabase.com/v1/projects/{urllib.parse.quote(project_ref)}/database/query",
        token=token,
        body={"query": query},
        timeout=45,
    )


def _ensure_snapshot_table(project_ref: str, token: str) -> None:
    _run_supabase_sql(
        project_ref,
        token,
        """
        create table if not exists public.caldrexa_deployment_snapshots (
          deployment_key text primary key,
          project_id text not null,
          snapshot jsonb not null,
          updated_at timestamptz not null default now()
        );
        create index if not exists caldrexa_deployment_snapshots_project_idx
          on public.caldrexa_deployment_snapshots(project_id);
        alter table public.caldrexa_deployment_snapshots enable row level security;
        """.strip(),
    )


def _save_snapshot(project_ref: str, token: str, key: str, project_id: str, snapshot: Dict[str, Any]) -> None:
    encoded = json.dumps(snapshot, separators=(",", ":"), ensure_ascii=False)
    escape = lambda value: str(value).replace("'", "''")
    sql = (
        "insert into public.caldrexa_deployment_snapshots "
        "(deployment_key, project_id, snapshot, updated_at) values "
        f"('{escape(key)}', '{escape(project_id)}', '{escape(encoded)}'::jsonb, now()) "
        "on conflict (deployment_key) do update set project_id=excluded.project_id, "
        "snapshot=excluded.snapshot, updated_at=now();"
    )
    _run_supabase_sql(project_ref, token, sql)
