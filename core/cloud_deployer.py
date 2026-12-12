"""Secure one-click Supabase + Vercel deployment for a project dashboard.

Provider credentials are accepted for the duration of a request and persisted
only in Caldrexa's encrypted vault. The Vercel deployment is a static snapshot
of the current dashboard; it never embeds a Supabase management token or a
service-role key in browser code.
"""

from __future__ import annotations

import hashlib
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional

from core.project_store import get_project_root, load_project_flow, load_project_live, sanitize_project_id


class CloudDeploymentError(RuntimeError):
    pass


def _json_request(
    method: str,
    url: str,
    *,
    token: str,
    body: Optional[Any] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: int = 30,
) -> Any:
    request_headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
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


def validate_credentials(
    *,
    vercel_token: str,
    supabase_access_token: str,
    supabase_project_ref: str,
    vercel_team_id: str = "",
) -> Dict[str, Any]:
    if not vercel_token:
        raise CloudDeploymentError("Vercel access token is required.")
    if not supabase_access_token:
        raise CloudDeploymentError("Supabase personal access token or OAuth token is required.")
    vercel_url = "https://api.vercel.com/v2/user"
    if vercel_team_id:
        vercel_url += "?" + urllib.parse.urlencode({"teamId": vercel_team_id})
    vercel_user = _json_request("GET", vercel_url, token=vercel_token)
    supabase_project = _provider_project(supabase_project_ref, supabase_access_token)
    return {
        "vercel": {
            "connected": True,
            "user": (vercel_user.get("user") or vercel_user) if isinstance(vercel_user, dict) else {},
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
    # The query endpoint accepts SQL. Escaping is explicit; values never come
    # from an untrusted SQL fragment or identifier.
    sql = (
        "insert into public.caldrexa_deployment_snapshots "
        "(deployment_key, project_id, snapshot, updated_at) values "
        f"('{key.replace(chr(39), chr(39) * 2)}', "
        f"'{project_id.replace(chr(39), chr(39) * 2)}', "
        f"'{encoded.replace(chr(39), chr(39) * 2)}'::jsonb, now()) "
        "on conflict (deployment_key) do update set project_id=excluded.project_id, "
        "snapshot=excluded.snapshot, updated_at=now();"
    )
    _run_supabase_sql(project_ref, token, sql)


def _static_dashboard_html(project_id: str, html: str, snapshot: Dict[str, Any], deployment_key: str) -> str:
    payload = {
        "project_id": project_id,
        "dashboard": snapshot,
        "alerts": [],
        "running": False,
        "audit": [],
        "static_deployment": True,
    }
    encoded = json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c")
    safe_key = json.dumps(deployment_key)
    shim = f"""<script id=\"caldrexa-cloud-static-runtime\">
(() => {{
  const snapshot = {encoded};
  const deploymentKey = {safe_key};
  const originalFetch = window.fetch.bind(window);
  window.fetch = (input, init) => {{
    const url = typeof input === 'string' ? input : (input && input.url) || '';
    if (url.includes('/api/apps/{project_id}/live') || url.includes('/api/apps/{project_id}/run')) {{
      return Promise.resolve(new Response(JSON.stringify(snapshot), {{
        status: 200,
        headers: {{ 'Content-Type': 'application/json', 'X-Caldrexa-Deployment-Key': deploymentKey }}
      }}));
    }}
    return originalFetch(input, init);
  }};
  window.CALDREXA_STATIC_DEPLOYMENT = true;
}})();
</script>
"""
    match = re.search(r"</head>", html or "", flags=re.IGNORECASE)
    if match:
        return html[: match.start()] + shim + html[match.start() :]
    return shim + (html or "")


def _upload_vercel_file(token: str, filename: str, content: bytes, team_id: str = "") -> str:
    digest = hashlib.sha1(content).hexdigest()
    query = ("?" + urllib.parse.urlencode({"teamId": team_id})) if team_id else ""
    request = urllib.request.Request(
        f"https://api.vercel.com/v2/files{query}",
        data=content,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/octet-stream",
            "Content-Length": str(len(content)),
            "x-vercel-digest": digest,
            "x-vercel-filename": filename,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            if response.status not in (200, 201, 202, 204):
                raise CloudDeploymentError(f"Vercel file upload failed ({response.status}).")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        # A digest already present is safe to reuse.
        if exc.code not in (409,):
            if exc.code == 403:
                token_hint = ""
                if token.startswith("vck_"):
                    token_hint = " The supplied vck_ credential is a Vercel API key; create a vcp_ Personal Access Token with deployment write permission instead."
                raise CloudDeploymentError(
                    "Vercel denied file upload (403). Use a Vercel token with deployment/file-upload permission "
                    "and set the matching Vercel Team ID when the token belongs to a team." + token_hint
                ) from exc
            raise CloudDeploymentError(f"Vercel file upload failed ({exc.code}): {raw[:400]}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise CloudDeploymentError(f"Vercel file upload connection failed: {exc}") from exc
    return digest


def _create_vercel_deployment(
    token: str,
    name: str,
    filename: str,
    digest: str,
    size: int,
    team_id: str = "",
    target: str = "production",
) -> Dict[str, Any]:
    query = ("?" + urllib.parse.urlencode({"teamId": team_id})) if team_id else ""
    body = {
        "name": name,
        "target": target if target in {"production", "preview"} else "production",
        "files": [{"file": filename, "sha": digest, "size": size}],
        "projectSettings": {"framework": None},
    }
    result = _json_request("POST", f"https://api.vercel.com/v13/deployments{query}", token=token, body=body, timeout=60)
    if not isinstance(result, dict):
        raise CloudDeploymentError("Vercel returned an invalid deployment response.")
    url = result.get("url") or result.get("alias", [None])[0]
    if url and not str(url).startswith("http"):
        url = f"https://{url}"
    return {
        "id": result.get("id") or result.get("uid"),
        "url": url,
        "ready_state": result.get("readyState") or result.get("readyState"),
        "project_id": result.get("projectId"),
        "raw": {k: result.get(k) for k in ("id", "uid", "url", "readyState", "projectId") if k in result},
    }


def deploy_static_dashboard(
    *,
    project_id: str,
    vercel_token: str,
    vercel_project_name: str = "",
    vercel_team_id: str = "",
    vercel_target: str = "production",
    snapshot_override: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Deploy the current dashboard snapshot to Vercel.

    This is intentionally independent from Supabase so the Vercel node can be
    composed with a separate Supabase node in a workflow. No provider secret
    is embedded in the generated browser bundle.
    """
    if not vercel_token:
        raise CloudDeploymentError("Vercel access token is required.")
    pid = sanitize_project_id(project_id)
    project_dir = get_project_root(pid)
    dashboard_file = project_dir + "/dashboard/index.html"
    try:
        with open(dashboard_file, "r", encoding="utf-8") as handle:
            dashboard_html = handle.read()
    except OSError as exc:
        raise CloudDeploymentError(f"Dashboard for project '{pid}' is not generated yet.") from exc

    flow = load_project_flow(pid)
    live = load_project_live(pid)
    snapshot = snapshot_override if isinstance(snapshot_override, dict) else (live if isinstance(live, dict) else {})
    deployment_key = hashlib.sha256(f"{pid}:vercel".encode()).hexdigest()[:24]
    static_html = _static_dashboard_html(pid, dashboard_html, snapshot, deployment_key)
    project_name = re.sub("[^a-z0-9-]+", "-", (vercel_project_name or f"caldrexa-{pid}").lower()).strip("-")[:52]
    if len(project_name) < 3:
        project_name = f"caldrexa-{pid}"[:52]

    content = static_html.encode("utf-8")
    digest = _upload_vercel_file(vercel_token, "index.html", content, team_id=vercel_team_id)
    deployment = _create_vercel_deployment(
        vercel_token,
        project_name,
        "index.html",
        digest,
        len(content),
        team_id=vercel_team_id,
        target=vercel_target,
    )
    return {
        "status": "deployed",
        "project_id": pid,
        "project_name": project_name,
        "deployment_key": deployment_key,
        "vercel": deployment,
        "workflow_title": flow.get("flow_title") if isinstance(flow, dict) else None,
        "snapshot": {"project_id": pid, "keys": sorted(snapshot.keys()) if isinstance(snapshot, dict) else []},
        "steps": [
            {"id": "vercel_upload", "status": "completed", "label": "Dashboard uploaded to Vercel"},
            {"id": "vercel_deploy", "status": "completed", "label": "Vercel deployment created"},
        ],
    }


def one_click_deploy(
    *,
    project_id: str,
    vercel_token: str,
    supabase_access_token: str,
    supabase_project_ref: str,
    vercel_project_name: str = "",
    vercel_team_id: str = "",
    vercel_target: str = "production",
) -> Dict[str, Any]:
    pid = sanitize_project_id(project_id)

    validation = validate_credentials(
        vercel_token=vercel_token,
        supabase_access_token=supabase_access_token,
        supabase_project_ref=supabase_project_ref,
        vercel_team_id=vercel_team_id,
    )
    live = load_project_live(pid)
    snapshot = live if isinstance(live, dict) else {}
    deployment_key = hashlib.sha256(f"{pid}:{supabase_project_ref}".encode()).hexdigest()[:24]

    _ensure_snapshot_table(supabase_project_ref, supabase_access_token)
    _save_snapshot(supabase_project_ref, supabase_access_token, deployment_key, pid, snapshot)
    deployment = deploy_static_dashboard(
        project_id=pid,
        vercel_token=vercel_token,
        vercel_project_name=vercel_project_name,
        vercel_team_id=vercel_team_id,
        vercel_target=vercel_target,
        snapshot_override=snapshot,
    )
    return {
        "status": "deployed",
        "project_id": pid,
        "project_name": deployment["project_name"],
        "deployment_key": deployment_key,
        "vercel": deployment["vercel"],
        "supabase": {
            "project_ref": supabase_project_ref,
            "project_name": validation["supabase"]["project"].get("name"),
            "snapshot_table": "public.caldrexa_deployment_snapshots",
        },
        "steps": [
            {"id": "validate", "status": "completed", "label": "Provider access validated"},
            {"id": "supabase_schema", "status": "completed", "label": "Supabase snapshot table ready"},
            {"id": "supabase_snapshot", "status": "completed", "label": "Current project snapshot saved"},
            {"id": "vercel_upload", "status": "completed", "label": "Dashboard uploaded to Vercel"},
            {"id": "vercel_deploy", "status": "completed", "label": "Vercel deployment created"},
        ],
    }
